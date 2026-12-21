"""Bounded static DASH. All remote reads use AeroGet's chosen proxy; FFmpeg sees local files only."""

from __future__ import annotations

import asyncio
import math
import os
import re
import tempfile
from contextlib import AsyncExitStack, asynccontextmanager
import xml.etree.ElementTree as ET
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urljoin

from . import net, proxy as routes
from .hls_download import (
    DOWNLOAD_TIMEOUT,
    MANIFEST_TIMEOUT,
    MAX_MANIFEST_BYTES,
    MAX_SEGMENT_BYTES,
    MAX_SEGMENTS,
    SEGMENT_TIMEOUT,
    _CheckedRoute,
    _publish,
    _response,
)
from .hls_manifest import _absolute
from .hls_remux import MAX_BYTES, MAX_SECONDS, Remuxer, _proc, check_clear_mp4


class DashError(ValueError):
    pass


@dataclass(frozen=True)
class Track:
    label: str
    urls: tuple[str, ...]
    bandwidth: int
    height: int
    mirrors: tuple[str, ...] = ()


@asynccontextmanager
async def _track_response(address, route, mirrors, **kwargs):
    # Try another server only before any bytes have been written. Never switch
    # proxy, representation, or retry a refusal of access.
    async with AsyncExitStack() as stack:
        for index, url in enumerate((address, *mirrors)):
            try:
                response = await stack.enter_async_context(_response(url, route, **kwargs))
                break
            except net.HttpError as exc:
                if index == len(mirrors) or exc.status not in (404, 502, 503, 504):
                    raise
            except routes.Unavailable:
                raise
            except (ConnectionError, TimeoutError):
                if index == len(mirrors):
                    raise
            route.check()
        yield response


def number(raw, minimum=0, limit=10**15):
    if not re.fullmatch(r"\d{1,16}", str(raw)) or not minimum <= int(raw) <= limit:
        raise DashError("DASH 时间或分段参数无效。")
    return int(raw)


def seconds(value):
    m = re.fullmatch(r"PT(?:(\d{1,3})H)?(?:(\d{1,3})M)?(?:(\d{1,5}(?:\.\d{1,9})?)S)?", value)
    if not m:
        raise DashError("DASH 需提供明确的点播时长。")
    result = sum(float(x or 0) * s for x, s in zip(m.groups(), (3600, 60, 1)))
    if not 0 < result <= MAX_SECONDS:
        raise DashError("DASH 时长超限。")
    return result


def one(node, tag):
    children = node.findall(tag)
    if len(children) > 1:
        raise DashError("DASH 含多个相互冲突的资源定义。")
    return children[0] if children else None


def resolve(base, value):
    value = value.strip()
    if not value or value.startswith("//") or any(ord(c) < 33 for c in value):
        raise DashError("DASH 资源地址缺失或无效。")
    return _absolute(urljoin(base, value))


def expand(pattern, rep, bw, index=0, tick=0):
    lookup = {"RepresentationID": rep, "Bandwidth": bw, "Number": index, "Time": tick}

    def substitute(match):
        val = lookup[match[1]]
        if val == "":
            raise DashError("DASH 缺少轨道编号。")
        return str(val).zfill(int(match[2] or 0))

    text = re.sub(r"\$(RepresentationID|Bandwidth|Number|Time)(?:%0([1-9]|1[0-6])d)?\$", substitute, pattern)
    if "$" in text:
        raise DashError("DASH 模板含不支持的占位符。")
    return text


def track_urls(nodes, base, rep, bw, duration):
    attrs = {}
    timeline = None
    listing = None
    own_base = False
    for node in nodes:
        sub = one(node, "BaseURL")
        if sub is not None:
            base = resolve(base, sub.text or "")
            own_base = True
        item = one(node, "SegmentList")
        if item is not None:
            listing = item
        template = one(node, "SegmentTemplate")
        if template is not None:
            attrs.update(template.attrib)
            seq = one(template, "SegmentTimeline")
            if seq is not None:
                timeline = seq
    if listing is not None:
        if attrs or any("range" in e.attrib or "mediaRange" in e.attrib for e in listing.iter()):
            raise DashError("不支持多段字节范围的 DASH 清单。")
        init = one(listing, "Initialization")
        parts = listing.findall("SegmentURL")
        if init is None or not 0 < len(parts) <= MAX_SEGMENTS:
            raise DashError("DASH 初始化段缺失或分段数量无效。")
        return tuple(
            resolve(base, x) for x in [init.get("sourceURL", "")] + [e.get("media", "") for e in parts]
        )
    if not attrs:
        if not own_base or base.endswith("/"):
            raise DashError("DASH 轨道没有完整的媒体地址。")
        return (base,)
    pattern = attrs.get("media", "")
    if not attrs.get("initialization") or not re.search(r"\$(Number|Time)(%0\d+d)?\$", pattern):
        raise DashError("需要 DASH 初始化段和有序媒体模板。")
    scale = number(attrs.get("timescale", 1), 1, 10**9)
    first = number(attrs.get("startNumber", 1))
    ticks = []
    if timeline is not None:
        t = 0
        for e in timeline:
            if e.tag != "S":
                raise DashError("不支持的 DASH 时间轴。")
            d = number(e.get("d"), 1)
            start = number(e.get("t", t))
            if ticks and start != t:
                raise DashError("DASH 时间轴不连续。")
            count = number(e.get("r", 0), 0, MAX_SEGMENTS) + 1
            if len(ticks) + count > MAX_SEGMENTS:
                raise DashError("DASH 分段数量超限。")
            t = start + count * d
            ticks.extend(range(start, t, d))
    else:
        d = number(attrs.get("duration"), 1)
        count = math.ceil(duration * scale / d)
        if count > MAX_SEGMENTS:
            raise DashError("DASH 分段数量超限。")
        ticks = range(0, count * d, d)
    if not ticks:
        raise DashError("DASH 时间轴为空。")
    init = resolve(base, expand(attrs["initialization"], rep, bw))
    return (init,) + tuple(resolve(base, expand(pattern, rep, bw, i, t)) for i, t in enumerate(ticks, first))


def parse_mpd(raw, base):
    if not raw or len(raw) > MAX_MANIFEST_BYTES:
        raise DashError("DASH 清单大小无效。")
    try:
        text = raw.decode("utf-8-sig")
        if re.search(r"<!\s*(DOCTYPE|ENTITY)", text, re.I) or "\0" in text:
            raise DashError("DASH 不支持外部实体。")
        root = ET.fromstring(text)
    except (ET.ParseError, UnicodeError):
        raise DashError("DASH 清单解析失败。") from None
    for i, e in enumerate(root.iter()):
        if i > 30000:
            raise DashError("DASH 清单结构超限。")
        e.tag = e.tag.split("}")[-1]
        if e.tag in {"ContentProtection", "Laurl", "pssh", "Protection", "license"} or any(
            k.split("}")[-1] in ("default_KID", "href") for k in e.attrib
        ):
            raise DashError("清单包含内容保护或外部依赖，已停止。")
    if root.tag != "MPD" or root.get("type", "static") != "static" or len(root.findall("Period")) != 1:
        raise DashError("仅支持单时段静态 DASH 点播，不支持直播。")
    period = root.find("Period")
    duration = seconds(period.get("duration", root.get("mediaPresentationDuration", "")))
    tracks = {"audio": [], "video": []}
    resources = 0
    for group in period.findall("AdaptationSet"):
        for rep in group.findall("Representation"):
            a = {**group.attrib, **rep.attrib}
            kind = a.get("contentType") or a.get("mimeType", "").split("/")[0]
            if kind not in tracks:
                continue
            codec = a.get("codecs", "").lower()
            if a.get("mimeType", kind + "/mp4") != kind + "/mp4" or (
                codec and not codec.startswith(("avc1", "avc3") if kind == "video" else ("mp4a",))
            ):
                continue
            rid = rep.get("id", "")
            if not re.fullmatch(r"[\w.-]{0,100}", rid):
                raise DashError("DASH 轨道编号无效。")
            height = number(a.get("height", 0), 0, 2160)
            bw = number(a.get("bandwidth", 0))
            urls = track_urls((root, period, group, rep), base, rid, bw, duration)
            resources += len(urls)
            if resources > 50000 or len(tracks[kind]) >= 64:
                raise DashError("DASH 轨道或分段总数超限。")
            label = (f"{height}p" if height else "视频") + (f" · {bw / 1000:.0f} kbps" if bw else "")
            tracks[kind].append(Track(label, urls, bw, height))
    if not tracks["video"] or not tracks["audio"]:
        raise DashError("需要独立的明文 H.264 视频轨和 AAC 音轨。")
    videos = sorted(tracks["video"], key=lambda x: (x.height, x.bandwidth), reverse=True)
    return videos, max(tracks["audio"], key=lambda x: x.bandwidth), duration


async def resolve_tracks(url, base, bilibili=False, selection=None):
    if bilibili:
        from .bilibili import resolve
        return await resolve(url, base, selection) if selection is not None else await resolve(url, base)
    else:
        route = _CheckedRoute(base, url)
        async with _response(
            _absolute(url), route, limit=MAX_MANIFEST_BYTES, timeout=MANIFEST_TIMEOUT,
            complete=False, dash=True, stage="DASH 清单",
        ) as (final, stream):
            raw = b"".join([part async for part in stream])
        videos, audio, duration = await asyncio.to_thread(parse_mpd, raw, final)
    return route, (videos, audio, duration)


async def download_dash(url, dest, *, proxy=None, on_progress=None, local_remux=None, choose=None,
                        bilibili=False, preferred="", selection=None):
    dest = Path(dest)
    if not isinstance(local_remux, Remuxer) or dest.suffix.lower() != ".mp4":
        raise DashError("请从配套入口启动，DASH 需要通过校验的 FFmpeg。")
    exe = await asyncio.to_thread(local_remux.checked_exe)
    base = proxy if isinstance(proxy, routes.Route) else routes.Route(proxy)
    async with asyncio.timeout(DOWNLOAD_TIMEOUT):
        route, (videos, audio, duration) = await resolve_tracks(url, base, bilibili, selection)
        if preferred:
            from .media_url import quality_index
            index = quality_index([v.label for v in videos], preferred)
        else:
            index = await choose([v.label for v in videos]) if len(videos) > 1 and choose else 0
        selected = videos[index]
        total = len(selected.urls) + len(audio.urls)
        written = done = 0
        dest.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(prefix=".aeroget-dash-", dir=dest.parent) as tmp:
            folder = Path(tmp)
            if on_progress:
                on_progress(0, total, 0)
            for name, track in (("video.mp4", selected), ("audio.m4a", audio)):
                with (folder / name).open("xb") as f:
                    for address in track.urls:
                        parts = len(track.urls) > 1
                        limit = min(MAX_BYTES - written, MAX_SEGMENT_BYTES if parts else MAX_BYTES)
                        async with _track_response(
                            address,
                            route,
                            track.mirrors,
                            limit=limit,
                            timeout=SEGMENT_TIMEOUT if parts else DOWNLOAD_TIMEOUT,
                            complete=True, meter=on_progress,
                            stage="视频轨道" if name=="video.mp4" else "音频轨道",
                            referer=route.page if bilibili else None,
                        ) as (_, stream):
                            prefix = bytearray()
                            async for data in stream:
                                prefix.extend(data[: max(0, 65536 - len(prefix))])
                                written += len(data)
                                if written > MAX_BYTES or f.write(data) != len(data):
                                    raise DashError("DASH 超出限制或写入不完整。")
                            if any(k in prefix for k in (b"pssh", b"encv", b"enca", b"tenc", b"senc")):
                                raise DashError("媒体带有保护标记，已停止。")
                        done += 1
                        if on_progress:
                            on_progress(done, total, written)
                        await asyncio.sleep(0)
            route.check()

            def source(name):
                return ("-f", "mov", "-enable_drefs", "0", "-use_absolute_path", "0", "-i", name)

            result = folder / "merged.mp4"
            await _proc(
                exe,
                folder,
                (
                    *source("video.mp4"),
                    "-protocol_whitelist",
                    "file",
                    *source("audio.m4a"),
                    "-map",
                    "0:v:0",
                    "-map",
                    "1:a:0",
                    "-map_metadata",
                    "-1",
                    "-c",
                    "copy",
                    "-movflags",
                    "+faststart",
                    "-fs",
                    str(MAX_BYTES),
                    "-n",
                    result.name,
                ),
                lambda _: None,
            )
            if not result.is_file() or result.stat().st_size >= MAX_BYTES:
                raise DashError("合并结果无效或超出限制。")
            await check_clear_mp4(local_remux, result, expected_seconds=duration, expected_height=selected.height)
            route.check()
            with result.open("r+b") as fd:
                os.fsync(fd.fileno())
            return _publish(result, dest)
