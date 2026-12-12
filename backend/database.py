# -*- coding: utf-8 -*-
"""数据层：SQLite 连接、建表、默认数据初始化。

本模块只依赖 Python 标准库，保证在任意装了 Python 3.8+ 的电脑上双击即可运行。
"""
import os
import json
import sqlite3
import hashlib
import secrets
import threading
from datetime import datetime, timedelta

_WRITE_LOCK = threading.RLock()

# 工程根目录（本文件位于 <root>/backend/database.py）
BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DATA_DIR = os.path.join(BASE_DIR, "data")
DB_PATH = os.path.join(DATA_DIR, "ledger.db")

SESSION_DAYS = 7          # 登录有效期（天）
PBKDF2_ROUNDS = 60000


# --------------------------------------------------------------------------
# 连接
# --------------------------------------------------------------------------
_CONN = None      # 进程内共享的 SQLite 连接（首次使用时创建）


def get_conn():
    """返回进程内共享的 SQLite 连接。

    不每次新建连接的原因：新建连接本身很快，但首次读取数据库页面在部分文件系统上
    （网络盘、U 盘、虚拟机共享目录、容器叠加层）可能要几百毫秒，表现为“每个接口都
    先卡一下”。复用同一连接可彻底消除这项固定开销。
    共享连接通过 _WRITE_LOCK 串行化访问，多线程下同样安全。
    journal_mode 是数据库文件的持久属性，只在 init_db() 初始化时设置一次；
    这里绝不能重复执行 PRAGMA journal_mode=WAL——该切换需要独占锁，会导致并发请求互等。
    """
    global _CONN
    with _WRITE_LOCK:
        if _CONN is None:
            os.makedirs(DATA_DIR, exist_ok=True)
            conn = sqlite3.connect(DB_PATH, timeout=30, check_same_thread=False)
            conn.row_factory = sqlite3.Row
            conn.execute("PRAGMA busy_timeout=30000")
            _CONN = conn
        return _CONN


def close_conn():
    """关闭共享连接（仅在需要整体释放数据库文件时调用）。"""
    global _CONN
    with _WRITE_LOCK:
        if _CONN is not None:
            try:
                _CONN.close()
            except sqlite3.Error:
                pass
            _CONN = None


def backup_to(dest_path):
    """把数据库完整备份到 dest_path（使用独立连接，不影响共享连接）。"""
    with _WRITE_LOCK:
        src = sqlite3.connect(DB_PATH, timeout=30)
        try:
            dst = sqlite3.connect(dest_path, timeout=30)
            try:
                src.backup(dst)
            finally:
                dst.close()
        finally:
            src.close()
    return dest_path


def query(sql, args=(), one=False):
    with _WRITE_LOCK:
        cur = get_conn().execute(sql, args)
        rows = [dict(r) for r in cur.fetchall()]
    return (rows[0] if rows else None) if one else rows


def execute(sql, args=()):
    with _WRITE_LOCK:
        conn = get_conn()
        try:
            cur = conn.execute(sql, args)
            conn.commit()
            return cur.lastrowid, cur.rowcount
        except sqlite3.Error:
            conn.rollback()
            raise


# --------------------------------------------------------------------------
# 密码
# --------------------------------------------------------------------------
def hash_password(pwd):
    salt = secrets.token_hex(8)
    h = hashlib.pbkdf2_hmac("sha256", pwd.encode("utf-8"),
                            salt.encode("utf-8"), PBKDF2_ROUNDS).hex()
    return salt + "$" + h


def verify_password(pwd, stored):
    if not stored or "$" not in stored:
        return False
    salt, h = stored.split("$", 1)
    calc = hashlib.pbkdf2_hmac("sha256", pwd.encode("utf-8"),
                               salt.encode("utf-8"), PBKDF2_ROUNDS).hex()
    return secrets.compare_digest(calc, h)


# --------------------------------------------------------------------------
# 建表
# --------------------------------------------------------------------------
SCHEMA = """
CREATE TABLE IF NOT EXISTS users (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    username    TEXT UNIQUE NOT NULL,
    password    TEXT NOT NULL,
    real_name   TEXT,
    role        TEXT NOT NULL DEFAULT 'staff',
    duty        TEXT,
    phone       TEXT,
    enabled     INTEGER DEFAULT 1,
    created_at  TEXT,
    last_login  TEXT
);

CREATE TABLE IF NOT EXISTS sessions (
    token       TEXT PRIMARY KEY,
    user_id     INTEGER NOT NULL,
    created_at  TEXT,
    expires_at  TEXT
);

CREATE TABLE IF NOT EXISTS settings (
    key         TEXT PRIMARY KEY,
    value       TEXT
);

CREATE TABLE IF NOT EXISTS ledger_years (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    year        INTEGER UNIQUE NOT NULL,
    is_current  INTEGER DEFAULT 0,
    remark      TEXT
);

CREATE TABLE IF NOT EXISTS categories (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    name        TEXT UNIQUE NOT NULL,
    sort_order  INTEGER DEFAULT 0,
    enabled     INTEGER DEFAULT 1
);

CREATE TABLE IF NOT EXISTS field_defs (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    table_key   TEXT NOT NULL,
    field_key   TEXT NOT NULL,
    label       TEXT NOT NULL,
    ftype       TEXT NOT NULL DEFAULT 'text',
    options     TEXT,
    required    INTEGER DEFAULT 0,
    enabled     INTEGER DEFAULT 1,
    sort_order  INTEGER DEFAULT 0,
    is_system   INTEGER DEFAULT 1,
    width       INTEGER DEFAULT 130,
    UNIQUE(table_key, field_key)
);

CREATE TABLE IF NOT EXISTS records (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    table_key   TEXT NOT NULL,
    year        INTEGER,
    category    TEXT,
    data        TEXT NOT NULL DEFAULT '{}',
    created_by  TEXT,
    created_at  TEXT,
    updated_by  TEXT,
    updated_at  TEXT
);
CREATE INDEX IF NOT EXISTS idx_records_tk ON records(table_key, year, category);

CREATE TABLE IF NOT EXISTS operation_logs (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    username    TEXT,
    action      TEXT,
    detail      TEXT,
    created_at  TEXT
);
"""


# --------------------------------------------------------------------------
# 旧数据库兼容：为已存在的库补齐后续版本新增的列
# --------------------------------------------------------------------------
MIGRATIONS = [
    ("users", "duty", "ALTER TABLE users ADD COLUMN duty TEXT"),
    ("categories", "code", "ALTER TABLE categories ADD COLUMN code TEXT"),
    ("field_defs", "default_show",
     "ALTER TABLE field_defs ADD COLUMN default_show INTEGER DEFAULT 1"),
]


def _ensure_columns(conn):
    for table, col, sql in MIGRATIONS:
        cols = [r["name"] for r in conn.execute("PRAGMA table_info(%s)" % table).fetchall()]
        if col not in cols:
            conn.execute(sql)


# --------------------------------------------------------------------------
# 三类台账默认字段定义
#   结构: (field_key, label, ftype, options, required, sort_order, width)
#   ftype: text / date / number / select / textarea
# --------------------------------------------------------------------------
# 材料台账新增的业务项目（同时用于旧数据库的字段补齐）
# 结构: (field_key, label, ftype, options, required, sort_order, width)
NEW_MATERIAL_FIELDS = [
    ("entrust_unit",  "委托单位", "text", None, 0, 81, 180),
    ("test_category", "检测类别", "text", None, 0, 82, 130),
    ("test_item",     "检测项目", "text", None, 0, 83, 150),
    ("project_part",  "工程部位", "text", None, 0, 84, 150),
]

# 报告收费发放台账后续版本新增的业务项目（同时用于旧数据库的字段补齐）
# 结构: (field_key, label, ftype, options, required, sort_order, width)
NEW_REPORT_FIELDS = [
    ("entrust_unit", "委托单位", "text", None, 0, 65, 190),
    ("pay_unit",     "缴费单位", "text", None, 0, 105, 190),
]

DEFAULT_FIELDS = {
    "materials": [
        ("entrust_date",   "委托日期",            "date",   None, 1, 10, 120),
        ("entrust_no",     "委托编号",            "text",   None, 1, 20, 140),
        ("sample_no",      "样品编号",            "text",   None, 1, 30, 140),
        ("spec",           "规格型号/分类",        "text",   None, 0, 40, 150),
        ("sample_name",    "样品名称",            "text",   None, 1, 50, 140),
        ("quantity",       "点数/组数/构件件数等",  "text",   None, 0, 60, 160),
        ("construction_unit", "施工单位",          "text",   None, 0, 70, 190),
        ("project_name",   "工程名称",            "text",   None, 0, 80, 210),
        ("receiver",       "样品接收/受理人",      "text",   None, 0, 90, 150),
        ("tester",         "样品领取/试验人",      "text",   None, 0, 100, 150),
        ("dispose_approver", "处置批准人",         "text",   None, 0, 110, 130),
        ("dispose_person", "已检样品处置人",       "text",   None, 0, 120, 150),
        ("dispose_date",   "样品处置日期",         "date",   None, 0, 130, 130),
    ] + NEW_MATERIAL_FIELDS,
    "reports": [
        ("entrust_date",   "委托日期",            "date",   None, 1, 10, 120),
        ("entrust_no",     "委托编号",            "text",   None, 1, 20, 140),
        ("sample_no",      "样品编号",            "text",   None, 1, 30, 140),
        ("spec",           "规格型号/分类",        "text",   None, 0, 40, 150),
        ("sample_name",    "样品名称",            "text",   None, 1, 50, 140),
        ("quantity",       "点数/组数/构件件数等",  "text",   None, 0, 60, 160),
        ("entrust_unit",   "委托单位",            "text",   None, 0, 65, 190),
        ("construction_unit", "施工单位",          "text",   None, 0, 70, 190),
        ("project_name",   "工程名称",            "text",   None, 0, 80, 210),
        ("report_receiver", "检测报告领取人",       "text",   None, 0, 90, 150),
        ("receive_date",   "领取日期",             "date",   None, 0, 100, 120),
        ("pay_unit",       "缴费单位",            "text",   None, 0, 105, 190),
        ("settle_method",  "结算方式",            "select",
         ["现金", "转账", "支票", "月结", "未结算", "其他"], 0, 110, 120),
        ("is_settled",     "是否结算",            "select", ["是", "否"], 0, 120, 110),
        ("is_invoiced",    "是否开票",            "select", ["是", "否"], 0, 130, 110),
        ("remark",         "备注",                "textarea", None, 0, 140, 160),
    ],
    "nonconforming": [
        ("supervise_reg_no", "质量监督登记号",      "text", None, 0, 10, 160),
        ("project_name",   "工程名称",            "text", None, 1, 20, 210),
        ("sample_name",    "样品名称",            "text", None, 1, 30, 140),
        ("spec",           "规格型号",            "text", None, 0, 40, 150),
        ("project_part",   "工程部位",            "text", None, 0, 50, 150),
        ("report_no",      "报告编号",            "text", None, 0, 60, 140),
        ("report_date",    "不合格上报日期",        "date", None, 0, 70, 140),
        ("entrust_unit",   "委托单位",            "text", None, 0, 80, 180),
        ("test_category",  "检测类别",            "text", None, 0, 90, 130),
        ("test_item",      "检测项目",            "text", None, 0, 100, 150),
        ("test_result",    "检测结果/结论",        "text", None, 0, 110, 170),
        ("supervise_unit", "监督单位",            "text", None, 0, 120, 170),
        ("supervise_dept", "监督科室",            "text", None, 0, 130, 130),
        ("test_unit",      "检测单位",            "text", None, 0, 140, 170),
    ],
}

# 默认材料类别：只预置类别名称，类别代码由用户按本单位编码规则自定义填写
DEFAULT_CATEGORIES = [
    "水泥", "钢筋（含焊接与机械连接）", "砂石骨料", "混凝土", "砂浆", "墙体材料",
    "防水材料", "沥青及混合料", "土工", "外加剂", "建筑用钢型材", "管材管件",
    "装饰装修材料", "保温节能材料",
]

# 早期版本会自动为上述默认类别写入代码；类别代码应由用户自定义，
# 故启动时把这些“系统生成”的旧代码清空（用户自行改过的其他代码不受影响）
LEGACY_DEFAULT_CODES = {
    "水泥": "SN", "钢筋（含焊接与机械连接）": "GJ", "砂石骨料": "SS",
    "混凝土": "HNT", "砂浆": "SJ", "墙体材料": "QT", "防水材料": "FS",
    "沥青及混合料": "LQ", "土工": "TG", "外加剂": "WJJ", "建筑用钢型材": "XG",
    "管材管件": "GC", "装饰装修材料": "ZS", "保温节能材料": "BW",
}

DEFAULT_SETTINGS = {
    "org_name": "××建设工程质量检测有限公司",
    "system_name": "检测机构检测台账管理系统",
    "logo": "",
    "passcode_required": "1",
    "page_size": "20",
    "allow_staff_delete": "0",
    "passcode_for_batch_update": "1",
    "footer_text": "本系统数据保存在本机 data/ledger.db 文件中，请定期备份。",
}


def _now():
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def init_db():
    """首次运行建表并写入默认数据；已存在则只做兼容性补齐。"""
    os.makedirs(DATA_DIR, exist_ok=True)
    conn = get_conn()
    try:
        # journal_mode 是数据库文件的持久属性，在这里设置一次即可（后续连接不再重复切换）
        conn.execute("PRAGMA journal_mode=WAL")
        conn.commit()
        conn.executescript(SCHEMA)
        # 旧库补齐后续版本新增的列（已存在则跳过）
        _ensure_columns(conn)

        # 默认管理员
        if not conn.execute("SELECT 1 FROM users LIMIT 1").fetchone():
            now = _now()
            conn.execute(
                "INSERT INTO users(username,password,real_name,role,phone,enabled,created_at)"
                " VALUES(?,?,?,?,?,1,?)",
                ("admin", hash_password("admin123"), "系统管理员", "admin", "", now))
            conn.execute(
                "INSERT INTO users(username,password,real_name,role,phone,enabled,created_at)"
                " VALUES(?,?,?,?,?,1,?)",
                ("staff", hash_password("123456"), "检测员（示例）", "staff", "", now))

        # 默认年份
        if not conn.execute("SELECT 1 FROM ledger_years LIMIT 1").fetchone():
            y = datetime.now().year
            for i, yy in enumerate([y - 2, y - 1, y, y + 1]):
                conn.execute(
                    "INSERT OR IGNORE INTO ledger_years(year,is_current,remark)"
                    " VALUES(?,?,?)", (yy, 1 if yy == y else 0, ""))
            # 兜底：确保有一个 current
            conn.execute("UPDATE ledger_years SET is_current=1 WHERE year=?", (y,))

        # 默认材料类别（只写名称，类别代码留空由用户自定义；代码用于按委托编号自动归类）
        if not conn.execute("SELECT 1 FROM categories LIMIT 1").fetchone():
            for i, name in enumerate(DEFAULT_CATEGORIES):
                conn.execute(
                    "INSERT OR IGNORE INTO categories(name,code,sort_order,enabled)"
                    " VALUES(?,?,?,1)", (name, "", i * 10))
        else:
            # 旧库：清空早期版本自动写入的类别代码（类别代码应由用户自定义）
            for name, code in LEGACY_DEFAULT_CODES.items():
                conn.execute(
                    "UPDATE categories SET code='' WHERE name=? AND code=?", (name, code))

        # 默认字段定义
        cnt = conn.execute("SELECT COUNT(*) c FROM field_defs").fetchone()["c"]
        if not cnt:
            for table_key, fields in DEFAULT_FIELDS.items():
                for f in fields:
                    fk, label, ftype, options, req, order, width = f
                    conn.execute(
                        "INSERT INTO field_defs(table_key,field_key,label,ftype,options,"
                        "required,enabled,sort_order,is_system,width)"
                        " VALUES(?,?,?,?,?,?,1,?,1,?)",
                        (table_key, fk, label, ftype,
                         json.dumps(options, ensure_ascii=False) if options else None,
                         req, order, width))
        else:
            # 兼容旧数据库：补齐材料台账新增的业务项目（已存在则跳过，不影响用户的自定义改动）
            for f in NEW_MATERIAL_FIELDS:
                fk, label, ftype, options, req, order, width = f
                conn.execute(
                    "INSERT OR IGNORE INTO field_defs(table_key,field_key,label,ftype,options,"
                    "required,enabled,sort_order,is_system,width)"
                    " VALUES('materials',?,?,?,?,?,1,?,1,?)",
                    (fk, label, ftype,
                     json.dumps(options, ensure_ascii=False) if options else None,
                     req, order, width))
            # 兼容旧数据库：补齐报告收费发放台账后续版本新增的业务项目
            for f in NEW_REPORT_FIELDS:
                fk, label, ftype, options, req, order, width = f
                conn.execute(
                    "INSERT OR IGNORE INTO field_defs(table_key,field_key,label,ftype,options,"
                    "required,enabled,sort_order,is_system,width)"
                    " VALUES('reports',?,?,?,?,?,1,?,1,?)",
                    (fk, label, ftype,
                     json.dumps(options, ensure_ascii=False) if options else None,
                     req, order, width))

        # 默认系统设置
        for k, v in DEFAULT_SETTINGS.items():
            conn.execute("INSERT OR IGNORE INTO settings(key,value) VALUES(?,?)", (k, v))

        conn.commit()
    finally:
        # 共享连接不在初始化结束时关闭，后续请求继续复用
        pass


# --------------------------------------------------------------------------
# 设置读写
# --------------------------------------------------------------------------
def get_settings():
    rows = query("SELECT key,value FROM settings")
    d = dict(DEFAULT_SETTINGS)
    for r in rows:
        d[r["key"]] = r["value"]
    return d


def set_setting(key, value):
    execute("INSERT INTO settings(key,value) VALUES(?,?) "
            "ON CONFLICT(key) DO UPDATE SET value=excluded.value", (key, str(value)))


def get_setting(key, default=""):
    row = query("SELECT value FROM settings WHERE key=?", (key,), one=True)
    return row["value"] if row else default


# --------------------------------------------------------------------------
# 日志
# --------------------------------------------------------------------------
def log(username, action, detail=""):
    try:
        execute("INSERT INTO operation_logs(username,action,detail,created_at)"
                " VALUES(?,?,?,?)", (username, action, detail, _now()))
    except Exception:
        pass
