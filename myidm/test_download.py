"""AeroGet 本地下载回归测试。只使用临时目录与回环地址，不访问真实队列。"""

import asyncio
import hashlib
import json
import random
import re
import tempfile
import unittest
from pathlib import Path

from .core import dl, net

M = 1024 * 1024
DATA = random.Random(40).randbytes(10 * M + 371)


class DownloadTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.base = Path(self.tmp.name)
        self.mode = "normal"
        self.data = DATA
        self.calls = []
        self.links = 0
        self.srv = await asyncio.start_server(self.serve, "127.0.0.1", 0)
        self.url = "http://127.0.0.1:%d/test.bin" % self.srv.sockets[0].getsockname()[1]

    async def asyncTearDown(self):
        self.srv.close()
        await self.srv.wait_closed()
        self.tmp.cleanup()

    def job(self, **opts):
        return dl.Task(self.url, self.base / "test.bin", **opts)

    async def serve(self, r, w):
        self.links += 1
        try:
            while True:
                req = await r.readuntil(b"\r\n\r\n")
                m = re.search(rb"Range: bytes=(\d+)-(\d+)", req)
                a, b = map(int, m.groups()) if m else (0, len(self.data) - 1)
                self.calls.append((a, b))
                mode = self.mode
                if mode == "redirect" and req.startswith(b"GET /test.bin "):
                    w.write(b"HTTP/1.1 302 Found\r\nLocation: /real.bin\r\nContent-Length: 0\r\n\r\n")
                    return
                if mode == "empty" and m:
                    w.write(b"HTTP/1.1 416 Empty\r\nContent-Range: bytes */0\r\nContent-Length: 0\r\n\r\n")
                    return
                if mode in ("plain", "plain-chunked", "eof", "empty", "plain-short"):
                    a, b = 0, len(self.data) - 1
                    status = "200 OK"
                    content = ""
                else:
                    status = "206 Partial Content"
                    x = a + 1 if mode == "bad" and b else a
                    content = f"Content-Range: bytes {x}-{b}/{len(self.data)}\r\n"
                tag = "2" if mode == "changed" and b else "1"
                chunked = mode in ("chunked", "plain-chunked")
                framing = (
                    "Transfer-Encoding: chunked\r\n" if chunked else f"Content-Length: {b - a + 1}\r\n"
                )
                if mode == "eof":
                    framing = "Connection: close\r\n"
                w.write((f'HTTP/1.1 {status}\r\n{content}{framing}ETag: "{tag}"\r\n\r\n').encode())
                for off in range(a, b + 1, 65536):
                    ch = self.data[off : min(b + 1, off + 65536)]
                    if chunked:
                        ch = ("%X\r\n" % len(ch)).encode() + ch + b"\r\n"
                    w.write(ch)
                    await w.drain()
                    if mode == "slow" and b:
                        await asyncio.sleep(0.004)
                    if mode == "adaptive" and b:
                        await asyncio.sleep(0.016)
                    if mode in ("break", "plain-short") and off - a > 400000:
                        self.mode = "normal"
                        return
                if chunked:
                    w.write(b"0\r\nX-Test: ok\r\n\r\n")
                if mode == "eof":
                    return
        except (asyncio.IncompleteReadError, OSError):
            pass
        finally:
            w.close()

    async def run_job(self, task):
        path = await asyncio.wait_for(task.run(), 12)
        self.assertEqual(self.data, path.read_bytes())
        self.assertFalse(task.state_path.exists())
        self.assertFalse(task.part_path.exists())
        return path

    async def test_range_cap_and_hash(self):
        seen = []
        task = self.job(
            conns=4,
            checksum=hashlib.sha256(self.data).hexdigest(),
            progress=lambda done, total, speed: seen.append(done),
        )
        await self.run_job(task)
        self.assertLessEqual(self.links, 4)
        self.assertEqual(seen, sorted(seen))
        self.assertEqual(seen[-1], len(self.data))

    async def test_adaptive_concurrency(self):
        self.mode = "adaptive"
        self.data = DATA * 10
        active = []
        job = self.job(conns=16)
        job.progress = lambda *_: active.append(job.connections)
        await self.run_job(job)
        self.assertGreater(max(active), 8)
        self.assertLessEqual(max(active), 16)

    async def test_one_socket(self):
        await self.run_job(self.job(conns=1))
        self.assertEqual((self.links, len(self.calls)), (1, 2))

    async def test_plain_reuses_get(self):
        self.mode = "plain"
        await self.run_job(self.job())
        self.assertEqual(len(self.calls), 1)

    async def test_plain_short_fails(self):
        self.mode = "plain-short"
        with self.assertRaises(ConnectionError):
            await self.job().run()

    async def test_plain_chunked(self):
        self.mode = "plain-chunked"
        await self.run_job(self.job())

    async def test_eof(self):
        self.mode = "eof"
        await self.run_job(self.job())

    async def test_empty(self):
        self.data = b""
        self.mode = "empty"
        await self.run_job(self.job())

    async def test_chunked_keepalive(self):
        self.mode = "chunked"
        await self.run_job(self.job(conns=1))
        self.assertEqual(self.links, 1)

    async def test_redirect_once(self):
        self.mode = "redirect"
        self.assertEqual((await self.run_job(self.job(conns=2))).name, "real.bin")
        self.assertEqual(len(self.calls), 4)

    async def test_interruption_retries_suffix(self):
        self.mode = "break"
        await self.run_job(self.job(conns=1))
        self.assertGreater(self.calls[-1][0], 0)

    async def test_pause_restart(self):
        self.mode = "slow"
        job = self.job(conns=3)
        run = asyncio.create_task(job.run())
        async with asyncio.timeout(10):
            while job.done_bytes < 500000 and not run.done():
                await asyncio.sleep(0.01)
        self.assertFalse(run.done())
        job.pause()
        run.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await run
        self.assertTrue(job.state_path.exists())
        done = job.done_bytes
        self.mode = "normal"
        self.calls.clear()
        await self.run_job(self.job(conns=4))
        self.assertEqual(sum(b - a + 1 for a, b in self.calls[1:]), len(self.data) - done)

    async def test_v03_state(self):
        job = self.job(conns=3)
        job.part_path.write_bytes(self.data[:2000000])
        job.state_path.write_text(
            json.dumps(
                {
                    "done": [[0, 999999], [1500000, 1999999]],
                    "etag": '"1"',
                    "size": len(self.data),
                    "url": self.url,
                }
            )
        )
        await self.run_job(job)
        self.assertEqual(sum(b - a + 1 for a, b in self.calls[1:]), len(self.data) - 1500000)

    async def test_broken_state(self):
        job = self.job()
        job.part_path.write_bytes(b"short")
        job.state_path.write_text(json.dumps({"done": [[0, len(self.data) - 1]], "size": len(self.data)}))
        await self.run_job(job)

    async def test_server_range_mismatch(self):
        self.mode = "bad"
        with self.assertRaises(net.RangeError):
            await self.job().run()

    async def test_server_file_changed(self):
        self.mode = "changed"
        with self.assertRaises(net.RangeError):
            await self.job().run()

    async def test_hash_mismatch(self):
        job = self.job(checksum="0" * 32)
        with self.assertRaises(dl.DownloadError):
            await job.run()
        self.assertFalse(job.dest.exists())

    async def test_duplicate(self):
        job = self.job()
        job.dest.write_bytes(b"keep")
        saved = await self.run_job(job)
        self.assertEqual(saved.name, "test (1).bin")
        self.assertEqual((self.base / "test.bin").read_bytes(), b"keep")

    async def test_limit(self):
        self.data = self.data[: 512 * 1024]
        t = asyncio.get_running_loop().time()
        await self.run_job(self.job(limiter=dl.RateLimiter(M)))
        self.assertGreaterEqual(asyncio.get_running_loop().time() - t, 0.49)


if __name__ == "__main__":
    unittest.main()
