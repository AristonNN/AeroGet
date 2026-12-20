"""分段并发下载（IDM 风格）：Range 请求 + 断点续传 + 尾部动态再切分。"""

from __future__ import annotations

import asyncio
import hashlib
import json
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

MIB = 1024 * 1024
BLOCK = 32 * MIB  # 单次 Range 上限，实际分配取决于余量和连接速度
MIN_SPLIT = MIB
STATE_EVERY = 1.0

Progress = Callable[[int, int, float], None]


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

    async def prepare(self) -> None:
        if self._prepared:
            return
        conn = net.Conn(self.url, proxy=self.proxy, headers=self.headers)
        try:
            size, ranges, headers = await conn.negotiate()
            self._origin = conn.url
            self._request_headers = conn.headers.copy()
            self._response = headers
            self._prepare_file(size, ranges, headers, conn.url)
            self._seed = conn
        except BaseException:
            conn.discard()
            raise

    def _prepare_file(self, size, range_ok, headers, final_url) -> None:
        self._last_position = self._last_saved = -1
        if size <= 0 and range_ok:
            raise DownloadError("服务器没有返回文件大小，无法分段下载")
        self.size = size
        self.range_ok = range_ok
        self.etag = headers.get("etag", "") or headers.get("last-modified", "")
        self.dest.parent.mkdir(parents=True, exist_ok=True)

        original_dest = self.dest
        has_state = self.part_path.exists() and self.state_path.exists()
        if not has_state:
            picked = choose_filename(headers, final_url, self.url, self.dest)
            if picked and picked != self.dest.name:
                new_dest = unique_path(self.dest.with_name(picked))
                self.dest = new_dest
                self._log(f"使用服务器文件名：{new_dest.name}")
            new_dest = unique_path(self.dest)
            if new_dest != self.dest:
                self.dest = new_dest
                self._log(f"重名处理：{self.dest.name}")
        if self.renamed is not None and self.dest != original_dest:
            self.renamed(self.dest)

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

        self.done_bytes = sum(s.size for s in self._done)
        self._rebuild_queue()
        self._prepared = True

    def _open_new(self) -> None:
        # 先建立空文件，正式写入时按文件系统能力启用稀疏写入。
        self.part_path.parent.mkdir(parents=True, exist_ok=True)
        with open(self.part_path, "wb"):
            pass

    def _write_at(self, offset: int, data: bytes) -> None:
        # 所有协程在同一个下载事件循环中运行，seek 和 write 中间没有 await。
        if offset != self._last_position:
            self._fh.seek(offset)
        self._last_position = -1
        if self._fh.write(data) != len(data):
            raise DownloadError("文件写入不完整，请检查剩余磁盘空间")
        self._last_position = offset + len(data)

    def _load_state(self) -> None:
        try:
            data = json.loads(self.state_path.read_text("utf-8"))
        except Exception:  # noqa: BLE001
            self._done = []
            self._log("断点状态损坏，将重新下载")
            return
        if not isinstance(data, dict) or data.get("size") != self.size:
            self._done = []
            self._log("文件大小已变化，将重新下载")
            return
        if self.etag and data.get("etag") and data["etag"] != self.etag:
            self._done = []
            self._log("服务器文件已变化（ETag/Last-Modified 不一致），将重新下载")
            return
        try:
            spans = sorted((int(a), int(b)) for a, b in data.get("done", []))
            actual = self.part_path.stat().st_size
            limit = min(self.size, actual)
            if (
                actual > self.size
                or any(a < 0 or b < a or b >= limit for a, b in spans)
                or any(b >= c for (_, b), (c, _) in zip(spans, spans[1:]))
            ):
                raise ValueError("区间超出文件范围")
            self._done = [Segment(a, b) for a, b in spans]
        except (ValueError, TypeError):
            self._done = []
            self._log("断点区间不正确，将重新下载")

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

    def _save_state(self) -> None:
        if self._last_saved == self.done_bytes:
            return
        payload = {
            "url": self.url,
            "size": self.size,
            "etag": self.etag,
            "done": [[s.start, s.end] for s in self._done],
        }
        tmp = self.state_path.with_name(self.state_path.name + ".tmp")
        tmp.write_text(json.dumps(payload), "utf-8")
        os.replace(tmp, self.state_path)
        self._last_saved = self.done_bytes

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
            if lane.shared or seg.size < MIN_SPLIT or elapsed < 0.09:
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

    async def _fetch(self, lane: Lane, conn: net.Conn) -> None:
        seg = lane.segment
        for attempt in range(max(1, self.retries)):
            self._requests += 1
            end = seg.end
            try:
                async for piece in conn.stream(seg.start, end, total=self.size, validator=self.etag):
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
                if isinstance(exc, net.HttpError) and exc.status not in (408, 429, 500, 502, 503, 504):
                    raise
                if isinstance(exc, OSError) and exc.errno in (13, 28):
                    raise
                self._errors += 1
                if not seg.size:
                    return
                if attempt + 1 >= self.retries:
                    raise DownloadError(f"分段下载失败，已尝试 {attempt + 1} 次：{exc}") from exc
                # 已失效的长连接可以直接重连，服务端限流时则退避。
                delay = (
                    0.05 if attempt == 0 and isinstance(exc, ConnectionError) else min(0.5 * 2**attempt, 6)
                )
                await asyncio.sleep(delay)

    async def _worker(self, lane_id: int) -> None:
        conn = self._seed
        self._seed = None
        if conn is None:
            conn = net.Conn(self._origin, proxy=self.proxy, headers=self._request_headers)
        speed = 0.0
        try:
            while not self.paused:
                seg = self._claim(lane_id, speed)
                if seg is None and speed and self._lanes and not self._queue:
                    # 局域网/高速线路可能在首个速度采样前就已有空闲连接。
                    # 只为明显掉队且仍有大段数据的连接稍作等待。
                    now = time.monotonic()
                    for other in self._lanes.values():
                        age = now - other.began
                        if (
                            age < 0.09
                            and not other.shared
                            and other.segment.size >= MIN_SPLIT
                            and (other.segment.start - other.offset) < speed * age * 0.4
                        ):
                            await asyncio.sleep(0.095 - age)
                            seg = self._claim(lane_id, speed)
                            break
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
            with open(self.part_path, "wb") as fh:
                async for data in net.read_stream(conn.reader, self._response):
                    if self.paused:
                        raise asyncio.CancelledError
                    if self.limiter and self.limiter.rate:
                        await self.limiter.acquire(len(data))
                    if fh.write(data) != len(data):
                        raise DownloadError("文件写入不完整")
                    self.done_bytes += len(data)
                    if time.monotonic() - last > 0.25:
                        last = time.monotonic()
                        self._report()
        finally:
            self._active = 0
        if self.size and self.size != self.done_bytes:
            raise DownloadError("文件接收不完整")
        self.size = self.done_bytes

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
        part, state = self.part_path, self.state_path
        if self.dest.exists():
            self.dest = unique_path(self.dest)
            if self.renamed:
                self.renamed(self.dest)
        os.replace(part, self.dest)
        state.unlink(missing_ok=True)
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
            self._save_state()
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
                if now - last_save >= STATE_EVERY:
                    self._save_state()
                    last_save = now
                if now - last_tune >= 0.7 and not self.paused:
                    remaining = self.size - self.done_bytes
                    # 仅为还有充足工作量的任务增开连接，避免短任务结尾重复握手。
                    if self._errors > last_errors:
                        self._desired = max(1, self._desired // 2)
                    elif (
                        self._desired < self._cap
                        and len(workers) == self._desired
                        and remaining > max(self._desired * 4 * MIB, speed * 1.5)
                        and speed > 0
                        and speed >= last_speed * 0.95
                        and not (self.limiter and self.limiter.rate)
                    ):
                        self._desired = min(self._cap, self._desired + max(1, self._desired // 2))
                        launch()
                    last_errors, last_speed, last_tune = self._errors, speed, now
        finally:
            for worker in workers.values():
                worker.cancel()
            if workers:
                await asyncio.gather(*workers.values(), return_exceptions=True)
            self._fh.close()
            self._fh = None
            self._save_state()
            self._snap = ()

    async def run(self) -> Path:
        try:
            if not self._prepared:
                await self.prepare()
            self._t0 = time.monotonic()
            self._history = [(self._t0, self.done_bytes)]
            if self.paused:
                raise asyncio.CancelledError
            if not self.range_ok:
                await self._run_single()
            elif self.done_bytes < self.size:
                await self._parallel()
            if self.paused:
                raise asyncio.CancelledError
            if self.done_bytes != self.size or self.part_path.stat().st_size != self.size:
                raise DownloadError(f"文件未完成：{self.done_bytes}/{self.size}")
            if self.progress:
                self.progress(self.done_bytes, self.size, 0.0)
            if self.checksum:
                await asyncio.to_thread(self._verify, self.part_path)
            if self.paused:
                raise asyncio.CancelledError
            return self._finalize()
        finally:
            if self._seed is not None:
                self._seed.discard()
                self._seed = None
            self._prepared = False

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
