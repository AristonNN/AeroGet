"""Local-only HLS tests; no real downloads, settings, or proxy changes."""
import asyncio
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from urllib.parse import urlsplit

from .core import hls_download as hls, net, proxy as routes


def ts(value, packets=3):
    return b"".join(bytes((0x47, 0x41, 0, 0x10 | (i & 15))) + bytes((value,)) * 184
                    for i in range(packets))


def media(*segments):
    return ("#EXTM3U\n#EXT-X-VERSION:3\n#EXT-X-TARGETDURATION:6\n#EXT-X-MEDIA-SEQUENCE:0\n"
            "#EXT-X-PLAYLIST-TYPE:VOD\n"
            + "".join(f"#EXTINF:3.0,\n{item}\n" for item in segments)
            + "#EXT-X-ENDLIST\n").encode("ascii")


def master(low, high):
    return ("#EXTM3U\n#EXT-X-VERSION:3\n"
            f"#EXT-X-STREAM-INF:BANDWIDTH=250000,RESOLUTION=320x180\n{low}\n"
            f"#EXT-X-STREAM-INF:BANDWIDTH=800000,RESOLUTION=640x360\n{high}\n").encode("ascii")


class HLSDownloadTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tempdir = tempfile.TemporaryDirectory()
        self.addCleanup(self.tempdir.cleanup)
        self.directory = Path(self.tempdir.name)
        self.dest = self.directory / "clip.ts"
        self.seen = []
        self.responses = {}
        self.active = set()
        self.server = await asyncio.start_server(self._handle, "127.0.0.1", 0)
        self.addAsyncCleanup(self._stop)
        self.port = self.server.sockets[0].getsockname()[1]
        self.origin = f"http://127.0.0.1:{self.port}"

    async def _stop(self):
        self.server.close()
        await self.server.wait_closed()
        for task in tuple(self.active):
            task.cancel()
        await asyncio.gather(*tuple(self.active), return_exceptions=True)

    async def _handle(self, reader, writer):
        task = asyncio.current_task()
        self.active.add(task)
        try:
            line = await reader.readline()
            target = line.decode("ascii").split()[1]
            self.seen.append(target)
            while await reader.readline() not in (b"", b"\r\n"):
                pass
            response = self.responses.get(urlsplit(target).path, (404, {}, b"missing"))
            if callable(response):
                response = await response()
            code, headers, body = response
            out = {"Connection": "close", **headers}
            if "Content-Length" not in out and "Transfer-Encoding" not in out:
                out["Content-Length"] = str(len(body))
            lines = [f"HTTP/1.1 {code} fixture", *(f"{key}: {val}" for key, val in out.items())]
            writer.write(("\r\n".join(lines) + "\r\n\r\n").encode("ascii") + body)
            await writer.drain()
        except (IndexError, ConnectionError, OSError):
            pass
        finally:
            self.active.discard(task)
            writer.close()
            try:
                await writer.wait_closed()
            except (ConnectionError, OSError):
                pass

    def test_sample_start_codes_are_real_ts_frames(self):
        probe = hls._TSFraming()
        a = ts(1)
        probe.add(a[:107])
        probe.add(a[107:452])
        probe.add(a[452:])
        probe.finish()
        self.assertEqual(probe.packets, 3)

    async def test_redirected_master_relative_paths_order_and_progress(self):
        a, b = ts(17), ts(26)
        self.responses.update({
            "/entry.m3u8": (302, {"Location": "/dir/master.m3u8"}, b""),
            "/dir/master.m3u8": (200, {}, master("lo.m3u8", "hi.m3u8")),
            "/dir/hi.m3u8": (200, {}, media("first.ts", "second.ts")),
            "/dir/first.ts": (200, {"Content-Type": "video/mp2t"}, a),
            "/dir/second.ts": (200, {"Transfer-Encoding": "chunked"}, b"234\r\n" + b + b"\r\n0\r\n\r\n"),
        })
        progress = []
        final = await hls.download_hls(self.origin + "/entry.m3u8", self.dest,
                                       on_progress=lambda *event: progress.append(event))
        self.assertEqual(final, self.dest)
        self.assertEqual(final.read_bytes(), a + b)
        self.assertEqual(progress, [(0, 2, 0), (1, 2, len(a)), (2, 2, len(a) + len(b))])
        self.assertEqual(self.seen, ["/entry.m3u8", "/dir/master.m3u8", "/dir/hi.m3u8",
                                     "/dir/first.ts", "/dir/second.ts"])
        self.assertEqual(list(self.directory.iterdir()), [self.dest])

    async def test_bad_header_in_second_packet_or_truncation_leave_no_file(self):
        self.responses["/vod.m3u8"] = (200, {}, media("ok.ts", "bad.ts"))
        self.responses["/ok.ts"] = (200, {}, ts(1))
        for case in ("sync", "scrambled", "partial", "framing", "http"):
            with self.subTest(case=case):
                bad = bytearray(ts(2))
                headers = {}
                if case == "sync":
                    bad[188] = 0
                elif case == "scrambled":
                    bad[191] |= 0x80
                elif case == "partial":
                    bad.pop()
                elif case == "framing":
                    headers["Content-Length"] = str(len(bad) + 41)
                self.responses["/bad.ts"] = (404 if case == "http" else 200, headers, bytes(bad))
                with self.assertRaises((hls.HLSDownloadError, net.HttpError, ConnectionError)):
                    await hls.download_hls(self.origin + "/vod.m3u8", self.dest)
                self.assertEqual(list(self.directory.iterdir()), [])

    async def test_existing_destination_and_same_name_concurrency(self):
        self.responses["/vod.m3u8"] = (200, {}, media("clip.ts"))
        self.responses["/clip.ts"] = (200, {}, ts(9))
        self.dest.write_bytes(b"original")
        one, two = await asyncio.gather(
            hls.download_hls(self.origin + "/vod.m3u8", self.dest),
            hls.download_hls(self.origin + "/vod.m3u8", self.dest),
        )
        self.assertEqual(self.dest.read_bytes(), b"original")
        self.assertEqual({one.name, two.name}, {"clip (1).ts", "clip (2).ts"})
        self.assertEqual(one.read_bytes(), ts(9))
        self.assertEqual(two.read_bytes(), ts(9))

    async def test_cancel_waits_for_cleanup(self):
        started, unblock = asyncio.Event(), asyncio.Event()
        async def wait():
            started.set()
            await unblock.wait()
            return (200, {}, ts(2))
        self.responses.update({"/vod.m3u8": (200, {}, media("one.ts", "slow.ts")),
                               "/one.ts": (200, {}, ts(1)), "/slow.ts": wait})
        task = asyncio.create_task(hls.download_hls(self.origin + "/vod.m3u8", self.dest))
        try:
            await asyncio.wait_for(started.wait(), 3)
            task.cancel()
            with self.assertRaises(asyncio.CancelledError):
                await task
            self.assertEqual(list(self.directory.iterdir()), [])
        finally:
            unblock.set()
            if not task.done():
                task.cancel()
            await asyncio.gather(task, return_exceptions=True)

    async def test_size_limit_and_timeout_clean_up(self):
        self.responses.update({"/vod.m3u8": (200, {}, media("clip.ts")),
                               "/clip.ts": (200, {}, ts(3))})
        with patch.object(hls, "MAX_TOTAL_BYTES", 400):
            with self.assertRaises(hls.HLSDownloadError):
                await hls.download_hls(self.origin + "/vod.m3u8", self.dest)
        async def slow():
            await asyncio.sleep(4)
            return (200, {}, ts(3))
        self.responses["/clip.ts"] = slow
        with patch.object(hls, "SEGMENT_TIMEOUT", .12):
            with self.assertRaises(TimeoutError):
                await hls.download_hls(self.origin + "/vod.m3u8", self.dest)
        self.assertEqual(list(self.directory.iterdir()), [])

    async def test_all_requests_use_the_same_explicit_proxy(self):
        self.responses.update({"/vod.m3u8": (200, {}, media("clip.ts")),
                               "/clip.ts": (200, {}, ts(4))})
        proxy = routes.Route(f"http://127.0.0.1:{self.port}")
        final = await hls.download_hls("http://media-fixture.example/vod.m3u8", self.dest, proxy=proxy)
        self.assertEqual(final.read_bytes(), ts(4))
        self.assertEqual(self.seen, ["http://media-fixture.example/vod.m3u8",
                                     "http://media-fixture.example/clip.ts"])

    async def test_explicit_proxy_failure_never_opens_origin(self):
        class Fails(routes.Route):
            def endpoint(self, url):
                raise routes.Unavailable("offline proxy fixture")
        with self.assertRaises(routes.Unavailable):
            await hls.download_hls(self.origin + "/vod.m3u8", self.dest, proxy=Fails(None))
        self.assertEqual(self.seen, [])
        self.assertEqual(list(self.directory.iterdir()), [])

    async def test_protected_and_unverifiable_download_are_refused(self):
        protected = media("clip.ts").replace(b"#EXTINF", b'#EXT-X-KEY:METHOD=AES-128,URI="k.bin"\n#EXTINF')
        self.responses["/protected.m3u8"] = (200, {}, protected)
        with self.assertRaises(hls.HLSDownloadError):
            await hls.download_hls(self.origin + "/protected.m3u8", self.dest)
        with self.assertRaises(hls.HLSDownloadError):
            await hls.download_hls(self.origin + "/protected.m3u8?token=local-fixture", self.dest)
        self.assertEqual(self.seen, ["/protected.m3u8"])
        self.assertEqual(list(self.directory.iterdir()), [])


if __name__ == "__main__":
    unittest.main()
