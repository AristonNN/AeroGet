"""分段并发下载（IDM 风格）：Range 请求 + 断点续传 + 尾部动态再切分。"""

from __future__ import annotations

import asyncio
import hashlib
import json
import os
import re
import threading
import time
from collections import deque
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Optional
from urllib.parse import unquote, urlsplit

from . import net

BLOCK = 4 * 1024 * 1024     # 每次请求 4MB：1MB 时实测只有 8.6MB/s，4MB 能到 25MB/s
MIN_SPLIT = 4 * 1024 * 1024  # 剩余超过 4MB 才允许再切
STATE_EVERY = 1.0           # 状态落盘间隔（秒）

Progress = Callable[[int, int, float], None]


class DownloadError(RuntimeError):
    pass


class RateLimiter:
    """全局限速器（多个任务共享）：按字节/秒平滑排队。"""

    def __init__(self, rate_bps: float) -> None:
        self.rate = max(0.0, float(rate_bps))
        self._next = time.monotonic()
        self._lock = asyncio.Lock()

    async def acquire(self, n: int) -> None:
        if self.rate <= 0 or n <= 0:
            return
        async with self._lock:
            now = time.monotonic()
            start = max(now, self._next)
            self._next = start + n / self.rate
            delay = self._next - now
        if delay > 0:
            await asyncio.sleep(delay)


def safe_filename(name: str) -> str:
    name = name.replace("\\", "/").split("/")[-1]
    name = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", name).strip(" .")
    return name or "download.bin"


def parse_content_disposition(headers: dict[str, str]) -> Optional[str]:
    cd = headers.get("content-disposition", "")
    if not cd:
        return None
    m = re.search(r"filename\*\s*=\s*[^']*''([^;]+)", cd, re.I)
    if m:
        try:
            return safe_filename(unquote(m.group(1).strip()))
        except Exception:  # noqa: BLE001
            pass
    m = re.search(r'filename\s*=\s*"([^"]+)"', cd, re.I) or re.search(r"filename\s*=\s*([^;]+)", cd, re.I)
    if m:
        return safe_filename(m.group(1).strip().strip('"'))
    return None


_MIME_EXT = {
    "application/zip": ".zip",
    "application/x-zip-compressed": ".zip",
    "application/x-7z-compressed": ".7z",
    "application/x-rar-compressed": ".rar",
    "application/x-rar": ".rar",
    "application/x-tar": ".tar",
    "application/gzip": ".gz",
    "application/pdf": ".pdf",
    "application/x-msdownload": ".exe",
    "application/vnd.microsoft.portable-executable": ".exe",
    "image/jpeg": ".jpg",
    "image/png": ".png",
    "image/webp": ".webp",
    "video/mp4": ".mp4",
    "audio/mpeg": ".mp3",
}


def _basename_from_url(url: str) -> Optional[str]:
    try:
        name = unquote(urlsplit(url).path.rsplit("/", 1)[-1])
    except Exception:  # noqa: BLE001
        return None
    name = safe_filename(name)
    if not name or name in {"download", "download.bin", "dl", "index", "index.html"}:
        return None
    if name.isdigit():
        return None
    # 没有扩展名的路径通常不是真正的文件名
    return name if "." in name else None


def guess_extension(content_type: str) -> str:
    ct = (content_type or "").split(";", 1)[0].strip().lower()
    return _MIME_EXT.get(ct, "")


def choose_filename(
    headers: dict[str, str], final_url: str, original_url: str, current: Path
) -> str:
    """按优先级确定文件名：Content-Disposition → 重定向后的 URL → 原 URL。

    遇到只有数字 ID、没有扩展名的链接时，使用最终 URL 里的真实文件名；
    实在拿不到名字时保留当前名字，避免把已有文件名改坏。
    """
    names = (
        parse_content_disposition(headers),
        _basename_from_url(final_url),
        _basename_from_url(original_url),
    )
    for name in names:
        if not name:
            continue
        name = safe_filename(name)
        if not Path(name).suffix:
            ext = guess_extension(headers.get("content-type", ""))
            if ext:
                name += ext
        return name
    ext = guess_extension(headers.get("content-type", ""))
    if ext and not current.suffix:
        return current.name + ext
    return current.name


def _is_reserved(dest: Path) -> bool:
    return (
        dest.exists()
        or dest.with_name(dest.name + ".part").exists()
        or dest.with_name(dest.name + ".idmstate").exists()
    )


def unique_path(dest: Path) -> Path:
    if not _is_reserved(dest):
        return dest
    stem, suffix = dest.stem, dest.suffix
    for i in range(1, 100000):
        cand = dest.with_name(f"{stem} ({i}){suffix}")
        if not _is_reserved(cand):
            return cand
    raise DownloadError("无法生成不冲突的文件名")


@dataclass
class Segment:
    start: int
    end: int

    @property
    def size(self) -> int:
        return self.end - self.start + 1


@dataclass
class Task:
    url: str
    dest: Path
    conns: int = 8
    proxy: Optional[str] = None
    headers: dict[str, str] = field(default_factory=dict)
    progress: Optional[Progress] = None
    retries: int = 5
    log: Optional[Callable[[str], None]] = None
    checksum: str = ""
    limiter: Optional[RateLimiter] = None
    renamed: Optional[Callable[[Path], None]] = None

    size: int = 0
    range_ok: bool = False
    etag: str = ""
    paused: bool = False
    error: Optional[str] = None
    done_bytes: int = 0
    block_size: int = BLOCK

    _done: list[Segment] = field(default_factory=list)
    _queue: deque[Segment] = field(default_factory=deque)
    _active: int = 0
    _fd: int = -1
    _fh: Optional[object] = None
    _write_lock: threading.Lock = field(default_factory=threading.Lock)
    _conns_pool: list = field(default_factory=list)
    _t0: float = 0.0
    _history: list[tuple[float, int]] = field(default_factory=list)
    _prepared: bool = False

    def _log(self, msg: str) -> None:
        if self.log:
            try:
                self.log(msg)
            except Exception:  # noqa: BLE001
                pass

    @property
    def part_path(self) -> Path:
        return self.dest.with_name(self.dest.name + ".part")

    @property
    def state_path(self) -> Path:
        return self.dest.with_name(self.dest.name + ".idmstate")

    def _choose_block(self) -> int:
        if self.size <= 0:
            return BLOCK
        if self.size < 16 * 1024 * 1024:
            return 1024 * 1024
        if self.size < 64 * 1024 * 1024:
            return 2 * 1024 * 1024
        return BLOCK

    # ---------- 准备 ----------
    async def prepare(self) -> None:
        size, range_ok, headers, final_url = await net.probe(self.url, proxy=self.proxy, headers=self.headers)
        if size <= 0 and range_ok:
            raise DownloadError("服务器没有返回文件大小，无法分段下载")
        self.size = size
        self.range_ok = range_ok
        self.etag = headers.get("etag", "") or headers.get("last-modified", "")
        self.dest.parent.mkdir(parents=True, exist_ok=True)

        has_state = self.part_path.exists() and self.state_path.exists()
        if not has_state:
            picked = choose_filename(headers, final_url, self.url, self.dest)
            if picked and picked != self.dest.name:
                new_dest = unique_path(self.dest.with_name(picked))
                self.dest = new_dest
                self._log(f"使用服务器文件名：{new_dest.name}")
                if self.renamed is not None:
                    try:
                        self.renamed(new_dest)
                    except Exception:  # noqa: BLE001
                        pass
            new_dest = unique_path(self.dest)
            if new_dest != self.dest:
                self.dest = new_dest
                self._log(f"重名处理：{self.dest.name}")
        self.block_size = self._choose_block()

        if not self.range_ok:
            self._done = []
            self._open_new()
            self._queue = deque()
            self.done_bytes = 0
            self._prepared = True
            self._log("服务器不支持 Range，使用单连接流式下载")
            return

        if has_state:
            self._load_state()
            if not self._done:
                self._open_new()
        else:
            self._done = []
            self._open_new()

        self._rebuild_queue()
        self.done_bytes = sum(s.size for s in self._done)
        self._prepared = True

    def _open_new(self) -> None:
        # 不预分配：Windows 上 truncate 到几 GB 会真去写零，慢到能当卡顿；
        # 稀疏写入由 seek 越界自动完成，未写区域读出来就是 0。
        self.part_path.parent.mkdir(parents=True, exist_ok=True)
        with open(self.part_path, "wb"):
            pass

    def _write_at(self, offset: int, data: bytes) -> None:
        with self._write_lock:
            self._fh.seek(offset)
            self._fh.write(data)

    def _load_state(self) -> None:
        try:
            data = json.loads(self.state_path.read_text("utf-8"))
        except Exception:  # noqa: BLE001
            self._done = []
            self._log("断点状态损坏，将重新下载")
            return
        if data.get("size") != self.size:
            self._done = []
            self._log("文件大小已变化，将重新下载")
            return
        if self.etag and data.get("etag") and data["etag"] != self.etag:
            self._done = []
            self._log("服务器文件已变化（ETag/Last-Modified 不一致），将重新下载")
            return
        self._done = [Segment(int(a), int(b)) for a, b in data.get("done", [])]

    def _rebuild_queue(self) -> None:
        """把未完成的区间重新切成段；一开始就切成至少 conns*2 段，
        所有连接立刻并行干活（否则队列里就 1 个整段，只会开 1 个 worker）。"""
        self._done.sort(key=lambda s: s.start)
        cursor = 0
        gaps: list[tuple[int, int]] = []
        for seg in self._done:
            if seg.start > cursor:
                gaps.append((cursor, seg.start - 1))
            cursor = max(cursor, seg.end + 1)
        if cursor < self.size:
            gaps.append((cursor, self.size - 1))
        self._queue = deque()
        target_parts = max(1, self.conns * 2)
        bs = max(1, self.block_size)
        for a, b in gaps:
            piece = max(bs, (self.size + target_parts - 1) // target_parts)
            pos = a
            while pos <= b:
                n = min(piece, b - pos + 1)
                if b - pos + 1 - n <= bs:
                    n = b - pos + 1
                self._queue.append(Segment(pos, pos + n - 1))
                pos += n

    def _save_state(self) -> None:
        payload = {
            "url": self.url,
            "size": self.size,
            "etag": self.etag,
            "done": [[s.start, s.end] for s in self._done],
        }
        tmp = self.state_path.with_name(self.state_path.name + ".tmp")
        tmp.write_text(json.dumps(payload), "utf-8")
        os.replace(tmp, self.state_path)

    # ---------- 完成区间记录 ----------
    def _mark_done(self, start: int, end: int) -> None:
        merged: list[Segment] = []
        cur = Segment(start, end)
        for seg in self._done:
            if seg.end + 1 < cur.start:
                merged.append(seg)
            elif cur.end + 1 < seg.start:
                merged.append(cur)
                cur = seg
            else:
                cur = Segment(min(cur.start, seg.start), max(cur.end, seg.end))
        merged.append(cur)
        self._done = merged
        self.done_bytes = sum(s.size for s in self._done)

    # ---------- 抓取 ----------
    async def _fetch(self, start: int, end: int, holder: dict) -> None:
        """流式读取一段并边收边写盘，进度实时可见；出错从断点位置重试。"""
        pos = start
        last: Optional[Exception] = None
        for attempt in range(self.retries):
            if self.paused:
                raise asyncio.CancelledError
            conn = holder.get("conn")
            if conn is None:
                conn = net.Conn(self.url, proxy=self.proxy, headers=self.headers)
                holder["conn"] = conn
            try:
                async for piece in conn.stream(pos, end):
                    if self.paused:
                        raise asyncio.CancelledError
                    if self.limiter:
                        await self.limiter.acquire(len(piece))
                    self._write_at(pos, piece)
                    self._mark_done(pos, pos + len(piece) - 1)
                    pos += len(piece)
                if pos > end:
                    return
                raise ConnectionError(f"分片不全：{pos - start}/{end - start + 1}")
            except asyncio.CancelledError:
                await conn.close()
                holder["conn"] = None
                raise
            except Exception as e:  # noqa: BLE001
                last = e
                await conn.close()
                holder["conn"] = None
                await asyncio.sleep(min(0.4 * (2**attempt), 6.0))
        if isinstance(last, ConnectionRefusedError) and self.proxy:
            raise DownloadError(f"代理 {self.proxy} 未运行或端口错误，请检查代理（{last}）")
        raise DownloadError(f"分片 {pos}-{end} 重试 {self.retries} 次仍失败：{last}")

    async def _next(self) -> Optional[Segment]:
        if self._queue:
            return self._queue.popleft()
        return None

    async def _worker(self) -> None:
        holder: dict = {"conn": None}
        try:
            while not self.paused:
                seg = await self._next()
                if seg is None:
                    break
                self._active += 1
                try:
                    start, end = seg.start, seg.end
                    while start <= end and not self.paused:
                        n = min(self.block_size, end - start + 1)
                        await self._fetch(start, start + n - 1, holder)
                        start += n
                        # 尾部分段再切分：队列空了、别人还在跑、自己还有大块剩余
                        remaining = end - start + 1
                        if (
                            not self._queue
                            and remaining > MIN_SPLIT
                            and (self._active > 1 or self.conns > 1)
                        ):
                            mid = start + remaining // 2
                            self._queue.append(Segment(mid, end))
                            end = mid - 1
                finally:
                    self._active -= 1
        finally:
            conn = holder.get("conn")
            if conn is not None:
                await conn.close()

    # ---------- 单连接流式下载（服务器不支持 Range 时） ----------
    async def _run_single(self) -> Path:
        if self.done_bytes and not self.paused and self.part_path.exists():
            fh = open(self.part_path, "r+b", buffering=0)
            fh.truncate(self.done_bytes)
            fh.close()
        self._fh = open(self.part_path, "wb", buffering=0)
        self._t0 = time.monotonic()
        self._history = [(self._t0, self.done_bytes)]
        writer = None
        last_cb = [0.0]

        def report() -> None:
            if not self.progress:
                return
            now = time.monotonic()
            self._history.append((now, self.done_bytes))
            while len(self._history) > 2 and now - self._history[0][0] > 3.0:
                self._history.pop(0)
            span = now - self._history[0][0]
            speed = (self.done_bytes - self._history[0][1]) / span if span > 0.05 else 0.0
            self.progress(self.done_bytes, self.size, speed)

        try:
            reader, writer, headers = await net.open_stream(
                self.url, proxy=self.proxy, headers=self.headers
            )
            cl = headers.get("content-length")
            if cl and cl.isdigit():
                self.size = int(cl)
            chunked = headers.get("transfer-encoding", "").lower() == "chunked"
            while not self.paused:
                if chunked:
                    line = await reader.readline()
                    if not line:
                        break
                    size_str = line.decode("latin-1").strip().split(";")[0]
                    if not size_str:
                        continue
                    n = int(size_str, 16)
                    if n == 0:
                        await reader.readline()
                        break
                    left = n
                    while left > 0 and not self.paused:
                        buf = await reader.read(min(left, 1024 * 1024))
                        if not buf:
                            raise ConnectionError("连接提前结束")
                        self._fh.write(buf)
                        self.done_bytes += len(buf)
                        left -= len(buf)
                        if self.limiter:
                            await self.limiter.acquire(len(buf))
                        now = time.monotonic()
                        if now - last_cb[0] >= 0.5:
                            last_cb[0] = now
                            report()
                    if not self.paused:
                        await reader.readexactly(2)
                else:
                    buf = await reader.read(1024 * 1024)
                    if not buf:
                        break
                    self._fh.write(buf)
                    self.done_bytes += len(buf)
                    if self.limiter:
                        await self.limiter.acquire(len(buf))
                    now = time.monotonic()
                    if now - last_cb[0] >= 0.5:
                        last_cb[0] = now
                        report()
        finally:
            if writer is not None:
                try:
                    writer.close()
                except Exception:  # noqa: BLE001
                    pass
            if self._fh is not None:
                try:
                    self._fh.close()
                except Exception:  # noqa: BLE001
                    pass
                self._fh = None
        if self.paused:
            raise asyncio.CancelledError
        if self.size and self.done_bytes != self.size:
            raise DownloadError(f"未完成：{self.done_bytes}/{self.size}")
        if not self.size:
            self.size = self.done_bytes
        path = self._finalize()
        if self.progress:
            self.progress(self.done_bytes, self.size, 0.0)
        return path

    # ---------- 校验/收尾 ----------
    def _verify(self, path: Path) -> None:
        raw = (self.checksum or "").strip().lower()
        if not raw:
            return
        if raw.startswith("sha256:"):
            raw = raw[7:].strip()
        if raw.startswith("md5:"):
            raw = raw[4:].strip()
        if len(raw) == 64:
            algo = hashlib.sha256
        elif len(raw) == 32:
            algo = hashlib.md5
        else:
            raise DownloadError("校验值必须是 64 位 SHA256 或 32 位 MD5")
        h = algo()
        with open(path, "rb") as f:
            for buf in iter(lambda: f.read(1024 * 1024), b""):
                h.update(buf)
        got = h.hexdigest()
        if got != raw:
            raise DownloadError(f"校验失败：期望 {raw}，实际 {got}")
        self._log(f"{algo().name.upper()} 校验通过")

    def _finalize(self) -> Path:
        self._verify(self.part_path)
        os.replace(self.part_path, self.dest)
        self.state_path.unlink(missing_ok=True)
        return self.dest

    # ---------- 主流程 ----------
    async def run(self) -> Path:
        if not self._prepared:
            await self.prepare()
        if not self.range_ok:
            return await self._run_single()
        if self.done_bytes >= self.size and self.part_path.exists():
            return self._finalize()

        self._fh = open(self.part_path, "r+b", buffering=0)
        self._t0 = time.monotonic()
        self._history = [(self._t0, self.done_bytes)]
        stop = asyncio.Event()

        async def ticker() -> None:
            last_save = 0.0
            while not stop.is_set():
                try:
                    await asyncio.wait_for(stop.wait(), timeout=0.5)
                    return
                except asyncio.TimeoutError:
                    pass
                now = time.monotonic()
                while len(self._history) > 2 and now - self._history[0][0] > 3.0:
                    self._history.pop(0)
                self._history.append((now, self.done_bytes))
                span = now - self._history[0][0]
                speed = (self.done_bytes - self._history[0][1]) / span if span > 0.05 else 0.0
                if self.progress:
                    self.progress(self.done_bytes, self.size, speed)
                if now - last_save >= STATE_EVERY:
                    self._save_state()
                    last_save = now

        tick_task = asyncio.create_task(ticker())
        workers: list[asyncio.Task] = []
        try:
            workers = [
                asyncio.create_task(self._worker())
                for _ in range(max(1, min(self.conns, len(self._queue))))
            ]
            await asyncio.gather(*workers)
        except BaseException:
            for w in workers:
                w.cancel()
            if workers:
                await asyncio.gather(*workers, return_exceptions=True)
            raise
        finally:
            stop.set()
            try:
                await asyncio.wait_for(tick_task, timeout=2.0)
            except Exception:  # noqa: BLE001
                tick_task.cancel()
            if self._fh is not None:
                self._fh.close()
                self._fh = None
            self._save_state()

        if self.done_bytes >= self.size:
            if self.progress:
                self.progress(self.done_bytes, self.size, 0.0)
            return self._finalize()
        if self.paused:
            raise asyncio.CancelledError
        raise DownloadError(f"未完成：{self.done_bytes}/{self.size}")

    def pause(self) -> None:
        self.paused = True


async def download(
    url: str,
    dest: Path,
    *,
    conns: int = 8,
    proxy: Optional[str] = None,
    headers: Optional[dict[str, str]] = None,
    progress: Optional[Progress] = None,
    log: Optional[Callable[[str], None]] = None,
    checksum: str = "",
    limiter: Optional[RateLimiter] = None,
) -> Path:
    task = Task(
        url=url,
        dest=Path(dest),
        conns=conns,
        proxy=proxy,
        headers=headers or {},
        progress=progress,
        log=log,
        checksum=checksum,
        limiter=limiter,
    )
    return await task.run()
