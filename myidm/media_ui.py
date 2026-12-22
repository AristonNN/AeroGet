"""Queue integration for local media validation and conversion."""
import asyncio
import re
import time
from pathlib import Path
from urllib.parse import urlsplit, unquote, quote

from .core.net import HttpError
from .core.page_url import page_url
from .core.media_url import media_address
from .core.dl import safe_filename
from .core.hls_remux import Remuxer
from .core.proxy import Route


async def download_hls(*args, **kwargs):
    from .core.hls_download import download_hls as fetch
    return await fetch(*args, **kwargs)


async def probe_qualities(url, kind, proxy):
    """Read only the playlist or track metadata, never media bytes."""
    async with asyncio.timeout(10):
        route = Route(proxy)
        if kind == "m3u8":
            from .core.hls_download import _CheckedRoute, _playlist
            master = await _playlist(url, _CheckedRoute(route, url),
                                     allow_discontinuities=True, inspect_only=True)
            labels = master.labels
        else:
            from .core.dash import resolve_tracks
            _, (videos, _, _) = await resolve_tracks(url, route, kind == "bili")
            labels = [track.label for track in videos]
        return list(dict.fromkeys(labels))[:64]


def safe_error(exc: Exception) -> str:
    if isinstance(exc, TimeoutError):
        return "请求或处理超时。本次未保存文件。"
    if isinstance(exc, HttpError):
        stage = getattr(exc, "media_stage", "") or "媒体文件"
        if exc.status == 403:
            return (f"服务器拒绝访问{stage}（HTTP 403）。请刷新网页并重新播放，再选择最新来源。"
                    "如仍被拒绝，请使用网站提供的下载入口。本次未保存文件。")
        reason = {
            401: "网站要求登录或认证",
            404: "找不到媒体资源",
            410: "链接已失效",
            429: "网站限制了请求频率",
        }.get(exc.status, "服务器未返回可用媒体")
        return f"{reason}（HTTP {exc.status}）。本次未保存文件。"
    text = re.sub(r"(?i)\b(?:https?|socks5)://[^\s]+", "[地址已隐藏]", str(exc))
    text = " ".join(text.split())[:320]
    return text or type(exc).__name__



class DetectedManifest(Exception):
    pass


def detect(headers, final):
    mime = headers.get("content-type", "").split(";", 1)[0].strip().lower()
    if mime in {"application/vnd.apple.mpegurl", "audio/mpegurl", "audio/x-mpegurl", "application/x-mpegurl"}:
        raise DetectedManifest("m3u8")
    if mime == "application/dash+xml":
        raise DetectedManifest("mpd")
    if mime in {"", "application/octet-stream"}:
        kind = Path(urlsplit(final).path).suffix.lower()[1:]
        if kind in ("m3u8", "mpd"):
            raise DetectedManifest(kind)


def classify(url, hint=""):
    page = page_url(url)
    if page:
        return page, "bili"
    suffix = Path(unquote(urlsplit(url).path)).suffix.lower()[1:]
    kind = hint or (suffix if suffix in ("m3u8", "mpd") else "")
    if kind and not url.isascii():
        url = quote(url, safe=":/?#[]@!$&'()*+,;=%")
    if kind and not media_address(url,kind):
        raise ValueError("不支持该视频地址或参数，未加入队列。")
    return url, kind


def filename(url):
    u=urlsplit(url)
    base=Path(unquote(u.path.rstrip("/").split("/")[-1])).stem or "video"
    part="-P"+u.query[2:] if u.hostname=="www.bilibili.com" and u.query.startswith("p=") else ""
    return safe_filename(base+part+".mp4")


class MediaTask:
    """One scheduler slot and one progress source, including both DASH tracks."""
    def __init__(self, item, limiter, report, choose_quality):
        self.dest, self.proxy, self.url, self.kind = item.dest, item.proxy, item.url, item.media
        self.done_bytes = self.size = self.connections = 0
        self.limiter, self.report = limiter, report
        self.paused = False
        self.n, self.count = 0, 1
        self.last = time.monotonic()
        self.previous = 0
        self.speed = 0.0
        self.quality = item.preferred_quality
        self.selection = item.bili_selection
        self.choose_quality = choose_quality

    def pause(self):
        self.paused = True

    def resume(self):
        self.paused = False

    async def checkpoint(self):
        if self.paused:
            self.connections = 0
            while self.paused:
                await asyncio.sleep(.12)
            self.last, self.previous = time.monotonic(), self.done_bytes
            self.speed = 0.0

    async def receive(self, amount, length, position):
        await self.checkpoint()
        self.connections = 1
        if self.limiter and self.limiter.rate:
            await self.limiter.acquire(amount)
        self.done_bytes += amount
        if self.kind == "mp4":
            self.size = length
        if time.monotonic() - self.last >= .24:
            self.update(position/length if length else 0)

    def __call__(self, done, total, written):
        self.n, self.count, self.done_bytes = done, total, written
        self.connections = int(done < total)
        self.update(0)

    def update(self, fraction):
        now = time.monotonic()
        if now-self.last >= .24:
            self.speed = (self.done_bytes-self.previous)/(now-self.last)
            self.previous, self.last = self.done_bytes, now
        final = self.n == self.count
        unit = "轨道" if self.kind in ("bili","mpd") else "分片"
        text = {"bili":"哔哩哔哩","m3u8":"HLS","mpd":"DASH","mp4":"MP4"}[self.kind]
        if self.quality:
            text += " · " + self.quality
        if self.kind != "mp4":
            text += f" · {unit} {self.n}/{self.count}"
        self.report(self.done_bytes,self.size,0.0 if final else self.speed,
                    min(.99,(self.n+fraction)/self.count),text,final)

    async def choose(self, labels):
        await self.checkpoint()
        options = tuple(dict.fromkeys(labels))
        index = await self.choose_quality(options) if len(options)>1 else 0
        if index is None:
            raise asyncio.CancelledError
        self.quality = options[index]
        await self.checkpoint()
        self.update(0)
        return labels.index(self.quality)

    async def run(self):
        codec = Remuxer.from_environment()
        if codec is None:
            raise ValueError("请使用随包启动器加载 FFmpeg，视频合并需要本机组件。")
        params=dict(proxy=self.proxy,local_remux=codec,on_progress=self)
        if self.quality:
            params["preferred"] = self.quality
        if self.kind=="mp4":
            from .core.hls_download import download_clear_mp4
            result=await download_clear_mp4(self.url,self.dest,**params,response_hint=True)
        elif self.kind=="m3u8":
            result=await download_hls(self.url,self.dest,**params,choose=self.choose)
        else:
            try:
                from .core.dash import download_dash
                result=await download_dash(self.url,self.dest,**params,choose=self.choose,
                                           bilibili=self.kind=="bili",selection=self.selection)
            finally:
                self.selection = None
        self.dest=result
        self.connections=0
        self.done_bytes=self.size=result.stat().st_size
        return result
