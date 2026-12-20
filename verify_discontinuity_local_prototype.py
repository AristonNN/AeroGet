
"""Local-only development proof; never accepts third-party URLs or real video."""
import asyncio
from pathlib import Path
import re
import subprocess
from tempfile import TemporaryDirectory
from http.server import BaseHTTPRequestHandler
from unittest.mock import patch

from imageio_ffmpeg import get_ffmpeg_exe
from myidm.core.hls_download import download_hls
from verify_hls_media import ffmpeg, manifest, origin, sequence


def signature(path):
    result = subprocess.run(
        [get_ffmpeg_exe(), "-hide_banner", "-nostdin", "-loglevel", "info", "-xerror",
         "-protocol_whitelist", "file", "-f", "mpegts", "-i", str(path),
         "-map", "0", "-c", "copy", "-t", "0.1", "-f", "null", "-"],
        capture_output=True, text=True, timeout=12,
    )
    if result.returncode:
        raise ValueError("Unparseable MPEG-TS group")
    src = result.stderr.split("Stream mapping:", 1)[0]
    kinds = []
    for raw in src.splitlines():
        match = re.match(r"^\s*Stream #0:\d+\[[^\]]+\](?:\([^)]+\))?: (.*)$", raw)
        if not match:
            continue
        details = match[1].split(", start ", 1)[0]
        if not details.startswith(("Video: h264 ", "Audio: aac ")):
            raise ValueError("Unsupported stream in MPEG-TS group")
        kinds.append(details)
    if (sum(x.startswith("Video:") for x in kinds) != 1
         or sum(x.startswith("Audio:") for x in kinds) > 1):
        raise ValueError("Expected one H.264 stream and optionally one AAC stream")
    return tuple(kinds)


def remux(clips, path):
    sigs = list(map(signature, clips))
    if any(s != sigs[0] for s in sigs):
        raise ValueError("Encoding changes across discontinuity")
    # Fixture lengths are exactly 1 s. Do not hardcode values in product;
    # validate declared and probed group durations against bounded tolerances.
    if any(not re.fullmatch(r"group-\d\d\.ts", x.name) for x in clips):
        raise ValueError("Only generated local epoch names are permitted")
    concat = path.with_suffix(".ffconcat")
    concat.write_text("ffconcat version 1.0\n" +
                      "".join(f"file {x.name}\nduration 1.0\n" for x in clips),
                      encoding="ascii", newline="\n")
    ffmpeg("-protocol_whitelist", "file", "-f", "concat", "-safe", "1",
           "-i", concat, "-map", "0", "-c", "copy", "-mpegts_flags", "+resend_headers",
           "-f", "mpegts", path)


async def main():
    with TemporaryDirectory(prefix="aero-hls-discontinuity-proto-") as temp:
        root = Path(temp)
        payload = {}
        out = root / "out"
        out.mkdir()
        for n, (color, size) in enumerate((("red", "64x48"), ("lime", "64x48"),
                                           ("blue", "64x48"), ("red", "80x48"))):
            f = root / f"fixture-{n:02d}.ts"
            ffmpeg("-f", "lavfi", "-i", f"color=c={color}:s={size}:r=10:d=1",
                   "-c:v", "libx264", "-pix_fmt", "yuv420p", "-g", 10, "-f", "mpegts", f)
            payload[f"/{f.name}"] = f.read_bytes()
            payload[f"/epoch-{n:02d}.m3u8"] = manifest((f.name,))
        with origin(payload) as (base, hits, _):
            assert base.startswith("http://127.0.0.1:")
            groups = []
            for n in range(4):
                path = await asyncio.wait_for(
                    download_hls(f"{base}/epoch-{n:02d}.m3u8", out / f"group-{n:02d}.ts"),
                    timeout=10)
                assert path.read_bytes() == payload[f"/fixture-{n:02d}.ts"]
                groups.append(path)
            assert [p for verb, p in hits if verb == "GET"] == [
                part for n in range(4) for part in (f"/epoch-{n:02d}.m3u8", f"/fixture-{n:02d}.ts")
            ]
        good = out / "remuxed.ts"
        remux(groups[:3], good)
        assert sequence(good) == "R" * 10 + "G" * 10 + "B" * 10
        result = subprocess.run(
            [get_ffmpeg_exe(), "-hide_banner", "-nostdin", "-loglevel", "info", "-xerror",
             "-protocol_whitelist", "file", "-f", "mpegts", "-i", str(good),
             "-map", "0:v:0", "-vf", "showinfo", "-f", "null", "-"],
            capture_output=True, text=True, timeout=12, check=True,
        )
        seconds = list(map(float, re.findall(r"pts_time:\s*([+\-\d.]+)", result.stderr)))
        assert len(seconds) == 30 and all(abs((b - a) - 0.1) < 1e-6 for a, b in zip(seconds, seconds[1:])), seconds
        bad = out / "must-not-exist.ts"
        try:
            remux((groups[0], groups[3]), bad)
        except ValueError as e:
            assert str(e) == "Encoding changes across discontinuity"
        else:
            raise AssertionError("Changed resolution was incorrectly accepted")
        assert not bad.exists()
        print("PASS: four localhost MPEG-TS epochs downloaded through existing route and framing checks; compatible RGB epochs remuxed using local files only, 30 ordered frames / 0.1 s monotone cadence, incompatible fourth epoch rejected before publishing.")


if __name__ == "__main__":
    with patch.dict("os.environ", NO_PROXY="127.0.0.1,localhost", HTTP_PROXY="", HTTPS_PROXY="", ALL_PROXY=""):
        asyncio.run(main())

