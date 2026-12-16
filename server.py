# -*- coding: utf-8 -*-
"""检测机构检测台账管理系统 —— 服务入口（局域网版）。

直接运行：  python server.py
由「启动系统.bat」双击调用；仅使用 Python 标准库，无需安装任何第三方包。

常用启动参数（bat 会自动带上）：
    --port 9000       指定端口，默认 8080；被占用时自动顺延
    --host 0.0.0.0    指定监听地址，默认 0.0.0.0（局域网内其他电脑也可访问）
    --local           仅本机可访问（等同于 --host 127.0.0.1）
    --no-browser      启动后不自动打开浏览器
"""
import argparse
import json
import os
import socket
import sys
import threading
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlparse, parse_qs

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
if BASE_DIR not in sys.path:
    sys.path.insert(0, BASE_DIR)

from backend import api, database  # noqa: E402

# ----------------------------------------------------------------------
# 控制台编码兜底：无论 Windows 控制台当前是什么代码页，
# 打印中文都不会因为编码问题抛异常导致进程退出。
for _stream_name in ("stdout", "stderr"):
    _stream = getattr(sys, _stream_name, None)
    if _stream is not None and hasattr(_stream, "reconfigure"):
        try:
            # 行缓冲：无论输出到控制台还是重定向到文件，启动信息都能实时看到
            _stream.reconfigure(errors="replace", line_buffering=True)
        except Exception:
            try:
                _stream.reconfigure(errors="replace")
            except Exception:
                pass

WEB_DIR = os.path.join(BASE_DIR, "web")
DEFAULT_PORT = 8080
# 默认监听全部网卡：本机可用 127.0.0.1 访问，局域网内其他电脑用本机内网 IP 访问。
DEFAULT_HOST = "0.0.0.0"

MIME = {
    ".html": "text/html; charset=utf-8",
    ".js": "application/javascript; charset=utf-8",
    ".css": "text/css; charset=utf-8",
    ".json": "application/json; charset=utf-8",
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".gif": "image/gif",
    ".svg": "image/svg+xml",
    ".ico": "image/x-icon",
    ".woff": "font/woff",
    ".woff2": "font/woff2",
    ".txt": "text/plain; charset=utf-8",
    ".md": "text/markdown; charset=utf-8",
}


class Handler(BaseHTTPRequestHandler):
    server_version = "LedgerServer/1.1"
    protocol_version = "HTTP/1.1"

    # ------------------------------------------------------------------
    def log_message(self, fmt, *args):
        # 只在控制台输出精简日志
        try:
            sys.stdout.write("[%s] %s\n" % (self.log_date_time_string(), fmt % args))
            sys.stdout.flush()
        except Exception:
            pass

    # ------------------------------------------------------------------
    def _send(self, status, body, content_type, extra_headers=None):
        if isinstance(body, str):
            body = body.encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        for k, v in (extra_headers or {}).items():
            self.send_header(k, v)
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def _json(self, obj, status=200):
        body = json.dumps(obj, ensure_ascii=False)
        self._send(status, body, "application/json; charset=utf-8")

    def _read_body(self):
        try:
            length = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            length = 0
        if length <= 0:
            return {}
        raw = self.rfile.read(length)
        ctype = (self.headers.get("Content-Type") or "").lower()
        try:
            if "application/json" in ctype:
                return json.loads(raw.decode("utf-8"))
            if "form-urlencoded" in ctype:
                return {k: v[0] for k, v in parse_qs(raw.decode("utf-8")).items()}
            return json.loads(raw.decode("utf-8"))
        except Exception:
            return {}

    # ------------------------------------------------------------------
    def _handle_api(self, method):
        parsed = urlparse(self.path)
        path = parsed.path
        query = {k: v[0] for k, v in parse_qs(parsed.query).items()}
        try:
            body = self._read_body() if method in ("POST", "PUT", "PATCH", "DELETE") else {}
            token = self.headers.get("X-Token") or query.get("_token") or ""
            user = api.get_user_by_token(token)
            if api.needs_login(path) and not user:
                return self._json({"ok": False, "code": 401,
                                   "error": "登录已失效，请重新登录"}, 401)
            query["_token"] = token
            result = api.dispatch(method, path, query, body, user)
        except Exception as ex:
            import traceback
            traceback.print_exc()
            text = str(ex)
            low = text.lower()
            if ("malformed" in low or "file is not a database" in low
                    or "file is encrypted" in low or "not a database" in low):
                text = ("数据库文件已损坏（database disk image is malformed）。"
                        "请关闭系统窗口，双击目录下的「修复数据库.bat」进行抢救。")
            elif "database is locked" in low:
                text = "数据库正被占用（database is locked），请稍后重试。"
            result = {"ok": False, "error": "服务器处理异常：%s" % text, "code": 500}
        self._json(result)

    def _serve_static(self):
        parsed = urlparse(self.path)
        rel = parsed.path.lstrip("/")
        if rel == "" or rel.endswith("/"):
            rel = "index.html"
        full = os.path.normpath(os.path.join(WEB_DIR, rel))
        if not full.startswith(WEB_DIR):
            return self._send(403, "禁止访问", "text/plain; charset=utf-8")
        if not os.path.isfile(full):
            return self._send(404, "页面不存在：" + rel, "text/plain; charset=utf-8")
        ext = os.path.splitext(full)[1].lower()
        with open(full, "rb") as f:
            data = f.read()
        self._send(200, data, MIME.get(ext, "application/octet-stream"))

    # ------------------------------------------------------------------
    def do_GET(self):
        if urlparse(self.path).path.startswith("/api/"):
            return self._handle_api("GET")
        return self._serve_static()

    def do_HEAD(self):
        if urlparse(self.path).path.startswith("/api/"):
            return self._handle_api("GET")
        return self._serve_static()

    def do_POST(self):
        if urlparse(self.path).path.startswith("/api/"):
            return self._handle_api("POST")
        return self._send(404, "接口不存在", "text/plain; charset=utf-8")

    def do_PUT(self):
        if urlparse(self.path).path.startswith("/api/"):
            return self._handle_api("PUT")
        return self._send(404, "接口不存在", "text/plain; charset=utf-8")

    def do_DELETE(self):
        if urlparse(self.path).path.startswith("/api/"):
            return self._handle_api("DELETE")
        return self._send(404, "接口不存在", "text/plain; charset=utf-8")


class Server(ThreadingHTTPServer):
    """多线程服务器；抑制"客户端主动断开"这类不可避免的噪声堆栈。"""

    daemon_threads = True
    # 局域网多台电脑同时访问时，允许地址快速重用，避免重启时端口占用报错
    allow_reuse_address = True

    def handle_error(self, request, client_address):
        exc = sys.exc_info()[1]
        if isinstance(exc, (ConnectionResetError, BrokenPipeError, ConnectionAbortedError)):
            return
        super().handle_error(request, client_address)


# ----------------------------------------------------------------------
# 端口与网络地址
# ----------------------------------------------------------------------
def port_available(host, port):
    """检测 host:port 能否绑定（能绑定即视为可用）。

    加 settimeout 兜底：部分 Windows 安全软件会在程序首次 bind 时弹窗拦截，
    没有超时会一直挂起、控制台又还没打印进度，看起来就像“启动没反应”。
    """
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            s.settimeout(5)
            s.bind((host, port))
            return True
        except OSError:
            return False
        except Exception:  # noqa: BLE001  安全软件拦截 / 网络栈异常时一律按“不可用”处理
            return False


def find_free_port(host, start, span=100):
    """从 start 开始向后找一个可用端口；找不到返回 None。"""
    end = min(start + span, 65536)
    for p in range(start, end):
        if port_available(host, p):
            return p
    return None


def local_ipv4_list():
    """列出本机可用于局域网访问的 IPv4 地址（去重、排除回环）。

    两种探测都做了异常与超时兜底，避免在特殊网络配置（VPN、虚拟网卡、
    主机名解析异常）下长时间挂起导致“启动没反应”。
    """
    ips = []

    def add(ip):
        if ip and not ip.startswith("127.") and ip not in ips:
            ips.append(ip)

    # 方式一：UDP 连接不真正发包，只是让系统选出默认出口网卡
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        try:
            s.settimeout(2)
            s.connect(("10.255.255.255", 1))
            add(s.getsockname()[0])
        finally:
            s.close()
    except Exception:
        pass

    # 方式二：解析主机名拿到全部网卡地址（个别系统主机名解析会很慢，限时 2 秒）
    result = {}

    def _resolve():
        try:
            result["info"] = socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET)
        except Exception as ex:  # noqa: BLE001
            result["err"] = ex

    t = threading.Thread(target=_resolve, daemon=True)
    t.start()
    t.join(2.0)
    for info in (result.get("info") or []):
        add(info[4][0])

    return ips


def _pause():
    """等待用户回车；在无键盘输入的场景（如计划任务）下直接返回，不抛异常。"""
    try:
        input("按回车键退出…")
    except (EOFError, KeyboardInterrupt):
        pass


def build_parser():
    parser = argparse.ArgumentParser(
        prog="server.py",
        description="检测机构检测台账管理系统（局域网版）")
    parser.add_argument("--host", default=None,
                        help="监听地址，默认 0.0.0.0（局域网内其他电脑也可访问）")
    parser.add_argument("--port", type=int, default=None,
                        help="监听端口，默认 8080；被占用时自动顺延")
    parser.add_argument("--local", action="store_true",
                        help="仅本机访问（等同于 --host 127.0.0.1）")
    parser.add_argument("--no-browser", action="store_true",
                        help="启动后不自动打开浏览器")
    return parser


def resolve_host(args):
    if args.local:
        return "127.0.0.1"
    if args.host:
        return args.host
    env_host = (os.environ.get("LEDGER_HOST") or "").strip()
    if env_host:
        return env_host
    return DEFAULT_HOST


def resolve_port(args):
    if args.port:
        return args.port
    env_port = (os.environ.get("LEDGER_PORT") or "").strip()
    if env_port.isdigit():
        return int(env_port)
    return None


def _make_logger():
    """返回 log()：同时实时打印到控制台并写入 data/startup.log。

    这样即使控制台因编码或缓冲问题一片空白，也能从日志文件看清卡在哪一步。
    """
    try:
        os.makedirs(os.path.join(BASE_DIR, "data"), exist_ok=True)
        log_path = os.path.join(BASE_DIR, "data", "startup.log")
        fp = open(log_path, "a", encoding="utf-8")
        fp.write("\n" + "=" * 60 + "\n启动时间：%s\n"
                 % __import__("datetime").datetime.now().strftime("%Y-%m-%d %H:%M:%S"))
        fp.flush()
    except Exception:  # noqa: BLE001
        fp = None

    def log(text=""):
        try:
            sys.stdout.write(text + "\n")
            sys.stdout.flush()
        except Exception:
            pass
        if fp is not None:
            try:
                fp.write(text + "\n")
                fp.flush()
            except Exception:
                pass

    return log


def main(argv=None):
    args = build_parser().parse_args(argv)
    log = _make_logger()

    # ---- 阶段 1：纯本地工作（数据库体检 / 初始化 / 同步 / 备份），全程打印进度 ----
    log("正在启动：[1/6] 检查数据库健康度 …")
    try:
        status, note = database.ensure_healthy()
    except Exception as ex:  # noqa: BLE001
        log("数据库体检时发生异常：%s" % ex)
        status, note = "created", "体检异常，按首次运行处理"
    if status == "recovered":
        log("=" * 66)
        log("  【重要】检测到数据库文件损坏，已自动抢救并接管：")
        log("  " + note)
        log("  损坏的原文件已留底在 data 目录；请尽快用「系统设置 - 备份」")
        log("  再导出一份留档，并核对台账数据是否完整。")
        log("=" * 66)
    elif status == "corrupt":
        log("=" * 66)
        log("  【错误】数据库文件已损坏，且自动抢救未能完成：")
        log("  " + note)
        log("  请关闭本窗口，双击目录下的「修复数据库.bat」，按提示抢救数据。")
        log("=" * 66)
        _pause()
        return
    log("      数据库检查完成（%s）。" % status)

    log("正在启动：[2/6] 初始化数据表 …")
    try:
        database.init_db()
    except Exception as ex:  # noqa: BLE001
        log("=" * 66)
        log("  数据库初始化失败：%s" % ex)
        log("  请关闭本窗口，双击目录下的「修复数据库.bat」进行抢救。")
        log("=" * 66)
        _pause()
        return
    log("      数据表就绪。")

    # 报告收费发放台账随材料台账自动保持一致。
    # 注意：这一步放到服务就绪后的后台线程执行，避免数据量大、磁盘慢时
    # 在启动界面长时间卡住（历史版本在此逐条提交会放大成几十秒甚至更久）。
    log("正在启动：[3/6] 安排报告台账后台校正（不阻塞启动）…")

    log("正在启动：[4/6] 生成本机自动备份 …")
    try:
        auto_bk = database.auto_backup("auto")
    except Exception:  # noqa: BLE001
        auto_bk = None
    log("      备份完成。")

    # WebDAV 定时自动备份（在「系统设置」里开启后才会真正上传）
    try:
        api.start_webdav_scheduler()
    except Exception:  # noqa: BLE001
        pass

    # ---- 阶段 2：网络工作（端口 / 绑定）。这一步最容易被安全软件拦截，单独提示 ----
    host = resolve_host(args)
    requested = resolve_port(args)
    port = requested

    if port is not None and not (1 <= port <= 65535):
        log("端口号 %s 不合法，应为 1 - 65535 之间的整数。" % port)
        _pause()
        return

    log("正在启动：[5/6] 检查并绑定端口（如弹出防火墙询问请点“允许访问”）…")
    try:
        if port is None:
            port = find_free_port(host, DEFAULT_PORT)
            if port is None:
                log("在 %d 附近没有找到可用端口，请关闭占用端口的程序后重试。" % DEFAULT_PORT)
                _pause()
                return
        elif not port_available(host, port):
            alt = find_free_port(host, port + 1)
            if alt is None:
                alt = find_free_port(host, DEFAULT_PORT)
            if alt is None:
                log("端口 %d 已被占用，且未找到其他可用端口。" % port)
                _pause()
                return
            log("提示：端口 %d 已被占用，自动改用端口 %d。" % (port, alt))
            port = alt
    except Exception as ex:  # noqa: BLE001
        log("检查端口时发生异常：%s" % ex)
        log("可尝试：① 关闭占用 8080 的程序；② 改用“仅本机”模式；③ 换一个端口。")
        _pause()
        return

    try:
        httpd = Server((host, port), Handler)
    except OSError as ex:
        log("在 %s:%d 启动失败：%s" % (host, port, ex))
        _pause()
        return
    except Exception as ex:  # noqa: BLE001
        log("启动网络服务时发生异常：%s" % ex)
        log("若装了第三方安全软件，请允许本程序（python.exe）访问网络后重试。")
        _pause()
        return
    httpd.daemon_threads = True

    # 服务已能正常接客，此时再在后台做报告台账校正与 WebDAV 定时备份
    try:
        api.startup_sync_async()
    except Exception:  # noqa: BLE001
        pass

    lan_mode = host in ("0.0.0.0", "", "::")
    local_url = "http://127.0.0.1:%d/" % port

    log("正在启动：[6/6] 启动完成")
    log("=" * 66)
    log("  检测机构检测台账管理系统  已启动")
    if lan_mode:
        log("  访问模式： 局域网（本机 + 同一网络内的其他电脑）")
        log("  本机访问： " + local_url)
        try:
            ips = local_ipv4_list()
        except Exception:  # noqa: BLE001
            ips = []
        if ips:
            for ip in ips:
                log("  局域网访问：" + "http://%s:%d/" % (ip, port))
        else:
            log("  局域网访问： 未自动识别到内网 IP，请在「开始 → 运行 → cmd」中")
            log("              输入 ipconfig 查看「IPv4 地址」，再加上端口 %d" % port)
        if requested is not None and requested != port:
            log("  端口说明： 原指定端口 %d 已被占用，本次改用 %d" % (requested, port))
    else:
        log("  访问模式： 仅本机")
        log("  访问地址： http://%s:%d/" % (host, port))
    log("  数据文件： " + database.DB_PATH)
    log("  报告台账： 服务运行中在后台自动校正，无需等待")
    if auto_bk:
        log("  自动备份： data%sbackups%s%s"
            % (os.sep, os.sep, os.path.basename(auto_bk)))
    try:
        _wd = database.get_settings()
        if _wd.get("webdav_enabled", "0") == "1" and (_wd.get("webdav_url") or "").strip():
            log("  WebDAV   ： 已开启自动备份（每 %s 小时一次）→ %s"
                % (_wd.get("webdav_interval_hours") or "24", _wd.get("webdav_url")))
            if _wd.get("webdav_last_time"):
                log("              上次成功备份：%s" % _wd.get("webdav_last_time"))
        else:
            log("  WebDAV   ： 未开启（可在「系统设置 → WebDAV 自动备份」中配置）")
    except Exception:  # noqa: BLE001
        pass
    log("  停止服务： 在本窗口按 Ctrl+C，或直接关闭本窗口")
    log("=" * 66)
    if lan_mode:
        log("  提示：首次运行如弹出 Windows 防火墙询问，请选择「允许访问」，")
        log("        否则局域网内其他电脑无法打开本系统。")
        log("        把上面的「局域网访问」地址发给同事，在同一网络内即可打开。")
        log("=" * 66)

    if (not args.no_browser) and os.environ.get("LEDGER_NO_BROWSER") != "1":
        threading.Timer(1.0, lambda: webbrowser.open(local_url)).start()

    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        log("\n服务已停止。")
    finally:
        try:
            database.close_conn()
        except Exception:  # noqa: BLE001
            pass
        httpd.server_close()


if __name__ == "__main__":
    main()
