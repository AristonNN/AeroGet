"""Download unencrypted MPEG-TS VOD; local discontinuity remux is explicitly opt-in."""

from __future__ import annotations

import asyncio
import ipaddress
import os
import tempfile
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from pathlib import Path
from urllib.parse import urlsplit

from . import net
from . import proxy as routes
from .hls_manifest import (
    MAX_MANIFEST_BYTES,
    MAX_SEGMENTS,
    MAX_URL,
    Manifest,
    ManifestError,
    parse_hls,
)
from .hls_remux import (
    MAX_BYTES,
    Remuxer,
    RemuxError,
    check_clear_mp4,
    remux_local,
    verified_mp4,
)
from .media_url import public_query, quality_index

MAX_MANIFEST_REQUESTS = 4
MAX_SEGMENT_BYTES = 64 * 1024 * 1024
MAX_TOTAL_BYTES = 8 * 1024**3
MANIFEST_TIMEOUT = 45
SEGMENT_TIMEOUT = 120
DOWNLOAD_TIMEOUT = 4 * 60 * 60
TS_PACKET = 188
Progress = Callable[[int, int, int], None]


class HLSDownloadError(RuntimeError):
    """An HLS format, integrity, or size guard rejected this download."""


def _parts(url: str):
    if (
        not isinstance(url, str)
        or not url
        or len(url) > MAX_URL
        or not url.isascii()
        or any(ord(ch) < 33 or ord(ch) == 127 for ch in url)
        or chr(92) in url
    ):
        raise HLSDownloadError("媒体地址无效")
    if "#" in url or not public_query(url.partition("?")[2]):
        raise HLSDownloadError("媒体链接含凭据、非法参数或片段标识，未请求该地址")
    try:
        p = urlsplit(url)
        port = p.port
    except ValueError:
        raise HLSDownloadError("媒体地址无效") from None
    if (
        p.scheme not in ("http", "https")
        or not p.hostname
        or "@" in p.netloc
        or port == 0
        or p.netloc.endswith(":")
    ):
        raise HLSDownloadError("仅支持不带身份凭据的 HTTP(S) 媒体地址")
    return p


def _is_local(host: str) -> bool:
    host = host.rstrip(".").lower()
    try:
        address = ipaddress.ip_address(host)
        return not address.is_global or address.is_multicast
    except ValueError:
        return (
            "." not in host
            or host.endswith((".localhost", ".local", ".internal"))
            or all(c.isdecimal() or c == "." for c in host)
        )


class _CheckedRoute(routes.Route):
    """Validate before Conn opens each hop, delegating to one existing Route."""

    def __init__(self, route: routes.Route, source_url: str):
        self._base = route
        parts = _parts(source_url)
        self._tls = parts.scheme == "https"
        self._local = _is_local(parts.hostname)

    def check(self):
        self._base.check()

    def endpoint(self, url):
        parts = _parts(url)
        if self._tls and parts.scheme != "https":
            raise HLSDownloadError("HLS 下载不接受从 HTTPS 降级到 HTTP")
        if not self._local and _is_local(parts.hostname):
            raise HLSDownloadError("公开 HLS 地址不可跳转到本地或内网地址")
        return self._base.endpoint(url)


@asynccontextmanager
async def _response(
    url: str, route: _CheckedRoute, *, limit: int, timeout: int, complete: bool, dash=False, require_mp4=False,
    stage: str = "", meter=None, referer=None,
):
    if hasattr(meter,"checkpoint"):
        await meter.checkpoint()
    conn = net.Conn(url, proxy=route, headers={"Referer":referer}) if referer else net.Conn(url, proxy=route)
    try:
        async with asyncio.timeout(timeout):
            status, headers = await conn.request()
            if status != 200:
                error = net.HttpError(status, "媒体请求失败", headers)
                error.media_stage = stage
                raise error
            transfer = headers.get("transfer-encoding", "").strip().lower()
            coding = headers.get("content-encoding", "identity").strip().lower()
            length = headers.get("content-length")
            if coding not in ("identity", "") or transfer not in ("", "chunked"):
                raise HLSDownloadError("媒体响应的传输编码不受支持")
            if transfer and length is not None:
                raise HLSDownloadError("媒体响应同时声明分块编码与长度")
            if length is not None:
                if len(length) > 19 or not length.isascii() or not length.isdecimal():
                    raise HLSDownloadError("媒体响应长度无效")
                if not 0 < int(length) <= limit:
                    raise HLSDownloadError("媒体响应超出长度限制或为空")
            if complete and not (transfer or length is not None):
                raise HLSDownloadError("分片未声明可验证的 HTTP 长度或分块结束标记")
            mime = headers.get("content-type", "").split(";", 1)[0].strip().lower()
            if require_mp4 and mime != "video/mp4":
                raise HLSDownloadError("该地址的响应类型已变化，未收到视频 MP4。")
            if mime in {"text/html", "application/xhtml+xml", "application/json"} or (
                mime == "application/dash+xml" and not dash
            ):
                raise HLSDownloadError("服务器返回了网页、鉴权提示或错误的媒体类型")

            async def parts() -> AsyncIterator[bytes]:
                size = 0
                async for chunk in net.read_stream(conn.reader, headers):
                    size += len(chunk)
                    if size > limit:
                        raise HLSDownloadError("媒体响应已超过大小限制")
                    route.check()
                    if hasattr(meter, "receive"):
                        await meter.receive(len(chunk), int(length or 0), size)
                    yield chunk
                if not size:
                    raise HLSDownloadError("媒体响应为空")

            yield conn.url, parts()
    finally:
        conn.discard()


async def _playlist(url: str, route: _CheckedRoute, *, allow_discontinuities=False, choose=None,
                    inspect_only=False, preferred="") -> Manifest:
    visited: set[str] = set()
    for depth in range(MAX_MANIFEST_REQUESTS):
        if url in visited:
            raise HLSDownloadError("HLS 清单循环引用")
        async with _response(
            url, route, limit=MAX_MANIFEST_BYTES, timeout=MANIFEST_TIMEOUT, complete=False,
            stage="入口清单" if not depth else "所选画质的子清单",
        ) as (final, stream):
            if final in visited:
                raise HLSDownloadError("HLS 清单循环引用")
            buf = bytearray()
            async for chunk in stream:
                buf.extend(chunk)
        visited.update((url, final))
        try:
            manifest = parse_hls(bytes(buf), final, allow_discontinuities=allow_discontinuities)
        except ManifestError as exc:
            raise HLSDownloadError(str(exc)) from exc
        if manifest.segments:
            if preferred:
                raise HLSDownloadError("所选画质已不可用，请刷新播放器后重新选择。")
            if len(manifest.segments) > MAX_SEGMENTS:
                raise HLSDownloadError("HLS 分片数量超过限制")
            return manifest
        if not manifest.variants:
            raise HLSDownloadError("HLS 清单没有可下载的分片")
        # The parser supplies only video variants in descending quality order.
        # Failing the selected variant is explicit; no automatic fallback.
        index = 0
        if len(manifest.variants) > 1:
            if inspect_only:
                return manifest
            if preferred:
                index = quality_index(manifest.labels, preferred)
                preferred = ""
            elif choose:
                index = await choose(manifest.labels)
        url = manifest.variants[index]
    raise HLSDownloadError("HLS 清单嵌套超过限制")


class _TSFraming:
    """Check every packet's framing; this is not a codec-level decode."""

    def __init__(self):
        self.remainder = b""
        self.packets = 0
        self.has_payload = False

    def add(self, piece: bytes):
        data = self.remainder + piece
        consumed = len(data) // TS_PACKET * TS_PACKET
        for index in range(0, consumed, TS_PACKET):
            lead, pid_high, pid_low, controls = data[index : index + 4]
            mode = (controls >> 4) & 3
            if lead != 0x47 or pid_high & 0x80 or not mode:
                raise HLSDownloadError("分片不是完整的 188 字节 MPEG-TS 包")
            if controls & 0xC0:
                raise HLSDownloadError("不支持加扰或加密的 MPEG-TS 分片")
            if mode in (2, 3):
                adaptation = data[index + 4]
                if (mode == 2 and adaptation != 183) or (mode == 3 and adaptation > 182):
                    raise HLSDownloadError("MPEG-TS 分片的适配域长度无效")
            if mode in (1, 3) and ((pid_high & 31) << 8 | pid_low) != 0x1FFF:
                self.has_payload = True
            self.packets += 1
        self.remainder = data[consumed:]

    def finish(self):
        if self.remainder or self.packets < 2 or not self.has_payload:
            raise HLSDownloadError("MPEG-TS 分片截断或没有有效负载")


def _publish(temp: Path, dest: Path) -> Path:
    """Atomically publish an already-closed file, never replacing a name."""
    for i in range(10000):
        candidate = dest if not i else dest.with_name(f"{dest.stem} ({i}){dest.suffix}")
        if any(
            candidate.with_name(candidate.name + ext).exists()
            for ext in (".part", ".idmstate", ".idmstate.bak")
        ):
            continue
        try:
            if os.name == "nt":
                os.rename(temp, candidate)  # Windows rename fails if destination exists.
            else:
                os.link(temp, candidate)  # POSIX rename would overwrite.
        except FileExistsError:
            continue
        return candidate
    raise HLSDownloadError("无法生成不冲突的下载文件名")


async def _stream_segment(address, route, file, written, index, meter):
    frame = _TSFraming()
    limit = min(MAX_SEGMENT_BYTES, MAX_TOTAL_BYTES - written)
    if limit <= 0:
        raise HLSDownloadError("HLS 下载超过总大小限制")
    async with _response(address, route, limit=limit, timeout=SEGMENT_TIMEOUT, complete=True,
                         meter=meter, stage=f"第 {index} 个视频分片") as (_, stream):
        async for data in stream:
            frame.add(data)
            if file.write(data) != len(data):
                raise HLSDownloadError("MPEG-TS 文件写入不完整")
            written += len(data)
    frame.finish()
    return written


async def _remux_download(plan, route, dest, local_remux, on_progress):
    # Verify explicit trusted executable before fetching any TS payload.
    await asyncio.to_thread(local_remux.checked_exe)
    written, total = 0, len(plan.segments)
    if on_progress is not None:
        on_progress(0, total, 0)
    # The same directory/filesystem as dest is required for atomic publishing.
    with tempfile.TemporaryDirectory(prefix=".aeroget-hls-remux-", dir=dest.parent) as temp_dir:
        root = Path(temp_dir)
        epochs = []
        starts = [a for a, _ in plan.epochs] + [total]
        for i, (a, dur) in enumerate(plan.epochs):
            filename = f"epoch-{i:04d}.ts"
            epochs.append((filename, dur))
            with root.joinpath(filename).open("xb") as fd:
                for n in range(a, starts[i + 1]):
                    written = await _stream_segment(plan.segments[n], route, fd, written, n + 1, on_progress)
                    if on_progress is not None:
                        on_progress(n + 1, total, written)
                    await asyncio.sleep(0)
                fd.flush()
                os.fsync(fd.fileno())
        route.check()
        path = await remux_local(local_remux, root, tuple(epochs), to_mp4=dest.suffix.lower() == ".mp4")
        route.check()
        with path.open("r+b") as ready:
            os.fsync(ready.fileno())
        return _publish(path, dest)


async def download_hls(
    url: str,
    dest: Path,
    *,
    proxy=None,
    on_progress: Progress | None = None,
    local_remux: Remuxer | None = None,
    choose=None,
    preferred="",
) -> Path:
    """Download clear HLS VOD; produce real MP4 only with explicitly configured offline FFmpeg."""
    dest = Path(dest)
    fmt = dest.suffix.lower()
    if fmt not in (".ts", ".mp4"):
        raise HLSDownloadError("HLS 输出必须使用 .ts 或 .mp4")
    if fmt == ".mp4":
        if not isinstance(local_remux, Remuxer):
            raise HLSDownloadError("输出 MP4 需要经校验的本机 FFmpeg。")
        await asyncio.to_thread(local_remux.checked_exe)
    _parts(url)
    base = proxy if isinstance(proxy, routes.Route) else routes.Route(proxy)
    route = _CheckedRoute(base, url)
    temp: Path | None = None
    try:
        async with asyncio.timeout(DOWNLOAD_TIMEOUT):
            plan = await _playlist(url, route, allow_discontinuities=local_remux is not None,
                                   choose=choose, preferred=preferred)
            dest.parent.mkdir(parents=True, exist_ok=True)
            if plan.epochs:
                if not isinstance(local_remux, Remuxer):
                    raise HLSDownloadError("未显式配置经校验的本机重封装器。")
                try:
                    return await _remux_download(plan, route, dest, local_remux, on_progress)
                except RemuxError as exc:
                    raise HLSDownloadError(str(exc)) from exc
            segments = plan.segments
            fd, tmp = tempfile.mkstemp(prefix=".aeroget-hls-", suffix=".part", dir=dest.parent)
            temp = Path(tmp)
            try:
                file = os.fdopen(fd, "wb")
            except BaseException:
                os.close(fd)
                raise
            total = len(segments)
            written = 0
            with file:
                if on_progress is not None:
                    on_progress(0, total, 0)
                for index, address in enumerate(segments, start=1):
                    written = await _stream_segment(address, route, file, written, index, on_progress)
                    if on_progress is not None:
                        on_progress(index, total, written)
                    # Last progress callback can cooperatively request cancellation.
                    await asyncio.sleep(0)
                route.check()
                file.flush()
                os.fsync(file.fileno())
            if fmt == ".mp4":
                try:
                    with tempfile.TemporaryDirectory(prefix=".aeroget-hls-mp4-", dir=dest.parent) as temp_dir:
                        root = Path(temp_dir)
                        staged = root / "clear.ts"
                        os.replace(temp, staged)
                        path = root / "result.mp4"
                        await verified_mp4(local_remux, staged, path)
                        route.check()
                        with path.open("r+b") as ready:
                            os.fsync(ready.fileno())
                        return _publish(path, dest)
                except RemuxError as exc:
                    raise HLSDownloadError(str(exc)) from exc
        # Commit without an await; cancellation cannot split finalization.
        return _publish(temp, dest)
    finally:
        if temp is not None:
            temp.unlink(missing_ok=True)


async def download_clear_mp4(
    url: str, dest: Path, *, proxy=None, on_progress=None, local_remux=None, response_hint=False
) -> Path:
    """Fetch clear MP4 without browser credentials and publish only after format/decoding validation."""
    dest = Path(dest)
    if dest.suffix.lower() != ".mp4" or not isinstance(local_remux, Remuxer):
        raise HLSDownloadError("直链 MP4 下载需要经校验的本机 FFmpeg。")
    unnamed = not _parts(url).path.lower().endswith(".mp4")
    if unnamed and not response_hint:
        raise HLSDownloadError("仅接受公开 MP4 直链。")
    await asyncio.to_thread(local_remux.checked_exe)
    base = proxy if isinstance(proxy, routes.Route) else routes.Route(proxy)
    route = _CheckedRoute(base, url)
    dest.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix=".aeroget-direct-mp4-", dir=dest.parent) as temp_dir:
        target = Path(temp_dir) / "video.mp4"
        async with asyncio.timeout(DOWNLOAD_TIMEOUT):
            async with _response(
                url, route, limit=MAX_BYTES, timeout=DOWNLOAD_TIMEOUT, complete=True, require_mp4=unnamed, meter=on_progress
            ) as (
                _,
                stream,
            ):
                with target.open("xb") as fd:
                    async for chunk in stream:
                        if fd.write(chunk) != len(chunk):
                            raise HLSDownloadError("MP4 写入不完整。")
                    fd.flush()
                    os.fsync(fd.fileno())
            try:
                if on_progress:
                    on_progress(1, 1, target.stat().st_size)
                await check_clear_mp4(local_remux, target)
            except RemuxError as exc:
                raise HLSDownloadError(str(exc)) from exc
            route.check()
        return _publish(target, dest)
