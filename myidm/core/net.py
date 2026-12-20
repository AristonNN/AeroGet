"""最小 HTTP/1.1 客户端：Range 请求、keep-alive 长连接、重定向、SOCKS5 代理。

只依赖标准库。为多线程分段下载设计：每个 worker 复用一个长连接，
避免每 256KB 就握手一次（那才是真正的性能杀手）。
"""

from __future__ import annotations

import asyncio
import ssl
from typing import Optional
from urllib.parse import urljoin, urlsplit

UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/141.0.0.0 Safari/537.36"
)

MAX_REDIRECTS = 8


class HttpError(RuntimeError):
    def __init__(self, status: int, msg: str = "") -> None:
        super().__init__(f"HTTP {status} {msg}".strip())
        self.status = status


class Response:
    __slots__ = ("status", "headers", "body")

    def __init__(self, status: int, headers: dict[str, str], body: bytes) -> None:
        self.status = status
        self.headers = headers
        self.body = body

    def header(self, name: str) -> str:
        return self.headers.get(name.lower(), "")


def parse_proxy(proxy: Optional[str]) -> Optional[tuple[str, int, Optional[tuple[str, str]]]]:
    if not proxy:
        return None
    parts = urlsplit(proxy if "://" in proxy else f"socks5://{proxy}")
    if parts.scheme.lower() not in ("socks5", "socks5h"):
        raise ValueError(f"只支持 socks5 代理，收到：{proxy}")
    auth = None
    if parts.username:
        auth = (parts.username, parts.password or "")
    return parts.hostname or "127.0.0.1", parts.port or 1080, auth


def _merge_headers(defaults: dict[str, str], extra: dict[str, str]) -> dict[str, str]:
    """合并请求头：用户头可覆盖默认头，但 Range/Connection/Host 由客户端控制。"""
    out = dict(defaults)
    lower = {k.lower(): k for k in out}
    for k, v in (extra or {}).items():
        lk = k.lower()
        if lk in ("range", "connection", "host"):
            continue
        if lk in lower:
            out.pop(lower[lk], None)
        out[k] = v
        lower[lk] = k
    return out


async def _socks5_connect(
    proxy: tuple[str, int, Optional[tuple[str, str]]],
    host: str,
    port: int,
) -> tuple[asyncio.StreamReader, asyncio.StreamWriter]:
    p_host, p_port, auth = proxy
    reader, writer = await asyncio.open_connection(p_host, p_port)

    methods = b"\x05\x02\x00\x02" if auth else b"\x05\x01\x00"
    writer.write(b"\x05" + methods)
    await writer.drain()
    ver, method = await reader.readexactly(2)
    if ver != 5:
        raise ConnectionError("SOCKS5 版本错误")
    if method == 0x02:
        if not auth:
            raise PermissionError("代理要求认证但未提供账号")
        user = auth[0].encode()
        pwd = auth[1].encode()
        writer.write(b"\x01" + bytes([len(user)]) + user + bytes([len(pwd)]) + pwd)
        await writer.drain()
        _, status = await reader.readexactly(2)
        if status != 0:
            raise PermissionError("SOCKS5 认证失败")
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
    return reader, writer


async def _connect(
    url: str, proxy: Optional[str]
) -> tuple[asyncio.StreamReader, asyncio.StreamWriter]:
    parts = urlsplit(url)
    host = parts.hostname or ""
    if not host:
        raise ValueError(f"URL 缺少主机名：{url}")
    tls = parts.scheme.lower() == "https"
    port = parts.port or (443 if tls else 80)

    p = parse_proxy(proxy)
    if p:
        reader, writer = await _socks5_connect(p, host, port)
    else:
        reader, writer = await asyncio.open_connection(host, port)

    if tls:
        ctx = ssl.create_default_context()
        await writer.start_tls(ctx, server_hostname=host)
    return reader, writer


def _request_target(url: str) -> tuple[str, str]:
    parts = urlsplit(url)
    target = parts.path or "/"
    if parts.query:
        target += "?" + parts.query
    host = parts.hostname or ""
    host_header = host if parts.port is None else f"{host}:{parts.port}"
    return target, host_header


async def _read_headers(reader: asyncio.StreamReader) -> tuple[int, dict[str, str]]:
    status_line = (await reader.readline()).decode("latin-1").strip()
    if not status_line:
        raise ConnectionError("连接被对端关闭")
    try:
        _, code, *_ = status_line.split(" ", 2)
        status = int(code)
    except ValueError as e:
        raise ConnectionError(f"非法状态行：{status_line!r}") from e
    headers: dict[str, str] = {}
    while True:
        line = (await reader.readline()).decode("latin-1").strip()
        if not line:
            break
        if ":" in line:
            k, v = line.split(":", 1)
            headers[k.strip().lower()] = v.strip()
    return status, headers


async def _read_body(reader: asyncio.StreamReader, headers: dict[str, str], want: int | None) -> bytes:
    if headers.get("transfer-encoding", "").lower() == "chunked":
        buf = bytearray()
        while True:
            line = (await reader.readline()).decode("latin-1").strip()
            if not line:
                break
            size = int(line.split(";")[0], 16)
            if size == 0:
                await reader.readline()
                break
            buf += await reader.readexactly(size)
            await reader.readexactly(2)
        data = bytes(buf)
        return data[:want] if want else data
    length = headers.get("content-length")
    if length is None:
        data = await reader.read()
        return data[:want] if want else data
    n = int(length)
    if want is not None:
        n = min(n, want)
    if n <= 0:
        return b""
    return await reader.readexactly(n)


class Conn:
    """可复用的 HTTP/1.1 长连接，专供分段下载使用。"""

    def __init__(self, url: str, *, proxy: Optional[str] = None, headers: Optional[dict[str, str]] = None) -> None:
        self.url = url
        self.proxy = proxy
        self.headers = dict(headers or {})
        self.reader: Optional[asyncio.StreamReader] = None
        self.writer: Optional[asyncio.StreamWriter] = None
        self._target, self._host = _request_target(url)

    async def close(self) -> None:
        if self.writer is not None:
            try:
                self.writer.close()
                await asyncio.wait_for(self.writer.wait_closed(), timeout=2.0)
            except Exception:  # noqa: BLE001
                pass
        self.reader = None
        self.writer = None

    async def _connect(self) -> None:
        self.reader, self.writer = await _connect(self.url, self.proxy)

    async def _send(self, start: int, end: int, *, read_body: bool = True) -> Response:
        for _ in range(MAX_REDIRECTS):
            if self.writer is None or self.reader is None:
                await self._connect()
            assert self.writer is not None and self.reader is not None
            hdrs = _merge_headers({
                "User-Agent": UA,
                "Accept": "*/*",
                "Accept-Encoding": "identity",
                "Connection": "keep-alive",
                "Host": self._host,
                "Range": f"bytes={start}-{end}",
            }, self.headers)
            head = f"GET {self._target} HTTP/1.1\r\n" + "".join(f"{k}: {v}\r\n" for k, v in hdrs.items()) + "\r\n"
            self.writer.write(head.encode("latin-1"))
            await self.writer.drain()
            status, headers = await _read_headers(self.reader)
            if status in (301, 302, 303, 307, 308):
                if read_body:
                    await _read_body(self.reader, headers, None)
                else:
                    await self.close()
                loc = headers.get("location", "")
                if not loc:
                    raise HttpError(status, "重定向缺少 Location")
                self.url = urljoin(self.url, loc)
                self._target, self._host = _request_target(self.url)
                await self.close()
                continue
            if not read_body:
                return Response(status, headers, b"")
            want = end - start + 1
            body = await _read_body(self.reader, headers, want if status == 206 else None)
            return Response(status, headers, body)
        raise HttpError(508, "重定向次数过多")

    async def fetch(self, start: int, end: int) -> bytes:
        want = end - start + 1
        resp = await self._send(start, end)
        if resp.status == 206:
            if len(resp.body) < want:
                raise ConnectionError(f"分片不全：{len(resp.body)}/{want}")
            return resp.body[:want]
        if resp.status == 200:
            if start == 0 and len(resp.body) >= want:
                return resp.body[:want]
            raise HttpError(resp.status, "服务器忽略 Range")
        raise HttpError(resp.status)

    async def stream(self, start: int, end: int):
        """按块流式读取 Range 响应，边接收边交给调用方写盘。"""
        want = end - start + 1
        for _ in range(MAX_REDIRECTS):
            if self.writer is None or self.reader is None:
                await asyncio.wait_for(self._connect(), timeout=15)
            assert self.writer is not None and self.reader is not None
            hdrs = _merge_headers({
                "User-Agent": UA,
                "Accept": "*/*",
                "Accept-Encoding": "identity",
                "Connection": "keep-alive",
                "Host": self._host,
                "Range": f"bytes={start}-{end}",
            }, self.headers)
            head = f"GET {self._target} HTTP/1.1\r\n" + "".join(f"{k}: {v}\r\n" for k, v in hdrs.items()) + "\r\n"
            self.writer.write(head.encode("latin-1"))
            await self.writer.drain()
            status, headers = await asyncio.wait_for(_read_headers(self.reader), timeout=30)
            if status in (301, 302, 303, 307, 308):
                try:
                    await _read_body(self.reader, headers, None)
                except Exception:  # noqa: BLE001
                    pass
                await self.close()
                loc = headers.get("location", "")
                if not loc:
                    raise HttpError(status, "重定向缺少 Location")
                self.url = urljoin(self.url, loc)
                self._target, self._host = _request_target(self.url)
                continue
            if status == 200:
                await self.close()
                raise HttpError(status, "服务器忽略 Range")
            if status != 206:
                await self.close()
                raise HttpError(status)
            chunked = headers.get("transfer-encoding", "").lower() == "chunked"
            cl = headers.get("content-length")
            if cl and cl.isdigit() and int(cl) < want:
                await self.close()
                raise ConnectionError(f"分片不全：{cl}/{want}")
            received = 0
            if chunked:
                while received < want:
                    line = await asyncio.wait_for(self.reader.readline(), timeout=30)
                    if not line:
                        raise ConnectionError("连接提前结束")
                    size_str = line.decode("latin-1").strip().split(";")[0]
                    if not size_str:
                        continue
                    n = int(size_str, 16)
                    if n == 0:
                        await self.reader.readline()
                        break
                    left = n
                    while left > 0:
                        take = min(left, want - received, 256 * 1024)
                        buf = await asyncio.wait_for(self.reader.readexactly(take), timeout=30)
                        left -= take
                        received += take
                        yield buf
                    if left:
                        await asyncio.wait_for(self.reader.readexactly(left), timeout=30)
                    await asyncio.wait_for(self.reader.readexactly(2), timeout=30)
            else:
                remaining = want
                while remaining > 0:
                    buf = await asyncio.wait_for(self.reader.read(min(remaining, 256 * 1024)), timeout=30)
                    if not buf:
                        raise ConnectionError(f"分片不全：{want - remaining}/{want}")
                    remaining -= len(buf)
                    received += len(buf)
                    yield buf
            if received < want:
                raise ConnectionError(f"分片不全：{received}/{want}")
            if headers.get("connection", "").lower() == "close":
                await self.close()
            return
        raise HttpError(508, "重定向次数过多")


async def probe(
    url: str, *, proxy: Optional[str] = None, headers: Optional[dict[str, str]] = None
) -> tuple[int, bool, dict[str, str], str]:
    """探测文件大小与 Range 支持。返回 (size, range_ok, headers, final_url)。"""
    conn = Conn(url, proxy=proxy, headers=headers)
    try:
        resp = await conn._send(0, 0, read_body=False)
    finally:
        await conn.close()

    size = 0
    cr = resp.header("content-range")
    if cr and "/" in cr:
        total = cr.split("/")[-1].strip()
        if total.isdigit():
            size = int(total)
    if resp.status == 206:
        return size, True, resp.headers, conn.url
    if resp.status == 200:
        cl = resp.header("content-length")
        return (int(cl) if cl.isdigit() else size), False, resp.headers, conn.url
    raise HttpError(resp.status, "探测失败")


async def open_stream(url: str, *, proxy: Optional[str] = None, headers: Optional[dict[str, str]] = None):
    """非分段下载：发一个不带 Range 的 GET，返回 (reader, writer, headers)。"""
    conn = Conn(url, proxy=proxy, headers=headers)
    try:
        for _ in range(MAX_REDIRECTS):
            await conn._connect()
            hdrs = _merge_headers({
                "User-Agent": UA,
                "Accept": "*/*",
                "Accept-Encoding": "identity",
                "Connection": "close",
                "Host": conn._host,
            }, conn.headers)
            head = f"GET {conn._target} HTTP/1.1\r\n" + "".join(f"{k}: {v}\r\n" for k, v in hdrs.items()) + "\r\n"
            conn.writer.write(head.encode("latin-1"))
            await conn.writer.drain()
            status, hheaders = await _read_headers(conn.reader)
            if status in (301, 302, 303, 307, 308):
                loc = hheaders.get("location", "")
                if not loc:
                    raise HttpError(status, "重定向缺少 Location")
                conn.url = urljoin(conn.url, loc)
                conn._target, conn._host = _request_target(conn.url)
                await conn.close()
                continue
            if status != 200:
                await conn.close()
                raise HttpError(status)
            reader, writer = conn.reader, conn.writer
            conn.reader = None
            conn.writer = None
            return reader, writer, hheaders
        raise HttpError(508, "重定向次数过多")
    finally:
        await conn.close()
