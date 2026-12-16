# -*- coding: utf-8 -*-
"""业务接口层：登录鉴权、系统设置、用户、年份、类别、字段、台账记录、导入导出。"""
import base64
import csv
import io
import json
import re
import secrets
import threading
import time
from datetime import datetime, timedelta

from . import database as db
from . import webdav
from . import license as lic
from .xlsx_lite import xlsx_bytes, read_xlsx_bytes

TABLE_LABELS = {
    "materials": "材料台账",
    "reports": "报告收费发放台账",
    "nonconforming": "不合格台账",
}

# 报告台账与材料台账的共有字段（用于"从材料台账同步"）
SHARED_FIELDS = ["entrust_date", "entrust_no", "sample_no", "spec",
                 "sample_name", "quantity", "entrust_unit",
                 "construction_unit", "project_name"]

# 报告收费发放台账为「派生台账」：只能由材料台账同步生成，不支持手工新增与导入
DERIVED_TABLES = {"reports"}

# 用户岗位角色（材料台账中人员类项目的候选值来源）
DUTIES = ["样品接收/受理人", "样品领取/试验人", "处置批准人", "已检样品处置人"]

# 登录角色：管理员（全部权限）、员工（录入与查询）、员工（查询，只读）
ROLES = ("admin", "staff", "viewer")
ROLE_LABELS = {"admin": "管理员（全部权限）",
               "staff": "员工（录入与查询）",
               "viewer": "员工（查询）"}

# 试用到期 / 年费到期后仍然放行的接口（登录、退出、查看与提交注册码）
# 试用到期 / 年费到期后仍然放行的接口（登录、退出、查看与提交注册码、导出与模板下载）
LICENSE_OPEN_PATHS = {"/api/login", "/api/logout", "/api/license", "/api/license/activate",
                      "/api/records/export", "/api/records/template"}

PUBLIC_PATHS = {"/api/login", "/api/brand"}

ROUTES = []


def route(method, pattern):
    rx = re.compile("^" + pattern + "$")

    def deco(fn):
        ROUTES.append((method, rx, fn))
        return fn

    return deco


def ok(data=None, **kw):
    d = {"ok": True}
    if isinstance(data, dict):
        d.update(data)
    elif data is not None:
        d["data"] = data
    d.update(kw)
    return d


def err(msg, code=400):
    return {"ok": False, "error": msg, "code": code}


class Ctx(object):
    def __init__(self, user, body, query, params):
        self.user = user or {}
        self.body = body if isinstance(body, dict) else {}
        self.query = query or {}
        self.params = params or {}


# --------------------------------------------------------------------------
# 公共服务
# --------------------------------------------------------------------------
def _now():
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def _is_admin(ctx):
    return ctx.user.get("role") == "admin"


def _passcode_ok(pc):
    return str(pc or "").strip() == datetime.now().strftime("%Y%m%d")


def _is_viewer(ctx):
    """是否为「员工（查询）」角色（只读）。"""
    return bool(ctx.user and ctx.user.get("role") == "viewer")


def _can_edit(ctx):
    """是否有权增删改台账数据：管理员与员工可以，员工（查询）只读。"""
    return bool(ctx.user and ctx.user.get("role") in ("admin", "staff"))


def _viewer_denied():
    return err("当前账号为「员工（查询）」，仅可查看与导出台账，不能新增、修改或删除", 403)


# --------------------------------------------------------------------------
# 系统注册（授权）状态
# --------------------------------------------------------------------------
_LIC_CACHE = {"t": 0.0, "v": False}


def _license_state():
    """汇总当前注册 / 试用状态，供前端与写操作拦截共用。"""
    s = db.get_settings()
    today = datetime.now().date()
    install = lic.to_date(s.get("install_date")) or today
    trial_left = lic.days_between(today, install + timedelta(days=lic.TRIAL_DAYS))
    kind = str(s.get("reg_kind") or "").strip().upper()
    registered = bool(str(s.get("reg_code") or "").strip()) and kind in ("A", "P")
    reg_org = s.get("reg_org") or ""
    expire_txt = s.get("reg_expire") or ""

    if registered and kind == "P":
        expire_date, expire_days, expired = None, -1, False
    elif registered:
        expire_date = lic.to_date(expire_txt)
        expire_days = lic.days_between(today, expire_date) if expire_date else -1
        expired = bool(not expire_date or expire_date < today)
    else:
        expire_date, expire_days, expired = None, 0, trial_left <= 0

    if registered and kind == "P":
        msg = "已注册（永久有效）"
    elif registered and not expired:
        msg = "已注册（按年注册），有效期至 %s，剩余 %d 天" % (lic.fmt_date(expire_txt), expire_days)
    elif registered:
        msg = "按年注册已到期（有效期至 %s），请输入新的注册码续期" % lic.fmt_date(expire_txt)
    elif not expired:
        msg = "未注册，试用中（免费试用 %d 天，剩余 %d 天）" % (lic.TRIAL_DAYS, max(0, trial_left))
    else:
        msg = "试用期已结束，请完成系统注册后继续使用"

    return {
        "registered": registered,
        "locked": registered,               # 注册后机构名称锁定，不可再修改
        "org": reg_org,
        "kind": kind,
        "kind_label": {"A": "按年注册", "P": "永久注册"}.get(kind, ""),
        "expire": lic.fmt_date(expire_txt) if (registered and kind == "A") else "",
        "expire_days": expire_days,
        "registered_at": s.get("reg_at") or "",
        "install_date": install.strftime("%Y-%m-%d"),
        "trial_days": lic.TRIAL_DAYS,
        "trial_left": max(0, trial_left),
        "expired": bool(expired),
        "message": msg,
    }


def _license_expired():
    """是否已超出试用期 / 注册有效期（结果缓存 5 秒，避免每个写操作都查库）。"""
    now = time.time()
    if now - _LIC_CACHE["t"] < 5:
        return _LIC_CACHE["v"]
    try:
        v = bool(_license_state()["expired"])
    except Exception:  # noqa: BLE001
        v = False
    _LIC_CACHE["t"], _LIC_CACHE["v"] = now, v
    return v


def _sync_last_state():
    """上一次同步（含启动校正）的结果，用于台账页显示「上次同步」。"""
    return {
        "time": db.get_setting("sync_last_time", ""),
        "result": db.get_setting("sync_last_result", ""),
    }


def _str(v, default=""):
    if v is None:
        return default
    return str(v).strip()


def _int(v, default=0):
    try:
        return int(v)
    except (TypeError, ValueError):
        return default


def _public_user(row):
    return {
        "id": row["id"],
        "username": row["username"],
        "real_name": row["real_name"] or "",
        "role": row["role"],
        "duty": row["duty"] or "",
        "phone": row["phone"] or "",
        "enabled": row["enabled"],
        "created_at": row["created_at"],
        "last_login": row["last_login"],
    }


def _cleanup_sessions():
    db.execute("DELETE FROM sessions WHERE expires_at < ?", (_now(),))


# --------------------------------------------------------------------------
# 登录 / 会话
# --------------------------------------------------------------------------
def get_user_by_token(token):
    if not token:
        return None
    row = db.query(
        "SELECT u.* FROM sessions s JOIN users u ON u.id = s.user_id "
        "WHERE s.token=? AND s.expires_at >= ?", (token, _now()), one=True)
    if not row or not row["enabled"]:
        return None
    return _public_user(row)


@route("POST", r"/api/login")
def api_login(ctx):
    username = _str(ctx.body.get("username"))
    password = _str(ctx.body.get("password"))
    if not username or not password:
        return err("请输入用户名和密码")
    row = db.query("SELECT * FROM users WHERE username=?", (username,), one=True)
    if not row or not db.verify_password(password, row["password"]):
        return err("用户名或密码错误")
    if not row["enabled"]:
        return err("该账号已被停用，请联系管理员")
    _cleanup_sessions()
    token = secrets.token_urlsafe(24)
    now = datetime.now()
    db.execute("INSERT INTO sessions(token,user_id,created_at,expires_at) VALUES(?,?,?,?)",
               (token, row["id"], now.strftime("%Y-%m-%d %H:%M:%S"),
                (now + timedelta(days=db.SESSION_DAYS)).strftime("%Y-%m-%d %H:%M:%S")))
    db.execute("UPDATE users SET last_login=? WHERE id=?", (_now(), row["id"]))
    db.log(username, "登录系统", "IP 会话建立")
    return ok({"token": token, "user": _public_user(row)})


@route("POST", r"/api/logout")
def api_logout(ctx):
    token = ctx.query.get("_token") or ""
    if token:
        db.execute("DELETE FROM sessions WHERE token=?", (token,))
    return ok()


@route("GET", r"/api/me")
def api_me(ctx):
    return ok({"user": ctx.user})


@route("POST", r"/api/change-password")
def api_change_password(ctx):
    old = _str(ctx.body.get("old_password"))
    new = _str(ctx.body.get("new_password"))
    if len(new) < 6:
        return err("新密码长度不得少于 6 位")
    row = db.query("SELECT * FROM users WHERE id=?", (ctx.user["id"],), one=True)
    if not row or not db.verify_password(old, row["password"]):
        return err("原密码不正确")
    db.execute("UPDATE users SET password=? WHERE id=?", (db.hash_password(new), row["id"]))
    db.log(ctx.user["username"], "修改密码", "")
    return ok()


# --------------------------------------------------------------------------
# 初始化数据（一次拉取前端所需全部元数据）
# --------------------------------------------------------------------------
def _duty_users():
    """按岗位角色归集启用用户的姓名，供录入表单下拉选用。"""
    out = {}
    for u in db.query("SELECT username,real_name,duty FROM users WHERE enabled=1"):
        duty = (u["duty"] or "").strip()
        if duty:
            out.setdefault(duty, []).append(u["real_name"] or u["username"])
    return out


def _brand_payload():
    s = db.get_settings()
    return {
        "org_name": s.get("org_name", ""),
        "system_name": s.get("system_name", ""),
        "logo": s.get("logo", ""),
    }


@route("GET", r"/api/brand")
def api_brand(ctx):
    """登录页也要展示机构名称与图标，因此该接口不要求登录。"""
    return ok(_brand_payload())


@route("GET", r"/api/init")
def api_init(ctx):
    years = db.query("SELECT * FROM ledger_years ORDER BY year DESC")
    current = next((y["year"] for y in years if y["is_current"]), None)
    if current is None and years:
        current = years[0]["year"]
    cats = db.query("SELECT * FROM categories WHERE enabled=1 ORDER BY sort_order, id")
    fields = {}
    for tk in TABLE_LABELS:
        fields[tk] = _fields_of(tk)
    return ok({
        "user": ctx.user,
        "settings": db.get_settings(),
        "years": years,
        "current_year": current,
        "categories": cats,
        "fields": fields,
        "table_labels": TABLE_LABELS,
        "duties": DUTIES,
        "duty_users": _duty_users(),
        "backup_remind": _backup_remind_state(ctx),
        "webdav": _webdav_state(),
        "license": _license_state(),
        "sync_last": _sync_last_state(),
        "role_labels": ROLE_LABELS,
    })


def _fields_of(table_key):
    rows = db.query(
        "SELECT * FROM field_defs WHERE table_key=? ORDER BY sort_order, id", (table_key,))
    out = []
    for r in rows:
        opts = []
        if r["options"]:
            try:
                opts = json.loads(r["options"])
            except ValueError:
                opts = []
        out.append({
            "id": r["id"], "table_key": r["table_key"], "field_key": r["field_key"],
            "label": r["label"], "ftype": r["ftype"], "options": opts,
            "required": r["required"], "enabled": r["enabled"],
            "default_show": 1 if r["default_show"] is None else r["default_show"],
            "sort_order": r["sort_order"], "is_system": r["is_system"],
            "width": r["width"],
        })
    return out


# --------------------------------------------------------------------------
# 系统设置
# --------------------------------------------------------------------------
@route("GET", r"/api/settings")
def api_get_settings(ctx):
    return ok({"settings": db.get_settings()})


@route("POST", r"/api/settings")
def api_save_settings(ctx):
    if not _is_admin(ctx):
        return err("仅管理员可修改系统设置", 403)
    data = ctx.body.get("settings") or {}
    if not isinstance(data, dict):
        return err("参数格式不正确")
    # 系统注册信息只能通过「系统注册」流程写入，不允许在设置里直接改
    for k in list(data.keys()):
        if str(k) in db.LICENSE_KEYS or str(k).startswith("reg_"):
            return err("系统注册信息不允许直接修改，请在「系统注册」处输入注册码完成注册")
    # 一旦完成注册，机构名称即与注册码绑定，不能再改动（否则注册码会失效）
    if "org_name" in data:
        st = _license_state()
        if st["registered"] and lic.norm_org(data.get("org_name")) != lic.norm_org(st["org"]):
            return err("机构名称已与系统注册信息绑定（%s），注册后不可修改" % st["org"])
    for k, v in data.items():
        k = str(k)
        if k == "webdav_pass":
            # WebDAV 密码不回传前端：留空表示不修改；填 __CLEAR__ 表示清空
            if str(v) == "__CLEAR__":
                db.set_setting("webdav_pass", "")
            elif str(v or "").strip() == "":
                continue
            else:
                db.set_setting("webdav_pass", v)
            continue
        if k in ("webdav_last_time", "webdav_last_result"):
            continue                     # 这两个由备份流程自己维护
        db.set_setting(k, v)
    db.log(ctx.user["username"], "修改系统设置", ",".join(str(k) for k in data.keys()))
    return ok({"settings": db.get_settings()})


# --------------------------------------------------------------------------
# 用户管理
# --------------------------------------------------------------------------
@route("GET", r"/api/users")
def api_users(ctx):
    if not _is_admin(ctx):
        return err("仅管理员可查看用户列表", 403)
    rows = db.query("SELECT * FROM users ORDER BY id")
    return ok({"users": [_public_user(r) for r in rows]})


@route("POST", r"/api/users")
def api_user_create(ctx):
    if not _is_admin(ctx):
        return err("仅管理员可新增用户", 403)
    username = _str(ctx.body.get("username"))
    password = _str(ctx.body.get("password")) or "123456"
    if not re.match(r"^[A-Za-z0-9_.@-]{2,32}$", username):
        return err("用户名只能包含字母、数字、下划线等，长度 2-32 位")
    if db.query("SELECT 1 FROM users WHERE username=?", (username,), one=True):
        return err("该用户名已存在")
    role = ctx.body.get("role") if ctx.body.get("role") in ROLES else "staff"
    duty = _str(ctx.body.get("duty"))
    if duty and duty not in DUTIES:
        return err("岗位角色只能选择：%s" % "、".join(DUTIES))
    db.execute(
        "INSERT INTO users(username,password,real_name,role,duty,phone,enabled,created_at)"
        " VALUES(?,?,?,?,?,?,?,?)",
        (username, db.hash_password(password), _str(ctx.body.get("real_name")),
         role, duty, _str(ctx.body.get("phone")), 1 if ctx.body.get("enabled", 1) else 0, _now()))
    db.log(ctx.user["username"], "新增用户", username)
    return ok()


@route("PUT", r"/api/users/(?P<uid>\d+)")
def api_user_update(ctx):
    if not _is_admin(ctx):
        return err("仅管理员可修改用户", 403)
    uid = _int(ctx.params["uid"])
    row = db.query("SELECT * FROM users WHERE id=?", (uid,), one=True)
    if not row:
        return err("用户不存在")
    # 未提交的字段保持原值（前端「重置密码」「单独改岗位」等场景只提交部分字段）
    real_name = _str(ctx.body.get("real_name")) if "real_name" in ctx.body else row["real_name"]
    phone = _str(ctx.body.get("phone")) if "phone" in ctx.body else row["phone"]
    role = ctx.body.get("role") if ctx.body.get("role") in ROLES else row["role"]
    enabled = 1 if ctx.body.get("enabled", row["enabled"]) else 0
    # 任何修改都不允许导致系统里没有启用状态的管理员
    if not enabled or role != "admin":
        cnt = db.query(
            "SELECT COUNT(*) c FROM users WHERE role='admin' AND enabled=1 AND id<>?",
            (uid,), one=True)["c"]
        if cnt == 0:
            return err("系统必须始终保留至少一名启用状态的管理员，该操作会导致无管理员可用，已阻止")
    if uid == ctx.user["id"] and not enabled:
        return err("不能停用当前登录账号")
    duty = row["duty"] or ""
    if "duty" in ctx.body:
        duty = _str(ctx.body.get("duty"))
        if duty and duty not in DUTIES:
            return err("岗位角色只能选择：%s" % "、".join(DUTIES))
    db.execute("UPDATE users SET real_name=?,phone=?,role=?,duty=?,enabled=? WHERE id=?",
               (real_name, phone, role, duty, enabled, uid))
    pwd = _str(ctx.body.get("password"))
    if pwd:
        if len(pwd) < 6:
            return err("密码长度不得少于 6 位")
        db.execute("UPDATE users SET password=? WHERE id=?", (db.hash_password(pwd), uid))
    db.log(ctx.user["username"], "修改用户", row["username"])
    return ok()


@route("DELETE", r"/api/users/(?P<uid>\d+)")
def api_user_delete(ctx):
    if not _is_admin(ctx):
        return err("仅管理员可删除用户", 403)
    uid = _int(ctx.params["uid"])
    if uid == ctx.user["id"]:
        return err("不能删除当前登录账号")
    row = db.query("SELECT * FROM users WHERE id=?", (uid,), one=True)
    if not row:
        return err("用户不存在")
    if row["role"] == "admin":
        cnt = db.query("SELECT COUNT(*) c FROM users WHERE role='admin'", one=True)["c"]
        if cnt <= 1:
            return err("系统必须保留至少一名管理员")
    db.execute("DELETE FROM users WHERE id=?", (uid,))
    db.execute("DELETE FROM sessions WHERE user_id=?", (uid,))
    db.log(ctx.user["username"], "删除用户", row["username"])
    return ok()


# --------------------------------------------------------------------------
# 台账年份
# --------------------------------------------------------------------------
@route("GET", r"/api/years")
def api_years(ctx):
    return ok({"years": db.query("SELECT * FROM ledger_years ORDER BY year DESC")})


@route("POST", r"/api/years")
def api_year_add(ctx):
    if not _is_admin(ctx):
        return err("仅管理员可设置台账年份", 403)
    y = _int(ctx.body.get("year"))
    if y < 1990 or y > 2100:
        return err("请输入 1990-2100 之间的年份")
    if db.query("SELECT 1 FROM ledger_years WHERE year=?", (y,), one=True):
        return err("该年份已存在")
    is_cur = 1 if ctx.body.get("is_current") else 0
    if is_cur:
        db.execute("UPDATE ledger_years SET is_current=0")
    db.execute("INSERT INTO ledger_years(year,is_current,remark) VALUES(?,?,?)",
               (y, is_cur, _str(ctx.body.get("remark"))))
    db.log(ctx.user["username"], "新增台账年份", str(y))
    return ok()


@route("PUT", r"/api/years/(?P<yid>\d+)")
def api_year_update(ctx):
    if not _is_admin(ctx):
        return err("仅管理员可设置台账年份", 403)
    yid = _int(ctx.params["yid"])
    row = db.query("SELECT * FROM ledger_years WHERE id=?", (yid,), one=True)
    if not row:
        return err("年份不存在")
    remark = ctx.body.get("remark", row["remark"])
    db.execute("UPDATE ledger_years SET remark=? WHERE id=?", (_str(remark), yid))
    if ctx.body.get("is_current"):
        db.execute("UPDATE ledger_years SET is_current=0")
        db.execute("UPDATE ledger_years SET is_current=1 WHERE id=?", (yid,))
    db.log(ctx.user["username"], "修改台账年份", str(row["year"]))
    return ok()


@route("DELETE", r"/api/years/(?P<yid>\d+)")
def api_year_delete(ctx):
    if not _is_admin(ctx):
        return err("仅管理员可删除台账年份", 403)
    yid = _int(ctx.params["yid"])
    row = db.query("SELECT * FROM ledger_years WHERE id=?", (yid,), one=True)
    if not row:
        return err("年份不存在")
    cnt = db.query("SELECT COUNT(*) c FROM records WHERE year=?", (row["year"],), one=True)["c"]
    if cnt:
        return err("该年份下已有 %d 条台账记录，请先处理后再删除" % cnt)
    db.execute("DELETE FROM ledger_years WHERE id=?", (yid,))
    db.log(ctx.user["username"], "删除台账年份", str(row["year"]))
    return ok()


# --------------------------------------------------------------------------
# 材料台账类别
# --------------------------------------------------------------------------
@route("GET", r"/api/categories")
def api_categories(ctx):
    return ok({"categories": db.query(
        "SELECT * FROM categories ORDER BY sort_order, id")})


@route("POST", r"/api/categories")
def api_category_add(ctx):
    if not _is_admin(ctx):
        return err("仅管理员可维护材料台账类别", 403)
    name = _str(ctx.body.get("name"))
    if not name:
        return err("请输入类别名称")
    code = _str(ctx.body.get("code")).upper()
    if code and not re.match(r"^[A-Z0-9]{1,10}$", code):
        return err("类别代码请使用大写字母或数字，长度不超过 10 位（如水泥的代码为 SN）")
    if db.query("SELECT 1 FROM categories WHERE name=?", (name,), one=True):
        return err("该类别已存在")
    if code and db.query("SELECT 1 FROM categories WHERE code=?", (code,), one=True):
        return err("该类别代码已被其他类别使用")
    mx = db.query("SELECT MAX(sort_order) m FROM categories", one=True)["m"] or 0
    db.execute("INSERT INTO categories(name,code,sort_order,enabled) VALUES(?,?,?,1)",
               (name, code, mx + 10))
    db.log(ctx.user["username"], "新增材料类别", name)
    reclassified = _auto_reclassify_empty(ctx.user["username"]) if code else 0
    return ok({"reclassified": reclassified})


@route("PUT", r"/api/categories/(?P<cid>\d+)")
def api_category_update(ctx):
    if not _is_admin(ctx):
        return err("仅管理员可维护材料台账类别", 403)
    cid = _int(ctx.params["cid"])
    row = db.query("SELECT * FROM categories WHERE id=?", (cid,), one=True)
    if not row:
        return err("类别不存在")
    name = _str(ctx.body.get("name")) or row["name"]
    code = _str(ctx.body.get("code"), row["code"] or "").upper()
    if code and not re.match(r"^[A-Z0-9]{1,10}$", code):
        return err("类别代码请使用大写字母或数字，长度不超过 10 位（如水泥的代码为 SN）")
    if code and db.query("SELECT 1 FROM categories WHERE code=? AND id<>?",
                         (code, cid), one=True):
        return err("该类别代码已被其他类别使用")
    enabled = 1 if ctx.body.get("enabled", row["enabled"]) else 0
    if name != row["name"]:
        # 同步历史记录中的类别名
        db.execute("UPDATE records SET category=? WHERE category=?", (name, row["name"]))
    db.execute("UPDATE categories SET name=?,code=?,enabled=? WHERE id=?",
               (name, code, enabled, cid))
    db.log(ctx.user["username"], "修改材料类别", row["name"])
    # 补改 / 新增代码后，自动把历史上空类的记录按委托编号归位，避免「选该类别没有数据」
    reclassified = _auto_reclassify_empty(ctx.user["username"]) if code else 0
    return ok({"reclassified": reclassified})


@route("DELETE", r"/api/categories/(?P<cid>\d+)")
def api_category_delete(ctx):
    if not _is_admin(ctx):
        return err("仅管理员可维护材料台账类别", 403)
    cid = _int(ctx.params["cid"])
    row = db.query("SELECT * FROM categories WHERE id=?", (cid,), one=True)
    if not row:
        return err("类别不存在")
    cnt = db.query("SELECT COUNT(*) c FROM records WHERE category=?", (row["name"],),
                   one=True)["c"]
    if cnt:
        return err("该类别下已有 %d 条台账记录，请先处理后再删除" % cnt)
    db.execute("DELETE FROM categories WHERE id=?", (cid,))
    db.log(ctx.user["username"], "删除材料类别", row["name"])
    return ok()


@route("POST", r"/api/categories/reclassify")
def api_category_reclassify(ctx):
    """按委托编号中的类别代码，重新归类材料台账记录，并同步报告台账。

    用于：早期类别代码被清空 / 补改代码后，已导入但 category 为空（或归类错误）
    的历史记录重新归位。
      - scope=missing（默认）：只处理当前 category 为空、但能从委托编号推断出类别的记录；
      - scope=all：对全部材料记录按委托编号重算类别（会覆盖原类别）。
    可选 year 限定年份；推断不出类别的记录保持原样（missing 模式下仍为空）。
    """
    if not _is_admin(ctx):
        return err("仅管理员可执行重新归类", 403)
    scope = _str(ctx.body.get("scope"), "missing")
    year = _int(ctx.body.get("year")) or None
    code_map = _category_code_map()
    if not code_map:
        return err("当前还没有任何类别设置了类别代码，请先在材料类别中维护代码")

    def _do(conn):
        where = "table_key='materials'"
        args = []
        if year:
            where += " AND year=?"
            args.append(year)
        if scope != "all":
            where += " AND (category IS NULL OR category='')"
        rows = conn.execute(
            "SELECT id,year,category,data FROM records WHERE " + where, args
        ).fetchall()
        scanned = len(rows)
        updated = 0
        still_missing = 0
        rep_args = []
        for r in rows:
            try:
                d = json.loads(r["data"] or "{}")
            except Exception:
                d = {}
            new_cat = _pick_category_by_code(d.get("entrust_no"), code_map)
            if not new_cat:
                if scope != "all" and not (r["category"] or ""):
                    still_missing += 1
                continue
            if str(r["category"] or "") != str(new_cat):
                conn.execute("UPDATE records SET category=? WHERE id=?",
                             (new_cat, r["id"]))
                rep_args.append((new_cat, r["year"], r["id"]))
                updated += 1
        # 同步报告台账的类别（按同一条材料记录 id 无法对应，改按同步键对齐）
        if rep_args:
            mats = conn.execute(
                "SELECT data,category,year FROM records WHERE table_key='materials'"
            ).fetchall()
            cat_by_key = {}
            for m in mats:
                try:
                    md = json.loads(m["data"] or "{}")
                except Exception:
                    continue
                k = (str(md.get("entrust_no", "")).strip(),
                     str(md.get("sample_no", "")).strip())
                if k[0] or k[1]:
                    cat_by_key[k] = (m["category"], m["year"])
            reps = conn.execute(
                "SELECT id,data,category,year FROM records WHERE table_key='reports'"
            ).fetchall()
            for rp in reps:
                try:
                    rd = json.loads(rp["data"] or "{}")
                except Exception:
                    continue
                k = (str(rd.get("entrust_no", "")).strip(),
                     str(rd.get("sample_no", "")).strip())
                tgt = cat_by_key.get(k)
                if tgt and (str(rp["category"] or "") != str(tgt[0] or "")
                            or int(rp["year"] or 0) != int(tgt[1] or 0)):
                    conn.execute(
                        "UPDATE records SET category=?,year=? WHERE id=?",
                        (tgt[0], tgt[1], rp["id"]))
        return {"scanned": scanned, "updated": updated, "still_missing": still_missing}

    info = db.transaction(_do)
    db.log(ctx.user["username"], "重新归类材料台账",
           "扫描 %d 条，归类 %d 条" % (info["scanned"], info["updated"]))
    return ok(info)


def _align_reports_category(conn):
    """按「委托编号+样品编号」把报告台账记录的类别 / 年份与材料台账对齐。"""
    mats = conn.execute(
        "SELECT data,category,year FROM records WHERE table_key='materials'"
    ).fetchall()
    cat_by_key = {}
    for m in mats:
        try:
            md = json.loads(m["data"] or "{}")
        except Exception:
            continue
        k = (str(md.get("entrust_no", "")).strip(),
             str(md.get("sample_no", "")).strip())
        if k[0] or k[1]:
            cat_by_key[k] = (m["category"], m["year"])
    reps = conn.execute(
        "SELECT id,data,category,year FROM records WHERE table_key='reports'"
    ).fetchall()
    n = 0
    for rp in reps:
        try:
            rd = json.loads(rp["data"] or "{}")
        except Exception:
            continue
        k = (str(rd.get("entrust_no", "")).strip(),
             str(rd.get("sample_no", "")).strip())
        tgt = cat_by_key.get(k)
        if tgt and (str(rp["category"] or "") != str(tgt[0] or "")
                    or int(rp["year"] or 0) != int(tgt[1] or 0)):
            conn.execute("UPDATE records SET category=?,year=? WHERE id=?",
                         (tgt[0], tgt[1], rp["id"]))
            n += 1
    return n


def _auto_reclassify_empty(actor):
    """类别代码新增 / 修改后自动执行：把「类别为空、但能按委托编号识别出类别」
    的材料台账记录归位，并同步报告台账类别 / 年份。

    只补空类，不改动已正确归类的记录，因此不会误伤用户手动选择的类别。
    返回新归类的材料记录条数。
    """
    code_map = _category_code_map()
    if not code_map:
        return 0

    def _do(conn):
        rows = conn.execute(
            "SELECT id,data FROM records WHERE table_key='materials'"
            " AND (category IS NULL OR category='')"
        ).fetchall()
        n = 0
        for r in rows:
            try:
                d = json.loads(r["data"] or "{}")
            except Exception:
                d = {}
            new_cat = _pick_category_by_code(d.get("entrust_no"), code_map)
            if new_cat:
                conn.execute("UPDATE records SET category=? WHERE id=?",
                             (new_cat, r["id"]))
                n += 1
        if n:
            _align_reports_category(conn)
        return n

    try:
        return db.transaction(_do)
    except Exception:
        return 0


# --------------------------------------------------------------------------
# 台账项目（字段）设置
# --------------------------------------------------------------------------
@route("GET", r"/api/fields")
def api_fields(ctx):
    tk = ctx.query.get("table_key") or "materials"
    if tk not in TABLE_LABELS:
        return err("台账类型不存在")
    return ok({"fields": _fields_of(tk)})


@route("POST", r"/api/fields")
def api_field_add(ctx):
    if not _is_admin(ctx):
        return err("仅管理员可维护台账项目", 403)
    tk = ctx.body.get("table_key")
    if tk not in TABLE_LABELS:
        return err("台账类型不存在")
    label = _str(ctx.body.get("label"))
    if not label:
        return err("请输入项目名称")
    ftype = ctx.body.get("ftype") if ctx.body.get("ftype") in (
        "text", "date", "number", "select", "textarea") else "text"
    fk = "custom_" + secrets.token_hex(4)
    mx = db.query("SELECT MAX(sort_order) m FROM field_defs WHERE table_key=?",
                  (tk,), one=True)["m"] or 0
    opts = ctx.body.get("options")
    db.execute(
        "INSERT INTO field_defs(table_key,field_key,label,ftype,options,required,"
        "enabled,default_show,sort_order,is_system,width) VALUES(?,?,?,?,?,?,1,1,?,0,?)",
        (tk, fk, label, ftype,
         json.dumps(opts, ensure_ascii=False) if isinstance(opts, list) and opts else None,
         1 if ctx.body.get("required") else 0, mx + 10,
         _int(ctx.body.get("width"), 130)))
    db.log(ctx.user["username"], "新增台账项目", "%s/%s" % (TABLE_LABELS[tk], label))
    return ok({"field_key": fk})


@route("PUT", r"/api/fields/(?P<fid>\d+)")
def api_field_update(ctx):
    if not _is_admin(ctx):
        return err("仅管理员可维护台账项目", 403)
    fid = _int(ctx.params["fid"])
    row = db.query("SELECT * FROM field_defs WHERE id=?", (fid,), one=True)
    if not row:
        return err("项目不存在")
    label = _str(ctx.body.get("label")) or row["label"]
    ftype = ctx.body.get("ftype") or row["ftype"]
    required = 1 if ctx.body.get("required", row["required"]) else 0
    enabled = 1 if ctx.body.get("enabled", row["enabled"]) else 0
    default_show = 1 if ctx.body.get("default_show", row["default_show"]) else 0
    width = _int(ctx.body.get("width"), row["width"])
    opts = ctx.body.get("options", None)
    if opts is None:
        opts_json = row["options"]
    else:
        opts_json = json.dumps(opts, ensure_ascii=False) if opts else None
    db.execute(
        "UPDATE field_defs SET label=?,ftype=?,options=?,required=?,enabled=?,"
        "default_show=?,width=? WHERE id=?",
        (label, ftype, opts_json, required, enabled, default_show, width, fid))
    db.log(ctx.user["username"], "修改台账项目", row["label"])
    return ok()


@route("DELETE", r"/api/fields/(?P<fid>\d+)")
def api_field_delete(ctx):
    if not _is_admin(ctx):
        return err("仅管理员可维护台账项目", 403)
    fid = _int(ctx.params["fid"])
    row = db.query("SELECT * FROM field_defs WHERE id=?", (fid,), one=True)
    if not row:
        return err("项目不存在")
    if row["is_system"]:
        return err("系统预置项目不可删除，如需隐藏请点击「停用」")
    db.execute("DELETE FROM field_defs WHERE id=?", (fid,))
    db.log(ctx.user["username"], "删除台账项目", row["label"])
    return ok()


@route("POST", r"/api/fields/reorder")
def api_field_reorder(ctx):
    if not _is_admin(ctx):
        return err("仅管理员可调整台账项目顺序", 403)
    order = ctx.body.get("order") or []
    for i, fid in enumerate(order):
        db.execute("UPDATE field_defs SET sort_order=? WHERE id=?", ((i + 1) * 10, _int(fid)))
    db.log(ctx.user["username"], "调整台账项目顺序", str(len(order)))
    return ok()


# --------------------------------------------------------------------------
# 台账记录
# --------------------------------------------------------------------------
def _record_dict(row):
    try:
        data = json.loads(row["data"] or "{}")
    except ValueError:
        data = {}
    return {
        "id": row["id"], "table_key": row["table_key"], "year": row["year"],
        "category": row["category"], "data": data,
        "created_by": row["created_by"], "created_at": row["created_at"],
        "updated_by": row["updated_by"], "updated_at": row["updated_at"],
    }


def _load_records(table_key, year=None, category=None):
    sql = "SELECT * FROM records WHERE table_key=?"
    args = [table_key]
    if year:
        sql += " AND year=?"
        args.append(_int(year))
    if category:
        sql += " AND category=?"
        args.append(category)
    sql += " ORDER BY id ASC"
    return [_record_dict(r) for r in db.query(sql, args)]


def _category_code_map():
    """类别代码 → 类别名称（代码统一按大写匹配）。"""
    m = {}
    for c in db.query("SELECT name,code FROM categories WHERE code IS NOT NULL AND code<>''"):
        code = str(c["code"]).strip().upper()
        if code:
            m[code] = c["name"]
    return m


def _pick_category_by_code(entrust_no, code_map=None):
    """按委托编号中的类别代码推断类别名称；推断不出时返回空字符串。

    优先匹配委托编号中「整段字母串」恰好等于某类别代码的情形（最长优先），
    否则退化为按字母边界匹配，避免代码被当成更长字母串的一部分而误判。
    """
    no = str(entrust_no or "").upper()
    if not no:
        return ""
    if code_map is None:
        code_map = _category_code_map()
    if not code_map:
        return ""
    for tok in sorted(set(re.findall(r"[A-Z]+", no)), key=len, reverse=True):
        if tok in code_map:
            return code_map[tok]
    best_name, best_len = "", -1
    for code, name in code_map.items():
        if re.search(r"(?<![A-Z])" + re.escape(code) + r"(?![A-Z])", no) and len(code) > best_len:
            best_name, best_len = name, len(code)
    return best_name


def _sync_key(data):
    """材料 / 报告台账的同步唯一键：委托编号 + 样品编号。"""
    return (str(data.get("entrust_no", "")).strip(),
            str(data.get("sample_no", "")).strip())


def _reports_key_map():
    """报告收费发放台账中已有的记录，按同步键索引（同一键保留最早的一条）。"""
    m = {}
    for r in _load_records("reports"):
        m.setdefault(_sync_key(r["data"]), r)
    return m


def _valid_sync_key(key):
    """委托编号与样品编号全为空时，不参与同步（避免大量空行被并成一条）。"""
    return bool(key and (key[0] or key[1]))


# 同步专用锁：保证同一时刻只有一个全量校正在跑（后台启动校正 / 手动接口 / 写操作触发）
_SYNC_LOCK = threading.Lock()


def _autosync_reports(actor="system"):
    """把材料台账的记录自动同步到报告收费发放台账（批量事务，一次提交）。

    规则：
      1. 以「委托编号 + 样品编号」为唯一键；两键全空的记录不参与同步。
      2. 材料台账新出现的键 → 在报告台账新增一条（带入共有项目）。
      3. 已存在的键 → 用材料台账数据更新共有项目，报告台账专属项目原样保留。
      4. 材料台账中已不存在的键 → 对应报告记录一并删除（保持两表一致）。
    所有增 / 改 / 删收集后在单个事务内 executemany 并只 commit 一次，
    避免 synchronous=FULL 下逐条 fsync 导致大数据量时启动长时间卡住。
    返回新增 / 更新 / 清除条数。
    """
    with _SYNC_LOCK:
        now = _now()

        def _do(conn):
            mats = _load_records("materials")
            reps = _load_records("reports")
            exist = {}
            for r in reps:
                k = _sync_key(r["data"])
                if _valid_sync_key(k):
                    exist.setdefault(k, r)
            seen = set()
            inserts, updates, deletes = [], [], []
            for m in mats:
                k = _sync_key(m["data"])
                if not _valid_sync_key(k) or k in seen:
                    continue
                seen.add(k)
                vals = {f: m["data"].get(f, "") for f in SHARED_FIELDS}
                old = exist.get(k)
                if old is None:
                    inserts.append(
                        (m["year"], m["category"],
                         json.dumps(vals, ensure_ascii=False), actor, now, actor, now))
                    continue
                merged = dict(old["data"]) if isinstance(old["data"], dict) \
                    else json.loads(old["data"] or "{}")
                dirty = False
                for f in SHARED_FIELDS:
                    if str(merged.get(f, "") or "") != str(vals.get(f, "") or ""):
                        merged[f] = vals.get(f, "")
                        dirty = True
                if (not dirty and old["year"] == m["year"]
                        and str(old["category"] or "") == str(m["category"] or "")):
                    continue
                updates.append(
                    (m["year"], m["category"],
                     json.dumps(merged, ensure_ascii=False), actor, now, old["id"]))
            for k, r in exist.items():
                if k not in seen:
                    deletes.append((r["id"],))
            if inserts:
                conn.executemany(
                    "INSERT INTO records(table_key,year,category,data,created_by,created_at,"
                    "updated_by,updated_at) VALUES('reports',?,?,?,?,?,?,?)", inserts)
            if updates:
                conn.executemany(
                    "UPDATE records SET year=?,category=?,data=?,updated_by=?,updated_at=? "
                    "WHERE id=?", updates)
            if deletes:
                conn.executemany("DELETE FROM records WHERE id=?", deletes)
            return {"added": len(inserts), "updated": len(updates), "removed": len(deletes)}

        return db.transaction(_do)


def run_startup_sync():
    """同步执行一次报告台账校正（供需要立即拿到结果的场合，如手动接口）。"""
    try:
        return _autosync_reports("system")
    except Exception:  # noqa: BLE001
        return None


_STARTUP_SYNC_DONE = threading.Event()


def startup_sync_async():
    """服务就绪后在后台线程校正报告台账，绝不阻塞端口绑定与页面访问。

    首次升级到自动同步版本时，报告台账可能为空，需要按材料台账补全，
    记录很多时这一步即便已批量化也应放在后台，避免拖慢/卡住启动。
    """
    def _job():
        try:
            r = _autosync_reports("system")
            if r and (r.get("added") or r.get("updated") or r.get("removed")):
                msg = "启动校正：新增 %d 条、更新 %d 条、清除 %d 条" % (
                    r.get("added", 0), r.get("updated", 0), r.get("removed", 0))
                db.set_setting("sync_last_time", _now())
                db.set_setting("sync_last_result", msg)
                print("【启动校正】报告台账已与材料台账对齐：新增 %s、更新 %s、清除 %s。"
                      % (r.get("added", 0), r.get("updated", 0), r.get("removed", 0)))
        except Exception as ex:  # noqa: BLE001
            print("【启动校正】报告台账校正失败（不影响使用，可在台账页点“立即同步”）：%s" % ex)
        finally:
            _STARTUP_SYNC_DONE.set()

    t = threading.Thread(target=_job, name="startup-sync", daemon=True)
    t.start()


def _to_num(v):
    try:
        return float(str(v).strip())
    except (TypeError, ValueError):
        return None


def _match(rec, f):
    # 「全部项目」：对记录的所有字段做模糊匹配（任一命中即算匹配）
    if f.get("field") == "__any__":
        op = f.get("op", "contains")
        val = f.get("value", "")
        if val is None or str(val) == "":
            return True
        sv = str(val).lower()
        vals = [str(x).lower() for x in rec["data"].values() if x is not None]
        if op == "notcontains":
            return all(sv not in x for x in vals)
        return any(sv in x for x in vals)
    v = rec["data"].get(f.get("field", ""), "")
    v = "" if v is None else str(v)
    op = f.get("op", "contains")
    val = f.get("value", "")
    if op == "empty":
        return v.strip() == ""
    if op == "notempty":
        return v.strip() != ""
    if val is None or str(val) == "":
        return True
    sv = str(val)
    if op == "contains":
        return sv.lower() in v.lower()
    if op == "notcontains":
        return sv.lower() not in v.lower()
    if op == "eq":
        return v.strip() == sv.strip()
    if op == "ne":
        return v.strip() != sv.strip()
    if op == "startswith":
        return v.lower().startswith(sv.lower())
    if op == "endswith":
        return v.lower().endswith(sv.lower())
    if op in ("gt", "gte", "lt", "lte"):
        a, b = _to_num(v), _to_num(sv)
        if a is None or b is None:
            a, b = v.strip(), sv.strip()
        if op == "gt":
            return a > b
        if op == "gte":
            return a >= b
        if op == "lt":
            return a < b
        return a <= b
    if op == "between":
        if not isinstance(val, list) or len(val) != 2:
            return True
        lo, hi = str(val[0]).strip(), str(val[1]).strip()
        if not lo and not hi:
            return True
        if lo and v.strip() < lo:
            return False
        if hi and v.strip() > hi:
            return False
        return True
    return True


def _apply_filters(records, filters):
    if not filters:
        return records
    out = []
    for r in records:
        if all(_match(r, f) for f in filters):
            out.append(r)
    return out


def _sort_key(v):
    s = "" if v is None else str(v).strip()
    n = _to_num(s)
    if n is not None:
        return (0, n, "")
    return (1, 0.0, s)


def _apply_sort(records, sort_field, order):
    if not sort_field:
        return records
    reverse = str(order).lower() == "desc"
    return sorted(records, key=lambda r: _sort_key(r["data"].get(sort_field, "")),
                  reverse=reverse)


@route("GET", r"/api/records")
def api_records(ctx):
    tk = ctx.query.get("table_key") or "materials"
    if tk not in TABLE_LABELS:
        return err("台账类型不存在")
    records = _load_records(tk, ctx.query.get("year"), ctx.query.get("category"))
    filters = []
    if ctx.query.get("filters"):
        try:
            filters = json.loads(ctx.query["filters"])
        except ValueError:
            filters = []
    records = _apply_filters(records, filters)
    records = _apply_sort(records, ctx.query.get("sort"), ctx.query.get("order"))

    total = len(records)
    size = _int(ctx.query.get("size"), 0)
    page = max(1, _int(ctx.query.get("page"), 1))
    if size > 0:
        start = (page - 1) * size
        rows = records[start:start + size]
    else:
        rows = records
    return ok({"total": total, "page": page, "size": size, "rows": rows,
               "table_label": TABLE_LABELS[tk]})


def _prepare_values(table_key, data):
    """按字段类型规整数据，返回 (values, error)。"""
    fields = _fields_of(table_key)
    vals = {}
    for f in fields:
        if not f["enabled"]:
            continue
        raw = data.get(f["field_key"], "")
        if isinstance(raw, (list, dict)):
            raw = json.dumps(raw, ensure_ascii=False)
        raw = "" if raw is None else str(raw).strip()
        if f["ftype"] == "date" and raw:
            raw = _norm_date(raw)
        vals[f["field_key"]] = raw
    for f in fields:
        if f["enabled"] and f["required"] and not vals.get(f["field_key"]):
            return None, "「%s」为必填项，不能为空" % f["label"]
    return vals, None


def _norm_date(v):
    s = str(v or "").strip()
    if not s:
        return ""
    s = s.replace("年", "-").replace("月", "-").replace("日", "").strip()
    m = re.match(r"^(\d{4})[-/.](\d{1,2})[-/.](\d{1,2})", s)
    if m:
        return "%04d-%02d-%02d" % (int(m.group(1)), int(m.group(2)), int(m.group(3)))
    m = re.match(r"^(\d{4})(\d{2})(\d{2})$", s)
    if m:
        return "%s-%s-%s" % m.groups()
    return s


def _guess_year(table_key, vals, fallback):
    for k in ("entrust_date", "report_date", "receive_date", "dispose_date"):
        v = vals.get(k, "")
        if v:
            m = re.match(r"^(\d{4})", str(v))
            if m:
                return int(m.group(1))
    return _int(fallback) or datetime.now().year


@route("POST", r"/api/records")
def api_record_create(ctx):
    if not _can_edit(ctx):
        return _viewer_denied()
    tk = ctx.body.get("table_key")
    if tk not in TABLE_LABELS:
        return err("台账类型不存在")
    if tk in DERIVED_TABLES:
        return err("「%s」由材料台账自动同步生成，不支持手工新增" % TABLE_LABELS[tk])
    vals, e = _prepare_values(tk, ctx.body.get("data") or {})
    if e:
        return err(e)
    year = _guess_year(tk, vals, ctx.body.get("year"))
    category = _str(ctx.body.get("category"))
    if not category and tk == "materials":
        # 未选择类别时，按委托编号中的类别代码自动归类
        category = _pick_category_by_code(vals.get("entrust_no"))
    db.execute(
        "INSERT INTO records(table_key,year,category,data,created_by,created_at,"
        "updated_by,updated_at) VALUES(?,?,?,?,?,?,?,?)",
        (tk, year, category, json.dumps(vals, ensure_ascii=False),
         ctx.user["username"], _now(), ctx.user["username"], _now()))
    db.log(ctx.user["username"], "新增%s" % TABLE_LABELS[tk],
           "%s / %s" % (vals.get("sample_no", ""), vals.get("sample_name", "")))
    if tk == "materials":
        _autosync_reports(ctx.user["username"])
    return ok({"year": year})


@route("PUT", r"/api/records/(?P<rid>\d+)")
def api_record_update(ctx):
    if not _can_edit(ctx):
        return _viewer_denied()
    rid = _int(ctx.params["rid"])
    row = db.query("SELECT * FROM records WHERE id=?", (rid,), one=True)
    if not row:
        return err("记录不存在")
    if row["table_key"] not in TABLE_LABELS:
        return err("台账类型异常")
    if not _is_admin(ctx) and row["created_by"] != ctx.user["username"]:
        return err("只能修改本人录入的台账记录", 403)
    old = json.loads(row["data"] or "{}")
    merged = dict(old)
    merged.update(ctx.body.get("data") or {})
    vals, e = _prepare_values(row["table_key"], merged)
    if e:
        return err(e)
    year = _guess_year(row["table_key"], vals, ctx.body.get("year") or row["year"])
    category = _str(ctx.body.get("category"), row["category"] or "")
    if not category and row["table_key"] == "materials":
        category = _pick_category_by_code(vals.get("entrust_no"))
    db.execute(
        "UPDATE records SET year=?,category=?,data=?,updated_by=?,updated_at=? WHERE id=?",
        (year, category, json.dumps(vals, ensure_ascii=False),
         ctx.user["username"], _now(), rid))
    db.log(ctx.user["username"], "修改%s" % TABLE_LABELS[row["table_key"]],
           "ID=%d %s" % (rid, vals.get("sample_no", "")))
    if row["table_key"] == "materials":
        _autosync_reports(ctx.user["username"])
    return ok()


@route("DELETE", r"/api/records/(?P<rid>\d+)")
def api_record_delete(ctx):
    if not _can_edit(ctx):
        return _viewer_denied()
    rid = _int(ctx.params["rid"])
    row = db.query("SELECT * FROM records WHERE id=?", (rid,), one=True)
    if not row:
        return err("记录不存在")
    if not _passcode_ok(ctx.query.get("passcode")):
        return err("口令不正确。口令为当天日期（格式 YYYYMMDD），请重新输入", 403)
    if not _is_admin(ctx):
        if db.get_setting("allow_staff_delete", "0") != "1":
            return err("当前仅管理员可删除台账记录", 403)
        if row["created_by"] != ctx.user["username"]:
            return err("只能删除本人录入的台账记录", 403)
    db.execute("DELETE FROM records WHERE id=?", (rid,))
    db.log(ctx.user["username"], "删除%s" % TABLE_LABELS.get(row["table_key"], ""),
           "ID=%d" % rid)
    if row["table_key"] == "materials":
        _autosync_reports(ctx.user["username"])
    return ok()


@route("POST", r"/api/records/batch-delete")
def api_records_batch_delete(ctx):
    if not _can_edit(ctx):
        return _viewer_denied()
    if not _passcode_ok(ctx.body.get("passcode")):
        return err("口令不正确。口令为当天日期（格式 YYYYMMDD），请重新输入", 403)
    ids = [_int(i) for i in (ctx.body.get("ids") or [])]
    if not ids:
        return err("请先勾选需要删除的记录")
    placeholders = ",".join("?" for _ in ids)
    rows = db.query("SELECT * FROM records WHERE id IN (%s)" % placeholders, ids)
    if not _is_admin(ctx):
        if db.get_setting("allow_staff_delete", "0") != "1":
            return err("当前仅管理员可删除台账记录", 403)
        rows = [r for r in rows if r["created_by"] == ctx.user["username"]]
        if not rows:
            return err("只能删除本人录入的台账记录", 403)
    del_ids = [r["id"] for r in rows]
    ph = ",".join("?" for _ in del_ids)
    db.execute("DELETE FROM records WHERE id IN (%s)" % ph, del_ids)
    db.log(ctx.user["username"], "批量删除台账记录", "%d 条" % len(del_ids))
    if any(r["table_key"] == "materials" for r in rows):
        _autosync_reports(ctx.user["username"])
    return ok({"deleted": len(del_ids)})


@route("POST", r"/api/records/batch-update")
def api_records_batch_update(ctx):
    if not _can_edit(ctx):
        return _viewer_denied()
    if db.get_setting("passcode_for_batch_update", "1") == "1":
        if not _passcode_ok(ctx.body.get("passcode")):
            return err("口令不正确。口令为当天日期（格式 YYYYMMDD），请重新输入", 403)
    tk = ctx.body.get("table_key")
    if tk not in TABLE_LABELS:
        return err("台账类型不存在")
    ids = [_int(i) for i in (ctx.body.get("ids") or [])]
    values = ctx.body.get("values") or {}
    if not ids:
        return err("请先勾选需要修改的记录")
    if not isinstance(values, dict) or not values:
        return err("请选择要批量修改的项目并填写新值")
    rows = db.query("SELECT * FROM records WHERE id IN (%s)"
                    % ",".join("?" for _ in ids), ids)
    field_types = {f["field_key"]: f["ftype"] for f in _fields_of(tk)}
    changed = 0
    for r in rows:
        if r["table_key"] != tk:
            continue
        if not _is_admin(ctx) and r["created_by"] != ctx.user["username"]:
            continue
        data = json.loads(r["data"] or "{}")
        for k, v in values.items():
            if k not in field_types:
                continue
            v = "" if v is None else str(v).strip()
            if field_types[k] == "date" and v:
                v = _norm_date(v)
            data[k] = v
        year = _guess_year(tk, data, r["year"])
        db.execute("UPDATE records SET year=?,data=?,updated_by=?,updated_at=? WHERE id=?",
                   (year, json.dumps(data, ensure_ascii=False), ctx.user["username"], _now(), r["id"]))
        changed += 1
    db.log(ctx.user["username"], "批量修改%s" % TABLE_LABELS[tk],
           "%d 条，字段：%s" % (changed, ",".join(values.keys())))
    if tk == "materials":
        _autosync_reports(ctx.user["username"])
    return ok({"updated": changed})


# --------------------------------------------------------------------------
# 导入 / 导出 / 模板
# --------------------------------------------------------------------------
def _field_map(table_key):
    m = {}
    for f in _fields_of(table_key):
        m[_norm_key(f["label"])] = f["field_key"]
        m[_norm_key(f["field_key"])] = f["field_key"]
    return m


def _norm_key(s):
    return re.sub(r"[\s　/_\\\-（）()【】\[\]:：·,，.。]+", "", str(s or "")).lower()


# 导入任务缓存：用于「分批导入 + 进度（剩余/总数）显示」。
_IMPORT_JOBS = {}
_IMPORT_LOCK = threading.RLock()
_IMPORT_JOB_TTL = 900          # 秒；超时未提交的任务自动清理
IMPORT_CHUNK_SIZE = 200        # 每批提交的数据行数


def _clear_records(tk, year, category):
    """覆盖模式：清空同表、同年（可含类别）的原有数据。"""
    if category:
        db.execute("DELETE FROM records WHERE table_key=? AND year=? AND category=?",
                   (tk, year, category))
    else:
        db.execute("DELETE FROM records WHERE table_key=? AND year=?", (tk, year))


def _prepare_import_rows(tk, filename, raw, year_default, category, mode):
    """解析导入文件，返回待插入行与统计。只解析不写库；覆盖模式的清空延后到提交阶段执行。"""
    try:
        blob = base64.b64decode(raw)
    except Exception:
        return {"ok": False, "error": "文件内容解析失败"}
    try:
        if filename.lower().endswith((".xlsx", ".xlsm")):
            rows = read_xlsx_bytes(blob)
        else:
            text = None
            for enc in ("utf-8-sig", "utf-8", "gbk", "gb18030"):
                try:
                    text = blob.decode(enc)
                    break
                except UnicodeDecodeError:
                    continue
            if text is None:
                return {"ok": False, "error": "文件编码无法识别，请另存为 UTF-8 或 GBK 的 CSV 后再导入"}
            rows = [r for r in csv.reader(io.StringIO(text))]
    except Exception as ex:
        return {"ok": False, "error": "文件解析失败：%s" % ex}

    if not rows:
        return {"ok": False, "error": "文件内容为空"}
    headers = [str(h).strip() for h in rows[0]]
    fm = _field_map(tk)
    col_keys = [fm.get(_norm_key(h)) for h in headers]
    if not any(col_keys):
        return {"ok": False, "error": "未识别到任何已知的台账项目，请使用「下载导入模板」中的表头"}

    fields = {f["field_key"]: f for f in _fields_of(tk)}
    # 未选择类别时，按委托编号中的类别代码自动归类（仅材料台账）
    code_map = _category_code_map() if tk == "materials" else {}

    # 去重模式：已有的 委托编号+样品编号 组合
    existing = set()
    if mode == "skip_dup":
        for r in _load_records(tk):
            d = r["data"]
            existing.add((str(d.get("entrust_no", "")).strip(),
                          str(d.get("sample_no", "")).strip()))

    to_insert = []
    skipped = 0
    errors = []
    for i, row in enumerate(rows[1:], start=2):
        if all(str(c).strip() == "" for c in row):
            continue
        vals = {}
        for j, key in enumerate(col_keys):
            if not key:
                continue
            v = row[j] if j < len(row) else ""
            if isinstance(v, float) and v == int(v):
                v = int(v)
            v = "" if v is None else str(v).strip()
            if fields.get(key, {}).get("ftype") == "date" and v:
                v = _norm_date(v)
            vals[key] = v
        miss = [fields[f]["label"] for f in fields
                if fields[f]["required"] and not vals.get(f)]
        if miss:
            skipped += 1
            if len(errors) < 20:
                errors.append("第 %d 行：必填项 %s 为空" % (i, "、".join(miss)))
            continue
        if mode == "skip_dup":
            key2 = (str(vals.get("entrust_no", "")).strip(),
                    str(vals.get("sample_no", "")).strip())
            if key2 in existing:
                skipped += 1
                continue
            existing.add(key2)
        year = _guess_year(tk, vals, year_default)
        cat_used = category
        if not cat_used and code_map:
            cat_used = _pick_category_by_code(vals.get("entrust_no"), code_map)
        to_insert.append([tk, year, cat_used, json.dumps(vals, ensure_ascii=False)])

    return {"ok": True, "rows": to_insert, "skipped": skipped, "errors": errors,
            "total_rows": len(rows) - 1, "total": len(to_insert)}


def _cleanup_import_jobs():
    now = datetime.now()
    for k in list(_IMPORT_JOBS.keys()):
        if (now - _IMPORT_JOBS[k]["ts"]).total_seconds() > _IMPORT_JOB_TTL:
            _IMPORT_JOBS.pop(k, None)


@route("POST", r"/api/records/import")
def api_records_import(ctx):
    """一次性导入（兼容旧调用）：解析后立即全部写入。"""
    if not _can_edit(ctx):
        return _viewer_denied()
    tk = ctx.body.get("table_key")
    if tk not in TABLE_LABELS:
        return err("台账类型不存在")
    if tk in DERIVED_TABLES:
        return err("「%s」由材料台账自动同步生成，不支持导入" % TABLE_LABELS[tk])
    raw = ctx.body.get("content") or ""
    filename = _str(ctx.body.get("filename"), "import")
    mode = ctx.body.get("mode") or "append"
    if not raw:
        return err("未收到文件内容")
    year_default = _int(ctx.body.get("year")) or datetime.now().year
    category = _str(ctx.body.get("category"))
    res = _prepare_import_rows(tk, filename, raw, year_default, category, mode)
    if not res.get("ok"):
        return err(res["error"])

    if mode == "replace":
        _clear_records(tk, year_default, category)
    now = _now()
    user = ctx.user["username"]
    for it in res["rows"]:
        db.execute("INSERT INTO records(table_key,year,category,data,created_by,created_at,"
                   "updated_by,updated_at) VALUES(?,?,?,?,?,?,?,?)",
                   (it[0], it[1], it[2], it[3], user, now, user, now))
    db.log(user, "导入%s" % TABLE_LABELS[tk],
           "%s 共 %d 条" % (filename, len(res["rows"])))
    if tk == "materials":
        _autosync_reports(user)
    return ok({"imported": len(res["rows"]), "skipped": res["skipped"],
               "errors": res["errors"], "total_rows": res["total_rows"]})


@route("POST", r"/api/records/import/prepare")
def api_import_prepare(ctx):
    """导入第一步：解析文件并登记任务，返回总数，供前端确认与显示进度。"""
    if not _can_edit(ctx):
        return _viewer_denied()
    tk = ctx.body.get("table_key")
    if tk not in TABLE_LABELS:
        return err("台账类型不存在")
    if tk in DERIVED_TABLES:
        return err("「%s」由材料台账自动同步生成，不支持导入" % TABLE_LABELS[tk])
    raw = ctx.body.get("content") or ""
    if not raw:
        return err("未收到文件内容")
    filename = _str(ctx.body.get("filename"), "import")
    mode = ctx.body.get("mode") or "append"
    year_default = _int(ctx.body.get("year")) or datetime.now().year
    category = _str(ctx.body.get("category"))
    res = _prepare_import_rows(tk, filename, raw, year_default, category, mode)
    if not res.get("ok"):
        return err(res["error"])
    with _IMPORT_LOCK:
        _cleanup_import_jobs()
        job_id = secrets.token_hex(12)
        _IMPORT_JOBS[job_id] = {
            "tk": tk, "year": year_default, "category": category, "mode": mode,
            "filename": filename, "rows": res["rows"], "skipped": res["skipped"],
            "errors": res["errors"], "total_rows": res["total_rows"],
            "user": ctx.user["username"], "cleared": False, "ts": datetime.now(),
        }
    return ok({"job_id": job_id, "total": res["total"], "total_rows": res["total_rows"],
               "skipped": res["skipped"], "errors": res["errors"],
               "will_clear": mode == "replace", "chunk_size": IMPORT_CHUNK_SIZE})


@route("POST", r"/api/records/import/commit")
def api_import_commit(ctx):
    """导入第二步：按 offset 分批写入，返回「已导入 / 总数 / 剩余」。"""
    if not _can_edit(ctx):
        return _viewer_denied()
    job_id = _str(ctx.body.get("job_id"))
    try:
        offset = int(ctx.body.get("offset") or 0)
    except (TypeError, ValueError):
        offset = 0
    if offset < 0:
        offset = 0
    with _IMPORT_LOCK:
        job = _IMPORT_JOBS.get(job_id)
        if not job:
            return err("导入任务已失效，请重新选择文件导入")
        job["ts"] = datetime.now()
        if not job["cleared"]:
            if job["mode"] == "replace":
                _clear_records(job["tk"], job["year"], job["category"])
            job["cleared"] = True
        rows = job["rows"]
        total = len(rows)
        chunk = rows[offset:offset + IMPORT_CHUNK_SIZE]
        now = _now()
        user = job["user"]
        for it in chunk:
            db.execute("INSERT INTO records(table_key,year,category,data,created_by,created_at,"
                       "updated_by,updated_at) VALUES(?,?,?,?,?,?,?,?)",
                       (it[0], it[1], it[2], it[3], user, now, user, now))
        imported = offset + len(chunk)
        done = imported >= total
        if done:
            db.log(user, "导入%s" % TABLE_LABELS[job["tk"]],
                   "%s 共 %d 条" % (job["filename"], total))
            _IMPORT_JOBS.pop(job_id, None)
            if job["tk"] == "materials":
                _autosync_reports(user)
    return ok({"imported": imported, "total": total,
               "remaining": max(0, total - imported), "done": done})

def _export_rows(table_key, year, category, filters, sort, order):
    records = _load_records(table_key, year, category)
    records = _apply_filters(records, filters)
    records = _apply_sort(records, sort, order)
    fields = [f for f in _fields_of(table_key) if f["enabled"]]
    headers = ["序号"] + [f["label"] for f in fields]
    rows = []
    for i, r in enumerate(records, start=1):
        line = [i]
        for f in fields:
            line.append(r["data"].get(f["field_key"], ""))
        rows.append(line)
    widths = [60] + [f["width"] for f in fields]
    return headers, rows, widths, len(records)


@route("POST", r"/api/records/export")
def api_records_export(ctx):
    tk = ctx.body.get("table_key") or ctx.query.get("table_key")
    if tk not in TABLE_LABELS:
        return err("台账类型不存在")
    year = ctx.body.get("year")
    category = ctx.body.get("category")
    filters = ctx.body.get("filters") or []
    fmt = (ctx.body.get("format") or "xlsx").lower()
    headers, rows, widths, n = _export_rows(
        tk, year, category, filters, ctx.body.get("sort"), ctx.body.get("order"))
    if fmt == "csv":
        buf = io.StringIO()
        w = csv.writer(buf)
        w.writerow(headers)
        for r in rows:
            w.writerow(r)
        content = ("\ufeff" + buf.getvalue()).encode("utf-8")
        ctype = "text/csv;charset=utf-8"
        ext = "csv"
    else:
        sheet = TABLE_LABELS[tk] + (("_" + str(year)) if year else "")
        content = xlsx_bytes(sheet, headers, rows, col_widths=widths)
        ctype = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
        ext = "xlsx"
    name = "%s%s_%s.%s" % (TABLE_LABELS[tk], ("_" + str(year)) if year else "",
                           datetime.now().strftime("%Y%m%d"), ext)
    db.log(ctx.user["username"], "导出%s" % TABLE_LABELS[tk], "%d 条 / %s" % (n, ext))
    return ok({"filename": name, "content_type": ctype,
               "content": base64.b64encode(content).decode("ascii"), "count": n})


@route("POST", r"/api/records/template")
def api_records_template(ctx):
    tk = ctx.body.get("table_key") or ctx.query.get("table_key")
    if tk not in TABLE_LABELS:
        return err("台账类型不存在")
    if tk in DERIVED_TABLES:
        return err("「%s」不支持导入，无需导入模板" % TABLE_LABELS[tk])
    fields = [f for f in _fields_of(tk) if f["enabled"]]
    headers = [f["label"] for f in fields]
    sample = []
    for f in fields:
        if f["ftype"] == "date":
            sample.append(datetime.now().strftime("%Y-%m-%d"))
        elif f["ftype"] == "select" and f["options"]:
            sample.append(f["options"][0])
        else:
            sample.append("")
    for i, f in enumerate(fields):
        if f["required"] and not sample[i]:
            sample[i] = "（必填）"
    content = xlsx_bytes(TABLE_LABELS[tk] + "导入模板", headers, [sample],
                         col_widths=[f["width"] for f in fields])
    name = "%s_导入模板.xlsx" % TABLE_LABELS[tk]
    return ok({"filename": name,
               "content_type": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
               "content": base64.b64encode(content).decode("ascii")})


@route("GET", r"/api/records/sync-candidates")
def api_sync_candidates(ctx):
    """材料台账中可作为同步来源的记录，并标注该项是否已同步到报告收费发放台账。"""
    year = ctx.query.get("year")
    category = ctx.query.get("category")
    src = _load_records("materials", year, category or None)
    exist = _reports_key_map()
    rows = []
    for r in src:
        key = _sync_key(r["data"])
        rows.append({
            "id": r["id"],
            "year": r["year"],
            "category": r["category"],
            "synced": key in exist,
            "data": {k: r["data"].get(k, "") for k in SHARED_FIELDS},
        })
    return ok({"rows": rows, "total": len(rows), "shared_fields": SHARED_FIELDS})


# 同步进度状态（供「立即同步」按钮显示 已同步 / 剩余）
SYNC_CHUNK = 300                      # 每批写入条数：既能看到进度，又不会逐条 fsync
_SYNC_STATE = {
    "running": False, "total": 0, "done": 0,
    "added": 0, "updated": 0, "removed": 0,
    "started_at": "", "finished_at": "", "message": "", "error": "",
}
_SYNC_STATE_LOCK = threading.Lock()


def _sync_state():
    with _SYNC_STATE_LOCK:
        return dict(_SYNC_STATE)


def _sync_update(**kw):
    with _SYNC_STATE_LOCK:
        _SYNC_STATE.update(kw)


def _sync_job(actor="system"):
    """按材料台账全量校正报告收费发放台账，并实时汇报进度。

    与写操作触发的 _autosync_reports 同一套规则，区别是：
      * 分批提交（每 SYNC_CHUNK 条一次事务），因此可以显示「已同步 / 剩余」；
      * 结果写入 settings，前台随时能看到「上次同步」；
      * 全程持 _SYNC_LOCK，与写操作触发的自动同步互斥，不会互相冲突。
    """
    with _SYNC_LOCK:
        try:
            mats = _load_records("materials")
            reps = _load_records("reports")
            exist = {}
            for r in reps:
                k = _sync_key(r["data"])
                if _valid_sync_key(k):
                    exist.setdefault(k, r)

            seen = set()
            ops = []                    # ("ins"/"upd"/"del", year, category, data_json, rec_id)
            for m in mats:
                k = _sync_key(m["data"])
                if not _valid_sync_key(k) or k in seen:
                    continue
                seen.add(k)
                vals = {f: m["data"].get(f, "") for f in SHARED_FIELDS}
                old = exist.get(k)
                if old is None:
                    ops.append(("ins", m["year"], m["category"],
                                json.dumps(vals, ensure_ascii=False), None))
                    continue
                merged = dict(old["data"]) if isinstance(old["data"], dict) \
                    else json.loads(old["data"] or "{}")
                dirty = False
                for f in SHARED_FIELDS:
                    if str(merged.get(f, "") or "") != str(vals.get(f, "") or ""):
                        merged[f] = vals.get(f, "")
                        dirty = True
                if (not dirty and old["year"] == m["year"]
                        and str(old["category"] or "") == str(m["category"] or "")):
                    continue
                ops.append(("upd", m["year"], m["category"],
                            json.dumps(merged, ensure_ascii=False), old["id"]))
            for k, r in exist.items():
                if k not in seen:
                    ops.append(("del", None, None, None, r["id"]))

            total = len(ops)
            _sync_update(total=total, done=0, added=0, updated=0, removed=0,
                         message="正在同步…" if total else "已是最新，无需同步")
            if not total:
                _sync_update(running=False, finished_at=_now(),
                             message="已是最新，无需同步（材料台账与报告台账完全一致）")
                db.set_setting("sync_last_time", _now())
                db.set_setting("sync_last_result", "已是最新，无需同步")
                return {"added": 0, "updated": 0, "removed": 0}

            now = _now()
            done = added = updated = removed = 0
            for i in range(0, total, SYNC_CHUNK):
                batch = ops[i:i + SYNC_CHUNK]

                def _do(conn, batch=batch):
                    ins = [(o[1], o[2], o[3], actor, now, actor, now)
                           for o in batch if o[0] == "ins"]
                    upd = [(o[1], o[2], o[3], actor, now, o[4])
                           for o in batch if o[0] == "upd"]
                    dele = [(o[4],) for o in batch if o[0] == "del"]
                    if ins:
                        conn.executemany(
                            "INSERT INTO records(table_key,year,category,data,created_by,"
                            "created_at,updated_by,updated_at)"
                            " VALUES('reports',?,?,?,?,?,?,?)", ins)
                    if upd:
                        conn.executemany(
                            "UPDATE records SET year=?,category=?,data=?,updated_by=?,"
                            "updated_at=? WHERE id=?", upd)
                    if dele:
                        conn.executemany("DELETE FROM records WHERE id=?", dele)
                    return len(ins), len(upd), len(dele)

                c = db.transaction(_do)
                done += len(batch)
                added += c[0]
                updated += c[1]
                removed += c[2]
                _sync_update(done=done, added=added, updated=updated, removed=removed)
                time.sleep(0)          # 让出时间片，避免长时间独占解释器

            msg = "同步完成：已同步 %d 条（新增 %d、更新 %d、清除 %d）" % (
                done, added, updated, removed)
            _sync_update(running=False, done=total, finished_at=_now(), message=msg)
            db.set_setting("sync_last_time", _now())
            db.set_setting("sync_last_result", msg)
            if added or updated or removed:
                db.log(actor, "同步材料台账至报告台账", msg)
            return {"added": added, "updated": updated, "removed": removed}
        except Exception as ex:  # noqa: BLE001
            _sync_update(running=False, finished_at=_now(),
                         message="同步失败：%s" % ex, error=str(ex))
            return {"added": 0, "updated": 0, "removed": 0, "error": str(ex)}


def _start_sync_job(actor):
    """启动后台同步任务；若已有任务在跑则直接返回 False（前端接着轮询进度）。"""
    with _SYNC_STATE_LOCK:
        if _SYNC_STATE.get("running"):
            return False
        _SYNC_STATE.update({
            "running": True, "total": 0, "done": 0, "added": 0, "updated": 0,
            "removed": 0, "started_at": _now(), "finished_at": "",
            "message": "正在统计需要同步的记录…", "error": "",
        })
    t = threading.Thread(target=_sync_job, args=(actor,), name="manual-sync", daemon=True)
    t.start()
    return True


@route("GET", r"/api/records/sync-status")
def api_sync_status(ctx):
    """查询同步进度：总数 / 已同步 / 剩余。"""
    st = _sync_state()
    st["remaining"] = max(0, st["total"] - st["done"])
    return ok({"state": st, "last": _sync_last_state()})


@route("POST", r"/api/records/sync-start")
def api_sync_start(ctx):
    """点「立即同步」：启动后台同步任务，前端随后轮询 /api/records/sync-status。"""
    if not _can_edit(ctx):
        return _viewer_denied()
    started = _start_sync_job(ctx.user["username"])
    st = _sync_state()
    st["remaining"] = max(0, st["total"] - st["done"])
    return ok({"started": started, "state": st})


@route("POST", r"/api/records/sync-from-materials")
def api_sync_from_materials(ctx):
    """把材料台账中选定的记录同步到报告收费发放台账（仅带入共有项目）。

    参数：
      year / category  材料台账的年份、类别筛选
      ids              勾选的材料台账记录 id 列表（为空且 all=1 时表示全部）
      all              是否同步所选年份 / 类别下的全部记录
      mode             skip（仅新增，已同步的跳过）/ update（新增，并更新已同步记录的共有项目）
    """
    if not _can_edit(ctx):
        return _viewer_denied()
    year = ctx.body.get("year")
    category = _str(ctx.body.get("category"))
    ids = [_int(i) for i in (ctx.body.get("ids") or [])]
    use_all = bool(ctx.body.get("all"))
    mode = ctx.body.get("mode") if ctx.body.get("mode") in ("skip", "update") else "skip"

    src = _load_records("materials", year, category or None)
    if not use_all:
        if not ids:
            return err("请先勾选需要同步的材料台账记录")
        idset = set(ids)
        src = [r for r in src if r["id"] in idset]
    if not src:
        return err("所选范围内没有可同步的材料台账记录")

    exist = _reports_key_map()
    handled = set()
    added = updated = skipped = 0
    for r in src:
        key = _sync_key(r["data"])
        vals = {k: r["data"].get(k, "") for k in SHARED_FIELDS}
        if key in handled:
            skipped += 1
            continue
        handled.add(key)
        old = exist.get(key)
        if old is not None:
            if mode == "update":
                merged = dict(old["data"]) if isinstance(old.get("data"), dict) else json.loads(old["data"] or "{}")
                for k in SHARED_FIELDS:
                    merged[k] = vals.get(k, "")
                db.execute(
                    "UPDATE records SET data=?,category=?,updated_by=?,updated_at=? WHERE id=?",
                    (json.dumps(merged, ensure_ascii=False), r["category"] or old["category"],
                     ctx.user["username"], _now(), old["id"]))
                updated += 1
            else:
                skipped += 1
            continue
        db.execute(
            "INSERT INTO records(table_key,year,category,data,created_by,created_at,"
            "updated_by,updated_at) VALUES(?,?,?,?,?,?,?,?)",
            ("reports", r["year"], r["category"], json.dumps(vals, ensure_ascii=False),
             ctx.user["username"], _now(), ctx.user["username"], _now()))
        added += 1
    db.log(ctx.user["username"], "同步材料台账至报告台账",
           "新增 %d 条、更新 %d 条、跳过 %d 条" % (added, updated, skipped))
    if ctx.body.get("auto_sync"):
        _autosync_reports(ctx.user["username"])
    return ok({"added": added, "updated": updated, "skipped": skipped, "source": len(src)})


@route("POST", r"/api/records/sync-auto")
def api_sync_auto(ctx):
    """立即按材料台账全量校正报告收费发放台账（与自动同步同一套规则）。"""
    if not _can_edit(ctx):
        return _viewer_denied()
    r = _autosync_reports(ctx.user["username"])
    msg = "同步完成：新增 %d 条、更新 %d 条、清除 %d 条" % (
        r["added"], r["updated"], r["removed"])
    db.set_setting("sync_last_time", _now())
    db.set_setting("sync_last_result", msg)
    db.log(ctx.user["username"], "同步材料台账至报告台账", msg)
    return ok(r)



# --------------------------------------------------------------------------
# 系统注册（授权）
# --------------------------------------------------------------------------
@route("GET", r"/api/license")
def api_license(ctx):
    return ok({"license": _license_state()})


@route("POST", r"/api/license/activate")
def api_license_activate(ctx):
    """完成系统注册：校验机构名称与注册码是否一致，通过后锁定机构名称。"""
    if not _is_admin(ctx):
        return err("仅管理员可完成系统注册", 403)
    org = _str(ctx.body.get("org"))
    code = _str(ctx.body.get("code"))
    if not org:
        return err("请填写机构名称")
    if not code:
        return err("请填写注册码")
    st = _license_state()
    if st["registered"] and lic.norm_org(org) != lic.norm_org(st["org"]):
        return err("本系统已与机构名称「%s」完成绑定，注册后机构名称不可修改" % st["org"])
    res = lic.parse_code(org, code)
    if not res["ok"]:
        return err(res["msg"])
    db.set_setting("reg_org", org.strip())
    db.set_setting("reg_code", lic.strip_code(code))
    db.set_setting("reg_kind", res["kind"])
    db.set_setting("reg_expire", res["expire"])
    db.set_setting("reg_at", _now())
    # 注册信息与系统设置中的机构名称保持一致（此后该名称锁定）
    db.set_setting("org_name", org.strip())
    _LIC_CACHE["t"] = 0
    label = lic.KIND_LABELS.get(res["kind"], res["kind"])
    detail = lic.fmt_date(res["expire"]) if res["kind"] == lic.ANNUAL_CHAR else "永久有效"
    db.log(ctx.user["username"], "系统注册", "%s / %s / %s" % (org.strip(), label, detail))
    return ok({"license": _license_state(), "message": "注册成功，机构名称已绑定且不可修改"})


# --------------------------------------------------------------------------
# 统计 / 日志 / 备份
# --------------------------------------------------------------------------
@route("GET", r"/api/stats")
def api_stats(ctx):
    year = ctx.query.get("year")
    yint = _int(year) if str(year or "").strip() else None

    # 一次性按台账类型加载全部记录，避免对同一张表反复查询。
    all_rows = {tk: _load_records(tk) for tk in TABLE_LABELS}

    def _in_year(rows):
        """按年度过滤；未指定年度时返回全部。"""
        if not yint:
            return rows
        return [r for r in rows if _int(r.get("year")) == yint]

    tables = {}
    for tk, label in TABLE_LABELS.items():
        tables[tk] = {"label": label,
                      "count": len(_in_year(all_rows[tk])),
                      "count_all": len(all_rows[tk])}

    # 委托数：按委托编号去重（编号相同的多行记录视为同一个委托）
    def _entrust_count(rows):
        seen = set()
        for r in rows:
            no = str((r["data"] or {}).get("entrust_no") or "").strip()
            if no:
                seen.add(no)
        return len(seen)

    mats_all = all_rows.get("materials", [])
    nc_all = all_rows.get("nonconforming", [])
    mats_year = _in_year(mats_all)
    nc_year = _in_year(nc_all)

    summary = {
        "ledger_total": len(mats_all),
        "ledger_year": len(mats_year),
        "defect_total": len(nc_all),
        "defect_year": len(nc_year),
        "entrust_total": _entrust_count(mats_all),
        "entrust_year": _entrust_count(mats_year),
    }

    result = {"tables": tables, "summary": summary,
              "by_category": [], "recent": [], "by_month": []}

    cat_count = {}
    for r in mats_year:
        c = r["category"] or "未分类"
        cat_count[c] = cat_count.get(c, 0) + 1
    result["by_category"] = sorted(
        [{"name": k, "count": v} for k, v in cat_count.items()],
        key=lambda x: -x["count"])[:12]

    month_count = {}
    for tk in TABLE_LABELS:
        for r in _in_year(all_rows[tk]):
            v = r["data"].get("entrust_date") or r["data"].get("report_date") or ""
            m = re.match(r"^(\d{4})-(\d{2})", str(v))
            if m:
                month_count[m.group(2)] = month_count.get(m.group(2), 0) + 1
    result["by_month"] = [{"month": "%02d" % i, "count": month_count.get("%02d" % i, 0)}
                          for i in range(1, 13)]

    recent = []
    for tk in TABLE_LABELS:
        for r in _in_year(all_rows[tk]):
            recent.append({"table_key": tk, "table_label": TABLE_LABELS[tk],
                           "id": r["id"], "created_at": r["created_at"],
                           "created_by": r["created_by"],
                           "title": r["data"].get("sample_name") or r["data"].get("project_name") or "",
                           "no": r["data"].get("sample_no") or r["data"].get("report_no") or ""})
    recent.sort(key=lambda x: x["created_at"] or "", reverse=True)
    result["recent"] = recent[:12]
    return ok(result)


@route("GET", r"/api/logs")
def api_logs(ctx):
    if not _is_admin(ctx):
        return err("仅管理员可查看操作日志", 403)
    limit = min(500, max(10, _int(ctx.query.get("limit"), 200)))
    rows = db.query("SELECT * FROM operation_logs ORDER BY id DESC LIMIT ?", (limit,))
    return ok({"logs": rows})


@route("GET", r"/api/backup")
def api_backup(ctx):
    if not _is_admin(ctx):
        return err("仅管理员可备份数据", 403)
    import os
    import sqlite3
    import tempfile
    fd, tmp = tempfile.mkstemp(suffix=".db")
    os.close(fd)
    try:
        # 用 SQLite 自带的备份接口生成一致性快照。
        # WAL 模式下直接复制 .db 文件会漏掉仍留在 -wal 文件里的最新写入。
        db.backup_to(tmp)
        with open(tmp, "rb") as f:
            content = f.read()
    except (OSError, sqlite3.Error) as ex:
        return err("数据库备份失败：%s" % ex)
    finally:
        try:
            os.remove(tmp)
        except OSError:
            pass
    name = "台账数据备份_%s.db" % datetime.now().strftime("%Y%m%d_%H%M%S")
    db.log(ctx.user["username"], "备份数据库", name)
    return ok({"filename": name, "content_type": "application/octet-stream",
               "content": base64.b64encode(content).decode("ascii")})


# --------------------------------------------------------------------------
# 数据清空 / 备份提醒 / WebDAV 自动备份
# --------------------------------------------------------------------------
def _backup_remind_state(ctx):
    """管理员登录后提醒备份（一天一次）的状态。"""
    today = datetime.now().strftime("%Y-%m-%d")
    enabled = db.get_setting("backup_remind", "1") == "1"
    return {
        "enabled": enabled,
        "due": bool(enabled and _is_admin(ctx)
                    and db.get_setting("backup_remind_date", "") != today),
    }


def _webdav_state():
    """向前端返回 WebDAV 配置（不含密码）。"""
    s = db.get_settings()
    return {
        "enabled": s.get("webdav_enabled", "0") == "1",
        "url": s.get("webdav_url", ""),
        "user": s.get("webdav_user", ""),
        "dir": s.get("webdav_dir", ""),
        "interval_hours": s.get("webdav_interval_hours", "24"),
        "keep": s.get("webdav_keep", "10"),
        "insecure": s.get("webdav_insecure", "0") == "1",
        "has_pass": bool(s.get("webdav_pass", "")),
        "last_time": s.get("webdav_last_time", ""),
        "last_result": s.get("webdav_last_result", ""),
    }


@route("POST", r"/api/backup/remind-ack")
def api_backup_remind_ack(ctx):
    """记下今天已提醒过管理员备份，同一天不再弹窗。也清楚地表示今天不再提醒。"""
    db.set_setting("backup_remind_date", datetime.now().strftime("%Y-%m-%d"))
    return ok()


@route("POST", r"/api/clear")
def api_clear_data(ctx):
    """清空数据（仅管理员，需当天日期口令）。"""
    if not _is_admin(ctx):
        return err("仅管理员可清空数据", 403)
    if not _passcode_ok(ctx.body.get("passcode")):
        return err("口令不正确。口令为当天日期（格式 YYYYMMDD），请重新输入", 403)
    scope = _str(ctx.body.get("scope"))
    if scope not in db.CLEAR_SCOPES:
        return err("清空类型不存在")
    year = _int(ctx.body.get("year")) if str(ctx.body.get("year") or "").strip() else None
    if scope in ("materials_year", "nonconforming_year") and not year:
        return err("请选择要清空的年度")
    label = db.CLEAR_LABELS.get(scope, scope)
    try:
        info = db.clear_data(scope, year)
    except Exception as ex:  # noqa: BLE001
        return err("清空失败：%s" % ex)
    # 材料台账被清空后，报告收费发放台账需按新数据重新校正
    if scope in ("materials_year", "all_ledgers", "all_data"):
        try:
            _autosync_reports(ctx.user["username"])
        except Exception:  # noqa: BLE001
            pass
    detail = "、".join("%s %s" % (k, v) for k, v in info.items())
    db.log(ctx.user["username"], "清空数据", "%s：%s" % (label, detail))
    return ok({"scope": scope, "label": label, "detail": info,
               "settings": db.get_settings()})


def webdav_backup_now(trigger="manual"):
    """把数据库快照上传到 WebDAV。返回 (ok, message)。"""
    s = db.get_settings()
    url = (s.get("webdav_url") or "").strip()
    if not url:
        return False, "尚未配置 WebDAV 地址"
    try:
        content = db.webdav_snapshot_bytes()
    except Exception as ex:  # noqa: BLE001
        return False, "生成数据库快照失败：%s" % ex
    name = "ledger_%s.db" % datetime.now().strftime("%Y%m%d_%H%M%S")
    keep = _int(s.get("webdav_keep"), 10)
    okk, msg = webdav.upload(
        url, s.get("webdav_user", ""), s.get("webdav_pass", ""),
        s.get("webdav_dir", ""), name, content,
        insecure=(s.get("webdav_insecure") == "1"), keep=keep)
    stamp = _now()
    if okk:
        db.set_setting("webdav_last_time", stamp)
        db.set_setting("webdav_last_result", "%s 上传成功（%s）" % (stamp, name))
    else:
        db.set_setting("webdav_last_result", "%s 上传失败：%s" % (stamp, msg))
    return okk, msg


@route("POST", r"/api/webdav/test")
def api_webdav_test(ctx):
    """测试 WebDAV 连接（使用页面当前填写的值，可未保存）。"""
    if not _is_admin(ctx):
        return err("仅管理员可操作", 403)
    b = ctx.body
    url = _str(b.get("url")) or db.get_setting("webdav_url")
    user = _str(b.get("user")) if b.get("user") is not None else db.get_setting("webdav_user")
    pwd = _str(b.get("pass")) if b.get("pass") else db.get_setting("webdav_pass")
    subdir = _str(b.get("dir")) if b.get("dir") is not None else db.get_setting("webdav_dir")
    insecure = str(b.get("insecure")) == "1" or db.get_setting("webdav_insecure", "0") == "1"
    okk, msg = webdav.test(url, user, pwd, subdir, insecure)
    if okk:
        db.log(ctx.user["username"], "测试 WebDAV 连接", msg)
    return ok({"message": msg}) if okk else err(msg)


@route("POST", r"/api/webdav/backup")
def api_webdav_backup(ctx):
    """立即上传一份数据库快照到 WebDAV。"""
    if not _is_admin(ctx):
        return err("仅管理员可操作", 403)
    okk, msg = webdav_backup_now("manual")
    db.log(ctx.user["username"], "WebDAV 备份", msg)
    return ok({"message": msg}) if okk else err(msg)


# ---- WebDAV 定时自动备份（后台线程） ----
_WEBDAV_STARTED = threading.Event()


def _webdav_tick():
    s = db.get_settings()
    if s.get("webdav_enabled", "0") != "1" or not (s.get("webdav_url") or "").strip():
        return
    interval = _int(s.get("webdav_interval_hours"), 24)
    if interval <= 0:
        interval = 24
    last = (s.get("webdav_last_time") or "").strip()
    if last:
        try:
            last_dt = datetime.strptime(last, "%Y-%m-%d %H:%M:%S")
        except ValueError:
            last_dt = None
        if last_dt and (datetime.now() - last_dt).total_seconds() < interval * 3600:
            return
    okk, msg = webdav_backup_now("auto")
    print("【WebDAV 自动备份】%s" % msg)


def _webdav_loop():
    import time
    time.sleep(30)          # 启动后稍等片刻再试，避免与开机自检清林
    while True:
        try:
            _webdav_tick()
        except Exception as ex:  # noqa: BLE001
            print("【WebDAV 自动备份】检查失败：%s" % ex)
        time.sleep(60)


def start_webdav_scheduler():
    """供服务启动时调用：开启 WebDAV 定时自动备份线程（只启动一次）。"""
    if _WEBDAV_STARTED.is_set():
        return
    _WEBDAV_STARTED.set()
    t = threading.Thread(target=_webdav_loop, name="webdav-backup", daemon=True)
    t.start()


# --------------------------------------------------------------------------
# 路由分发
# --------------------------------------------------------------------------
def dispatch(method, path, query, body, user):
    # 试用期 / 按年注册到期后：只读接口照常放行，写操作一律拦下（登录与注册不受影响）
    if method != "GET" and path not in LICENSE_OPEN_PATHS:
        if _license_expired():
            return err("试用期或注册有效期已结束，请由管理员在「系统设置 → 系统注册」"
                       "中输入注册码完成注册后再操作", 403)
    for m, rx, fn in ROUTES:
        if m != method:
            continue
        mo = rx.match(path)
        if mo:
            ctx = Ctx(user, body, query, mo.groupdict())
            try:
                return fn(ctx)
            except Exception as ex:  # 兜底，避免单个接口异常导致服务崩溃
                import traceback
                traceback.print_exc()
                return err("服务器处理异常：%s" % ex, 500)
    return err("接口不存在：%s %s" % (method, path), 404)


def needs_login(path):
    return path.startswith("/api/") and path not in PUBLIC_PATHS
