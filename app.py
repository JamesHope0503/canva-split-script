import ctypes
import mimetypes
import os
import sys
import threading
import time
from ctypes import wintypes
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import unquote, urlsplit

import webview

APP_VERSION = "1.5.8"
APP_TITLE = f"Canva分割文案 · v{APP_VERSION}"
APP_W = 1200
APP_H = 1200
MAX_CSV_BYTES = 8 * 1024 * 1024
STATIC_FILES = {
    "/": "index.html",
    "/index.html": "index.html",
    "/styles.css": "styles.css",
    "/app.js": "app.js",
    "/vendor/handsontable.full.min.js": "vendor/handsontable.full.min.js",
    "/vendor/handsontable.full.min.css": "vendor/handsontable.full.min.css",
}
CONTENT_TYPES = {
    ".html": "text/html; charset=utf-8",
    ".css": "text/css; charset=utf-8",
    ".js": "text/javascript; charset=utf-8",
}
CSP = (
    "default-src 'self'; "
    "script-src 'self' 'unsafe-eval'; "
    "style-src 'self' 'unsafe-inline'; "
    "img-src 'self' data:; "
    "font-src 'self' data:; "
    "object-src 'none'; "
    "base-uri 'none'; "
    "frame-ancestors 'none'; "
    "form-action 'none'"
)


def resource_root():
    if getattr(sys, "frozen", False):
        return Path(getattr(sys, "_MEIPASS", Path(sys.executable).resolve().parent))
    return Path(__file__).resolve().parent


def writable_root():
    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parent


ROOT = resource_root()
GWL_STYLE = -16
WS_THICKFRAME = 0x00040000
WS_MAXIMIZEBOX = 0x00010000
SWP_NOMOVE = 0x0002
SWP_NOZORDER = 0x0004
SWP_FRAMECHANGED = 0x0020


class RECT(ctypes.Structure):
    _fields_ = [
        ("left", ctypes.c_long),
        ("top", ctypes.c_long),
        ("right", ctypes.c_long),
        ("bottom", ctypes.c_long),
    ]


class QuietHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, format, *args):
        return

    def _allowed_host(self):
        host = (self.headers.get("Host") or "").strip().lower()
        port = self.server.server_address[1]
        return host in {f"127.0.0.1:{port}", f"localhost:{port}"}

    def _static_target(self):
        path = unquote(urlsplit(self.path).path)
        relative = STATIC_FILES.get(path)
        if not relative:
            return None
        root = ROOT.resolve()
        target = (root / relative).resolve()
        if target != root and root not in target.parents:
            return None
        if not target.is_file():
            return None
        return target

    def _send_security_headers(self, content_type, length):
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(length))
        self.send_header("Cache-Control", "no-store, no-cache, must-revalidate")
        self.send_header("Pragma", "no-cache")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("X-Frame-Options", "DENY")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("Content-Security-Policy", CSP)

    def _serve_static(self, write_body):
        if not self._allowed_host():
            self.send_error(403, "Forbidden")
            return
        target = self._static_target()
        if target is None:
            self.send_error(404, "Not Found")
            return
        data = target.read_bytes()
        content_type = CONTENT_TYPES.get(
            target.suffix.lower(),
            mimetypes.guess_type(target.name)[0] or "application/octet-stream",
        )
        self.send_response(200)
        self._send_security_headers(content_type, len(data))
        self.end_headers()
        if write_body:
            self.wfile.write(data)

    def do_GET(self):
        self._serve_static(True)

    def do_HEAD(self):
        self._serve_static(False)


def start_static_server():
    server = ThreadingHTTPServer(("127.0.0.1", 0), QuietHandler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    return server.server_address[1]


def find_hwnd(win=None):
    native = getattr(win, "native", None) if win is not None else None
    handle = getattr(native, "Handle", None) if native is not None else None
    if handle is not None:
        try:
            return int(handle.ToInt64())
        except Exception:
            try:
                return int(handle)
            except Exception:
                pass
    return ctypes.windll.user32.FindWindowW(None, APP_TITLE)


def lock_fixed_window(win=None):
    try:
        user32 = ctypes.windll.user32
        hwnd = find_hwnd(win)
        if not hwnd:
            return False

        style = user32.GetWindowLongW(hwnd, GWL_STYLE)
        next_style = style & ~WS_THICKFRAME & ~WS_MAXIMIZEBOX
        if next_style != style:
            user32.SetWindowLongW(hwnd, GWL_STYLE, next_style)

        client = RECT()
        window = RECT()
        user32.GetClientRect(hwnd, ctypes.byref(client))
        user32.GetWindowRect(hwnd, ctypes.byref(window))
        extra_w = (window.right - window.left) - (client.right - client.left)
        extra_h = (window.bottom - window.top) - (client.bottom - client.top)
        user32.SetWindowPos(
            hwnd,
            0,
            0,
            0,
            APP_W + extra_w,
            APP_H + extra_h,
            SWP_NOMOVE | SWP_NOZORDER | SWP_FRAMECHANGED,
        )
        return True
    except Exception:
        return False


def hide_console():
    hwnd = ctypes.windll.kernel32.GetConsoleWindow()
    if hwnd:
        ctypes.windll.user32.ShowWindow(hwnd, 0)


def bring_to_front(hwnd):
    if not hwnd:
        return
    SW_RESTORE = 9
    ctypes.windll.user32.ShowWindow(hwnd, SW_RESTORE)
    ctypes.windll.user32.SetForegroundWindow(hwnd)


def show_error(message):
    ctypes.windll.user32.MessageBoxW(None, str(message), APP_TITLE, 0x10)


def default_save_dir():
    downloads = Path.home() / "Downloads"
    return str(downloads if downloads.is_dir() else Path.home())


def safe_filename(name):
    raw = Path(str(name or "export.csv")).name.strip() or "export.csv"
    cleaned = "".join("_" if ch in '<>:"/\\|?*' else ch for ch in raw).strip(" .")
    if not cleaned:
        cleaned = "export.csv"
    if not cleaned.lower().endswith(".csv"):
        cleaned += ".csv"
    return cleaned


class JsApi:
    def save_csv(self, filename, content):
        name = safe_filename(filename)
        text = "" if content is None else str(content)
        encoded = text.encode("utf-8")
        if len(encoded) > MAX_CSV_BYTES:
            return {"ok": False, "error": "content too large"}
        window = webview.windows[0] if webview.windows else None
        if window is None:
            return {"ok": False, "error": "window missing"}
        result = window.create_file_dialog(
            webview.SAVE_DIALOG,
            directory=default_save_dir(),
            save_filename=name,
            file_types=("CSV Files (*.csv)",),
        )
        if not result:
            return {"ok": False, "cancelled": True}
        path = result[0] if isinstance(result, (list, tuple)) else result
        target = Path(str(path))
        if not target.is_absolute() or (target.exists() and target.is_dir()):
            return {"ok": False, "error": "invalid path"}
        if target.suffix.lower() != ".csv":
            target = target.with_suffix(".csv") if target.suffix else target.with_name(target.name + ".csv")
        try:
            target.write_bytes(encoded)
        except OSError:
            return {"ok": False, "error": "write failed"}
        return {"ok": True, "path": str(target)}


def _window_pid(hwnd):
    pid = ctypes.c_ulong(0)
    ctypes.windll.user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
    return pid.value


def _process_image_path(pid):
    if not pid:
        return ""
    PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
    kernel32 = ctypes.windll.kernel32
    handle = kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
    if not handle:
        return ""
    try:
        buf = ctypes.create_unicode_buffer(32768)
        size = wintypes.DWORD(len(buf))
        if not kernel32.QueryFullProcessImageNameW(handle, 0, buf, ctypes.byref(size)):
            return ""
        return buf.value
    finally:
        kernel32.CloseHandle(handle)


def _norm_exe_path(path):
    if not path:
        return ""
    try:
        return os.path.normcase(str(Path(path).resolve()))
    except OSError:
        return os.path.normcase(str(path))


def _is_own_app_process(pid):
    path = _norm_exe_path(_process_image_path(pid))
    if not path:
        return False
    own_paths = {
        _norm_exe_path(_process_image_path(os.getpid())),
        _norm_exe_path(sys.executable),
    }
    own_paths.discard("")
    return path in own_paths


def _force_kill_pid(pid):
    if not pid or pid == os.getpid() or not _is_own_app_process(pid):
        return
    PROCESS_TERMINATE = 0x0001
    handle = ctypes.windll.kernel32.OpenProcess(PROCESS_TERMINATE, False, pid)
    if not handle:
        return
    ctypes.windll.kernel32.TerminateProcess(handle, 0)
    ctypes.windll.kernel32.CloseHandle(handle)


def close_existing():
    user32 = ctypes.windll.user32
    found = []

    @ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    def each(hwnd, _lparam):
        if not user32.IsWindowVisible(hwnd):
            return True
        buf = ctypes.create_unicode_buffer(512)
        user32.GetWindowTextW(hwnd, buf, 512)
        title = buf.value or ""
        if title.startswith("Canva分割文案") and _is_own_app_process(_window_pid(hwnd)):
            found.append(hwnd)
        return True

    user32.EnumWindows(each, 0)
    for hwnd in found:
        pid = _window_pid(hwnd)
        user32.PostMessageW(hwnd, 0x0010, 0, 0)
        closed = False
        for _ in range(8):
            time.sleep(0.05)
            if not user32.IsWindow(hwnd):
                closed = True
                break
        if not closed:
            _force_kill_pid(pid)
    time.sleep(0.2)


def _navigation_uri(args):
    if hasattr(args, "get_Uri"):
        return str(args.get_Uri())
    return str(getattr(args, "Uri", "") or "")


def navigation_allowed(uri, port):
    text = str(uri or "").strip()
    if text in {"about:blank", "about:blank#blocked"}:
        return True
    parts = urlsplit(text)
    if parts.scheme != "http":
        return False
    host = (parts.hostname or "").lower()
    if host not in {"127.0.0.1", "localhost"}:
        return False
    return parts.port == int(port)


def harden_webview(port):
    webview.settings["ALLOW_DOWNLOADS"] = False
    webview.settings["ALLOW_FILE_URLS"] = False
    webview.settings["OPEN_EXTERNAL_LINKS_IN_BROWSER"] = False
    webview.settings["IGNORE_SSL_ERRORS"] = False
    if sys.platform != "win32":
        return

    from webview.platforms.edgechromium import EdgeChrome

    def on_navigation_start(self, sender, args):
        try:
            uri = _navigation_uri(args)
        except Exception:
            args.Cancel = True
            return
        if not navigation_allowed(uri, port):
            args.Cancel = True

    EdgeChrome.on_navigation_start = on_navigation_start


def main():
    close_existing()

    index = ROOT / "index.html"
    if not index.exists():
        raise SystemExit(f"找不到页面：{index}")

    port = start_static_server()
    harden_webview(port)
    window = webview.create_window(
        APP_TITLE,
        url=f"http://127.0.0.1:{port}/index.html",
        js_api=JsApi(),
        width=APP_W,
        height=APP_H,
        resizable=False,
        maximized=False,
        fullscreen=False,
        easy_drag=False,
        text_select=True,
        min_size=(APP_W, APP_H),
        background_color="#E7EEF0",
    )

    def on_shown():
        try:
            hide_console()
            lock_fixed_window(window)
            bring_to_front(find_hwnd(window))
        except Exception:
            pass
        threading.Timer(0.25, lambda: lock_fixed_window(window) if window else None).start()

    window.events.shown += on_shown

    start_kwargs = {}
    if sys.platform == "win32":
        start_kwargs["gui"] = "edgechromium"
    webview.start(**start_kwargs)


if __name__ == "__main__":
    log_path = writable_root() / "launch.log"
    try:
        main()
    except Exception:
        import traceback
        detail = traceback.format_exc()
        log_path.write_text(detail, encoding="utf-8")
        show_error("启动失败，请查看 launch.log")
        raise

