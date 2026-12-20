"""AeroGet 本地接收服务：只监听 127.0.0.1，供 Edge 扩展提交下载链接。"""

from __future__ import annotations

import hmac
import json
import os
import secrets
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Callable, Optional
from urllib.parse import urlsplit

API_VERSION = "1.0.1"
MAX_BODY = 16 * 1024


def api_config_path() -> Path:
    base = os.environ.get("APPDATA") or str(Path.home())
    return Path(base) / "myidm-v101-independent" / "api.json"


def load_or_create_api_config() -> dict:
    """读取或生成扩展用的 Token 与端口，返回配置字典。"""
    p = api_config_path()
    data: dict = {}
    if p.exists():
        try:
            raw = json.loads(p.read_text("utf-8-sig"))
            if isinstance(raw, dict):
                data = raw
        except Exception:  # noqa: BLE001
            data = {}

    changed = False
    token = data.get("token")
    if not isinstance(token, str) or len(token) < 16:
        data["token"] = secrets.token_urlsafe(32)
        changed = True
    try:
        port = int(data.get("port", 0))
    except Exception:  # noqa: BLE001
        port = 0
        changed = True
    if not (0 <= port <= 65535):
        port = 0
        changed = True
    data["port"] = port

    if changed or not p.exists():
        try:
            p.parent.mkdir(parents=True, exist_ok=True)
            tmp = p.with_suffix(".tmp")
            tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), "utf-8")
            os.replace(tmp, p)
        except Exception:  # noqa: BLE001
            pass
    return data


def remember_port(config, port):
    # Keep the first dynamic development port stable across restarts.
    if config.get("port") == port:
        return
    p = api_config_path()
    if not p.exists():
        return
    raw = json.loads(p.read_text("utf-8-sig"))
    if raw.get("token") != config["token"]:
        return
    tmp = p.with_suffix(".tmp")
    tmp.write_text(json.dumps({**raw, "port": port}, indent=2), "utf-8")
    os.replace(tmp, p)


class _Server(ThreadingHTTPServer):
    daemon_threads = True
    # Windows 上 SO_REUSEADDR 可能让第二个进程抢绑同一端口，必须关闭。
    allow_reuse_address = False

    def __init__(self, addr, handler):
        super().__init__(addr, handler)
        self.api: Optional["LocalApiServer"] = None


class _Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    server_version = "AeroGet-local-api/" + API_VERSION

    @property
    def api(self) -> "LocalApiServer":
        return self.server.api  # type: ignore[attr-defined]

    def log_message(self, fmt: str, *args) -> None:
        try:
            self.api.logger(f"本地 API：{self.address_string()} {fmt % args}")
        except Exception:  # noqa: BLE001
            pass

    def _origin_allowed(self) -> tuple[bool, Optional[str]]:
        origin = self.headers.get("Origin", "").strip()
        if not origin:
            return True, None
        if origin.startswith("chrome-extension://") or origin.startswith("edge-extension://"):
            return True, origin
        return False, origin

    def _cors_headers(self, origin: Optional[str]) -> list[tuple[str, str]]:
        if not origin:
            return []
        return [
            ("Access-Control-Allow-Origin", origin),
            ("Vary", "Origin"),
            ("Access-Control-Allow-Methods", "GET, POST, OPTIONS"),
            ("Access-Control-Allow-Headers", "Content-Type, X-AeroGet-Token, X-MyIDM-Token"),
            ("Access-Control-Max-Age", "600"),
        ]

    def _send_json(self, status: int, obj: object, origin: Optional[str] = None) -> None:
        body = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        self.close_connection = True
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("Connection", "close")
        for key, value in self._cors_headers(origin):
            self.send_header(key, value)
        self.end_headers()
        try:
            self.wfile.write(body)
        except Exception:  # noqa: BLE001
            pass

    def _send_empty(self, status: int, origin: Optional[str] = None) -> None:
        self.close_connection = True
        self.send_response(status)
        self.send_header("Content-Length", "0")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Connection", "close")
        for key, value in self._cors_headers(origin):
            self.send_header(key, value)
        self.end_headers()

    def _check_origin(self) -> tuple[bool, Optional[str]]:
        ok, origin = self._origin_allowed()
        if not ok:
            self._send_json(403, {"ok": False, "error": "origin not allowed"}, None)
            return False, None
        return True, origin

    def _check_token(self, origin: Optional[str] = None) -> bool:
        token = self.headers.get("X-AeroGet-Token", "")
        if not token:
            token = self.headers.get("X-MyIDM-Token", "")
        if not token or not hmac.compare_digest(token, self.api.token):
            self._send_json(401, {"ok": False, "error": "invalid token"}, origin)
            return False
        return True

    def do_OPTIONS(self) -> None:  # noqa: N802
        ok, origin = self._check_origin()
        if not ok:
            return
        self._send_empty(204, origin)

    def do_GET(self) -> None:  # noqa: N802
        ok, origin = self._check_origin()
        if not ok:
            return
        if not self._check_token(origin):
            return
        path = urlsplit(self.path).path
        if path != "/ping":
            self._send_json(404, {"ok": False, "error": "not found"}, origin)
            return
        self._send_json(
            200,
            {
                "ok": True,
                "name": "AeroGet",
                "version": API_VERSION,
                "handoff_protocol": 2,
                "port": self.api.port,
            },
            origin,
        )

    def do_POST(self) -> None:  # noqa: N802
        received_at = time.monotonic()
        ok, origin = self._check_origin()
        if not ok:
            return
        if not self._check_token(origin):
            return
        path = urlsplit(self.path).path
        if path not in ("/add", "/batch", "/handoff/prepare", "/handoff/discard", "/handoff/start", "/handoff/stage", "/handoff/status"):
            self._send_json(404, {"ok": False, "error": "not found"}, origin)
            return
        try:
            length = int(self.headers.get("Content-Length", "0") or "0")
        except Exception:  # noqa: BLE001
            self._send_json(400, {"ok": False, "error": "bad content-length"}, origin)
            return
        if length < 0 or length > (1024 * 1024 if path == "/batch" else MAX_BODY):
            self._send_json(413, {"ok": False, "error": "request body too large"}, origin)
            return
        raw = self.rfile.read(length)
        try:
            payload = json.loads(raw.decode("utf-8"))
        except Exception:  # noqa: BLE001
            self._send_json(400, {"ok": False, "error": "invalid json"}, origin)
            return
        if not isinstance(payload, dict):
            self._send_json(400, {"ok": False, "error": "json object required"}, origin)
            return
        payload.pop("_operation", None)
        if path.startswith("/handoff/"):
            payload = {
                "_operation": path.rsplit("/", 1)[1],
                "_received_at": received_at,
                "expected": payload.get("expected"),
                "ticket": payload.get("ticket"),
                **({"url": payload["url"]} if "url" in payload else {}),
            }
        elif path == "/batch":
            urls = payload.get("urls")
            if (
                not isinstance(urls, list)
                or not 1 <= len(urls) <= 1000
                or not all(
                    isinstance(v, str)
                    and v.startswith(("http://", "https://"))
                    and not any(c.isspace() for c in v)
                    for v in urls
                )
            ):
                self._send_json(400, {"ok": False, "error": "需要 1–1000 个 HTTP/HTTPS 链接"}, origin)
                return
            payload = {"_operation": "batch", "urls": urls}
        else:
            url = payload.get("url")
            if not isinstance(url, str):
                self._send_json(400, {"ok": False, "error": "url required"}, origin)
                return
            url = url.strip()
            if not (url.startswith("http://") or url.startswith("https://")):
                self._send_json(400, {"ok": False, "error": "only http/https allowed"}, origin)
                return
            payload["url"] = url
        page_url = payload.get("page_url")
        if page_url is not None and not isinstance(page_url, str):
            payload.pop("page_url", None)
        user_agent = payload.get("user_agent")
        if user_agent is not None and not isinstance(user_agent, str):
            payload.pop("user_agent", None)
        try:
            result = self.api.on_add(payload)
        except Exception as exc:  # noqa: BLE001
            self._send_json(500, {"ok": False, "error": f"{type(exc).__name__}: {exc}"}, origin)
            return
        if not isinstance(result, dict):
            self._send_json(500, {"ok": False, "error": "internal error"}, origin)
            return
        status = int(result.get("status_code", 200)) if not result.get("ok", True) else 200
        self._send_json(status, result, origin)


class LocalApiServer:
    """在后台线程运行的本机 HTTP API，不是独立服务。"""

    def __init__(
        self,
        token: str,
        port: int,
        on_add: Callable[[dict], dict],
        logger: Optional[Callable[[str], None]] = None,
    ) -> None:
        self.token = token
        self.preferred_port = int(port)
        self.on_add = on_add
        self.logger = logger or (lambda _msg: None)
        self.httpd: Optional[_Server] = None
        self.thread: Optional[threading.Thread] = None
        self.port: Optional[int] = None

    def start(self) -> int:
        if self.httpd is not None:
            return int(self.port or 0)
        last_error: Optional[BaseException] = None
        ports = (
            [0] if self.preferred_port == 0 else list(range(self.preferred_port, self.preferred_port + 11))
        )
        for p in ports:
            try:
                httpd = _Server(("127.0.0.1", p), _Handler)
            except OSError as exc:
                last_error = exc
                continue
            httpd.api = self
            self.httpd = httpd
            self.port = int(httpd.server_address[1])
            self.thread = threading.Thread(
                target=httpd.serve_forever,
                name="aeroget-local-api",
                daemon=True,
            )
            self.thread.start()
            return self.port
        raise OSError(
            f"无法绑定 127.0.0.1:{self.preferred_port}–{self.preferred_port + 10}: {last_error}"
        ) from last_error

    def stop(self) -> None:
        httpd = self.httpd
        self.httpd = None
        if httpd is not None:
            try:
                httpd.shutdown()
                httpd.server_close()
            except Exception:  # noqa: BLE001
                pass
        thread = self.thread
        self.thread = None
        if thread is not None:
            thread.join(timeout=2)
        self.port = None
