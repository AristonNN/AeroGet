"""Resolve a Bilibili page without importing browser cookies or storing CDN links."""
import asyncio
import json
import re
import zlib
from dataclasses import dataclass
from urllib.parse import urlsplit, parse_qs

from . import net, proxy as routes
from .dash import Track, DashError
from .hls_download import HLSDownloadError, _CheckedRoute, _parts
from .hls_remux import MAX_SECONDS

ID = re.compile(r"(?:BV[A-Za-z0-9]{10}|av[1-9]\d{0,17})", re.I)
MAX_PAGE = 4 * 1024 * 1024


def page_url(value):
    if ID.fullmatch(value):
        value = "https://www.bilibili.com/video/" + value
    u = urlsplit(value)
    if u.hostname not in {"bilibili.com", "www.bilibili.com", "m.bilibili.com"} or not u.path.startswith("/video/"):
        return ""
    vid = u.path.removeprefix("/video/").removesuffix("/")
    if (u.scheme not in ("http", "https") or u.username is not None or u.port is not None or not ID.fullmatch(vid)):
        raise ValueError("请输入 B 站视频页链接或完整的 BV、av 号。")
    part = parse_qs(u.query, keep_blank_values=True, max_num_fields=128).get("p", ["1"])
    if len(part)!=1 or not re.fullmatch(r"[1-9]\d{0,4}", part[0]):
        raise ValueError("B 站分 P 编号无效。")
    vid = ("BV" if vid[:2].upper()=="BV" else "av") + vid[2:]
    return "https://www.bilibili.com/video/" + vid + "/" + ("?p="+part[0] if part[0]!="1" else "")


def cdn(url):
    u = _parts(url)
    if (u.scheme != "https" or u.port not in (None,443) or not u.hostname.endswith((".bilivideo.com",".bilivideo.cn"))
            or not re.fullmatch(r"[a-z0-9.-]+",u.hostname)):
        raise DashError("B 站音视频地址不属于支持的媒体域名。")
    return url


def media_servers(track):
    """Pick supported HTTPS mirrors from this representation only."""
    servers = []
    for key in ("baseUrl", "base_url", "backupUrl", "backup_url"):
        candidates = track.get(key)
        if isinstance(candidates, str):
            candidates = [candidates]
        if not isinstance(candidates, list):
            continue
        for address in candidates[:8]:
            if not isinstance(address, str) or address in servers:
                continue
            try:
                servers.append(cdn(address))
            except (ValueError, HLSDownloadError):
                continue
            if len(servers) == 3:
                return tuple(servers)
    return tuple(servers)


@dataclass(frozen=True, repr=False)
class EdgeSelection:
    cid: int
    duration: float
    video: Track
    audio: Track


def edge_selection(source, quality):
    """Accept only the two selected HTTPS tracks, never browser headers or a session."""
    if not isinstance(source, dict) or set(source) != {"cid", "duration", "height", "video", "audio"}:
        raise DashError("无效的分轨信息。")
    cid, duration, height = source["cid"], source["duration"], source["height"]
    if (type(cid) is not int or not 0 < cid < 2**53 or
            type(duration) not in (int, float) or not 0 < duration <= MAX_SECONDS or
            type(height) is not int or not 0 < height <= 2160 or
            quality.split(" · ")[0] != f"{height}p"):
        raise DashError("分轨信息与所选画质不符。")

    def selected(key, label, h):
        urls = source[key]
        if (not isinstance(urls, list) or not 1 <= len(urls) <= 3
                or any(not isinstance(u, str) for u in urls)):
            raise DashError("无效的轨道地址。")
        valid = tuple(cdn(address) for address in urls)
        return Track(label, valid[:1], 0, h, valid[1:])

    return EdgeSelection(cid, duration, selected("video", quality, height), selected("audio", "AAC", 0))


class BiliRoute(_CheckedRoute):
    def __init__(self, base, page):
        super().__init__(base, page)
        self.page = page

    def endpoint(self, url):
        u = _parts(url)
        if u.hostname not in {"www.bilibili.com", "api.bilibili.com"}:
            cdn(url)
        elif u.scheme != "https" or u.port not in (443,None):
            raise DashError("B 站页面地址无效。")
        return super().endpoint(url)


async def metadata(url, route, stage):
    conn = net.Conn(url,proxy=route)
    try:
        async with asyncio.timeout(32):
            status, headers = await conn.request()
            if status!=200:
                err = net.HttpError(status)
                err.media_stage=stage
                raise err
            raw = bytearray()
            async for piece in net.read_stream(conn.reader,headers):
                route.check()
                raw.extend(piece)
                if len(raw)>MAX_PAGE:
                    raise DashError("B 站页面超出大小限制。")
            coding=headers.get("content-encoding","identity").lower()
            if coding=="gzip":
                decoder=zlib.decompressobj(31)
                raw=decoder.decompress(raw,MAX_PAGE+1)
                if not decoder.eof or len(raw)>MAX_PAGE:
                    raise DashError("B 站页面压缩数据不完整或过大。")
            elif coding!="identity":
                raise DashError("暂不支持此网页响应编码。")
            return raw.decode("utf8")
    finally:
        conn.discard()


def page_info(text, page):
    marker=re.search(r'window\.__INITIAL_STATE__\s*=\s*',text)
    if not marker:
        raise DashError("该页面未提供公开的视频信息，请检查视频是否可在未登录时播放。")
    state=json.JSONDecoder().raw_decode(text[marker.end():])[0]
    video=state["videoData"]
    vid=urlsplit(page).path.split("/")[2]
    bvid=video["bvid"]
    if not ID.fullmatch(bvid) or vid not in (bvid,"av"+str(video.get("aid"))):
        raise DashError("页面视频编号与请求不一致。")
    part=int(parse_qs(urlsplit(page).query).get("p",["1"])[0])
    pages=video["pages"]
    if not 1<=part<=len(pages):
        raise DashError(f"该视频没有第 {part} P。")
    selected=pages[part-1]
    cid=int(selected["cid"])
    if cid<=0 or int(selected["page"])!=part:
        raise DashError("B 站分 P 信息不匹配。")
    return bvid,cid,int(selected.get("duration") or 0)


def tracks(reply, seconds):
    if reply.get("code")!=0:
        raise DashError("B 站没有提供公开播放信息，请确认视频可用。")
    data=reply["data"]
    dash=data.get("dash") or {}
    if (data.get("is_preview") or data.get("is_drm") or data.get("drm_tech_type")
            or data.get("has_paid") is False or not dash):
        raise DashError("未获得公开完整的 DASH 音视频轨道。")
    duration=float(data.get("timelength",0))/1000 or float(dash["duration"])
    if not 0<duration<=MAX_SECONDS or (seconds and abs(seconds-duration)>2):
        raise DashError("视频时长不符或只能试看，未保存。")

    def pick(role,codec):
        choices=[]
        for t in dash.get(role) or []:
            if not isinstance(t, dict):
                continue
            if (not str(t.get("codecs","")).lower().startswith(codec) or
                any(t.get(k) for k in ("drm","drm_key","contentProtection","widevine","pssh","license_url"))):
                continue
            try:
                height=int(t.get("height") or 0)
                bitrate = int(t.get("bandwidth") or 0)
            except (ValueError, TypeError, OverflowError):
                continue
            if role=="video" and not 0<height<=2160:
                continue
            addresses = media_servers(t)
            if not addresses or not 0 <= bitrate <= 10**12:
                continue
            label = f"{height}p" if height else "AAC"
            if height and bitrate:
                label += f" · {bitrate / 1000:.0f} kbps"
            choices.append(Track(label, addresses[:1], bitrate, height, addresses[1:]))
        if not choices:
            raise DashError("B 站没有返回可用的 H.264 视频线路。" if role=="video" else "B 站没有返回可用的 AAC 音频线路。")
        return sorted(choices,key=lambda t:(t.height,t.bandwidth),reverse=True)
    return pick("video","avc1"),pick("audio","mp4a")[0],duration


async def resolve(page, base, selection=None):
    page=page_url(page)
    if not page:
        raise DashError("无效的 B 站视频页。")
    route=BiliRoute(base,page)
    try:
        info=page_info(await metadata(page,route,"B 站视频页"),page)
        bvid,cid,seconds=info
        if selection is not None:
            if not isinstance(selection, EdgeSelection) or cid != selection.cid or not seconds or abs(seconds-selection.duration)>2:
                raise DashError("所选分 P 或时长与当前页面不一致，请在 Edge 重新选择画质。")
            return route, ([selection.video], selection.audio, selection.duration)
        url=f"https://api.bilibili.com/x/player/playurl?bvid={bvid}&cid={cid}&qn=80&fnval=16"
        data=json.loads(await metadata(url,route,"B 站播放信息"))
        return route,tracks(data,seconds)
    except DashError:
        raise
    except (KeyError,ValueError,IndexError,TypeError,AttributeError,zlib.error,OverflowError,RecursionError):
        raise DashError("无法读取 B 站公开播放信息，网站返回的数据不完整。") from None
