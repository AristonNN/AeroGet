
"""Opt-in offline remux worker for a tightly bounded H.264 video + optional AAC TS subset.

The calling downloader, not FFmpeg, retrieves and checks all media bytes. Never
pass a URL, site-controlled filename, existing playlist, or stream credentials
to this module.
"""
from __future__ import annotations

import asyncio
from dataclasses import dataclass
from hashlib import file_digest
from hmac import compare_digest
import math
import os
from pathlib import Path
import re
import subprocess

ENV_EXE = "AEROGET_HLS_LOCAL_FFMPEG"
ENV_SHA256 = "AEROGET_HLS_LOCAL_FFMPEG_SHA256"
MAX_FRAMES = 500_000
MAX_SECONDS = 3 * 60 * 60
MAX_BYTES = 8 * 1024**3
_FRAME = re.compile(r"\bn:\s*(\d+)\s+pts:\s*\d+\s+pts_time:([0-9eE+.-]+).*?\bfmt:([a-z0-9]+)\b.*?\bs:(\d+)x(\d+)\b")
_AUDIO = re.compile(r"\bn:\s*(\d+)\s+pts:\s*\d+\s+pts_time:([0-9eE+.-]+).*?\bfmt:([a-z0-9]+)\b.*?\bchannels:(\d+)\b.*?\bchlayout:(\S+).*?\brate:(\d+)\b.*?\bnb_samples:(\d+)\b")
_HEADER = re.compile(r"^\s*Stream #0:\d+(?:\[[^\]]+\])?(?:\([^)]+\))?: (.*)$")
_HEADER_SIZE = re.compile(r"(?:^|,\s)(\d+)x(\d+)\b")
_SHA = re.compile(r"[a-fA-F0-9]{64}\Z")
_NAMES = re.compile(r"epoch-\d{4}\.ts\Z")


class RemuxError(ValueError):
    pass


@dataclass(frozen=True)
class Remuxer:
    exe: Path
    sha256: str

    @classmethod
    def from_environment(cls):
        exe = os.environ.get(ENV_EXE)
        digest = os.environ.get(ENV_SHA256)
        if exe is None and digest is None:
            return None
        if not exe or not digest:
            raise RemuxError("启用 HLS 重封装必须同时指定可信 FFmpeg 和 SHA-256。")
        return cls(Path(exe), digest)

    def checked_exe(self):
        candidate = Path(self.exe)
        if not candidate.is_absolute() or (os.name == "nt" and (
                candidate.name.lower() != "ffmpeg.exe" or not re.match(r"^[A-Za-z]:\\", str(candidate)))):
            raise RemuxError("只允许显式配置本机可信的 FFmpeg 可执行文件。")
        try:
            resolved = candidate.resolve(strict=True)
            if os.name == "nt" and not re.match(r"^[A-Za-z]:\\", str(resolved)):
                raise ValueError
            if not _SHA.fullmatch(self.sha256) or not resolved.is_file():
                raise ValueError
            if not 1 <= resolved.stat().st_size <= 256 * 1024**2:
                raise ValueError
            with resolved.open("rb") as fd:
                verified = file_digest(fd, "sha256").hexdigest()
            if not compare_digest(verified, self.sha256.lower()):
                raise ValueError
            return resolved
        except (OSError, ValueError):
            raise RemuxError("FFmpeg 文件无法读取，或与配置的 SHA-256 不一致。") from None


async def _proc(exe: Path, cwd: Path, args, on_line):
    env = {k: os.environ[k] for k in ("SystemRoot", "WINDIR", "TEMP", "TMP") if k in os.environ}
    env["LC_ALL"] = "C"
    flags = {"creationflags": subprocess.CREATE_NO_WINDOW} if os.name == "nt" else {}
    try:
        process = await asyncio.create_subprocess_exec(
            str(exe), "-hide_banner", "-nostdin", "-nostats", "-xerror",
            "-loglevel", "info", "-max_alloc", "134217728", "-protocol_whitelist", "file",
            *args, cwd=cwd, env=env, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
            stderr=subprocess.PIPE, **flags,
        )
    except OSError:
        raise RemuxError("无法启动配置的 FFmpeg。") from None
    try:
        assert process.stderr is not None
        async for raw in process.stderr:
            on_line(raw.decode("utf-8", errors="replace").rstrip())
        if await process.wait() != 0:
            raise RemuxError("FFmpeg 拒绝处理受保护、损坏或不支持的内容。")
    except ValueError as exc:
        if isinstance(exc, RemuxError):
            raise
        raise RemuxError("FFmpeg 输出无效或超出上限。") from None
    finally:
        if process.returncode is None:
            try:
                process.kill()
            except ProcessLookupError:
                pass
            await process.wait()


@dataclass(frozen=True)
class Audio:
    config: tuple
    samples: int
    first: float
    end: float
    frame_samples: int


@dataclass(frozen=True)
class Frames:
    signature: tuple
    count: int
    first: float
    last: float
    delta: float
    audio: Audio | None

    @property
    def duration(self):
        if self.audio is None:
            return self.last - self.first + self.delta
        return max(self.last + self.delta, self.audio.end) - min(self.first, self.audio.first)


async def _probe(exe, root, filename, video_breaks=None, audio_breaks=frozenset(), *, input_format="mpegts", allow_terminal_silence=False):
    video_breaks = video_breaks or {}
    streams, config, aconf = [], None, None
    n, t0, prev, delta = 0, 0.0, None, None
    an, asamples, astart, aend = 0, 0, 0.0, None
    expected_aac_samples = 1024
    reading_input = True

    def line(text):
        nonlocal config, n, t0, prev, delta, reading_input
        nonlocal aconf, an, asamples, astart, aend, expected_aac_samples
        if text.startswith(("Output #", "Stream mapping:")):
            reading_input = False
        if reading_input and (entry := _HEADER.match(text)):
            stream = entry[1].split(", start ", 1)[0]
            # Stream summary frame-rate guesses depend on muxer packet
            # intervals. Codec/profile/color/dimensions remain in the signature;
            # actual frame rate and boundaries are verified using decoded PTS.
            stream = re.sub(r", [\d.]+k? (?:fps|tbr|tbn|kb/s)\b", "", stream)
            streams.append(stream)
            if (len(streams) > 2 or not stream.startswith(("Video: h264 ", "Audio: aac "))
                    or sum(x.startswith("Video:") for x in streams) > 1
                    or sum(x.startswith("Audio:") for x in streams) > 1):
                raise RemuxError("重封装只支持单路 H.264 视频及可选单路 AAC 音频。")
            if stream.startswith("Audio: aac (HE-AAC)"):
                expected_aac_samples = 2048
            if stream.startswith("Video:"):
                size = _HEADER_SIZE.search(stream)
                if not size or int(size[1]) > 4096 or int(size[2]) > 2160:
                    raise RemuxError("重封装视频尺寸超出支持范围。")
        if "[Parsed_ashowinfo" in text and (entry := _AUDIO.search(text)):
            ix, pts = int(entry[1]), float(entry[2])
            fmt, channels, layout, rate, samples = entry[3], int(entry[4]), entry[5], int(entry[6]), int(entry[7])
            key = fmt, channels, layout, rate
            if (ix != an or channels not in (1, 2) or rate not in (44100, 48000)
                    or not (1 <= samples <= expected_aac_samples if input_format == "mov" else samples == expected_aac_samples) or not math.isfinite(pts) or not 0 <= pts <= MAX_SECONDS
                    or (aconf and aconf != key)):
                raise RemuxError("AAC 音频参数中途改变或不受支持。")
            if aend is None:
                astart = pts
            elif abs(pts - aend) > (0.025 if asamples in audio_breaks else 0.002):
                raise RemuxError("AAC 音频时间轴边界不连续。")
            aconf, aend = key, pts + samples / rate
            an += 1
            asamples += samples
            if asamples > MAX_SECONDS * rate:
                raise RemuxError("重封装音频超过上限。")
            return
        if "[Parsed_showinfo" not in text or not (entry := _FRAME.search(text)):
            return
        i, pts, fmt, w, h = int(entry[1]), float(entry[2]), entry[3], int(entry[4]), int(entry[5])
        if not math.isfinite(pts) or not 0 <= pts <= MAX_SECONDS or i != n:
            raise RemuxError("视频时间轴不连续，或编码参数中途改变。")
        key = fmt, w, h
        if w > 4096 or h > 2160 or (config and key != config):
            raise RemuxError("视频编码参数中途改变。")
        config = key
        if prev is None:
            t0 = pts
        elif delta is None:
            delta = pts - prev
            if not 0.008 <= delta <= 0.5:
                raise RemuxError("视频帧率不受支持。")
        elif (pts <= prev or abs((pts - prev) - delta - video_breaks.get(n, 0.0))
              > (0.027 if n in video_breaks else 0.002)):
            raise RemuxError("重封装视频存在时间轴跳变或不稳定帧率。")
        prev = pts
        n += 1
        if n > MAX_FRAMES:
            raise RemuxError("重封装帧数超过上限。")

    await _proc(exe, root, (
        "-max_streams", "3", "-f", input_format, "-threads", "1", "-i", filename,
        "-map", "0:v:0", "-an", "-sn", "-dn", "-filter_threads", "1",
        "-vf", "showinfo=checksum=0", "-fps_mode", "passthrough", "-f", "null", "-",
    ), line)
    # Filters can log from separate FFmpeg threads; never parse interleaved
    # video-side data and timing diagnostics from concurrent audio filters.
    if any(x.startswith("Audio:") for x in streams):
        reading_input = False
        await _proc(exe, root, (
            "-max_streams", "3", "-f", input_format, "-threads", "1", "-i", filename,
            "-map", "0:a:0", "-vn", "-sn", "-dn", "-filter_threads", "1",
            "-af", "ashowinfo", "-f", "null", "-",
        ), line)
    if sum(s.startswith("Video:") for s in streams) != 1 or config is None or prev is None or delta is None:
        raise RemuxError("无法验证每一组的视频轨道和完整时间轴。")
    audio = None
    if any(x.startswith("Audio:") for x in streams):
        if aconf is None or aend is None or not asamples:
            raise RemuxError("已声明 AAC 音频但无法验证完整音轨。")
        end_gap = (prev + delta) - aend
        # A continuous source may legitimately end narration/music slightly
        # before the last video frame. Never invent audio or shift the track.
        max_silence = 0.5 if allow_terminal_silence else 0.080
        if abs(astart - t0) > 0.080 or not -0.080 <= end_gap <= max_silence:
            raise RemuxError("音频和视频时长无法安全同步。")
        audio = Audio(aconf, asamples, astart, aend, expected_aac_samples)
    elif asamples:
        raise RemuxError("视频中途出现未知音轨。")
    return Frames((tuple(streams), config, aconf), n, t0, prev, delta, audio)


async def remux_local(remuxer: Remuxer, root: Path, epochs: tuple[tuple[str, float], ...], *, to_mp4=False) -> Path:
    if not 2 <= len(epochs) <= 512:
        raise RemuxError("HLS 时间线组数超出使用范围。")
    if any(name != f"epoch-{i:04d}.ts" or not _NAMES.fullmatch(name)
           or not math.isfinite(seconds) or not 0 < seconds <= MAX_SECONDS
           for i, (name, seconds) in enumerate(epochs)):
        raise RemuxError("重封装仅接受本地生成的编号文件。")
    if sum(x[1] for x in epochs) > MAX_SECONDS:
        raise RemuxError("重封装媒体总时长超出上限。")
    exe = await asyncio.to_thread(remuxer.checked_exe)
    first, frames, samples = None, 0, 0
    durations, video_breaks, audio_breaks = [], {}, set()
    previous_tail = 0.0
    for name, nominal in epochs:
        got = await _probe(exe, root, name)
        if first is None:
            first = got
        elif first.signature != got.signature or abs(got.delta - first.delta) > 0.002:
            raise RemuxError("时间线组的编码参数不同，不会合成或丢弃片段。")
        if frames:
            # Concat advances by the longer track. Account for measured AAC
            # padding and the next track's start offset only at this exact join.
            video_breaks[frames] = previous_tail + max(0.0, got.first - got.audio.first) if got.audio else 0.0
        previous_tail = max(0.0, got.audio.end - got.last - got.delta) if got.audio else 0.0
        if samples:
            audio_breaks.add(samples)
        frames += got.count
        samples += got.audio.samples if got.audio is not None else 0
        if frames > MAX_FRAMES:
            raise RemuxError("重封装帧数超过上限。")
        seconds = got.duration
        if abs(seconds - nominal) > max(0.080, 1.5 * got.delta):
            raise RemuxError("视频解码时长和播放列表不一致。")
        durations.append(seconds)
    root.joinpath("generated.ffconcat").write_text(
        "ffconcat version 1.0\n" + "".join(
            f"file {name}\nduration {seconds:.8f}\n" for (name, _), seconds in zip(epochs, durations)
        ), encoding="ascii", newline="\n")
    name = "remuxed.ts"
    target = root / name
    def check(line):
        if "non-monoton" in line.lower():
            raise RemuxError("重封装输出时间戳无法保持单调顺序。")
    await _proc(exe, root, (
        "-f", "concat", "-safe", "1", "-i", "generated.ffconcat",
        "-map", "0", "-c", "copy", "-fs", str(MAX_BYTES), "-f", "mpegts",
        "-mpegts_flags", "+resend_headers", "-n", name,
    ), check)
    verified = await _probe(exe, root, name, video_breaks, frozenset(audio_breaks))
    if (first is None or not target.exists() or not 0 < target.stat().st_size < MAX_BYTES
            or verified.signature != first.signature or verified.count != frames
            or abs(verified.delta - first.delta) > 0.002
            or (verified.audio.samples if verified.audio else 0) != samples
            or abs(verified.duration - sum(durations)) > 0.081):
        raise RemuxError("重封装输出没有通过帧数与时长验收。")
    if to_mp4:
        output = root / "result.mp4"
        await verified_mp4(remuxer, target, output, before=verified,
                           video_breaks=video_breaks, audio_breaks=frozenset(audio_breaks))
        return output
    return target


async def verified_mp4(remuxer: Remuxer, source: Path, target: Path, *, before=None,
                       video_breaks=None, audio_breaks=frozenset()) -> None:
    """Convert only a locally staged clear TS with H.264 and optional AAC."""
    if source.parent != target.parent or target.exists():
        raise RemuxError("MP4 输出仅允许写入独立暂存文件。")
    exe = await asyncio.to_thread(remuxer.checked_exe)
    root = target.parent
    continuous = before is None
    if before is None:
        before = await _probe(exe, root, source.name, allow_terminal_silence=True)
    def check(line):
        if "non-monoton" in line.lower():
            raise RemuxError("MP4 时间戳未通过检查。")
    await _proc(exe, root, (
        "-max_streams", "3", "-f", "mpegts", "-i", source.name,
        "-map", "0:v:0", "-map", "0:a:0?", "-c", "copy", "-movflags", "+faststart",
        "-fs", str(MAX_BYTES), "-f", "mp4", "-n", target.name,
    ), check)
    if not target.is_file() or not 12 <= target.stat().st_size < MAX_BYTES:
        raise RemuxError("MP4 输出为空或超出上限。")
    with target.open("rb") as result:
        if result.read(8)[4:] != b"ftyp":
            raise RemuxError("输出不是 MP4 容器。")
    after = await _probe(exe, root, target.name, video_breaks, audio_breaks, input_format="mov",
                         allow_terminal_silence=continuous)
    if (before.count != after.count or before.signature[1:] != after.signature[1:]
            or abs(before.duration - after.duration) > 0.081
            or bool(before.audio) != bool(after.audio)
            or (before.audio and after.audio and
                (before.audio.frame_samples != after.audio.frame_samples
                 or abs(before.audio.samples - after.audio.samples) > before.audio.frame_samples
                 or abs((before.audio.first - before.first) - (after.audio.first - after.first)) > 0.050
                 or abs((before.audio.end - before.last) - (after.audio.end - after.last)) > 0.055))):
        raise RemuxError("MP4 帧数、音轨或时长与下载内容不一致。")

def _clear_mp4_tracks(path: Path) -> tuple[int, bool]:
    """Return clear AAC track count and presence of a legacy timed-text track."""
    protected = {b"pssh", b"uuid", b"encv", b"enca", b"enct", b"sinf", b"schm", b"schi",
                 b"tenc", b"senc", b"saiz", b"saio"}
    with path.open("rb") as f:
        size = path.stat().st_size
        if not 12 <= size < MAX_BYTES:
            raise RemuxError("MP4 为空或超出上限。")
        budget = 100_000

        def boxes(start, end, *, root=False):
            nonlocal budget
            at = start
            while at < end:
                budget -= 1
                if budget < 0 or end-at < 8:
                    raise RemuxError("MP4 的容器结构超限或已截断。")
                f.seek(at)
                header = f.read(8)
                n, kind = int.from_bytes(header[:4], "big"), header[4:]
                body = at+8
                if root and at == start and kind != b"ftyp":
                    raise RemuxError("响应不是 MP4 容器。")
                if n == 1:
                    if end-at < 16:
                        raise RemuxError("MP4 扩展长度已截断。")
                    n = int.from_bytes(f.read(8), "big")
                    body += 8
                if n == 0:
                    if not root or kind != b"mdat":
                        raise RemuxError("MP4 容器长度无效。")
                    n = end-at
                if n < body-at or at+n > end:
                    raise RemuxError("MP4 容器长度无效。")
                if kind in protected:
                    raise RemuxError("不支持受保护或附加数据类型不明的 MP4。")
                yield kind, body, at+n
                at += n

        def select(items, kind, maximum=1):
            matches = [(a,b) for k,a,b in items if k == kind]
            if not 1 <= len(matches) <= maximum:
                raise RemuxError("MP4 容器缺少唯一或支持数量的轨道结构。")
            return matches

        def leaf(start, end, limit, min_len):
            if not min_len <= end-start <= limit:
                raise RemuxError("MP4 轨道说明长度无效。")
            f.seek(start)
            data = f.read(end-start)
            if len(data) != end-start:
                raise RemuxError("MP4 轨道说明被截断。")
            return data

        top = list(boxes(0, size, root=True))
        [(moov_start, moov_end)] = select(top, b"moov")
        if not any(k == b"mdat" and b > a for k,a,b in top):
            raise RemuxError("MP4 缺少视频样本。")
        if any(k == b"moof" for k,_,_ in top):
            raise RemuxError("此直链预览不支持碎片式 MP4 容器。")
        moov = list(boxes(moov_start, moov_end))
        if any(k == b"mvex" for k,_,_ in moov):
            raise RemuxError("此直链预览不支持碎片式 MP4 容器。")
        formats = []
        for a,b in select(moov, b"trak", maximum=4):
            [(a,b)] = select(list(boxes(a,b)),b"mdia")
            metadata = list(boxes(a,b))
            [(start,end)] = select(metadata,b"hdlr")
            handler = leaf(start,end,4096,24)
            [(a,b)] = select(metadata,b"minf")
            [(a,b)] = select(list(boxes(a,b)),b"stbl")
            [(a,b)] = select(list(boxes(a,b)),b"stsd")
            desc = leaf(a,b,1024**2,24)
            if desc[:8] != b"\x00\x00\x00\x00\x00\x00\x00\x01":
                raise RemuxError("暂不支持复杂 MP4 轨道描述。")
            entries = list(boxes(a+8,b))
            if len(entries)!=1:
                raise RemuxError("MP4 样本描述不是单一格式。")
            entry, pos, end = entries[0]
            pair = handler[8:12], entry
            if pair in ((b"vide",b"avc1"),(b"vide",b"avc3")):
                offset = 78
            elif pair == (b"soun",b"mp4a"):
                entrydata=leaf(pos,end,1024**2,28)
                version=int.from_bytes(entrydata[8:10],"big")
                if version not in (0,1):
                    raise RemuxError("MP4 AAC 样本描述版本不受支持。")
                offset = 28 if version==0 else 44
            elif pair == (b"text",b"text"):
                text=leaf(pos,end,65536,16)
                if any(marker in text for marker in protected):
                    raise RemuxError("MP4 文字轨道含有不支持的保护信息。")
                formats.append("text")
                continue
            else:
                raise RemuxError("MP4 轨道与已支持的明文 H.264、AAC 或旧式文字字幕不匹配。")
            if pos+offset>end:
                raise RemuxError("MP4 样本描述长度无效。")
            for kind,x,y in boxes(pos+offset,end):
                if kind==b"wave":
                    # QuickTime version 1 audio examples wrap ES metadata here.
                    tuple(boxes(x,y))
            formats.append("video" if offset==78 else "audio")
        video, audio, text = (formats.count(k) for k in ("video","audio","text"))
        if video!=1 or audio>2 or text>1 or (text and audio!=2):
            raise RemuxError("MP4 轨道组合不受支持。")
        return audio, bool(text)


async def check_clear_mp4(remuxer: Remuxer, path: Path, *, expected_seconds=None, expected_height=0) -> None:
    """Decode each supported clear track; publication preserves all original bytes."""
    audio_count, has_text = await asyncio.to_thread(_clear_mp4_tracks, path)
    exe = await asyncio.to_thread(remuxer.checked_exe)
    frames = 0
    last_video = 0.0
    source = []
    stream_headers = True

    def video_line(text):
        nonlocal frames, stream_headers, last_video
        if text.startswith(("Output #", "Stream mapping:")):
            stream_headers = False
        if stream_headers and (header := _HEADER.match(text)):
            source.append(header[1])
        if "[Parsed_showinfo" in text and (entry := _FRAME.search(text)):
            ix, pts, _, w, h = entry.groups()
            if (int(ix) != frames or not 0 <= float(pts) <= MAX_SECONDS
                    or not 1 <= int(w) <= 4096 or not 1 <= int(h) <= 2160):
                raise RemuxError("MP4 视频帧数据不受支持。")
            if expected_height and int(h)!=expected_height:
                raise RemuxError("视频分辨率与所选 DASH 画质不符。")
            last_video=float(pts)
            frames += 1
            if frames > MAX_FRAMES:
                raise RemuxError("MP4 视频帧数超限。")

    n = 1+audio_count+int(has_text)
    # Protocol whitelist in _proc is file-only; also disallow external MOV data
    # references explicitly. Subtitles are decoded to a disposable stream.
    source_args = ("-max_streams",str(n),"-f","mov","-enable_drefs","0","-use_absolute_path","0",
                   "-threads","1","-i",path.name)
    await _proc(exe,path.parent,(
        *source_args,"-map","0:v:0","-an","-sn","-dn","-filter_threads","1",
        "-vf","showinfo=checksum=0","-fps_mode","passthrough","-f","null","-",
    ),video_line)
    decoded_text = sum(x.startswith(("Subtitle: text ", "Subtitle: mov_text "))
                       and "(text / 0x74786574)" in x for x in source)
    opaque_legacy_text = sum(x.startswith("Data: bin_data (text / 0x74786574)") for x in source)
    if (not frames or len(source)!=n
            or sum(x.startswith("Video: h264 ") for x in source)!=1
            or sum(x.startswith("Audio: aac ") for x in source)!=audio_count
            or decoded_text + opaque_legacy_text != int(has_text)):
        raise RemuxError("MP4 实际解码轨道和声明的明文格式不一致。")

    if expected_seconds is not None and (audio_count!=1 or abs(last_video-expected_seconds)>.65):
        raise RemuxError("音轨缺失或视频长度与 DASH 清单不符。")

    # A good default track must not hide a corrupted second language track.
    for track in range(audio_count):
        samples = 0
        rate_channels = None
        def audio_line(text):
            nonlocal samples, rate_channels
            if "[Parsed_ashowinfo" in text and (entry := _AUDIO.search(text)):
                _, pts, _, channels, _, rate, nframe = entry.groups()
                key = int(rate), int(channels)
                if (not 0 <= float(pts) <= MAX_SECONDS or key[1] not in (1,2,6) or (key[1]==6 and entry[5] not in ('5.1','5.1(side)'))
                        or key[0] not in (44100,48000) or not 1 <= int(nframe) <= 2048
                        or rate_channels not in (None, key)):
                    raise RemuxError("MP4 音轨参数不受支持。")
                rate_channels = key
                samples += int(nframe)
                if samples > MAX_SECONDS*key[0]:
                    raise RemuxError("MP4 音轨超出时长限制。")
        await _proc(exe,path.parent,(
            *source_args,"-map",f"0:a:{track}","-vn","-sn","-dn","-filter_threads","1","-af",
            "ashowinfo","-f","null","-",
        ),audio_line)
        if not samples:
            raise RemuxError("无法完整解码一条 MP4 音轨。")
        if expected_seconds is not None and abs(samples/rate_channels[0]-expected_seconds)>.65:
            raise RemuxError("音轨长度与 DASH 清单不符。")
    if decoded_text:
        await _proc(exe,path.parent,(
            *source_args,"-map","0:s:0","-vn","-an","-dn","-c:s","srt","-f","srt","-",
        ),lambda _line:None)
    elif opaque_legacy_text:
        # Some conforming legacy text tracks are surfaced by FFmpeg as bin_data.
        # We already verified the exact text/text structural pairing and text
        # codec tag. Demux all packets only; original bytes are kept on publish.
        await _proc(exe,path.parent,(
            *source_args,"-map","0:d:0","-vn","-an","-sn","-c:d","copy","-f","data","-",
        ),lambda _line:None)
