# -*- coding: utf-8 -*-
"""系统注册（授权）模块：注册码生成与校验、试用期计算。

本模块保持「纯函数」——不访问数据库、不读写文件，便于被系统本体与注册机共用。

注册码结构（共 27 个字符，显示时按 5 位一组用短横线分隔）：

    NNNNN-NNNNN-NNNNN-NNNNN-NNNNN-NN
    |        |            |
    |        |            +-- 10 位签名：前 17 位的 HMAC-SHA256（十六进制，取前 10 位）
    |        +-- 8 位授权到期日：YYYYMMDD；永久注册固定为 99991231
    +-- 第 9 位为授权类型：A = 按年注册，P = 永久注册
    +-- 前 8 位为「机构名称指纹」，用于验证注册码与输入的机构名称是否一致

机构名称在生成与校验前会做归一化（去掉全部空白、半角全角统一、统一转大写），
因此「×× 检测 有限公司」与「××检测有限公司」被视为同一名称。
"""
import hmac
import hashlib
import re
from datetime import datetime, timedelta

# 注册码签名密钥。系统本体与注册机共用同一密钥。
SECRET = b"LedgerSys-2026-License-Key-9f3c7a5b1d8e2c4f"

TRIAL_DAYS = 30                      # 未注册的免费试用天数
PERMANENT_CHAR = "P"
ANNUAL_CHAR = "A"
PERMANENT_EXPIRE = "99991231"        # 永久注册的到期日占位值

_CODE_LEN = 27
_PAYLOAD_LEN = 17                    # 8 位指纹 + 1 位类型 + 8 位到期日
_SIG_LEN = 10

KIND_LABELS = {ANNUAL_CHAR: "按年注册", PERMANENT_CHAR: "永久注册"}

# 全角字符 → 半角字符
_FW_MAP = str.maketrans(
    "０１２３４５６７８９ＡＢＣＤＥＦＧＨＩＪＫＬＭＮＯＰＱＲＳＴＵＶＷＸＹＺ"
    "ａｂｃｄｅｆｇｈｉｊｋｌｍｎｏｐｑｒｓｔｕｖｗｘｙｚ",
    "0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZ"
    "abcdefghijklmnopqrstuvwxyz")


# --------------------------------------------------------------------------
# 机构名称
# --------------------------------------------------------------------------
def norm_org(name):
    """机构名称归一化：全角转半角、去掉所有空白、统一大写。"""
    s = str(name or "").translate(_FW_MAP)
    s = re.sub(r"[\s\u3000]+", "", s)
    return s.upper()


def org_fingerprint(name):
    """机构名称指纹（8 位大写十六进制），用于注册码与机构名称的一致性校验。"""
    n = norm_org(name)
    if not n:
        return ""
    return hmac.new(SECRET, ("ORG:" + n).encode("utf-8"),
                    hashlib.sha256).hexdigest()[:8].upper()


# --------------------------------------------------------------------------
# 注册码
# --------------------------------------------------------------------------
def _sign(payload):
    return hmac.new(SECRET, payload.encode("utf-8"),
                    hashlib.sha256).hexdigest()[:_SIG_LEN].upper()


def strip_code(code):
    """去掉注册码里的空格、换行与短横线，只保留字母数字并转大写。"""
    return re.sub(r"[^A-Za-z0-9]", "", str(code or "")).upper()


def group_code(code):
    """把 27 位注册码按 5 位一组、用短横线分隔，便于人工抄录。"""
    c = strip_code(code)
    return "-".join(c[i:i + 5] for i in range(0, len(c), 5))


def valid_expire(text):
    """校验 YYYYMMDD 是否为合法日期文本。"""
    t = re.sub(r"[^0-9]", "", str(text or ""))
    if len(t) != 8:
        return None
    try:
        datetime(int(t[0:4]), int(t[4:6]), int(t[6:8]))
    except ValueError:
        return None
    return t


def make_code(org, kind, expire):
    """生成注册码。

    org    机构名称（原文即可，内部会归一化）
    kind   ANNUAL_CHAR（按年注册）或 PERMANENT_CHAR（永久注册）
    expire 到期日 YYYYMMDD；永久注册传 PERMANENT_EXPIRE 或留空
    返回 (注册码, 错误信息)；错误信息为空表示成功。
    """
    fp = org_fingerprint(org)
    if not fp:
        return "", "机构名称不能为空"
    kind = str(kind or "").strip().upper()
    if kind not in (ANNUAL_CHAR, PERMANENT_CHAR):
        return "", "授权类型只能为按年注册（A）或永久注册（P）"
    if kind == PERMANENT_CHAR:
        exp = PERMANENT_EXPIRE
    else:
        exp = valid_expire(expire)
        if not exp:
            return "", "到期日格式应为 YYYYMMDD"
    payload = fp + kind + exp
    return group_code(payload + _sign(payload)), ""


def parse_code(org, code, today=None):
    """校验注册码，并返回解析结果。

    返回 dict：
      ok      是否通过校验
      kind    授权类型（A / P）
      expire  到期日 YYYYMMDD（永久注册为 99991231）
      msg     错误说明；ok 为 True 时为空
    """
    today = today or datetime.now().date()
    c = strip_code(code)
    if not c:
        return {"ok": False, "kind": "", "expire": "", "msg": "请输入注册码"}
    if len(c) != _CODE_LEN:
        return {"ok": False, "kind": "", "expire": "",
                "msg": "注册码长度不正确（应为 %d 位，可含短横线与空格）" % _CODE_LEN}
    payload, sig = c[:_PAYLOAD_LEN], c[_PAYLOAD_LEN:]
    if not hmac.compare_digest(_sign(payload), sig):
        return {"ok": False, "kind": "", "expire": "",
                "msg": "注册码校验失败，请核对后重新输入"}
    fp, kind, expire = payload[:8], payload[8], payload[9:17]
    if kind not in (ANNUAL_CHAR, PERMANENT_CHAR):
        return {"ok": False, "kind": "", "expire": "", "msg": "注册码类型异常"}
    want_fp = org_fingerprint(org)
    if not want_fp:
        return {"ok": False, "kind": "", "expire": "", "msg": "请先填写机构名称"}
    if not hmac.compare_digest(fp, want_fp):
        return {"ok": False, "kind": kind, "expire": expire,
                "msg": "注册码与机构名称不一致，请核对机构名称是否与注册时填写的完全一致"}
    if kind == ANNUAL_CHAR:
        d = valid_expire(expire)
        if not d:
            return {"ok": False, "kind": kind, "expire": expire, "msg": "注册码中的到期日无效"}
        end = datetime(int(d[0:4]), int(d[4:6]), int(d[6:8])).date()
        if end <= today:
            return {"ok": False, "kind": kind, "expire": expire, "msg": "该按年注册码已过期"}
    return {"ok": True, "kind": kind, "expire": expire, "msg": ""}


# --------------------------------------------------------------------------
# 日期辅助
# --------------------------------------------------------------------------
def to_date(text):
    """把 YYYY-MM-DD / YYYYMMDD 文本转成 date 对象；失败返回 None。"""
    t = re.sub(r"[^0-9]", "", str(text or ""))
    if len(t) != 8:
        return None
    try:
        return datetime(int(t[0:4]), int(t[4:6]), int(t[6:8])).date()
    except ValueError:
        return None


def fmt_date(text):
    d = to_date(text)
    return d.strftime("%Y-%m-%d") if d else ""


def add_years(d, years):
    """在日期上累加整年（2 月 29 日顺势回退到 2 月 28 日）。"""
    years = int(years or 0)
    try:
        return d.replace(year=d.year + years)
    except ValueError:
        return d.replace(year=d.year + years, day=28)


def days_between(a, b):
    """b - a 的天数差。"""
    return (b - a).days
