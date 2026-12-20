"""Strict, network-free subset of RFC 8216 for ordinary MPEG-TS VOD.

An accepted media manifest is complete and unencrypted at the manifest layer.
The downloader still must validate each response and its MPEG-TS container.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import datetime
from ipaddress import IPv4Address, IPv6Address
from urllib.parse import unquote, urljoin, urlsplit

from .media_url import public_query

MAX_MANIFEST_BYTES = 2 * 1024 * 1024
MAX_SEGMENTS = 12_000
MAX_VARIANTS = 100
MAX_URL = 4096


class ManifestError(ValueError):
    """Malformed or unsupported HLS. Messages contain no source URLs."""


@dataclass(frozen=True, slots=True)
class Manifest:
    variants: tuple[str, ...] = ()
    segments: tuple[str, ...] = ()
    # (first segment index, total EXTINF seconds); present only when opt-in and discontinuous.
    epochs: tuple[tuple[int, float], ...] = ()
    labels: tuple[str, ...] = ()


# Metadata which cannot change the storage format or introduce a second URL.
_VARIANT_ATTRS = {
    "BANDWIDTH",
    "AVERAGE-BANDWIDTH",
    "RESOLUTION",
    "CODECS",
    "FRAME-RATE",
    "VIDEO-RANGE",
    "HDCP-LEVEL",
    "CLOSED-CAPTIONS",
    "PROGRAM-ID",
    "NAME",
}
_REJECT = {
    "#EXT-X-KEY": "仅支持未加密点播，密钥、DRM 和鉴权不受支持。",
    "#EXT-X-SESSION-KEY": "含会话密钥的 HLS 不受支持。",
    "#EXT-X-MEDIA": "分离音轨、字幕和备用画面不受支持。",
    "#EXT-X-RENDITION-REPORT": "低延迟或分离的 HLS 不受支持。",
    "#EXT-X-MAP": "fMP4 或独立初始化资源不受支持。",
    "#EXT-X-BYTERANGE": "HLS 字节区间不受支持。",
    "#EXT-X-I-FRAMES-ONLY": "仅 I 帧的 HLS 不受支持。",
    "#EXT-X-I-FRAME-STREAM-INF": "仅 I 帧的 HLS 不受支持。",
    "#EXT-X-DISCONTINUITY": "含时间线断点的 HLS 不能安全直接拼接。",
    "#EXT-X-DISCONTINUITY-SEQUENCE": "含时间线断点的 HLS 不能安全直接拼接。",
    "#EXT-X-GAP": "清单标记存在缺失的分段。",
    "#EXT-X-PART": "低延迟或未完成的 HLS 不受支持。",
    "#EXT-X-PART-INF": "低延迟或未完成的 HLS 不受支持。",
    "#EXT-X-PRELOAD-HINT": "低延迟或未完成的 HLS 不受支持。",
    "#EXT-X-SERVER-CONTROL": "低延迟或直播 HLS 不受支持。",
    "#EXT-X-SKIP": "增量或直播 HLS 不受支持。",
    "#EXT-X-DEFINE": "含可变地址的 HLS 不受支持。",
}
# Preserve the encoded path for the HTTP client; disallow separators, controls,
# traversal encodings and double encoding that can resolve differently upstream.
_PATH = re.compile(r"[A-Za-z0-9._~%!$&'()+,;=@:/-]*\Z")
_BAD_PERCENT = re.compile(r"%(?![0-9a-fA-F]{2})")
_AMBIGUOUS_PERCENT = re.compile(r"%(?:[01][0-9a-f]|7f|2e|2f|5c|25|3f|23|3a|40)", re.IGNORECASE)
_LABEL = re.compile(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\Z")
_INT = re.compile(r"[0-9]{1,12}\Z")
_SECONDS = re.compile(r"[0-9]{1,7}(?:\.[0-9]{1,9})?\Z")
_ATTR = re.compile(r"([A-Z0-9-]+)=")
_RESOLUTION = re.compile(r"([0-9]{1,5})x([0-9]{1,5})\Z")


def _fail(message: str) -> None:
    raise ManifestError(message)


def _digits(value: str | None, *, allow_zero=False) -> int:
    if not isinstance(value, str) or not _INT.fullmatch(value):
        _fail("HLS 数值字段不合法。")
    out = int(value)
    if not allow_zero and out == 0:
        _fail("HLS 数值必须为正数。")
    return out


def _checked_path(path: str) -> None:
    if not _PATH.fullmatch(path) or _BAD_PERCENT.search(path) or _AMBIGUOUS_PERCENT.search(path):
        _fail("HLS 地址包含无效或含糊的路径。")
    try:
        unquote(path, encoding="utf-8", errors="strict")
    except UnicodeError:
        _fail("HLS 地址包含无效编码。")


def _parts(text: str):
    # urlsplit removes some C0 characters before parsing; check the raw text first.
    if not isinstance(text, str) or not text or len(text) > MAX_URL:
        _fail("HLS 地址为空或超出允许长度。")
    if not text.isascii() or any(ord(x) < 33 or ord(x) == 127 for x in text):
        _fail("HLS 地址包含空格、不安全字符或未编码文字。")
    if "\\" in text or "#" in text:
        _fail("不接管带反斜线或片段的 HLS 地址。")
    try:
        parts = urlsplit(text)
    except ValueError:
        _fail("无法解析 HLS 地址。")
    if not public_query(parts.query):
        _fail("清单中的地址含凭据或参数格式无效，未请求该资源。")
    _checked_path(parts.path)
    return parts


def _absolute(text: str) -> str:
    p = _parts(text)
    if p.scheme not in ("http", "https") or not p.netloc or "@" in p.netloc:
        _fail("HLS 地址必须是无用户名或密码的 HTTP(S) 地址。")
    try:
        port = p.port
        host = p.hostname
        if not host or (port is not None and port < 1) or p.netloc.endswith(":"):
            _fail("HLS 主机或端口无效。")
        if ":" in host:
            # Reject IPv6 zone IDs and any punctuation after bracket other than a port.
            if "%" in host or not re.fullmatch(r"\[[0-9a-fA-F:.]+\](?::[0-9]+)?", p.netloc):
                _fail("HLS IPv6 地址不合法。")
            IPv6Address(host)
        elif all(c.isdigit() or c == "." for c in host):
            IPv4Address(host)
        elif (
            len(host) > 253
            or not all(_LABEL.fullmatch(d) for d in host.split("."))
            or re.fullmatch(r"0x[0-9a-f]+", host)
            or re.search(r"(?:^|\.)0x[0-9a-f]+(?:\.|$)", host)
        ):
            _fail("HLS 主机名不合法。")
    except (ValueError, AttributeError):
        _fail("HLS 主机或端口无效。")
    return p.geturl()


def _resolve(base: str, text: str) -> str:
    p = _parts(text)
    if p.scheme:
        return _absolute(text)
    if p.netloc or text.startswith("//") or not p.path:
        _fail("不接管协议相对或空路径的 HLS 地址。")
    return _absolute(urljoin(base, text))


def _attributes(text: str | None) -> dict[str, str]:
    if not text or len(text) > 8192:
        _fail("HLS 属性列表不合法。")
    attrs, pos = {}, 0
    while True:
        match = _ATTR.match(text, pos)
        if not match:
            _fail("HLS 属性必须使用名称和值。")
        key = match[1]
        pos = match.end()
        if key in attrs:
            _fail("HLS 属性重复。")
        if text[pos : pos + 1] == '"':
            if key == "PROGRAM-ID":
                _fail("HLS PROGRAM-ID 必须是十进制整数。")
            end = text.find('"', pos + 1)
            if end < 0:
                _fail("HLS 引号不完整。")
            val, pos = text[pos + 1 : end], end + 1
        else:
            if key == "NAME":
                _fail("HLS NAME 只接受引号包围的标签。")
            end = text.find(",", pos)
            if end < 0:
                end = len(text)
            val, pos = text[pos:end], end
            if any(c.isspace() or c == '"' for c in val):
                _fail("HLS 属性格式不合法。")
        if not val or "\\" in val:
            _fail("HLS 属性值不合法。")
        attrs[key] = val
        if pos == len(text):
            return attrs
        if text[pos] != "," or pos + 1 == len(text):
            _fail("HLS 属性列表不完整。")
        pos += 1


def _quality(raw: str | None) -> tuple[int, int, int]:
    attrs = _attributes(raw)
    if any(k in attrs for k in ("AUDIO", "VIDEO", "SUBTITLES")):
        _fail("分离音轨、字幕和备用画面不受支持。")
    if attrs.get("CLOSED-CAPTIONS", "NONE") != "NONE":
        _fail("外部分组的隐藏字幕不受支持。")
    if attrs.get("HDCP-LEVEL", "NONE") != "NONE":
        _fail("受 HDCP 保护的清单不受支持。")
    if set(attrs) - _VARIANT_ATTRS:
        _fail("HLS 清晰度含有未知属性，无法安全确认格式。")
    # Pre-v6 HLS can carry a legacy program identifier. Treat it only as
    # informational metadata: never use it to pick a rendition or URL.
    if "PROGRAM-ID" in attrs:
        _digits(attrs["PROGRAM-ID"], allow_zero=True)
    # Some public masters supply a legacy human-readable rendition label.
    # Never resolve it as a URL or let it select content/disable media checks.
    if "NAME" in attrs and not re.fullmatch(r"[A-Za-z0-9 _-]{1,64}", attrs["NAME"]):
        _fail("HLS NAME 标签格式不受支持。")
    bandwidth = _digits(attrs.get("BANDWIDTH"))
    if "AVERAGE-BANDWIDTH" in attrs:
        _digits(attrs["AVERAGE-BANDWIDTH"])
    if "FRAME-RATE" in attrs and (
        not _SECONDS.fullmatch(attrs["FRAME-RATE"]) or float(attrs["FRAME-RATE"]) <= 0
    ):
        _fail("HLS 帧率字段不合法。")
    area = 0
    if "RESOLUTION" in attrs:
        m = _RESOLUTION.fullmatch(attrs["RESOLUTION"])
        if not m or int(m[1]) == 0 or int(m[2]) == 0:
            _fail("HLS 清晰度的尺寸不合法。")
        area = int(m[1]) * int(m[2])
    return area, bandwidth, int(m[2]) if area else 0


def parse_hls(data: bytes, base_url: str, *, allow_discontinuities=False) -> Manifest:
    """Return one ordered tuple of URL references; perform no network access."""
    if not isinstance(data, bytes) or not 1 <= len(data) <= MAX_MANIFEST_BYTES:
        _fail("HLS 清单为空、不是二进制字节或超出允许大小。")
    base = _absolute(base_url)
    try:
        text = data.decode("utf-8-sig")
    except UnicodeError:
        _fail("HLS 清单必须是 UTF-8。")
    text = text.replace("\r\n", "\n")
    if any(ord(c) < 32 and c != "\n" or 0x7F <= ord(c) <= 0x9F for c in text):
        _fail("HLS 清单含控制字符。")
    lines = text.split("\n")
    if lines[0] != "#EXTM3U":
        _fail("不是标准的 HLS 清单。")

    master: list[tuple[tuple[int, int, int], str]] = []
    segments: list[str] = []
    seen = set()
    pending = None
    mode = ""
    ended = False
    starts = [0]
    boundary = False
    durations: list[float] = []

    for line in lines[1:]:
        if not line or (line.startswith("#") and not line.startswith("#EXT")):
            continue
        if len(line) > 8192:
            _fail("HLS 清单含过长的记录。")
        if ended:
            _fail("HLS 结束标记后仍有有效记录。")
        if not line.startswith("#"):
            if pending is None:
                _fail("HLS 地址前没有对应的分段或清晰度标签。")
            uri = _resolve(base, line)
            if mode == "master":
                master.append((pending, uri))
                if len(master) > MAX_VARIANTS:
                    _fail("HLS 清晰度选项过多。")
            else:
                leaf = urlsplit(uri).path.rsplit("/", 1)[-1].lower()
                if not leaf or ("." in leaf and not leaf.endswith(".ts")):
                    _fail("仅支持 MPEG-TS 分段，不支持此媒体格式。")
                # A discontinuity belongs to the next segment. Leading, repeated
                # and trailing markers never create empty FFmpeg inputs.
                if boundary and segments:
                    if len(starts) >= 512:
                        _fail("HLS 时间线组超过上限。")
                    starts.append(len(segments))
                boundary = False
                segments.append(uri)
                if len(segments) > MAX_SEGMENTS:
                    _fail("HLS 分段数超过这一版本的限制。")
            pending = None
            continue

        tag, colon, raw = line.partition(":")
        value = raw if colon else None
        if tag == "#EXT-X-DISCONTINUITY-SEQUENCE" and allow_discontinuities:
            if mode == "master" or pending is not None or segments or boundary or tag in seen:
                _fail("HLS 时间线序号重复或位置不合法。")
            _digits(value, allow_zero=True)
            seen.add(tag)
            mode = "media"
            continue
        if tag == "#EXT-X-DISCONTINUITY" and allow_discontinuities:
            if value is not None or mode == "master":
                _fail("HLS 时间线断点不可带参数或混入主清单。")
            mode = "media"
            boundary = True
            continue
        if tag in _REJECT:
            if tag != "#EXT-X-KEY" or _attributes(value) != {"METHOD": "NONE"}:
                _fail(_REJECT[tag])
            if mode == "master":
                _fail("主清单不能混入媒体密钥标签。")
            mode = "media"
            continue
        if pending is not None:
            _fail("HLS 清单缺少前一标签对应的地址。")
        if tag == "#EXT-X-STREAM-INF":
            if mode == "media":
                _fail("HLS 主清单和媒体清单不能混用。")
            mode = "master"
            pending = _quality(value)
        elif tag == "#EXTINF":
            if mode == "master":
                _fail("HLS 主清单和媒体数据不能混用。")
            if value is None or "," not in value:
                _fail("HLS 分段时长标签不完整。")
            duration = value.split(",", 1)[0]
            if not _SECONDS.fullmatch(duration) or not 0 < float(duration) <= 86400:
                _fail("HLS 分段时长不合法。")
            durations.append(float(duration))
            mode, pending = "media", True
        elif tag == "#EXT-X-ENDLIST":
            if value is not None or mode != "media" or not segments:
                _fail("HLS 完成标记不合法或没有媒体分段。")
            ended = True
        elif tag in ("#EXT-X-TARGETDURATION", "#EXT-X-MEDIA-SEQUENCE", "#EXT-X-PLAYLIST-TYPE"):
            if mode == "master" or tag in seen or segments:
                _fail("HLS 媒体头部的标签重复或位置不合法。")
            seen.add(tag)
            mode = "media"
            if tag == "#EXT-X-PLAYLIST-TYPE":
                if value != "VOD":
                    _fail("仅支持完整点播，不接管 EVENT 或直播。")
            else:
                _digits(value, allow_zero=tag == "#EXT-X-MEDIA-SEQUENCE")
        elif tag == "#EXT-X-PROGRAM-DATE-TIME":
            if mode == "master" or value is None or "T" not in value:
                _fail("HLS 时间标签不合法。")
            try:
                at = datetime.fromisoformat(value.replace("Z", "+00:00"))
                if at.tzinfo is None:
                    _fail("HLS 时间标签缺少时区。")
            except ValueError:
                _fail("HLS 时间标签不合法。")
            mode = "media"
        elif tag in ("#EXT-X-VERSION", "#EXT-X-INDEPENDENT-SEGMENTS", "#EXT-X-START"):
            if tag in seen:
                _fail("HLS 公共标签重复。")
            seen.add(tag)
            if tag == "#EXT-X-VERSION":
                _digits(value)
            elif tag == "#EXT-X-INDEPENDENT-SEGMENTS":
                if value is not None:
                    _fail("HLS 独立分段标签不合法。")
            else:
                attrs = _attributes(value)
                off = attrs.get("TIME-OFFSET", "").removeprefix("-")
                if (
                    not _SECONDS.fullmatch(off)
                    or set(attrs) - {"TIME-OFFSET", "PRECISE"}
                    or attrs.get("PRECISE", "NO") not in ("YES", "NO")
                ):
                    _fail("HLS 开始播放偏移标签不合法。")
        else:
            _fail("HLS 清单含有未支持的标签，无法确认是普通点播。")
    if pending is not None:
        _fail("HLS 清单末尾缺少一个地址。")
    if master:
        master.sort(key=lambda item: item[0], reverse=True)
        choices = {}
        for (_, bps, height), uri in master:
            label = f"{height}p" if height else "视频"
            choices.setdefault(uri, f"{label} · {bps / 1000:.0f} kbps")
        return Manifest(variants=tuple(choices), labels=tuple(choices.values()))
    if not ended or not segments:
        _fail("未给出完整的 HLS 点播结束标记，不接管直播或未完成清单。")
    if len(starts) > 1:
        ends = [*starts[1:], len(segments)]
        epochs = tuple((a, sum(durations[a:b])) for a, b in zip(starts, ends))
        return Manifest(segments=tuple(segments), epochs=epochs)
    return Manifest(segments=tuple(segments))
