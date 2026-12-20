"""Isolated AeroGet v0.9 HLS media acceptance; no production profiles or services.

Run: python -B -X utf8 verify_hls_media.py [fixture | test_case]
The fixture-only command needs just the already installed imageio_ffmpeg.
"""
from __future__ import annotations

import asyncio
import os
import socket
import subprocess
import sys
import tempfile
import threading
import unittest
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest.mock import patch
from urllib.parse import urlsplit

from imageio_ffmpeg import get_ffmpeg_exe

FRAME_BYTES = 64 * 48 * 3
COLORS = ("red", "lime", "blue")
EXPECTED = "R" * 10 + "G" * 10 + "B" * 10


def ffmpeg(*args):
    proc = subprocess.run(
        [get_ffmpeg_exe(), "-hide_banner", "-nostdin", "-loglevel", "error", "-xerror", *map(str, args)],
        check=False, capture_output=True, timeout=20,
    )
    if proc.returncode:
        raise RuntimeError(proc.stderr.decode("utf-8", errors="replace"))
    return proc.stdout


def make_segments(root):
    args = []
    for color in COLORS:
        args += ["-f", "lavfi", "-i", f"color=c={color}:s=64x48:r=10:d=1"]
    ffmpeg(
        *args, "-filter_complex", "[0:v][1:v][2:v]concat=n=3:v=1:a=0[out]", "-map", "[out]",
        "-pix_fmt", "yuv420p", "-c:v", "libx264", "-g", 10, "-keyint_min", 10, "-sc_threshold", 0,
        "-f", "hls", "-hls_time", 1, "-hls_list_size", 0, "-hls_playlist_type", "vod",
        "-hls_segment_filename", root / "segment-%03d.ts", root / "encoded.m3u8",
    )
    files = sorted(root.glob("segment-*.ts"))
    if len(files) != 3 or any(f.stat().st_size == 0 for f in files):
        raise AssertionError(f"FFmpeg fixture expected three nonempty transport segments, got {len(files)}")
    return files


def sequence(path):
    raw = ffmpeg("-i", path, "-map", "0:v:0", "-an", "-fps_mode", "passthrough", "-pix_fmt", "rgb24", "-f", "rawvideo", "-")
    if len(raw) % FRAME_BYTES:
        raise AssertionError("Decoder returned a partial RGB frame")
    result = []
    for i in range(0, len(raw), FRAME_BYTES):
        offset = i + (24 * 64 + 32) * 3
        values = list(raw[offset:offset + 3])
        peak = max(values)
        if peak < min(values) + 120 or values.count(peak) != 1:
            raise AssertionError(f"Not a recognizable primary-color frame: {values}")
        result.append("RGB"[values.index(peak)])
    return "".join(result)


def manifest(names, *, live=False, decoration="", version=3):
    rows = ["#EXTM3U", f"#EXT-X-VERSION:{version}", "#EXT-X-TARGETDURATION:1", "#EXT-X-MEDIA-SEQUENCE:0"]
    if not live:
        rows.append("#EXT-X-PLAYLIST-TYPE:VOD")
    if decoration:
        rows.append(decoration)
    for name in names:
        rows += ["#EXTINF:1.000000,", name]
    if not live:
        rows.append("#EXT-X-ENDLIST")
    return ("\n".join(rows) + "\n").encode("ascii")


@contextmanager
def origin(contents, *, pause_path=""):
    hits = []
    halfway = threading.Event()
    release = threading.Event()

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *_):
            pass

        def do_HEAD(self):
            self.answer(False)

        def do_GET(self):
            self.answer(True)

        def answer(self, body):
            key = urlsplit(self.path).path
            hits.append((self.command, key))
            raw = contents.get(key)
            if raw is None:
                self.send_error(404)
                return
            self.send_response(200)
            self.send_header("Content-Type", "application/vnd.apple.mpegurl" if key.endswith(".m3u8") else "video/mp2t")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            if not body:
                return
            try:
                if key == pause_path:
                    pivot = len(raw) // 2
                    self.wfile.write(raw[:pivot])
                    self.wfile.flush()
                    halfway.set()
                    release.wait(12)
                    self.wfile.write(raw[pivot:])
                else:
                    self.wfile.write(raw)
            except (BrokenPipeError, ConnectionAbortedError, ConnectionResetError):
                pass

    with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server:
        thread = threading.Thread(target=lambda: server.serve_forever(poll_interval=0.02), daemon=True)
        thread.start()
        try:
            yield f"http://127.0.0.1:{server.server_port}", hits, halfway
        finally:
            release.set()
            server.shutdown()
            thread.join(timeout=2)


class HlsMediaAcceptance(unittest.IsolatedAsyncioTestCase):
    @classmethod
    def setUpClass(cls):
        cls.fixture_root = Path(cls.enterClassContext(tempfile.TemporaryDirectory(prefix="aeroget-lane4-media-")))
        segments = make_segments(cls.fixture_root)
        cls.names = ["segment-z.ts", "segment-a.ts", "segment-m.ts"]
        cls.media = {"/" + n: p.read_bytes() for n, p in zip(cls.names, segments)}
        probe = cls.fixture_root / "fixture-probe.ts"
        probe.write_bytes(b"".join(cls.media.values()))
        if sequence(probe) != EXPECTED:
            raise AssertionError("Independent FFmpeg fixture failed validation")

    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory(prefix="aeroget-lane4-qaprof-"))).resolve()
        self.profile = self.root / "profile"
        self.output = self.root / "output"
        self.profile.mkdir()
        self.output.mkdir()
        self.enterContext(patch.dict(os.environ,
            APPDATA=str(self.profile), LOCALAPPDATA=str(self.profile), USERPROFILE=str(self.profile),
            HOME=str(self.profile), NO_PROXY="127.0.0.1,localhost", HTTP_PROXY="", HTTPS_PROXY="", ALL_PROXY=""))

    async def run_hls(self, url, target, **kwargs):
        from myidm.core.hls_download import download_hls

        return await asyncio.wait_for(download_hls(url, target, **kwargs), timeout=8)

    def assert_clean(self):
        self.assertEqual(list(self.output.iterdir()), [], "Failed/cancelled job left a file in its output directory")

    async def test_unencrypted_vod_decodes_entirely_and_in_playlist_order(self):
        # Timestamps advance normally; URI order deliberately differs from alphabetical order.
        wanted = list(self.names)
        legacy_master = b"#EXTM3U\n#EXT-X-STREAM-INF:PROGRAM-ID=1,BANDWIDTH=128,RESOLUTION=1920x880\nvod.m3u8\n"
        payload = dict(self.media, **{"/master.m3u8": legacy_master, "/vod.m3u8": manifest(wanted)})
        with origin(payload) as (base, hits, _):
            target = self.output / "assembled.ts"
            result = await self.run_hls(base + "/master.m3u8", target)
            self.assertIn(("GET", "/master.m3u8"), hits)
            self.assertIn(("GET", "/vod.m3u8"), hits)
            self.assertEqual(result, target)
            self.assertCountEqual([p for verb, p in hits if verb == "GET" and p.endswith(".ts")], ["/" + n for n in wanted])
        self.assertEqual(sequence(result), EXPECTED)
        self.assertEqual(list(self.output.iterdir()), [target])

    async def test_encrypted_drm_live_are_rejected_before_segments(self):
        cases = (
            ("encrypted", manifest(self.names, decoration='#EXT-X-KEY:METHOD=AES-128,URI="fake-key"')),
            ("drm", manifest(self.names, decoration='#EXT-X-KEY:METHOD=SAMPLE-AES,URI="fake-license",KEYFORMAT="com.apple.streamingkeydelivery"', version=5)),
            ("live", manifest(self.names, live=True)),
        )
        for name, playlist in cases:
            with self.subTest(name=name), origin(dict(self.media, **{"/denied.m3u8": playlist})) as (base, hits, _):
                with self.assertRaises(Exception) as outcome:
                    await self.run_hls(base + "/denied.m3u8", self.output / (name + ".ts"))
                self.assertNotIsInstance(outcome.exception, (TimeoutError, ImportError))
                self.assertTrue(hits)
                self.assertEqual({path for _, path in hits}, {"/denied.m3u8"})
                self.assert_clean()

    async def test_cancel_while_second_segment_is_partially_streamed(self):
        with origin(dict(self.media, **{"/cancel.m3u8": manifest(self.names)}),
                    pause_path="/" + self.names[1]) as (base, hits, halfway):
            target = self.output / "cancelled.ts"
            task = asyncio.create_task(self.run_hls(base + "/cancel.m3u8", target))
            try:
                self.assertTrue(await asyncio.to_thread(halfway.wait, 3), "No partial second-segment response arrived")
                self.assertFalse(task.done(), "Task had already completed before the cancellation point")
                task.cancel()
                with self.assertRaises(asyncio.CancelledError):
                    await task
                self.assert_clean()
                self.assertIn(("GET", "/" + self.names[0]), hits)
                self.assertIn(("GET", "/" + self.names[1]), hits)
            finally:
                if not task.done():
                    task.cancel()
                await asyncio.gather(task, return_exceptions=True)

    async def test_unavailable_manual_proxy_never_hits_origin(self):
        payload = dict(self.media, **{"/would-work-direct.m3u8": manifest(self.names)})
        # A bound but non-listening port is reserved and deterministically unavailable.
        for mode in ("http", "socks5"):
            with self.subTest(mode=mode), socket.socket() as dead, origin(payload) as (base, hits, _):
                if hasattr(socket, "SO_EXCLUSIVEADDRUSE"):
                    dead.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
                dead.bind(("127.0.0.1", 0))
                url = f"{mode}://127.0.0.1:{dead.getsockname()[1]}"
                with self.assertRaises(Exception) as outcome:
                    await self.run_hls(base + "/would-work-direct.m3u8", self.output / (mode + ".ts"), proxy=url)
                self.assertNotIsInstance(outcome.exception, (TimeoutError, ImportError))
                self.assertEqual(hits, [], "Manually selected proxy failed but direct source was contacted")
                self.assert_clean()


    async def test_segment_failure_behind_working_http_proxy_does_not_fall_back(self):
        served = manifest(self.names)
        # The proxy services the playlist but refuses each TS request. The same
        # resources are all available at the true origin as a fallback trap.
        with origin(dict(self.media, **{"/pinned.m3u8": served})) as (near, actual_hits, _):
            with origin({"/pinned.m3u8": served}) as (fake_proxy, proxy_hits, _):
                with self.assertRaises(Exception) as outcome:
                    await self.run_hls(near + "/pinned.m3u8", self.output / "pinned.ts", proxy=fake_proxy)
                self.assertNotIsInstance(outcome.exception, (TimeoutError, ImportError))
        self.assertIn(("GET", "/pinned.m3u8"), proxy_hits)
        self.assertTrue(any(p.endswith(".ts") for _, p in proxy_hits))
        self.assertEqual(actual_hits, [], "Segment failure caused an unapproved direct origin request")
        self.assert_clean()


def fixture_only():
    with tempfile.TemporaryDirectory(prefix="aeroget-lane4-fixture-check-") as d:
        root = Path(d)
        segments = make_segments(root)
        joined = root / "probe.ts"
        joined.write_bytes(b"".join(p.read_bytes() for p in segments))
        actual = sequence(joined)
        if actual != EXPECTED:
            raise AssertionError(f"Expected 30 R/G/B frames, got {actual!r}")
        print("FIXTURE PASS: 3 genuine MPEG-TS segments (H.264), 30 decodable RGB frames in order")


if __name__ == "__main__":
    if sys.argv[1:] == ["fixture"]:
        fixture_only()
    else:
        unittest.main(verbosity=2)

