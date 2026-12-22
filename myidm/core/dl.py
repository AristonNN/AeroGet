"""分段并发下载（IDM 风格）：Range 请求 + 断点续传 + 尾部动态再切分。"""

from __future__ import annotations

import asyncio
import hashlib
import os
import re
import time
from bisect import bisect_left
from collections import deque
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Optional
from urllib.parse import unquote, urlsplit

from . import net
from . import proxy as routes
from . import recovery as rec

MIB = 1024 * 1024
BLOCK = 32 * MIB  # 单次 Range 上限，实际分配取决于余量和连接速度
MIN_SPLIT = MIB


Progress = Callable[[int, int, float], None]


class LanePool:
    """One desktop event loop shares a cap across direct and Edge range workers."""

    def __init__(self, limit=32):
        self.limit = limit
        self.slots = asyncio.Semaphore(limit)
        self.demand = {}

    def share(self, key):
        # Give short files their full, small demand before dividing the rest.
        available = self.limit
        pending = len(self.demand)
        for owner, demand in sorted(self.demand.items(), key=lambda v: v[1]):
            grant = min(demand, max(1, available // pending))
            if owner == key:
                return grant
            available -= grant
            pending -= 1
        return 1


class DownloadError(RuntimeError):
    pass


def _sparse(fh) -> bool:
    """Windows 分段写入跳过空洞补零。只对当前的 .part 句柄操作。"""
    if os.name != "nt":
        return False
    import ctypes
    import msvcrt

    try:
        handle = ctypes.c_void_p(msvcrt.get_osfhandle(fh.fileno()))
        flag = ctypes.c_ubyte(1)
        count = ctypes.c_ulong()
        # FSCTL_SET_SPARSE，文件系统不支持时照常进行普通写入。
        return bool(
            ctypes.windll.kernel32.DeviceIoControl(
                handle, 0x000900C4, ctypes.byref(flag), 1, None, 0, ctypes.byref(count), None
            )
        )
    except (OSError, AttributeError):
        return False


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


def choose_filename(headers: dict[str, str], final_url: str, original_url: str, current: Path) -> str:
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
        or dest.with_name(dest.name + ".idmstate.bak").exists()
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
class Lane:
    segment: Segment
    began: float
    offset: int
    shared: bool = False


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

    policy: rec.Policy = field(default_factory=rec.Policy)
    phase: Optional[Callable[[str], None]] = None
    budget: rec.SpaceBudget = field(default_factory=rec.SpaceBudget)
    expected: dict | None = None
    detect_media: Optional[Callable] = None
    fast_start: bool = False
    pool: LanePool | None = None
    _index: rec.BlockIndex = field(default_factory=rec.BlockIndex)
    _last_space: float = 0
    _verified: bool = False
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
    _fh: Optional[object] = None
    _seed: Optional[net.Conn] = None
    _origin: str = ""
    _route: routes.Route | None = field(default=None, init=False)
    _request_headers: dict = field(default_factory=dict)
    _response: dict = field(default_factory=dict)
    _lanes: dict[int, Lane] = field(default_factory=dict)
    _cap: int = 1
    _desired: int = 1
    _requests: int = 0
    _errors: int = 0
    _last_position: int = -1
    _last_saved: int = -1
    _snap: tuple = ()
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

    @property
    def connections(self) -> int:
        return self._active

    @property
    def lanes(self) -> tuple:
        # 只发布不可变快照，界面线程不会遍历正在修改的下载区间。
        return self._snap

    def _phase(self, status):
        if self.phase:
            self.phase(status)

    def _check_space(self):
        remaining = max(0, self.size - self.done_bytes)
        self._last_space = self.budget.check(id(self), self.dest.parent, remaining)

    async def _inspect(self, conn, size, ranges, headers, force=False):
        record, used_backup = rec.read_record(self.state_path)
        if not record:
            if force and self.part_path.exists():
                raise rec.PreserveError("缺少断点信息，无法确认原数据，已保留临时文件")
            return None
        if not self.part_path.is_file():
            raise rec.PreserveError("临时文件已移走或被删除，无法直接恢复")
        if used_backup:
            self._log("主断点不可用，已从上一次有效记录恢复")
        self._phase("恢复中")
        if record.get("streaming"):
            if force:
                raise rec.PreserveError("原下载不支持断点续传，请新建下载任务")
            if record.get("url") != self.url:
                raise rec.PreserveError("原任务不支持更换地址续传")
            self._log("原服务器不支持分段，本次将从头重新接收")
            return record
        tag = headers.get("etag") or headers.get("last-modified", "")
        self._index, bad = await rec.complete_io(
            rec.BlockIndex.load, self.part_path, record, lambda: self.paused
        )
        spans = self._index.spans()
        if bad:
            self._log(f"已定位 {bad} 个损坏或缺失的数据块，将仅补下载这些块和未完成部分")
        self._done = [Segment(a, b) for a, b in spans]
        self.done_bytes = sum(s.size for s in self._done)
        if record.get("done"):
            old_origin = record.get("final_origin")
            if old_origin and old_origin != list(rec.origin(conn.url)):
                record = {**record, "full_check": True}
            await rec.verify_source(conn, self.part_path, record, size, ranges, tag, self.url, spans, force)
        return record

    async def validate_remote(self):
        """Preview link changes and integrity checks without mutating any queue or file."""
        rec.origin(self.url)
        conn = net.Conn(self.url, proxy=self.proxy, headers=self.headers)
        try:
            size, ranges, headers = await conn.negotiate()
            rec.check_type(headers, self.dest, self.url)
            record = await self._inspect(conn, size, ranges, headers, True)
            return (
                size,
                self.done_bytes,
                sum(b - a + 1 for a, b in record["done"]) - self.done_bytes if record else 0,
            )
        finally:
            conn.discard()

    async def prepare(self):
        if self._prepared:
            return
        rec.origin(self.url)
        self._route = routes.Route(self.proxy)
        conn = net.Conn(self.url, proxy=self._route, headers=self.headers)
        try:
            prefix = 0
            if (self.fast_start and not _is_reserved(self.dest)
                    and not (self.limiter and self.limiter.rate)):
                prefix = min(MIB, self.expected["size"]) if self.expected else MIB
            size, ranges, headers = await conn.negotiate(prefix) if prefix else await conn.negotiate()
            if prefix and conn.prefix_length and _is_reserved(self.dest):
                # A competing job created a checkpoint while the request was in flight.
                conn.discard()
                size, ranges, headers = await conn.negotiate()
            rec.check_type(headers, self.dest, self.url)
            if self.detect_media and not self.expected and not self.part_path.exists() and not self.state_path.exists() and not rec.backup(self.state_path).exists():
                self.detect_media(headers, conn.url)
            if self.expected:
                rec.check_expected(headers,size,self.expected)
            if ranges and size <= 0:
                raise DownloadError("文件大小未知，不能安全分段")
            self._origin = conn.url
            self._request_headers = conn.headers.copy()
            self._response = headers
            self._last_position = self._last_saved = -1
            self._verified = False
            self.size = size
            self.range_ok = ranges
            self.etag = headers.get("etag") or headers.get("last-modified", "")
            self._done = []
            self.done_bytes = 0
            self._index = rec.BlockIndex()
            self.dest.parent.mkdir(parents=True, exist_ok=True)
            record = await self._inspect(conn, size, ranges, headers)
            if not record:
                original_dest = self.dest
                picked = self.dest.name if self.expected else choose_filename(headers, conn.url, self.url, self.dest)
                if (self.dest.suffix.lower() in rec.BINARY and picked
                        and Path(picked).suffix.lower() in {".json", ".html", ".htm", ".xhtml"}):
                    raise rec.PreserveError("服务器返回提示文件，未按下载内容保存", "链接失效")
                self.dest = unique_path(self.dest.with_name(picked or self.dest.name))
                if self.renamed and self.dest != original_dest:
                    self.renamed(self.dest)
            self._check_space()
            if not record:
                with self.part_path.open("xb"):
                    pass
            if ranges:
                self._rebuild_queue()
                if record:
                    self._log(f"已核实 {self.done_bytes / MIB:.2f} MiB 断点数据")
            else:
                self._log("服务器不支持 Range，本任务中断后将从头接收")
            self._prepared = True
            self._seed = conn
            self._phase("下载中")
        except BaseException:
            conn.discard()
            self.budget.release(id(self))
            raise

    def _write_at(self, offset, data):
        if offset != self._last_position:
            self._fh.seek(offset)
        self._last_position = -1
        if self._fh.write(data) != len(data):
            raise rec.LowSpace(len(data), 0)
        self._last_position = offset + len(data)
        self._index.record(offset, data)

    def _rebuild_queue(self) -> None:
        self._queue.clear()
        cursor = 0
        for seg in self._done:
            if cursor < seg.start:
                self._queue.append(Segment(cursor, seg.start - 1))
            cursor = seg.end + 1
        if cursor < self.size:
            self._queue.append(Segment(cursor, self.size - 1))

        todo = self.size - self.done_bytes
        self._cap = max(1, min(32, int(self.conns), (todo + 2 * MIB - 1) // (2 * MIB)))
        if self.limiter and self.limiter.rate:
            self._cap = min(self._cap, max(1, int(self.limiter.rate // (256 * 1024))))
        self._desired = min(self._cap, 8)
        # 首轮尽量均分，最后一段由取任务的协程按剩余量重新计算。
        self.block_size = max(1, min(BLOCK, (todo + self._desired - 1) // self._desired))
        self._log(f"分段下载 · 初始 {self._desired} 路 · 上限 {self._cap} 路")

    def _durable(self, fd, payload):
        # Flush data before publishing a snapshot. New writes beyond the snapshot are never claimed.
        if fd is not None and payload["done"]:
            os.fsync(fd)
        rec.store(self.state_path, payload, rotate=self.policy.backup)

    async def _save_state(self, streaming=False):
        if self._last_saved == self.done_bytes and not streaming:
            return
        saved = self.done_bytes
        payload = {
            "url": self.url,
            "size": self.size,
            "etag": self.etag,
            "final_origin": list(rec.origin(self._origin)),
            "done": [[s.start, s.end] for s in self._done],
            "blocks": self._index.snapshot(),
            "streaming": streaming,
        }
        fd = self._fh.fileno() if self._fh is not None else None
        if saved == self.size and saved and self.policy.verify and not self.paused:
            # At EOF workers no longer mutate .part. Verify while the OS flushes the file.
            self._phase("校验中")
            pair = asyncio.gather(
                rec.complete_io(self._durable, fd, payload),
                rec.complete_io(self._readback, payload),
                return_exceptions=True,
            )
            try:
                flush, check = await asyncio.shield(pair)
            except asyncio.CancelledError:
                await pair
                raise
            if isinstance(flush, BaseException):
                raise flush
            if isinstance(check, BaseException):
                raise check
            self._verified = True
        else:
            await rec.complete_io(self._durable, fd, payload)
        self._last_saved = saved

    def _mark_done(self, start: int, end: int) -> None:
        """写入所有权由 _claim 独占。只合并相邻项，不重复扫描全部历史。"""
        parts = self._done
        i = bisect_left(parts, start, key=lambda s: s.start)
        if (i and parts[i - 1].end >= start) or (i < len(parts) and parts[i].start <= end):
            raise DownloadError("检测到下载区间重叠")
        prev = i and parts[i - 1].end + 1 == start
        following = i < len(parts) and parts[i].start == end + 1
        if prev and following:
            parts[i - 1].end = parts.pop(i).end
        elif prev:
            parts[i - 1].end = end
        elif following:
            parts[i].start = start
        else:
            parts.insert(i, Segment(start, end))
        self.done_bytes += end - start + 1
        self.budget.update(id(self), self.size - self.done_bytes)

    def _claim(self, lane_id: int, speed: float) -> Optional[Segment]:
        """只有此处能交付区间，分配和收缩区间在同一事件循环内原子完成。"""
        if lane_id >= self._desired:
            return None
        if self._queue:
            gap = self._queue[0]
            size = self.block_size
            if speed:
                size = int(min(BLOCK, max(2 * MIB, speed * 3.0)))
            waiting = max(1, self._desired - len(self._lanes))
            if gap.size >= waiting * MIN_SPLIT:
                size = min(size, (gap.size + waiting - 1) // waiting)
            if gap.size <= size or (waiting == 1 and gap.size <= size + MIB // 4):
                return self._queue.popleft()
            out = Segment(gap.start, gap.start + size - 1)
            gap.start += size
            return out

        # 空闲连接只接管明显落后的区间。保留原连接前缀，后缀交给空闲连接。
        if self.limiter and self.limiter.rate:
            return None
        now = time.monotonic()
        for lane in sorted(self._lanes.values(), key=lambda x: -x.segment.size):
            seg = lane.segment
            elapsed = now - lane.began
            rate = (seg.start - lane.offset) / max(0.001, elapsed)
            if lane.shared or seg.size < MIN_SPLIT or elapsed < 0.35:
                continue
            if speed and (rate * 2.5 >= speed or seg.size < rate * 0.40):
                continue
            if not speed and seg.size < 4 * MIB:
                continue
            # 扩容时两条连接各承担一半，已有快速连接接管慢尾段时才缩短原段。
            keep = seg.size // 2
            if speed:
                keep = max(256 * 1024, min(keep, int(rate * 0.15)))
            out = Segment(seg.start + keep, seg.end)
            seg.end = out.start - 1
            lane.shared = True
            self._log(f"空闲连接接管尾段 {out.size / MIB:.1f} MiB")
            return out
        return None

    def _rescue(self, now, ceiling):
        """Split one persistent outlier before the fast lanes go idle."""
        if (self._queue or self._desired >= ceiling or self._errors
                or (self.limiter and self.limiter.rate)):
            return False
        samples = []
        for lane in self._lanes.values():
            age = now - lane.began
            if age >= .45:
                samples.append(((lane.segment.start - lane.offset) / age, lane))
        if len(samples) < 3:
            return False
        samples.sort(key=lambda pair: pair[0])
        rate, slow = samples[0]
        typical = samples[len(samples) // 2][0]
        seg = slow.segment
        if (slow.shared or seg.size < 2 * MIB or typical < 256 * 1024
                or rate * 2.5 >= typical or seg.size < typical * .35):
            return False
        keep = max(128 * 1024, min(seg.size // 3, int(rate * .18)))
        count = min(3, ceiling - self._desired, (seg.size - keep) // MIB)
        if not count:
            return False
        start, end = seg.start + keep, seg.end
        seg.end = start - 1
        slow.shared = True
        for i in range(count):
            n = (end - start + 1) // (count - i)
            self._queue.append(Segment(start, start + n - 1))
            start += n
        self._desired += count
        self._log(f"慢连接分流 · 新增 {count} 路")
        return True

    async def _pieces(self, conn, start, end):
        length = getattr(conn, "prefix_length", 0)
        if length:
            conn.prefix_length = 0
            if start != 0 or length > end + 1:
                conn.discard()
            else:
                self._route.check()
                async for data in net.read_stream(conn.reader, self._response, length):
                    yield data
                conn.finish_response(self._response)
                start = length
        if start <= end:
            async for data in conn.stream(start, end, total=self.size, validator=self.etag):
                yield data

    async def _fetch(self, lane: Lane, conn: net.Conn) -> None:
        seg = lane.segment
        for attempt in range(max(1, self.retries)):
            self._requests += 1
            end = seg.end
            try:
                async for piece in self._pieces(conn, seg.start, end):
                    if self.paused:
                        raise asyncio.CancelledError
                    if self.limiter and self.limiter.rate:
                        await self.limiter.acquire(len(piece))
                    # 在网络读取期间，尾部可能已让给其他连接。
                    if len(piece) > seg.size:
                        piece = memoryview(piece)[: seg.size]
                    if piece:
                        self._write_at(seg.start, piece)
                        self._mark_done(seg.start, seg.start + len(piece) - 1)
                        seg.start += len(piece)
                    if seg.start > seg.end and end != seg.end:
                        conn.discard()
                        return
                if not seg.size:
                    return
                raise ConnectionError("分段未接收完整")
            except (net.RangeError, DownloadError):
                raise
            except (OSError, net.HttpError, asyncio.IncompleteReadError) as exc:
                conn.discard()
                # 代理链路中断时交给现有恢复流程，重新探测并校验文件版本。
                if self.proxy or isinstance(exc, net.HttpError):
                    raise
                if isinstance(exc, OSError) and (
                    exc.errno in (13, 28) or getattr(exc, "winerror", None) in (32, 33, 112)
                ):
                    raise
                self._errors += 1
                if not seg.size:
                    return
                if attempt + 1 >= self.retries:
                    raise
                # 已失效的长连接可以直接重连，服务端限流时则退避。
                delay = (
                    0.05 if attempt == 0 and isinstance(exc, ConnectionError) else min(0.5 * 2**attempt, 6)
                )
                await asyncio.sleep(delay)

    async def _worker(self, lane_id: int) -> None:
        if self.pool is None:
            return await self._lane(lane_id)
        async with self.pool.slots:
            await self._lane(lane_id)

    async def _lane(self, lane_id: int) -> None:
        conn = self._seed
        self._seed = None
        if conn is None:
            conn = net.Conn(self._origin, proxy=self._route, headers=self._request_headers)
        speed = 0.0
        try:
            while not self.paused:
                seg = self._claim(lane_id, speed)
                if seg is None:
                    break
                lane = Lane(seg, time.monotonic(), seg.start)
                self._lanes[lane_id] = lane
                self._active = len(self._lanes)
                try:
                    await self._fetch(lane, conn)
                    speed = (seg.start - lane.offset) / max(0.001, time.monotonic() - lane.began)
                finally:
                    self._lanes.pop(lane_id, None)
                    self._active = len(self._lanes)
        finally:
            conn.discard()

    def _report(self) -> float:
        now = time.monotonic()
        self._history.append((now, self.done_bytes))
        while len(self._history) > 2 and now - self._history[0][0] > 2.0:
            self._history.pop(0)
        span = now - self._history[0][0]
        speed = (self.done_bytes - self._history[0][1]) / span if span > 0.05 else 0
        self._snap = tuple(
            (
                i + 1,
                lane.segment.start - lane.offset,
                lane.segment.end + 1 - lane.offset,
                (lane.segment.start - lane.offset) / max(0.01, now - lane.began),
            )
            for i, lane in sorted(self._lanes.items())
        )
        if self.progress:
            self.progress(self.done_bytes, self.size, speed)
        return speed

    async def _run_single(self) -> None:
        conn = self._seed
        self._active = 1
        last = 0.0
        try:
            await self._save_state(streaming=True)
            self._route.check()
            with open(self.part_path, "wb", buffering=0) as fh:
                async for data in net.read_stream(conn.reader, self._response):
                    if self.paused:
                        raise asyncio.CancelledError
                    if self.limiter and self.limiter.rate:
                        await self.limiter.acquire(len(data))
                    if fh.write(data) != len(data):
                        raise DownloadError("文件写入不完整")
                    self._index.record(self.done_bytes, data)
                    self.done_bytes += len(data)
                    self.budget.update(id(self), max(0, self.size - self.done_bytes))
                    if time.monotonic() - self._last_space >= 2:
                        self._check_space()
                    if time.monotonic() - last > 0.25:
                        last = time.monotonic()
                        self._report()
                await rec.complete_io(os.fsync, fh.fileno())
        finally:
            self._active = 0
        if self.size and self.size != self.done_bytes:
            raise DownloadError("文件接收不完整")
        self.size = self.done_bytes
        self._done = [Segment(0, self.size - 1)] if self.size else []

    # ---------- 校验/收尾 ----------
    def _readback(self, payload):
        _, bad = rec.BlockIndex.load(self.part_path, payload, lambda: self.paused)
        if bad:
            raise rec.PreserveError(f"{bad} 个分段写入校验失败，重试时将补下损坏区间", "校验失败")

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
                if self.paused:
                    raise asyncio.CancelledError
                h.update(buf)
        got = h.hexdigest()
        if got != raw:
            raise DownloadError(f"校验失败：期望 {raw}，实际 {got}")
        self._log(f"{algo().name.upper()} 校验通过")

    def _finalize(self) -> Path:
        part, state = self.part_path, self.state_path
        if self.dest.exists():
            self.dest = unique_path(self.dest)
            if self.renamed:
                self.renamed(self.dest)
        if os.name == "nt":
            os.rename(part, self.dest)
        else:
            os.link(part, self.dest)
            part.unlink()
        for marker in (state, rec.backup(state)):
            try:
                marker.unlink(missing_ok=True)
            except OSError as exc:
                self._log(f"已完成，无法清理断点记录：{exc}")
        return self.dest

    async def _parallel(self) -> None:
        self._fh = open(self.part_path, "r+b", buffering=0)
        # 普通文件写满后保留稀疏标记，取消标记可能触发整个文件的同步刷盘。
        # 可挂载的映像使用常规文件，避免影响之后的挂载。
        images = {".iso", ".img", ".vhd", ".vhdx", ".vdi", ".vmdk", ".wim", ".esd"}
        if self._desired > 1 and self.dest.suffix.lower() not in images:
            _sparse(self._fh)
        workers = {}
        last_save = last_tune = time.monotonic()
        last_speed = 0.0
        last_errors = 0
        last_tick = last_save

        def launch():
            for slot in range(self._desired):
                if slot not in workers:
                    workers[slot] = asyncio.create_task(self._worker(slot))

        try:
            if self.pool:
                self.pool.demand[id(self)] = self._cap
            await self._save_state()
            if self.pool:
                self._desired = min(self._desired, self.pool.share(id(self)))
                self.block_size = min(BLOCK, (self.size - self.done_bytes + self._desired - 1) // self._desired)
            launch()
            while workers:
                done, _ = await asyncio.wait(
                    workers.values(), timeout=0.25, return_when=asyncio.FIRST_COMPLETED
                )
                for slot, worker in list(workers.items()):
                    if worker in done:
                        worker.result()
                        workers.pop(slot)
                now = time.monotonic()
                if now - last_tick < 0.24 or not workers:
                    continue
                last_tick = now
                speed = self._report()
                ceiling = self.pool.share(id(self)) if self.pool else self._cap
                self._desired = min(self._desired, ceiling)
                if self._rescue(now, ceiling):
                    launch()
                    last_tune = now
                if now - self._last_space >= 2:
                    self._check_space()
                if now - last_save >= self.policy.interval and self.done_bytes < self.size:
                    await self._save_state()
                    last_save = now
                if now - last_tune >= 0.7 and not self.paused:
                    remaining = self.size - self.done_bytes
                    # 仅为还有充足工作量的任务增开连接，避免短任务结尾重复握手。
                    if self._errors > last_errors:
                        self._desired = max(1, self._desired // 2)
                    elif (
                        self._desired < ceiling
                        and len(workers) == self._desired
                        and remaining > max(self._desired * 4 * MIB, speed * 1.5)
                        and speed > 0
                        and speed >= last_speed * 0.95
                        and not (self.limiter and self.limiter.rate)
                    ):
                        self._desired = min(ceiling, self._desired + max(1, self._desired // 2))
                        launch()
                    last_errors, last_speed, last_tune = self._errors, speed, now
        finally:
            if self.pool:
                self.pool.demand.pop(id(self), None)
            for worker in workers.values():
                worker.cancel()
            if workers:
                await asyncio.gather(*workers.values(), return_exceptions=True)
            try:
                await self._save_state()
            finally:
                self._fh.close()
                self._fh = None
                self._snap = ()

    async def _transfer(self):
        operation = self._parallel if self.range_ok else self._run_single
        if self.proxy != routes.SYSTEM:
            await operation()
            return
        # 即使旧端口仍在传输或阻塞也能响应系统设置变化。
        transfer = asyncio.create_task(operation())
        try:
            while not transfer.done():
                done, _ = await asyncio.wait([transfer], timeout=1)
                if not done:
                    self._route.check()
            transfer.result()
        finally:
            if not transfer.done():
                transfer.cancel()
                # 必须等所有 worker 退出并且断点落盘，落盘异常优先报告。
                try:
                    await transfer
                except asyncio.CancelledError:
                    pass

    async def run(self) -> Path:
        try:
            if not self._prepared:
                await self.prepare()
            self._t0 = time.monotonic()
            self._history = [(self._t0, self.done_bytes)]
            if self.paused:
                raise asyncio.CancelledError
            if not self.range_ok or self.done_bytes < self.size:
                await self._transfer()
            if self.paused:
                raise asyncio.CancelledError
            if self.done_bytes != self.size or self.part_path.stat().st_size != self.size:
                raise DownloadError(f"文件未完成：{self.done_bytes}/{self.size}")
            if self.progress:
                self.progress(self.done_bytes, self.size, 0.0)
            if self._index.spans() != ([[0, self.size - 1]] if self.size else []):
                raise rec.PreserveError("仍有未完成区间，不能交付文件", "校验失败")
            if self.policy.verify or self.checksum:
                self._phase("校验中")
            if self.policy.verify and not self._verified:
                await rec.complete_io(self._readback, {"blocks": self._index.snapshot(), "size": self.size})
            if self.checksum:
                await rec.complete_io(self._verify, self.part_path)
            if self.paused:
                raise asyncio.CancelledError
            await rec.complete_io(rec.check_download, self.part_path, self.dest, self._response, self.expected)
            if self.paused:
                raise asyncio.CancelledError
            return self._finalize()
        finally:
            if self._seed is not None:
                self._seed.discard()
                self._seed = None
            self._prepared = False
            self.budget.release(id(self))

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
