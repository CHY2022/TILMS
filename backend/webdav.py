# -*- coding: utf-8 -*-
"""WebDAV 客户端（只用 Python 标准库，无需安装任何第三方包）。

提供「把数据库备份快照上传到 WebDAV」「列出远程备份」「删除旧备份」「测试连接」
几项能力，适配坚果云、群晖 / 威联通 NAS、Nextcloud、OwnCloud、Apache mod_dav 等
常见 WebDAV 服务。

所有函数统一返回 (ok: bool, message: str)，内部把网络异常都转成可读中文提示，
不向调用方抛异常（避免定时备份线程因一次网络故障而中断）。
"""
import base64
import re
import ssl
import urllib.error
import urllib.request
from urllib.parse import quote, unquote

TIMEOUT = 30                      # 单次请求超时（秒）
_DB_SUFFIX = ".db"


def _ssl_context(insecure=False):
    """insecure=True 时不校验证书（自签名证书的 NAS 常见）。"""
    if not insecure:
        return None
    ctx = ssl.create_default_context()
    ctx.check_hostname = False
    ctx.verify_mode = ssl.CERT_NONE
    return ctx


def _auth_header(username, password):
    if not username:
        return {}
    raw = ("%s:%s" % (username, password or "")).encode("utf-8")
    return {"Authorization": "Basic " + base64.b64encode(raw).decode("ascii")}


def normalize_base(url):
    """把用户填的地址规范成以 / 结尾的完整前缀；缺协议时按 http 处理。"""
    url = (url or "").strip()
    if not url:
        raise ValueError("尚未填写 WebDAV 地址")
    if not url.lower().startswith(("http://", "https://")):
        url = "http://" + url
    if not url.endswith("/"):
        url += "/"
    return url


def _subdir_parts(subdir):
    return [p for p in re.split(r"[/\\]+", (subdir or "").strip()) if p]


def dir_url(base, subdir):
    parts = [quote(p) for p in _subdir_parts(subdir)]
    if not parts:
        return base
    return base + "/".join(parts) + "/"


def file_url(base, subdir, filename):
    return dir_url(base, subdir) + quote(filename)


def _request(method, url, username, password, data=None, headers=None, insecure=False):
    """发一次 HTTP 请求，返回 (状态码, 响应体字节)。状态码 0 表示连接层失败。"""
    req = urllib.request.Request(url, data=data, method=method)
    for k, v in _auth_header(username, password).items():
        req.add_header(k, v)
    for k, v in (headers or {}).items():
        req.add_header(k, v)
    try:
        with urllib.request.urlopen(req, timeout=TIMEOUT,
                                    context=_ssl_context(insecure)) as resp:
            return resp.status, resp.read()
    except urllib.error.HTTPError as ex:
        body = b""
        try:
            body = ex.read()
        except Exception:  # noqa: BLE001
            pass
        return ex.code, body
    except urllib.error.URLError as ex:
        reason = getattr(ex, "reason", ex)
        return 0, ("无法连接服务器：%s" % reason).encode("utf-8", "replace")
    except Exception as ex:  # noqa: BLE001
        return 0, str(ex).encode("utf-8", "replace")


def _plain(body):
    text = body.decode("utf-8", "replace") if isinstance(body, (bytes, bytearray)) else str(body)
    text = re.sub(r"<[^>]+>", " ", text)
    text = re.sub(r"\s+", " ", text).strip()
    return text


def _err_text(code, body):
    text = _plain(body)
    if code == 0:
        return text or "无法连接服务器（网络不通或地址有误）"
    if code in (401, 403):
        detail = "（%s）" % text[:120] if text else ""
        return "认证失败：服务器返回 HTTP %d，请检查用户名与密码%s" % (code, detail)
    if code == 404:
        return "远程目录不存在（HTTP 404），请确认地址与远程目录是否正确"
    msg = "服务器返回 HTTP %d" % code
    if text:
        msg += "：" + text[:160]
    return msg


def ensure_dir(base, subdir, username, password, insecure=False):
    """逐级创建远程子目录；已存在（HTTP 405）视为成功。"""
    cur = base
    for p in _subdir_parts(subdir):
        cur = cur + quote(p) + "/"
        code, body = _request("MKCOL", cur, username, password, insecure=insecure)
        # 201=创建成功，405=已存在，200/204=部分服务返回的等价结果
        if code not in (200, 201, 204, 405):
            return False, "创建远程目录失败：" + _err_text(code, body)
    return True, "目录就绪"


def list_names(base, subdir, username, password, insecure=False):
    """列出远程目录下的文件名，返回 (名字列表, 错误说明)。"""
    body = (b'<?xml version="1.0" encoding="utf-8"?>'
            b'<d:propfind xmlns:d="DAV:"><d:prop><d:resourcetype/></d:prop></d:propfind>')
    code, data = _request("PROPFIND", dir_url(base, subdir), username, password,
                          data=body, insecure=insecure,
                          headers={"Depth": "1",
                                   "Content-Type": "application/xml; charset=utf-8"})
    if code not in (200, 207):
        return [], _err_text(code, data)
    text = data.decode("utf-8", "replace")
    names = []
    for m in re.finditer(r"<[a-zA-Z0-9:]*href[^>]*>([^<]+)</", text):
        raw = m.group(1).strip()
        tail = unquote(raw.rstrip("/").rsplit("/", 1)[-1])
        if tail:
            names.append(tail)
    return names, ""


def test(url, username="", password="", subdir="", insecure=False):
    """测试连接：目录可访问返回成功；不存在则顺带创建。"""
    try:
        base = normalize_base(url)
    except ValueError as ex:
        return False, str(ex)
    code, data = _request("PROPFIND", dir_url(base, subdir), username, password,
                          data=(b'<?xml version="1.0" encoding="utf-8"?>'
                                b'<d:propfind xmlns:d="DAV:"><d:prop><d:resourcetype/>'
                                b'</d:prop></d:propfind>'),
                          insecure=insecure,
                          headers={"Depth": "0",
                                   "Content-Type": "application/xml; charset=utf-8"})
    if code in (200, 207):
        return True, "连接成功，目录可访问"
    if code in (404, 409):
        okk, msg = ensure_dir(base, subdir, username, password, insecure)
        if okk:
            return True, "连接成功，远程目录已自动创建"
        return False, msg
    return False, _err_text(code, data)


def prune(base, subdir, username, password, insecure, keep, prefix="ledger_"):
    """只保留最近 keep 份备份（按文件名倒序），多出来的删除。返回 (删除数, 说明)。"""
    if not keep or keep <= 0:
        return 0, ""
    names, msg = list_names(base, subdir, username, password, insecure)
    if msg:
        return 0, msg
    backups = sorted(n for n in names if n.startswith(prefix) and n.lower().endswith(_DB_SUFFIX))
    extra = backups[:-keep] if len(backups) > keep else []
    removed = 0
    for name in extra:
        code, body = _request("DELETE", file_url(base, subdir, name),
                              username, password, insecure=insecure)
        if code in (200, 201, 204):
            removed += 1
    return removed, ""


def upload(base_url, username, password, subdir, filename, content,
           insecure=False, keep=0, prefix="ledger_"):
    """上传备份文件；keep>0 时顺带清理旧份。返回 (ok, message)。"""
    try:
        base = normalize_base(base_url)
    except ValueError as ex:
        return False, str(ex)
    okk, msg = ensure_dir(base, subdir, username, password, insecure)
    if not okk:
        return False, msg
    code, body = _request("PUT", file_url(base, subdir, filename),
                          username, password, data=content, insecure=insecure,
                          headers={"Content-Type": "application/octet-stream"})
    if code not in (200, 201, 204):
        return False, "上传失败：" + _err_text(code, body)
    if keep and keep > 0:
        removed, pmsg = prune(base, subdir, username, password, insecure, keep, prefix)
        if pmsg:
            return True, "上传成功（%s）；清理旧备份时提示：%s" % (filename, pmsg)
        if removed:
            return True, "上传成功（%s），已清理 %d 份旧备份" % (filename, removed)
    return True, "上传成功（%s）" % filename
