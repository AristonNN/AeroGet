"""最小 HTTP/1.1 客户端：Range 请求、keep-alive 长连接、重定向、HTTP / SOCKS5 代理。

只依赖标准库。为多线程分段下载设计：每个 worker 复用一个长连接，
避免每 256KB 就握手一次（那才是真正的性能杀手）。
"""

from __future__ import annotations

import asyncio
import base64
import re
import ssl
import time
from functools import lru_cache
from urllib.parse import quote, urljoin, urlsplit

from . import proxy as routes

UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/141.0.0.0 Safari/537.36"
)

MAX_REDIRECTS = 8


class HttpError(RuntimeError):
    def __init__(self, status: int, msg: str = "", headers=None) -> None:
        super().__init__(f"HTTP {status} {msg}".strip())
        delay = (headers or {}).get("retry-after", "")
        self.retry_after = int(delay) if delay.isdigit() and len(delay) < 8 else 0
        self.status = status


class Response:
    __slots__ = ("status", "headers", "body")

    def __init__(self, status: int, headers: dict[str, str], body: bytes) -> None:
        self.status = status
        self.headers = headers
        self.body = body

    def header(self, name: str) -> str:
        return self.headers.get(name.lower(), "")


def _merge_headers(defaults: dict[str, str], extra: dict[str, str]) -> dict[str, str]:
    """合并请求头：用户头可覆盖默认头，但 Range/Connection/Host 由客户端控制。"""
    out = dict(defaults)
    lower = {k.lower(): k for k in out}
    for k, v in (extra or {}).items():
        lk = k.lower()
        if lk in (
            "range",
            "connection",
            "host",
            "accept-encoding",
            "proxy-authorization",
            "proxy-connection",
        ):
            continue
        if lk in lower:
            out.pop(lower[lk], None)
        out[k] = v
        lower[lk] = k
    return out


async def _socks5_connect(
    proxy: routes.Endpoint,
    host: str,
    port: int,
) -> tuple[asyncio.StreamReader, asyncio.StreamWriter]:
    p_host, p_port, auth = proxy.host, proxy.port, proxy.auth
    reader, writer = await asyncio.open_connection(p_host, p_port, limit=256 * 1024)

    try:
        methods = b"\x05\x02\x00\x02" if auth else b"\x05\x01\x00"
        writer.write(methods)
        await writer.drain()
        ver, method = await reader.readexactly(2)
        if ver != 5:
            raise ConnectionError("SOCKS5 版本错误")
        if method == 0x02:
            if not auth:
                raise routes.ConfigurationError("代理要求认证但未提供账号")
            user = auth[0].encode()
            pwd = auth[1].encode()
            writer.write(b"\x01" + bytes([len(user)]) + user + bytes([len(pwd)]) + pwd)
            await writer.drain()
            _, status = await reader.readexactly(2)
            if status != 0:
                raise routes.ConfigurationError("SOCKS5 认证失败")
        elif method == 255:
            raise routes.ConfigurationError("SOCKS5 拒绝认证，请检查代理账号和密码")
        elif method != 0x00:
            raise ConnectionError(f"SOCKS5 不支持的认证方式：{method}")

        host_b = host.encode("idna")
        writer.write(b"\x05\x01\x00\x03" + bytes([len(host_b)]) + host_b + port.to_bytes(2, "big"))
        await writer.drain()

        ver, rep, _ = await reader.readexactly(3)
        if ver != 5 or rep != 0:
            raise ConnectionError(f"SOCKS5 连接失败，代码 {rep}")
        atyp = (await reader.readexactly(1))[0]
        if atyp == 1:
            await reader.readexactly(4)
        elif atyp == 3:
            n = (await reader.readexactly(1))[0]
            await reader.readexactly(n)
        elif atyp == 4:
            await reader.readexactly(16)
        else:
            raise ConnectionError(f"未知地址类型 {atyp}")
        await reader.readexactly(2)
    except BaseException:
        writer.close()
        raise
    return reader, writer


@lru_cache(maxsize=1)
def _tls_context() -> ssl.SSLContext:
    # 并发连接共享系统信任库，避免在主循环重复枚举 Windows 证书。
    return ssl.create_default_context()


def _add_auth(headers, endpoint):
    if endpoint.auth:
        token = base64.b64encode(":".join(endpoint.auth).encode()).decode("ascii")
        headers["Proxy-Authorization"] = "Basic " + token


def _check_proxy_status(status, tunnel=False):
    if status == 407:
        raise routes.ConfigurationError("HTTP 代理认证失败 (407)，请检查代理账号和密码")
    if tunnel and status != 200:
        error = (
            routes.ConfigurationError
            if 400 <= status < 500 and status not in (408, 429)
            else routes.Unavailable
        )
        raise error(f"HTTP 代理无法建立 HTTPS 隧道 (CONNECT {status})")


async def _http_connect(endpoint, host, port, tls):
    reader, writer = await asyncio.open_connection(endpoint.host, endpoint.port, limit=256 * 1024)
    if tls:
        try:
            target = (f"[{host}]" if ":" in host else host.encode("idna").decode("ascii")) + f":{port}"
            headers = {"Host": target}
            _add_auth(headers, endpoint)
            request = (
                f"CONNECT {target} HTTP/1.1\r\n"
                + "".join(f"{k}: {v}\r\n" for k, v in headers.items())
                + "\r\n"
            )
            writer.write(request.encode("ascii"))
            await writer.drain()
            status, _ = await _read_headers(reader)
            _check_proxy_status(status, True)
        except BaseException:
            writer.close()
            raise
    return reader, writer


async def _connect(
    url: str, proxy: routes.Endpoint | None
) -> tuple[asyncio.StreamReader, asyncio.StreamWriter]:
    parts = urlsplit(url)
    host = parts.hostname or ""
    if not host:
        raise ValueError(f"URL 缺少主机名：{url}")
    if parts.scheme not in ("http", "https"):
        raise ValueError("只支持 HTTP 和 HTTPS")
    tls = parts.scheme.lower() == "https"
    port = parts.port or (443 if tls else 80)

    if proxy:
        try:
            if proxy.kind == "http":
                reader, writer = await _http_connect(proxy, host, port, tls)
            else:
                reader, writer = await _socks5_connect(proxy, host, port)
        except routes.Unavailable:
            raise
        except (OSError, asyncio.IncompleteReadError) as exc:
            raise routes.Unavailable(f"{proxy.label} 连接或握手失败，请检查代理进程、端口和节点") from exc
    else:
        reader, writer = await asyncio.open_connection(host, port, limit=256 * 1024)

    if tls:
        try:
            await writer.start_tls(_tls_context(), server_hostname=host)
        except BaseException:
            writer.close()
            raise
    return reader, writer


def _request_target(url: str) -> tuple[str, str]:
    parts = urlsplit(url)
    target = parts.path or "/"
    if parts.query:
        target += "?" + parts.query
    host = parts.hostname or ""
    target = quote(target, safe="/?=&%+#:;,@!$'()*~-._[]")
    host = f"[{host}]" if ":" in host else host.encode("idna").decode("ascii")
    host_header = host if parts.port is None else f"{host}:{parts.port}"
    return target, host_header


async def _read_headers(reader: asyncio.StreamReader) -> tuple[int, dict[str, str]]:
    status_line = (await reader.readline()).decode("latin-1").strip()
    if not status_line:
        raise ConnectionError("连接被对端关闭")
    try:
        version, code, *_ = status_line.split(" ", 2)
        status = int(code)
    except ValueError as e:
        raise ConnectionError("服务器或代理返回了无效的 HTTP 状态行") from e
    headers: dict[str, str] = {}
    while True:
        line = (await reader.readline()).decode("latin-1").strip()
        if not line:
            break
        if ":" in line:
            k, v = line.split(":", 1)
            headers[k.strip().lower()] = v.strip()
    # HTTP/1.0 does not promise another response unless keep-alive was
    # negotiated. FIN can arrive after the last response byte is consumed.
    tokens = {v.strip().lower() for v in headers.get("connection", "").split(",")}
    if "close" in tokens or (version == "HTTP/1.0" and "keep-alive" not in tokens):
        headers["connection"] = "close"
    return status, headers


READ_SIZE = 256 * 1024
READ_TIMEOUT = 30
_CONTENT_RANGE = re.compile(r"bytes\s+(\d+)-(\d+)/(\d+|\*)", re.I)


class RangeError(RuntimeError):
    """服务器返回的区间或文件版本与请求不一致。"""


def check_range(headers, start, end, total=0):
    match = _CONTENT_RANGE.fullmatch(headers.get("content-range", ""))
    if not match or (int(match[1]), int(match[2])) != (start, end):
        raise RangeError("服务器返回的文件区间不匹配，已停止写入")
    size = int(match[3]) if match[3].isdigit() else 0
    if (total and size and total != size) or (size and end >= size):
        raise RangeError("下载过程中远端文件大小已变化")
    if "content-length" in headers and int(headers["content-length"]) != end - start + 1:
        raise RangeError("分段长度与请求不符")
    return size


async def read_stream(reader, headers, expected=None):
    """限制单次占用，合并短读。超时只覆盖等待网络的时间，不包含限速等待。"""
    chunked = "chunked" in headers.get("transfer-encoding", "").lower()
    length = headers.get("content-length")
    if expected is None and length and not chunked:
        expected = int(length)
    left = expected
    buf = bytearray()
    last = time.monotonic()
    while chunked or left is None or left > 0:
        if chunked:
            async with asyncio.timeout(READ_TIMEOUT):
                line = await reader.readline()
                if not line:
                    raise ConnectionError("分块传输提前结束")
                n = int(line.split(b";", 1)[0], 16)
                if n == 0:
                    while True:
                        trailer = await reader.readline()
                        if not trailer:
                            raise ConnectionError("分块响应缺少结束标记")
                        if trailer in (b"\r\n", b"\n"):
                            break
                    break
                if n < 0 or (left is not None and n > left):
                    raise RangeError("分块长度超出请求范围")
        else:
            n = left if left is not None else READ_SIZE
        while n:
            async with asyncio.timeout(READ_TIMEOUT):
                piece = await reader.read(min(n, READ_SIZE))
            if not piece:
                if left is not None or chunked:
                    raise ConnectionError("下载连接提前结束")
                if buf:
                    yield buf
                return
            n -= len(piece)
            if left is not None:
                left -= len(piece)
            now = time.monotonic()
            if not buf and len(piece) >= READ_SIZE // 2:
                yield piece
                last = now
            else:
                buf.extend(piece)
                if len(buf) >= READ_SIZE or now - last >= 0.08:
                    yield buf
                    buf = bytearray()
                    last = now
        if chunked:
            async with asyncio.timeout(READ_TIMEOUT):
                if await reader.readexactly(2) != b"\r\n":
                    raise ConnectionError("分块结尾不完整")
    if left:
        raise ConnectionError(f"响应缺少 {left} 字节")
    if buf:
        yield buf


class Conn:
    """每个下载协程持有一条 HTTP/1.1 连接。探测请求和首段可复用连接。"""

    def __init__(self, url, *, proxy=None, headers=None):
        self.url = url
        self.route = proxy if isinstance(proxy, routes.Route) else routes.Route(proxy)
        self.headers = dict(headers or {})
        self.reader = None
        self.writer = None
        self._target, self._host = _request_target(url)

    def discard(self):
        if self.writer is not None:
            self.writer.close()
        self.reader = self.writer = None

    async def close(self):
        self.discard()

    async def request(self, bounds=None):
        for _ in range(MAX_REDIRECTS):
            endpoint = self.route.endpoint(self.url)
            if self.reader and self.reader.at_eof():
                self.discard()
            if self.writer is None:
                try:
                    async with asyncio.timeout(15):
                        self.reader, self.writer = await _connect(self.url, endpoint)
                        self.route.check()
                except TimeoutError as exc:
                    if endpoint:
                        raise routes.Unavailable(f"{endpoint.label} 连接或握手超时") from exc
                    raise
            hdrs = {
                "User-Agent": UA,
                "Accept": "*/*",
                "Accept-Encoding": "identity",
                "Connection": "keep-alive" if bounds is not None else "close",
                "Host": self._host,
            }
            if bounds is not None:
                hdrs["Range"] = f"bytes={bounds[0]}-{bounds[1]}"
            hdrs = _merge_headers(hdrs, self.headers)
            target = self._target
            forward = endpoint and endpoint.kind == "http" and urlsplit(self.url).scheme == "http"
            if forward:
                target = f"http://{self._host}{target}"
                _add_auth(hdrs, endpoint)
            head = f"GET {target} HTTP/1.1\r\n" + "".join(f"{k}: {v}\r\n" for k, v in hdrs.items()) + "\r\n"
            async with asyncio.timeout(READ_TIMEOUT):
                self.writer.write(head.encode("latin-1"))
                await self.writer.drain()
                status, headers = await _read_headers(self.reader)
            if forward:
                _check_proxy_status(status)
            if status not in (301, 302, 303, 307, 308):
                return status, headers
            self.discard()
            location = headers.get("location")
            if not location:
                raise HttpError(status, "重定向缺少 Location")
            target = urljoin(self.url, location)
            old, new = urlsplit(self.url), urlsplit(target)
            if (old.scheme, old.netloc) != (new.scheme, new.netloc):
                self.headers = {
                    k: v
                    for k, v in self.headers.items()
                    if k.lower() not in ("cookie", "authorization", "proxy-authorization")
                }
            self.url = target
            self._target, self._host = _request_target(target)
        raise HttpError(508, "重定向次数过多")

    def finish_response(self, headers):
        if headers.get("connection", "").lower() == "close" or not (
            "content-length" in headers or "transfer-encoding" in headers
        ):
            self.discard()

    async def negotiate(self, prefix=0):
        """A fresh desktop job can consume a bounded first response as file data."""
        self.prefix_length = 0
        end = max(0, prefix - 1)
        status, headers = await self.request((0, end))
        if end and status == 206:
            match = _CONTENT_RANGE.fullmatch(headers.get("content-range", ""))
            size = int(match[3]) if match and match[3].isdigit() else 0
            if size and int(match[1]) == 0 and int(match[2]) == min(end, size - 1):
                self.prefix_length = min(prefix, size)
                check_range(headers, 0, self.prefix_length - 1, size)
                return size, True, headers
            # Some origins reject or fail to clamp ranges past EOF. Never use
            # that response body, retry the conservative probe on a fresh socket.
            if not match or int(match[1]) != 0 or not size or size > end:
                raise RangeError("首段响应区间无效")
            self.discard()
            return await self.negotiate()
        if end and status == 416 and headers.get("content-range") != "bytes */0":
            self.discard()
            return await self.negotiate()
        if status == 206:
            size = check_range(headers, 0, 0)
            async for _ in read_stream(self.reader, headers, 1):
                pass
            self.finish_response(headers)
            return size, True, headers
        if status == 200:
            # 未实现 Range 的服务已开始发送文件，直接消费本次响应。
            length = headers.get("content-length", "")
            return (int(length) if length.isdigit() else 0), False, headers
        if status == 416 and headers.get("content-range") == "bytes */0":
            self.discard()
            status, headers = await self.request()
            if status == 200:
                return 0, False, headers
        raise HttpError(status, "探测失败", headers)

    async def stream(self, start, end, *, total=0, validator=""):
        status, headers = await self.request((start, end))
        if status != 206:
            self.discard()
            raise HttpError(status, "分段请求失败", headers)
        check_range(headers, start, end, total)
        tag = headers.get("etag") or headers.get("last-modified")
        if headers.get("content-encoding", "identity").lower() not in ("identity", ""):
            raise RangeError("分段传输的编码发生变化")
        if validator and tag != validator:
            raise RangeError("服务器文件版本已变化，请重新下载")
        async for piece in read_stream(self.reader, headers, end - start + 1):
            yield piece
        self.finish_response(headers)

    async def fetch(self, start, end):
        return b"".join([b async for b in self.stream(start, end)])


async def probe(url, *, proxy=None, headers=None):
    conn = Conn(url, proxy=proxy, headers=headers)
    try:
        size, ranges, hdrs = await conn.negotiate()
        return size, ranges, hdrs, conn.url
    finally:
        conn.discard()


async def open_stream(url, *, proxy=None, headers=None):
    conn = Conn(url, proxy=proxy, headers=headers)
    try:
        status, hdrs = await conn.request()
        if status != 200:
            raise HttpError(status)
        return conn.reader, conn.writer, hdrs
    except BaseException:
        conn.discard()
        raise
