"""故障注入只使用临时目录、本机 HTTP 服务和本测试启动的子进程。"""

import asyncio
import hashlib
import random
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from . import test_download as fixture
from .core import dl, net
from .core import recovery as rec

M = 1024 * 1024


class RecoveryTests(unittest.IsolatedAsyncioTestCase):
    asyncSetUp = fixture.DownloadTests.asyncSetUp
    asyncTearDown = fixture.DownloadTests.asyncTearDown
    job = fixture.DownloadTests.job
    run_job = fixture.DownloadTests.run_job

    async def serve(self, r, w):
        if self.mode not in ("forbidden", "html", "drops", "busy"):
            return await fixture.DownloadTests.serve(self, r, w)
        try:
            while True:
                req = await r.readuntil(b"\r\n\r\n")
                if self.mode == "forbidden":
                    w.write(b"HTTP/1.1 403 Forbidden\r\nContent-Length: 0\r\n\r\n")
                    return
                if self.mode == "busy":
                    w.write(b"HTTP/1.1 429 Slow\r\nRetry-After: 25\r\nContent-Length: 0\r\n\r\n")
                    return
                if self.mode == "html":
                    w.write(b"HTTP/1.1 200 OK\r\nContent-Length: 4\r\nContent-Type: text/html\r\n\r\npage")
                    return
                a, b = map(int, fixture.re.search(rb"Range: bytes=(\d+)-(\d+)", req).groups())
                self.calls.append((a, b))
                w.write(
                    f'HTTP/1.1 206 OK\r\nContent-Range: bytes {a}-{b}/{len(self.data)}\r\nContent-Length: {b - a + 1}\r\nETag: "1"\r\n\r\n'.encode()
                )
                if b > a and self.drops:
                    w.write(self.data[a : min(b + 1, a + self.drops.pop())])
                    await w.drain()
                    return
                w.write(self.data[a : b + 1])
                await w.drain()
        except (asyncio.IncompleteReadError, OSError):
            pass
        finally:
            w.close()

    def seed(self, amount=3 * M):
        t = self.job()
        buf = self.data[:amount]
        t.part_path.write_bytes(buf)
        blocks = [
            [a, min(a + M, amount) - 1, hashlib.sha256(buf[a : a + M]).hexdigest()]
            for a in range(0, amount, M)
        ]
        snap = {
            "size": len(self.data),
            "etag": '"1"',
            "url": self.url,
            "done": [[0, amount - 1]],
            "blocks": blocks,
        }
        rec.store(t.state_path, snap)
        return t

    async def test_corrupt_primary_uses_backup(self):
        t = self.seed()
        t.state_path.write_bytes(b"{corrupt")
        await self.run_job(t)
        self.assertEqual(min(a for a, b in self.calls[1:]), 3 * M)

    async def test_damaged_block_only(self):
        t = self.seed()
        with t.part_path.open("r+b") as f:
            f.seek(M + 400)
            f.write(b"we broke a block")
        await self.run_job(t)
        self.assertIn((M, 2 * M - 1), self.calls)
        self.assertEqual(sum(b - a + 1 for a, b in self.calls[1:]), len(self.data) - 2 * M)

    async def test_lost_both_generations_preserves_bytes(self):
        t = self.seed()
        t.state_path.write_bytes(b"bad")
        rec.backup(t.state_path).write_bytes(b"{")
        with self.assertRaises(rec.PreserveError):
            await t.run()
        self.assertEqual(t.part_path.read_bytes(), self.data[: 3 * M])

    async def test_server_drops_range_support(self):
        t = self.seed()
        self.mode = "plain"
        with self.assertRaises(rec.PreserveError):
            await t.run()
        self.assertEqual(t.part_path.read_bytes(), self.data[: 3 * M])

    async def test_changed_link_same_size_wrong_file(self):
        t = self.seed()
        t.url += "?new-url"
        before = t.part_path.read_bytes()
        self.data = b"X" * len(self.data)
        with self.assertRaises(rec.PreserveError):
            await t.validate_remote()
        with self.assertRaises(rec.PreserveError):
            await t.run()
        self.assertEqual(t.part_path.read_bytes(), before)

    async def test_expired_link_and_renewal(self):
        t = self.seed()
        self.mode = "forbidden"
        with self.assertRaises(net.HttpError) as info:
            await t.run()
        self.assertEqual(t.policy.decide(info.exception, None, 0), ("链接失效", None))
        self.assertEqual(t.part_path.read_bytes(), self.data[: 3 * M])
        self.mode = "normal"
        t.url += "?updated"
        self.assertEqual(await t.validate_remote(), (len(self.data), 3 * M, 0))
        await self.run_job(t)

    async def test_html_rejected(self):
        self.mode = "html"
        t = self.job()
        with self.assertRaises(rec.PreserveError):
            await t.run()
        self.assertFalse(t.part_path.exists())

    async def test_server_backoff(self):
        self.mode = "busy"
        t = self.job()
        with self.assertRaises(net.HttpError) as info:
            await t.run()
        self.assertEqual(t.policy.decide(info.exception, None, 1), ("等待服务", 25))

    async def test_low_space_resume(self):
        t = self.seed()
        with patch.object(rec.shutil, "disk_usage", return_value=type("Disk", (), {"free": 2 * M})):
            with self.assertRaises(rec.LowSpace):
                await t.run()
        self.assertEqual(t.part_path.read_bytes(), self.data[: 3 * M])
        await self.run_job(t)

    async def test_random_disconnects(self):
        self.mode = "drops"
        rng = random.Random(25)
        self.drops = [rng.randrange(350000, 850000) for i in range(6)]
        for i in range(3):
            with self.assertRaises(ConnectionError):
                await self.job(conns=1, retries=2).run()
        await self.run_job(self.job(conns=4))

    async def test_fifty_pauses(self):
        self.data = self.data * 3
        count = 0
        real = dl.Task._write_at

        def interrupt(job, start, data):
            nonlocal count
            real(job, start, data)
            if not job.paused:
                job.pause()
                count += 1

        with patch.object(dl.Task, "_write_at", interrupt):
            for i in range(50):
                with self.assertRaises(asyncio.CancelledError):
                    await self.job(conns=1).run()
        self.assertEqual(count, 50)
        await self.run_job(self.job(conns=6))

    async def test_kill_only_test_process(self):
        self.mode = "slow"
        self.data = self.data * 3
        t = self.job()
        snippet = (
            "import asyncio,sys; from pathlib import Path; from myidm.core.dl import Task; "
            "from myidm.core.recovery import Policy; "
            "asyncio.run(Task(sys.argv[1],Path(sys.argv[2]),conns=1,policy=Policy(interval=1)).run())"
        )
        proc = await asyncio.create_subprocess_exec(
            sys.executable,
            "-B",
            "-c",
            snippet,
            self.url,
            str(t.dest),
            cwd=str(Path(__file__).resolve().parents[1]),
        )
        saved = 0
        try:
            async with asyncio.timeout(12):
                while proc.returncode is None:
                    if t.state_path.exists():
                        snap, _ = rec.read_record(t.state_path)
                        if snap["done"]:
                            saved = snap["done"][0][1] + 1
                            break
                    await asyncio.sleep(0.02)
        finally:
            if proc.returncode is None:
                proc.kill()
            await proc.wait()
        self.assertTrue(0 < saved < len(self.data))
        self.mode = "normal"
        self.calls.clear()
        await self.run_job(self.job(conns=7))
        self.assertGreaterEqual(min(a for a, b in self.calls[1:]), saved)

    async def test_move_while_stopped(self):
        job = self.seed()
        target = self.base / "second"
        target.mkdir()
        saved = rec.copy_partial(job.dest, target / job.dest.name)
        self.assertEqual(len(saved), 3)
        await self.run_job(dl.Task(self.url, target / job.dest.name))
        self.assertTrue(job.part_path.is_file())


class StorageTests(unittest.TestCase):
    def test_rolling_queue(self):
        with tempfile.TemporaryDirectory() as td:
            q = Path(td) / "queue.json"
            rec.store(q, {"items": [{"url": "test", "dest": "test.bin"}]}, "items")
            rec.store(q, {"items": []}, "items")
            q.write_bytes(b"damaged")
            obj, used = rec.read_record(q, "items")
            self.assertTrue(used)
            self.assertEqual(obj["items"][0]["dest"], "test.bin")

    def test_policy(self):
        p = rec.Policy()
        self.assertEqual(
            [p.decide(ConnectionError(), None, n)[1] for n in range(9)], [0, 2, 5, 10, 20, 40, 60, 60, 60]
        )
        self.assertEqual(p.decide(TimeoutError(), "socks5://localhost", 1), ("等待代理", 2))
        self.assertEqual(p.decide(rec.LowSpace(10, 0), None, 0)[0], "磁盘不足")
        p.proxy = False
        self.assertIsNone(p.decide(TimeoutError(), "socks5://localhost", 1)[1])
        locked = PermissionError()
        locked.winerror = 32
        self.assertEqual(p.decide(locked, None, 1)[0], "文件占用")

    def test_cumulative_disk_reservation(self):
        with (
            tempfile.TemporaryDirectory() as td,
            patch.object(rec.shutil, "disk_usage", return_value=type("Disk", (), {"free": 10 * M})),
        ):
            budget = rec.SpaceBudget()
            budget.check(1, Path(td), 6 * M)
            with self.assertRaises(rec.LowSpace):
                budget.check(2, Path(td), 5 * M)
            budget.release(1)
            budget.check(2, Path(td), 5 * M)
