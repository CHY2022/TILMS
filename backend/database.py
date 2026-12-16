# -*- coding: utf-8 -*-
"""数据层：SQLite 连接、建表、默认数据初始化。

本模块只依赖 Python 标准库，保证在任意装了 Python 3.8+ 的电脑上双击即可运行。
"""
import os
import json
import sqlite3
import hashlib
import secrets
import shutil
import threading
from datetime import datetime, timedelta

_WRITE_LOCK = threading.RLock()

# 工程根目录（本文件位于 <root>/backend/database.py）
BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DATA_DIR = os.path.join(BASE_DIR, "data")
DB_PATH = os.path.join(DATA_DIR, "ledger.db")

SESSION_DAYS = 7          # 登录有效期（天）
PBKDF2_ROUNDS = 60000

# 数据库自身的日志模式。
# 这里刻意用 DELETE（回滚日志）而不是 WAL：WAL 模式下新提交的数据先写进
# ledger.db-wal，主文件并不完整；一旦只复制/覆盖了 ledger.db，或 -wal 被误删、
# 被写坏，轻则表现为「数据丢失」，重则直接报 database disk image is malformed。
# DELETE 模式下 ledger.db 始终是自包含的单文件，复制即可完整备份。
JOURNAL_MODE = "DELETE"

# 自动备份目录与保留份数（每次启动自动做一份，数据库损坏时可回退）
BACKUP_DIR = os.path.join(DATA_DIR, "backups")
AUTO_BACKUP_KEEP = 12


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
    这里绝不能重复执行 PRAGMA journal_mode=...——该切换需要独占锁，会导致并发请求互等。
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
    """关闭共享连接（仅在需要整体释放数据库文件时调用）。

    关闭前做一次 wal_checkpoint，确保没有数据滞留在 -wal 里，
    ledger.db 始终是一份完整、可单独复制的文件。
    """
    global _CONN
    with _WRITE_LOCK:
        if _CONN is not None:
            try:
                _CONN.execute("PRAGMA wal_checkpoint(TRUNCATE)")
            except sqlite3.Error:
                pass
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



# --------------------------------------------------------------------------
# 健康检查、自动备份与损坏抢救（只用标准库，不依赖任何外部程序）
# --------------------------------------------------------------------------
def _ensure_journal_mode(conn):
    """把数据库日志模式统一为 JOURNAL_MODE（DELETE）。

    旧版本用过 WAL：切换前先把 -wal 里的数据合并回主库，
    避免出现「主文件看着正常、数据其实还在 -wal 里」的假性丢失。
    """
    try:
        row = conn.execute("PRAGMA journal_mode").fetchone()
        mode = (row[0] if row else "") or ""
        mode = str(mode).lower()
    except sqlite3.Error:
        mode = ""
    if mode == "wal":
        try:
            conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        except sqlite3.Error:
            pass
    try:
        conn.execute("PRAGMA journal_mode=%s" % JOURNAL_MODE)
    except sqlite3.Error:
        pass
    try:
        # 台账属于关键数据，牺牲一点写入速度换取掉电/强杀时的可靠性
        conn.execute("PRAGMA synchronous=FULL")
    except sqlite3.Error:
        pass


def integrity_check(path=None):
    """检查数据库文件是否完好，返回 (ok, message)。

    文件不存在视为 ok（首次运行会自动新建）。
    """
    path = path or DB_PATH
    if not os.path.exists(path):
        return True, "文件不存在（首次运行，将自动创建）"
    try:
        if os.path.getsize(path) == 0:
            return False, "文件大小为 0 字节（空文件）"
        with open(path, "rb") as f:
            head = f.read(16)
        if head[:15] != b"SQLite format 3":
            return False, "文件头不是 SQLite 格式（可能被别的程序覆盖过，或不是数据库文件）"
    except OSError as ex:
        return False, "无法读取文件：%s" % ex
    try:
        conn = sqlite3.connect(path, timeout=15)
        try:
            row = conn.execute("PRAGMA integrity_check").fetchone()
        finally:
            conn.close()
        msg = (row[0] if row else "") or ""
        msg = str(msg).strip()
        return (msg.lower() == "ok"), (msg or "未知问题")
    except sqlite3.Error as ex:
        return False, str(ex)


def db_files():
    """返回数据库主文件及可能存在的日志文件路径列表。"""
    return [DB_PATH + s for s in ("", "-wal", "-shm", "-journal")]


def _prune_backups():
    try:
        names = sorted(f for f in os.listdir(BACKUP_DIR)
                       if f.startswith("ledger_") and f.endswith(".db"))
    except OSError:
        return
    for f in names[:-AUTO_BACKUP_KEEP]:
        try:
            os.remove(os.path.join(BACKUP_DIR, f))
        except OSError:
            pass


def auto_backup(tag="auto"):
    """把当前数据库自动备份到 data/backups/，成功返回备份文件路径。

    已经损坏的库不做备份（避免把坏文件当成可回退的版本）。
    """
    if not os.path.exists(DB_PATH) or os.path.getsize(DB_PATH) == 0:
        return None
    ok, _ = integrity_check(DB_PATH)
    if not ok:
        return None
    try:
        os.makedirs(BACKUP_DIR, exist_ok=True)
        dst = os.path.join(
            BACKUP_DIR,
            "ledger_%s_%s.db" % (datetime.now().strftime("%Y%m%d_%H%M%S"), tag))
        backup_to(dst)
        _prune_backups()
        return dst
    except Exception:
        return None


def list_backups():
    """列出自动备份（最新的在前），并逐个体检。"""
    out = []
    try:
        names = [f for f in os.listdir(BACKUP_DIR)
                 if f.startswith("ledger_") and f.endswith(".db")]
    except OSError:
        return out
    for name in sorted(names, reverse=True):
        p = os.path.join(BACKUP_DIR, name)
        try:
            st = os.stat(p)
        except OSError:
            continue
        ok, msg = integrity_check(p)
        out.append({
            "path": p,
            "name": name,
            "size": st.st_size,
            "mtime": datetime.fromtimestamp(st.st_mtime).strftime("%Y-%m-%d %H:%M:%S"),
            "ok": ok,
            "message": msg,
        })
    return out


def count_records(path):
    """统计某个数据库里的台账记录数（用于比较哪份数据更完整）。"""
    total = 0
    try:
        conn = sqlite3.connect(path, timeout=15)
        try:
            for t in ("records", "users", "categories"):
                try:
                    total += int(conn.execute(
                        "SELECT COUNT(*) FROM %s" % t).fetchone()[0])
                except sqlite3.Error:
                    pass
        finally:
            conn.close()
    except sqlite3.Error:
        return -1
    return total


KNOWN_TABLES = ["users", "sessions", "settings", "ledger_years", "categories",
                "field_defs", "records", "operation_logs"]


def _src_tables(conn):
    names = []
    try:
        rows = conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table'"
            " AND name NOT LIKE 'sqlite_%'").fetchall()
        for r in rows:
            nm = r[0] if not isinstance(r, sqlite3.Row) else r["name"]
            if nm and nm not in names:
                names.append(nm)
    except sqlite3.Error:
        pass
    for t in KNOWN_TABLES:
        if t not in names:
            names.append(t)
    return names


def _dump_table(conn, table, miss_limit=3000):
    """尽量读出整张表；整表读取失败时退化为按 rowid 逐行读取。

    返回 (rows, mode)。
    """
    try:
        cur = conn.execute("SELECT * FROM %s" % table)
        rows = [dict(r) for r in cur.fetchall()]
        return rows, "整表"
    except sqlite3.Error:
        pass

    upper = None
    try:
        row = conn.execute("SELECT MAX(rowid) m FROM %s" % table).fetchone()
        if row is not None and row[0] is not None:
            upper = int(row[0])
    except (sqlite3.Error, ValueError, TypeError):
        upper = None

    rows = []
    misses = 0
    rid = 1
    hard_cap = 3000000
    while rid <= hard_cap:
        if upper is not None and rid > upper:
            break
        got = None
        try:
            cur = conn.execute("SELECT * FROM %s WHERE rowid=?" % table, (rid,))
            got = cur.fetchone()
        except sqlite3.Error:
            got = None
        if got is None:
            misses += 1
            if upper is None and misses >= miss_limit:
                break
        else:
            rows.append(dict(got))
            misses = 0
        rid += 1
    return rows, "逐行"


def _try_fix_header(src_path, work_path=None):
    """尝试修复“被截断”的数据库文件头：把声明的页数改回实际页数。

    文件被截断（复制中断、U 盘写入不全、磁盘满）后，文件头里记录的页数会大于
    实际存在的页数，SQLite 打开时会直接判为 malformed，一条数据也读不出。
    把页数改回实际值，通常就能把截断点之前的数据完整读出来。

    只在副本上操作，绝不修改原文件；无法改善时返回 None。
    """
    try:
        size = os.path.getsize(src_path)
        if size < 512:
            return None
        with open(src_path, "rb") as f:
            head = f.read(100)
    except OSError:
        return None
    if head[:15] != b"SQLite format 3":
        return None
    page_size = int.from_bytes(head[16:18], "big")
    if page_size == 1:
        page_size = 65536
    if page_size < 512 or page_size > 65536 or (page_size & (page_size - 1)):
        return None
    declared = int.from_bytes(head[28:32], "big")
    usable = (size - 100) // page_size
    if usable <= 0 or declared <= usable:
        return None                      # 页数声明正常，不是截断造成的
    work = work_path or (src_path + ".headfix")
    try:
        shutil.copy2(src_path, work)
        with open(work, "r+b") as f:
            f.seek(28)
            f.write(usable.to_bytes(4, "big"))
    except OSError:
        return None
    return work


def recover_db(src_path=None, dest_path=None, keep_source=True):
    """从损坏的数据库里尽量抢救数据，写入一个全新的、结构完整的数据库。

    返回 dict：
        ok            抢救出来的新库是否通过完整性检查
        dest          抢救结果文件路径
        stats         {表名: (读出行数, 写入行数)}
        errors        [过程中的问题]
        note          补充说明
        corrupt_copy  损坏原件的留底路径
        total_read / total_written
    """
    src_path = src_path or DB_PATH
    dest_path = dest_path or (DB_PATH + ".recovered")
    result = {"ok": False, "dest": dest_path, "stats": {}, "errors": [],
              "note": "", "corrupt_copy": "", "total_read": 0, "total_written": 0}

    if not os.path.exists(src_path):
        result["note"] = "源数据库文件不存在"
        return result

    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")

    # 1) 先把损坏的原件（含日志文件）复制留底，后续所有操作都不再碰原件
    if keep_source:
        first_kept = ""
        for suffix in ("", "-wal", "-shm", "-journal"):
            p = src_path + suffix
            if os.path.exists(p):
                try:
                    dst_copy = "%s.corrupt_%s%s" % (src_path, stamp, suffix)
                    shutil.copy2(p, dst_copy)
                    if not first_kept:
                        first_kept = dst_copy
                except OSError as ex:
                    result["errors"].append("留底失败 %s：%s" % (os.path.basename(p), ex))
        result["corrupt_copy"] = first_kept

    # 2) 以只读方式打开源库：抢救过程绝不修改损坏原件
    src = None
    try:
        src = sqlite3.connect(src_path, timeout=15)
        src.row_factory = sqlite3.Row
        src.execute("PRAGMA busy_timeout=15000")
        try:
            src.execute("PRAGMA query_only=ON")
        except sqlite3.Error:
            pass
    except sqlite3.Error as ex:
        result["errors"].append("打开数据库失败：%s" % ex)
        result["note"] = "无法打开数据库文件"
        return result

    # 结构表可能读不全（例如尾部页丢失）；读不到不放弃，改用下面两步尽力抢救。
    def _open(path):
        c = sqlite3.connect(path, timeout=15)
        c.row_factory = sqlite3.Row
        try:
            c.execute("PRAGMA busy_timeout=15000")
            c.execute("PRAGMA query_only=ON")
        except sqlite3.Error:
            pass
        return c

    try:
        src.execute("SELECT COUNT(*) FROM sqlite_master").fetchone()
    except sqlite3.Error as ex:
        result["note"] = "数据库结构读取异常（%s），将尽力抢救" % ex
        # 第一步：残留的 -wal/-shm 若已损坏会拖累整个库，移开后再试
        moved = []
        for suffix in ("-wal", "-shm"):
            p = src_path + suffix
            if os.path.exists(p):
                try:
                    os.rename(p, p + ".broken_%s" % stamp)
                    moved.append(os.path.basename(p))
                except OSError:
                    pass
        if moved:
            result["note"] += "；已移开日志文件 %s" % "、".join(moved)
        try:
            src.close()
        except sqlite3.Error:
            pass
        src = None
        try:
            src = _open(src_path)
            src.execute("SELECT COUNT(*) FROM sqlite_master").fetchone()
        except sqlite3.Error:
            # 第二步：文件被截断时，把文件头声明的页数改回实际页数再试
            fixed = _try_fix_header(src_path)
            if fixed:
                try:
                    if src is not None:
                        src.close()
                except sqlite3.Error:
                    pass
                try:
                    src = _open(fixed)
                    src.execute("SELECT COUNT(*) FROM sqlite_master").fetchone()
                    result["note"] += ("；已把文件头声明的页数改回实际页数"
                                       "（副本 %s）" % os.path.basename(fixed))
                except sqlite3.Error as e2:
                    result["note"] += "；修正页数后仍读不到结构（%s）" % e2

    # 3) 目标库：按标准结构新建（并补齐各版本新增的列）
    if os.path.exists(dest_path):
        try:
            os.remove(dest_path)
        except OSError:
            pass
    dst = sqlite3.connect(dest_path, timeout=15)
    dst.row_factory = sqlite3.Row
    try:
        dst.executescript(SCHEMA)
        _ensure_columns(dst)
        dst.commit()

        def dst_cols(table):
            try:
                return [r["name"] for r in
                        dst.execute("PRAGMA table_info(%s)" % table).fetchall()]
            except sqlite3.Error:
                return []

        # 4) 逐表把数据搬进新库（列取交集，兼容新旧结构差异）
        try:
            src_tables = _src_tables(src)
        except Exception:  # noqa: BLE001
            src_tables = list(KNOWN_TABLES)
        for t in src_tables:
            try:
                rows, _mode = _dump_table(src, t)
            except Exception as ex:  # noqa: BLE001
                result["errors"].append("读取表 %s 失败：%s" % (t, ex))
                continue
            cols = dst_cols(t)
            if not cols:
                if rows:
                    result["errors"].append(
                        "新库中没有表 %s，已跳过 %d 行" % (t, len(rows)))
                continue
            written = 0
            for r in rows:
                keys = [k for k in r.keys() if k in cols]
                if not keys:
                    continue
                holders = ",".join("?" * len(keys))
                vals = [r[k] for k in keys]
                try:
                    dst.execute("INSERT OR REPLACE INTO %s(%s) VALUES(%s)"
                                % (t, ",".join(keys), holders), vals)
                    written += 1
                except sqlite3.Error:
                    try:
                        dst.execute("INSERT OR IGNORE INTO %s(%s) VALUES(%s)"
                                    % (t, ",".join(keys), holders), vals)
                        written += 1
                    except sqlite3.Error:
                        pass
            dst.commit()
            result["stats"][t] = (len(rows), written)
    finally:
        try:
            if src is not None:
                src.close()
        except Exception:  # noqa: BLE001
            pass
        try:
            if dst is not None:
                dst.close()
        except Exception:  # noqa: BLE001
            pass

    ok, msg = integrity_check(dest_path)
    result["ok"] = ok
    if not ok:
        result["errors"].append("抢救出的新库未通过完整性检查：%s" % msg)
    result["total_read"] = sum(v[0] for v in result["stats"].values())
    result["total_written"] = sum(v[1] for v in result["stats"].values())
    return result


def ensure_healthy():
    """启动时调用：检查数据库健康度，损坏就自动抢救并接管。

    返回 (状态, 说明)：
        "created"    文件不存在（首次运行，稍后由 init_db 自动创建）
        "ok"         数据库正常
        "recovered"  检测到损坏，已自动抢救并替换使用（原文件已留底）
        "corrupt"    检测到损坏，自动抢救没成功，需要人工处理
    """
    if not os.path.exists(DB_PATH):
        return "created", "首次运行，将自动创建数据库"
    if os.path.getsize(DB_PATH) == 0:
        # 0 字节是“写入被中断”的典型产物：留底后按首次运行重建，不必卡住用户
        stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        try:
            os.replace(DB_PATH, DB_PATH + ".empty_%s" % stamp)
        except OSError:
            pass
        return "created", ("数据库文件为 0 字节（写入中断的常见结果），"
                           "已留底为 ledger.db.empty_%s 并重新初始化" % stamp)
    ok, msg = integrity_check(DB_PATH)
    if ok:
        return "ok", "数据库检查通过"

    res = recover_db()
    if not res.get("ok"):
        return "corrupt", "完整性检查未通过（%s），自动抢救的结果仍不完整" % msg
    if res.get("total_written", 0) <= 0:
        # 一条都没救出来时，绝不拿空库覆盖原文件（避免把可人工抢救的数据清掉）
        return "corrupt", ("原数据库已损坏（%s），且未能自动抢救出任何数据；"
                           "抢救结果留在 %s，请用「修复数据库.bat」处理"
                           % (msg, os.path.basename(res.get("dest") or "")))

    # 抢救成功：损坏原件已由 recover_db 留底，这里把抢救结果接管为正式数据文件
    close_conn()
    for p in db_files():
        if os.path.exists(p):
            try:
                os.remove(p)
            except OSError:
                pass
    try:
        os.replace(res["dest"], DB_PATH)
    except OSError as ex:
        return "corrupt", "抢救结果替换失败：%s" % ex
    return "recovered", ("原数据库文件损坏（%s）；已抢救 %d 条记录接管使用，"
                         "损坏的原文件已留底为 %s"
                         % (msg, res.get("total_written", 0),
                            os.path.basename(res.get("corrupt_copy") or "")))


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


def transaction(fn):
    """在一个事务、一次 fsync 内执行多条 SQL，避免逐条 commit 在慢磁盘上被放大。

    fn(conn) 内可任意执行 conn.execute / executemany；正常返回时统一 commit，
    抛异常时 rollback。全程持写锁，与共享连接的其它访问串行化。
    返回 fn 的返回值。
    """
    with _WRITE_LOCK:
        conn = get_conn()
        try:
            result = fn(conn)
            conn.commit()
            return result
        except Exception:
            try:
                conn.rollback()
            except sqlite3.Error:
                pass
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
    code        TEXT,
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
    default_show INTEGER DEFAULT 1,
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

# 说明：类别代码一律由用户自行填写与维护，系统不预置、也不自动生成。
# 历史版本曾在启动时把「与旧默认值相同」的类别代码自动清空，结果把用户自己
# 填写的代码（例如水泥填 SN、外加剂填 WJJ，恰好与旧默认值同名同值）也一并清掉，
# 表现为「改完代码、重启就没了」「按该类别筛选查不到数据」。
# 该逻辑已彻底移除：启动过程绝不再对 categories 表做任何 UPDATE / DELETE。

DEFAULT_SETTINGS = {
    "org_name": "××建设工程质量检测有限公司",
    "system_name": "检测机构检测台账管理系统",
    "logo": "",
    "passcode_required": "1",
    # 列表默认每页条数（操作日志等「台账以外」的列表），默认 50 条
    "page_size": "50",
    # 三类台账（材料 / 报告 / 不合格）默认每页条数，默认 20 条
    "ledger_page_size": "20",
    "allow_staff_delete": "0",
    "passcode_for_batch_update": "1",
    "footer_text": "本系统数据保存在本机 data/ledger.db 文件中，请定期备份。",
    # 管理员登录后提醒备份（一天一次）："1" 开启、"0" 关闭
    "backup_remind": "1",
    "backup_remind_date": "",
    # WebDAV 自动备份配置
    "webdav_enabled": "0",
    "webdav_url": "",
    "webdav_user": "",
    "webdav_pass": "",
    "webdav_dir": "",
    "webdav_interval_hours": "24",
    "webdav_keep": "10",
    "webdav_insecure": "0",
    "webdav_last_time": "",
    "webdav_last_result": "",
    # ---- 系统注册（授权）----
    "install_date": "",            # 首次运行日期，未注册时的试用期起算日
    "reg_org": "",                 # 注册时校验通过的机构名称（注册后不可修改）
    "reg_code": "",                # 已生效的注册码
    "reg_kind": "",                # A = 按年注册、P = 永久注册
    "reg_expire": "",              # 到期日 YYYYMMDD（永久注册为 99991231）
    "reg_at": "",                  # 完成注册的时间
}

# 清空设置 / 清空全部数据时需要原样保留的键（避免把已购买的授权一起清掉）
LICENSE_KEYS = ("install_date", "reg_org", "reg_code", "reg_kind", "reg_expire", "reg_at")


def _now():
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def init_db():
    """首次运行建表并写入默认数据；已存在则只做兼容性补齐。"""
    os.makedirs(DATA_DIR, exist_ok=True)
    conn = get_conn()
    try:
        # journal_mode 是数据库文件的持久属性，在这里设置一次即可。
        # 旧版本用过 WAL，切换前会先把 -wal 合并回主库，避免数据滞留在 -wal 里。
        _ensure_journal_mode(conn)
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

        # 默认材料类别：仅在「类别表为空」时写入默认名称，代码一律留空由用户自定义。
        # 已存在的库（含用户改过的名称与代码）一个字段都不动——启动时对 categories
        # 表不做任何 UPDATE / DELETE，保证类别名称与代码在任何一次重启后都原样保留。
        if not conn.execute("SELECT 1 FROM categories LIMIT 1").fetchone():
            for i, name in enumerate(DEFAULT_CATEGORIES):
                conn.execute(
                    "INSERT OR IGNORE INTO categories(name,code,sort_order,enabled)"
                    " VALUES(?,?,?,1)", (name, "", i * 10))
        try:
            conn.execute("PRAGMA user_version=1")
        except sqlite3.Error:
            pass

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

        # 一次性迁移：早期版本「列表默认每页条数」默认 20 条，现按需求默认 50 条。
        # 仅当该项仍是历史默认值 20（即用户从未改动过）时升级一次；
        # 用户已经自行改过的值一律不动，迁移也只执行这一次。
        row = conn.execute(
            "SELECT value FROM settings WHERE key='page_size_default_migrated'").fetchone()
        if row is None:
            pv = conn.execute(
                "SELECT value FROM settings WHERE key='page_size'").fetchone()
            if pv is not None and str(pv["value"]).strip() == "20":
                conn.execute("UPDATE settings SET value='50' WHERE key='page_size'")
            conn.execute(
                "INSERT OR IGNORE INTO settings(key,value)"
                " VALUES('page_size_default_migrated','1')")

        # 首次运行日期（未注册时用作 30 天试用期的起算日，一经写入不再改动）
        today = datetime.now().strftime("%Y-%m-%d")
        row = conn.execute("SELECT value FROM settings WHERE key='install_date'").fetchone()
        if row is None:
            conn.execute("INSERT INTO settings(key,value) VALUES('install_date',?)", (today,))
        elif not (row[0] or "").strip():
            conn.execute("UPDATE settings SET value=? WHERE key='install_date'", (today,))

        # 健康自愈：任何情况下都必须保证至少有一个「启用」的管理员，
        # 防止数据库被误替换、或历史脏数据导致全员停用时管理员无法登录。
        enabled_admins = conn.execute(
            "SELECT COUNT(*) c FROM users WHERE role='admin' AND enabled=1").fetchone()["c"]
        if enabled_admins == 0:
            any_admin = conn.execute(
                "SELECT id FROM users WHERE role='admin' ORDER BY id LIMIT 1").fetchone()
            if any_admin:
                conn.execute("UPDATE users SET enabled=1, role='admin' WHERE id=?",
                             (any_admin["id"],))
                print("【系统自愈】检测到没有启用状态的管理员，已自动恢复 id=%s 的管理员"
                      "账号为启用。" % any_admin["id"])
            else:
                conn.execute(
                    "INSERT INTO users(username,password,real_name,role,phone,enabled,created_at)"
                    " VALUES(?,?,?,?,?,1,?)",
                    ("admin", hash_password("admin123"), "系统管理员", "admin", "", _now()))
                print("【系统自愈】未找到管理员账号，已自动重建 admin（初始密码 admin123），"
                      "请登录后立即修改密码。")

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


# --------------------------------------------------------------------------
# 数据清空（管理员 + 口令校验通过后，由接口层调用）
# --------------------------------------------------------------------------
CLEAR_SCOPES = ["materials_year", "nonconforming_year", "all_ledgers",
                "categories", "settings", "all_data"]

CLEAR_LABELS = {
    "materials_year": "某年度材料台账",
    "nonconforming_year": "某年度不合格台账",
    "all_ledgers": "清空全部台账",
    "categories": "清空台账类别",
    "settings": "清空系统设置",
    "all_data": "清空全部数据（恢复出厂）",
}


def _reseed_defaults(conn, keep_license=None):
    """清空全部数据后，重建出厂状态的账号、年份、类别、字段与设置。

    keep_license：需要在清空后原样写回的注册信息（系统注册授权不应随数据清空而丢失）。
    """
    keep_license = keep_license or {}
    now = _now()
    conn.execute(
        "INSERT INTO users(username,password,real_name,role,phone,enabled,created_at)"
        " VALUES(?,?,?,?,?,1,?)",
        ("admin", hash_password("admin123"), "系统管理员", "admin", "", now))
    conn.execute(
        "INSERT INTO users(username,password,real_name,role,phone,enabled,created_at)"
        " VALUES(?,?,?,?,?,1,?)",
        ("staff", hash_password("123456"), "检测员（示例）", "staff", "", now))

    y = datetime.now().year
    for yy in [y - 2, y - 1, y, y + 1]:
        conn.execute("INSERT OR IGNORE INTO ledger_years(year,is_current,remark)"
                     " VALUES(?,?,?)", (yy, 1 if yy == y else 0, ""))
    conn.execute("UPDATE ledger_years SET is_current=1 WHERE year=?", (y,))

    for i, name in enumerate(DEFAULT_CATEGORIES):
        conn.execute("INSERT OR IGNORE INTO categories(name,code,sort_order,enabled)"
                     " VALUES(?,?,?,1)", (name, "", i * 10))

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

    for k, v in DEFAULT_SETTINGS.items():
        conn.execute("INSERT INTO settings(key,value) VALUES(?,?)", (k, v))

    for k, v in keep_license.items():
        conn.execute("INSERT OR REPLACE INTO settings(key,value) VALUES(?,?)", (k, v))


def clear_data(scope, year=None):
    """按范围清空数据，返回各项的受影响条数。

    只做数据操作，不负责权限与口令校验（由接口层负责）。
    """
    if scope not in CLEAR_SCOPES:
        raise ValueError("未知的清空类型：%s" % scope)
    info = {}
    keep_license = {}
    if scope in ("settings", "all_data"):
        # 已完成的系统注册属于购买凭证，不能随「清空设置 / 恢复出厂」一起被抹掉
        keep_license = {k: get_setting(k, DEFAULT_SETTINGS.get(k, "")) for k in LICENSE_KEYS}
    with _WRITE_LOCK:
        conn = get_conn()
        if scope == "materials_year":
            cur = conn.execute(
                "DELETE FROM records WHERE table_key='materials' AND year=?", (year,))
            info[u"材料台账"] = cur.rowcount
        elif scope == "nonconforming_year":
            cur = conn.execute(
                "DELETE FROM records WHERE table_key='nonconforming' AND year=?", (year,))
            info[u"不合格台账"] = cur.rowcount
        elif scope == "all_ledgers":
            cur = conn.execute("DELETE FROM records")
            info[u"台账记录"] = cur.rowcount
        elif scope == "categories":
            cur = conn.execute("DELETE FROM categories")
            info[u"台账类别"] = cur.rowcount
        elif scope == "settings":
            conn.execute("DELETE FROM settings")
            for k, v in DEFAULT_SETTINGS.items():
                conn.execute("INSERT INTO settings(key,value) VALUES(?,?)", (k, v))
            for k, v in keep_license.items():
                conn.execute("INSERT OR REPLACE INTO settings(key,value) VALUES(?,?)", (k, v))
            info[u"系统设置"] = "已恢复默认（系统注册信息已保留）"
        else:  # all_data
            for t in ("records", "categories", "field_defs", "ledger_years",
                      "operation_logs", "sessions", "settings", "users"):
                cur = conn.execute("DELETE FROM %s" % t)
                info[t] = cur.rowcount
            conn.commit()
            _reseed_defaults(conn, keep_license)
            info[u"系统注册"] = "已保留"
        conn.commit()
    return info


def webdav_snapshot_bytes():
    """生成一份数据库快照的二进制内容（用于上传 WebDAV）。"""
    import tempfile
    fd, tmp = tempfile.mkstemp(suffix=".db")
    os.close(fd)
    try:
        backup_to(tmp)
        with open(tmp, "rb") as f:
            return f.read()
    finally:
        try:
            os.remove(tmp)
        except OSError:
            pass
