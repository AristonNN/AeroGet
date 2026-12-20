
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


async def _probe(exe, root, filename, video_breaks=frozenset(), audio_breaks=frozenset(), *, input_format="mpegts", allow_terminal_silence=False):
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
        elif (pts <= prev or abs((pts - prev) - delta) > (0.027 if n in video_breaks else 0.002)):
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
    durations, video_breaks, audio_breaks = [], set(), set()
    for name, nominal in epochs:
        got = await _probe(exe, root, name)
        if first is None:
            first = got
        elif first.signature != got.signature or abs(got.delta - first.delta) > 0.002:
            raise RemuxError("时间线组的编码参数不同，不会合成或丢弃片段。")
        if frames:
            video_breaks.add(frames)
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
    verified = await _probe(exe, root, name, frozenset(video_breaks), frozenset(audio_breaks))
    if (first is None or not target.exists() or not 0 < target.stat().st_size < MAX_BYTES
            or verified.signature != first.signature or verified.count != frames
            or abs(verified.delta - first.delta) > 0.002
            or (verified.audio.samples if verified.audio else 0) != samples
            or abs(verified.duration - sum(durations)) > 0.081):
        raise RemuxError("重封装输出没有通过帧数与时长验收。")
    if to_mp4:
        output = root / "result.mp4"
        await verified_mp4(remuxer, target, output, before=verified,
                           video_breaks=frozenset(video_breaks), audio_breaks=frozenset(audio_breaks))
        return output
    return target


async def verified_mp4(remuxer: Remuxer, source: Path, target: Path, *, before=None,
                       video_breaks=frozenset(), audio_breaks=frozenset()) -> None:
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


async def check_clear_mp4(remuxer: Remuxer, path: Path) -> None:
    """Accept only recognizable ISO BMFF with clear H.264/AAC, and decode the entire file."""
    def inspect():
        # Inspect track sample descriptions, not a substring scan of sample payloads.
        with path.open("rb") as f:
            size = path.stat().st_size
            budget, video, audio = 100_000, 0, 0
            def boxes(start, end, depth=0):
                nonlocal budget, video, audio
                at = start
                first = True
                while at < end:
                    budget -= 1
                    if budget < 0 or end-at < 8:
                        raise RemuxError("MP4 的容器结构超限或已截断。")
                    f.seek(at)
                    header = f.read(8)
                    n, kind = int.from_bytes(header[:4], "big"), header[4:]
                    base = at+8
                    if not depth and first and kind != b"ftyp":
                        raise RemuxError("响应不是 MP4 容器。")
                    if n == 1:
                        n = int.from_bytes(f.read(8), "big")
                        base += 8
                    if n == 0:
                        n = end-at
                    if n < base-at or at+n > end:
                        raise RemuxError("MP4 容器长度无效。")
                    if kind == b"pssh":
                        raise RemuxError("不支持受保护的 MP4。")
                    if kind in (b"moov", b"trak", b"mdia", b"minf", b"stbl"):
                        if depth >= 6:
                            raise RemuxError("MP4 结构层级超限。")
                        boxes(base, at+n, depth+1)
                    if kind == b"stsd":
                        if at+n-base < 16:
                            raise RemuxError("MP4 无法读取轨道格式。")
                        f.seek(base)
                        head = f.read(16)
                        entry_size = int.from_bytes(head[8:12], "big")
                        if int.from_bytes(head[4:8], "big") != 1 or not 8 <= entry_size == at+n-base-8:
                            raise RemuxError("暂不支持复杂 MP4 轨道描述。")
                        track = head[12:16]
                        if track in (b"avc1", b"avc3"):
                            video += 1
                        elif track == b"mp4a":
                            audio += 1
                        else:
                            raise RemuxError("仅支持无加密的 H.264 视频与可选 AAC 音轨。")
                    at += n
                    first = False
            if not 12 <= size < MAX_BYTES:
                raise RemuxError("MP4 为空或超出上限。")
            boxes(0, size)
            if video != 1 or audio > 1:
                raise RemuxError("MP4 不是单路视频和可选单路音频。")
            return bool(audio)
    has_audio = await asyncio.to_thread(inspect)
    exe = await asyncio.to_thread(remuxer.checked_exe)
    # Direct MP4s may use edit lists or a short final AAC frame. These are
    # normal container semantics, not HLS discontinuities. Decode all tracks,
    # with bounds, without requiring the fixed-size AAC framing used for TS.
    frames, samples = 0, 0
    def line(text):
        nonlocal frames, samples
        if "[Parsed_showinfo" in text and (entry := _FRAME.search(text)):
            ix, pts, _, w, h = entry.groups()
            if (int(ix) != frames or not 0 <= float(pts) <= MAX_SECONDS
                    or not 1 <= int(w) <= 4096 or not 1 <= int(h) <= 2160):
                raise RemuxError("MP4 视频帧数据不受支持。")
            frames += 1
            if frames > MAX_FRAMES:
                raise RemuxError("MP4 视频帧数超限。")
        if "[Parsed_ashowinfo" in text and (entry := _AUDIO.search(text)):
            _, pts, _, channels, _, rate, n = entry.groups()
            if (not 0 <= float(pts) <= MAX_SECONDS or not 1 <= int(channels) <= 2
                    or int(rate) not in (44100,48000) or not 1 <= int(n) <= 2048):
                raise RemuxError("MP4 音轨参数不受支持。")
            samples += int(n)
            if samples > MAX_SECONDS*48000:
                raise RemuxError("MP4 音轨超出时长限制。")
    source_args = ("-max_streams","3","-f","mov","-threads","1","-i",path.name)
    await _proc(exe,path.parent,(
        *source_args,"-map","0:v:0","-an","-sn","-dn","-filter_threads","1",
        "-vf","showinfo=checksum=0","-fps_mode","passthrough","-f","null","-",
    ),line)
    if has_audio:
        await _proc(exe,path.parent,(
            *source_args,"-map","0:a:0","-vn","-sn","-dn","-filter_threads","1","-af",
            "ashowinfo","-f","null","-",
        ),line)
    if not frames or bool(samples) != has_audio:
        raise RemuxError("无法完整解码 MP4 音视频。")
