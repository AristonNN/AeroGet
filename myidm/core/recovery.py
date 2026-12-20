"""Durable JSON snapshots, verified ranges and retry decisions for AeroGet."""

from __future__ import annotations

import asyncio
import errno
import hashlib
import json
import os
import shutil
import socket
import ssl
import tempfile
import time
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlsplit

from . import net
from .proxy import ConfigurationError

MIB = 1 << 20
WINDOW = 8 * MIB
WAITING = ("等待网络", "等待代理", "等待服务", "磁盘不足", "文件占用", "自动重试")
ACTIVE = ("准备", "恢复中", "下载中", "校验中", "重试中")
ISSUES = ("失败", "已取消", "链接失效", "文件变化", "校验失败", "断点异常", "需要处理")


class PreserveError(RuntimeError):
    def __init__(self, text, status="断点异常"):
        super().__init__(text)
        self.status = status


class LowSpace(OSError):
    def __init__(self, needed, free):
        super().__init__(errno.ENOSPC, f"还需 {needed / MIB:.1f} MiB，可用 {free / MIB:.1f} MiB")


def backup(p):
    return p.with_name(p.name + ".bak")


def sidecars(dest):
    part = dest.with_name(dest.name + ".part")
    state = dest.with_name(dest.name + ".idmstate")
    return part, state, backup(state)


def encode(obj):
    return json.dumps(obj, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf8")


def decode(raw, key):
    obj = json.loads(raw.decode("utf-8-sig"))
    if not isinstance(obj, dict) or not isinstance(obj.get(key), list):
        raise ValueError("记录结构损坏")
    if "version" in obj or "sha256" in obj:
        digest = obj.pop("sha256", None)
        if obj.get("version") != 5 or digest != hashlib.sha256(encode(obj)).hexdigest():
            raise ValueError("记录校验未通过")
    if key == "items":
        for row in obj[key]:
            if not (
                isinstance(row, dict)
                and isinstance(row.get("url"), str)
                and isinstance(row.get("dest"), str)
                and row["dest"]
            ):
                raise ValueError("任务记录无效")
    else:
        if type(obj.get("size")) is not int or obj["size"] < 0:
            raise ValueError("文件长度无效")
        last = -1
        for a, b in obj["done"]:
            if type(a) is not int or type(b) is not int or not last < a <= b < obj["size"]:
                raise ValueError("区间不合法")
            last = b
        if obj.get("version") == 5:
            if not isinstance(obj.get("blocks"), list):
                raise ValueError("缺少校验信息")
            spans = []
            for a, b, h in obj["blocks"]:
                if (
                    type(a) is not int
                    or type(b) is not int
                    or a < 0
                    or b < a
                    or b >= obj["size"]
                    or not isinstance(h, str)
                    or len(h) != 64
                ):
                    raise ValueError("校验块无效")
                if spans and spans[-1][1] >= a:
                    raise ValueError("校验块重叠")
                if spans and spans[-1][1] + 1 == a:
                    spans[-1][1] = b
                else:
                    spans.append([a, b])
            if spans != obj["done"]:
                raise ValueError("完成范围与校验记录不符")
    return obj


def read_record(path, key="done"):
    for f in (path, backup(path)):
        try:
            return decode(f.read_bytes(), key), f != path
        except (FileNotFoundError, ValueError, TypeError, KeyError, OverflowError):
            pass
    if path.exists() or backup(path).exists():
        raise PreserveError("记录和备份均无法验证，原文件已保留")
    return None, False


def _commit(p, raw):
    fd, temp = tempfile.mkstemp(prefix=p.name + ".", suffix=".tmp", dir=p.parent)
    try:
        with os.fdopen(fd, "wb") as out:
            out.write(raw)
            out.flush()
            os.fsync(out.fileno())
        os.replace(temp, p)
    finally:
        Path(temp).unlink(missing_ok=True)


def store(path, data, key="done", rotate=True):
    """Only rotate the last known-good generation. Never move a damaged primary over a backup."""
    obj = {**data, "version": 5}
    obj["sha256"] = hashlib.sha256(encode(obj)).hexdigest()
    raw = encode(obj)
    decode(raw, key)
    if rotate:
        try:
            prior = path.read_bytes()
            decode(prior, key)
        except (FileNotFoundError, ValueError, TypeError, KeyError, OverflowError):
            if not backup(path).exists():
                _commit(backup(path), raw)
        else:
            _commit(backup(path), prior)
    _commit(path, raw)


async def complete_io(fn, *args):
    """A cancellation must not close or relocate a file still used by a worker thread."""
    op = asyncio.create_task(asyncio.to_thread(fn, *args))
    try:
        return await asyncio.shield(op)
    except asyncio.CancelledError:
        await op
        raise


class BlockIndex:
    """Hash bytes as they are written. An open hash belongs to a contiguous file interval."""

    def __init__(self):
        self.closed = []
        self.open = {}

    def record(self, start, data):
        base, h = self.open.pop(start, (start, None))
        if h is None:
            h = hashlib.sha256()
        h.update(data)
        end = start + len(data)
        if end - base >= WINDOW:
            self.closed.append((base, end - 1, h.hexdigest()))
        else:
            self.open[end] = (base, h)

    def snapshot(self):
        return sorted(
            self.closed + [(start, end - 1, h.hexdigest()) for end, (start, h) in self.open.items()]
        )

    @classmethod
    def load(cls, part, record, stopped=lambda: False):
        index = cls()
        saved = record.get("blocks")
        if saved is None:
            saved = (
                (i, min(b, i + WINDOW - 1), None)
                for a, b in record["done"]
                for i in range(a, b + 1, WINDOW)
            )
        damaged = 0
        with part.open("rb") as f:
            if os.fstat(f.fileno()).st_size > record["size"]:
                raise PreserveError("临时文件比原记录大，已停止续传")
            for a, b, old in saved:
                if stopped():
                    raise asyncio.CancelledError
                f.seek(a)
                actual = hashlib.sha256()
                left = b - a + 1
                while left:
                    buf = f.read(min(MIB, left))
                    if not buf:
                        break
                    actual.update(buf)
                    left -= len(buf)
                digest = actual.hexdigest()
                if left or (old and old != digest):
                    damaged += 1
                else:
                    index.closed.append((a, b, digest))
        return index, damaged

    def spans(self):
        out = []
        for a, b, _ in self.snapshot():
            if out and out[-1][1] + 1 == a:
                out[-1][1] = b
            else:
                out.append([a, b])
        return out


def origin(url):
    p = urlsplit(url)
    if p.scheme not in ("http", "https") or not p.hostname or p.username or p.password:
        raise ValueError("请输入有效的 HTTP 或 HTTPS 地址")
    return p.scheme, p.hostname, p.port or (443 if p.scheme == "https" else 80)


def check_type(headers, dest, original):
    mime = headers.get("content-type", "").lower().partition(";")[0].strip()
    if is_json(mime) and (
        dest.suffix.lower() in BINARY or Path(urlsplit(original).path).suffix.lower() in BINARY
    ):
        raise PreserveError("服务器返回 JSON，和所需文件格式不符，已停止下载", "链接失效")
    if mime in ("text/html", "application/xhtml+xml") and not any(
        p.lower().endswith((".html", ".htm", ".xhtml")) for p in (dest.name, urlsplit(original).path)
    ):
        raise PreserveError("返回了网页，可能需要登录或更新直链。未覆盖原文件。", "链接失效")
    if headers.get("content-encoding", "identity").lower() not in ("identity", ""):
        raise PreserveError("服务器返回了压缩编码，无法校验文件偏移", "文件变化")


async def verify_source(conn, part, record, size, ranges, tag, url, spans, force=False):
    if record["size"] != size or not ranges:
        raise PreserveError("文件大小变化或服务器不支持续传，已保留原数据", "文件变化")
    old = record.get("etag", "")
    changed = url != record.get("url", url)
    if old and tag and old != tag:
        raise PreserveError("文件版本标识变化，不能拼接到原文件", "文件变化")
    strong = bool(old and tag == old and old.startswith('"') and old.endswith('"'))
    if not spans:
        return
    if strong and not changed and not force and not record.get("full_check"):
        return
    # Same strong validator on the same origin: check three independent samples.
    # Across origins or without a reliable validator, compare every previously saved byte.
    sample = strong and not record.get("full_check") and origin(record.get("url") or url) == origin(url)
    if sample:
        regions = []
        for j, k in [(0, 0), (len(spans) // 2, 1), (-1, 2)]:
            a, b = spans[j]
            n = min(32768, b - a + 1)
            pos = a + (b - a + 1 - n) * k // 2
            regions.append((pos, pos + n - 1))
        regions = sorted(set(regions))
    else:
        regions = spans
    with part.open("rb") as f:
        for a, b in regions:
            f.seek(a)
            async for buf in conn.stream(a, b, total=size, validator=tag):
                if f.read(len(buf)) != buf:
                    raise PreserveError("已下载内容与服务器不一致，已保留原数据", "文件变化")


class SpaceBudget:
    """Only the download event loop updates the per-volume reservations."""

    def __init__(self):
        self.entries = {}

    def update(self, key, remaining):
        if key in self.entries:
            device, _ = self.entries[key]
            self.entries[key] = (device, remaining)

    def check(self, key, folder, remaining, now=None):
        now = time.monotonic() if now is None else now
        dev = folder.stat().st_dev
        free = shutil.disk_usage(folder).free
        other = sum(n for k, (d, n) in self.entries.items() if d == dev and k != key)
        needed = remaining + other + MIB
        if free < needed:
            raise LowSpace(needed, free)
        self.entries[key] = (dev, remaining)
        return now

    def release(self, key):
        self.entries.pop(key, None)


@dataclass
class Policy:
    network: bool = True
    proxy: bool = True
    disk: bool = True
    limit: int = 0
    ceiling: int = 60
    interval: int = 2
    auto_crash: bool = True
    auto_open: bool = False
    backup: bool = True
    verify: bool = True

    def decide(self, exc, proxy, attempt):
        if isinstance(exc, ConfigurationError):
            return "需要处理", None
        if isinstance(exc, PreserveError):
            return exc.status, None
        if isinstance(exc, net.RangeError):
            return "文件变化", None
        if isinstance(exc, net.HttpError):
            if exc.status in (401, 403, 404, 410):
                return "链接失效", None
            if exc.status not in (408, 429, 500, 502, 503, 504):
                return "失败", None
            status = "等待服务"
        elif isinstance(exc, ssl.SSLCertVerificationError):
            return "需要处理", None
        elif isinstance(exc, OSError) and (
            exc.errno == errno.ENOSPC or getattr(exc, "winerror", 0) in (39, 112)
        ):
            return "磁盘不足", max(5, min(self.ceiling, 20)) if self.disk else None
        elif isinstance(exc, OSError) and getattr(exc, "winerror", 0) in (32, 33):
            return "文件占用", min(10, self.ceiling) if self.disk and attempt < 10 else None
        elif isinstance(
            exc, (ConnectionError, TimeoutError, socket.gaierror, asyncio.IncompleteReadError, ssl.SSLError)
        ) or (
            isinstance(exc, OSError)
            and (
                exc.errno in (errno.ENETUNREACH, errno.EHOSTUNREACH, errno.ENETDOWN, errno.ECONNRESET)
                or getattr(exc, "winerror", 0)
                in (10050, 10051, 10052, 10053, 10054, 10060, 10061, 10065, 11001)
            )
        ):
            status = "等待代理" if proxy else "等待网络"
        else:
            return "失败", None
        if not self.network or (proxy and not self.proxy) or (self.limit and attempt >= self.limit):
            return "失败", None
        schedule = (0, 2, 5, 10, 20, 40, 60)
        delay = min(self.ceiling, schedule[min(attempt, 6)])
        if status == "等待服务":
            delay = max(2, delay, getattr(exc, "retry_after", 0))
        return status, delay


def copy_partial(source: Path, dest: Path):
    """Stage an unfinished task in another folder; caller commits queue before removing originals."""
    if source == dest or dest.exists() or any(p.exists() for p in sidecars(dest)):
        raise FileExistsError("目标文件或断点已存在，请选其他位置")
    old = sidecars(source)
    new = sidecars(dest)
    copied = []
    try:
        for a, b in zip(old, new):
            if not a.exists():
                continue
            if a.is_symlink() or not a.is_file():
                raise PreserveError("临时文件类型不支持迁移")
            digest = hashlib.sha256()
            with a.open("rb") as f, b.open("xb") as g:
                copied.append(b)
                for piece in iter(lambda: f.read(MIB), b""):
                    g.write(piece)
                    digest.update(piece)
                g.flush()
                os.fsync(g.fileno())
            with b.open("rb") as f:
                if hashlib.file_digest(f, "sha256").digest() != digest.digest():
                    raise PreserveError("新位置的文件校验失败")
        return [a for a, b in zip(old, new) if b in copied]
    except BaseException:
        for b in copied:
            b.unlink(missing_ok=True)
        raise


from .file_types import expanded_extensions
BINARY = frozenset("."+ext for ext in expanded_extensions()) | frozenset(
    ".zip .7z .rar .iso .exe .msi .pdf .mp4 .webm .bin .gz .tar .xz .docx .pptx .xlsx .apk .dmg .img .mp3 .mov .avi .mkv".split()
)
GENERIC = {
    "",
    "application/octet-stream",
    "application/x-download",
    "binary/octet-stream",
    "application/force-download",
}


def is_json(mime):
    return mime in ("text/json", "application/json") or mime.endswith("+json")


def check_expected(headers, size, expected):
    mime = headers.get("content-type", "").partition(";")[0].strip().lower()
    kind = expected["mime"]
    if size != expected["size"] or size <= 0:
        raise PreserveError("桌面端与 Edge 文件大小不一致", "文件变化")
    if mime in ("text/html", "application/xhtml+xml") or (is_json(mime) and not is_json(kind)):
        raise PreserveError("服务器返回了网页或 JSON 提示", "链接失效")
    if expected.get("etag") and headers.get("etag") != expected["etag"]:
        raise PreserveError("预检后文件版本变化", "文件变化")
    if headers.get("content-encoding", "identity").lower() not in ("identity", ""):
        raise PreserveError("无法比对经过压缩的文件", "文件变化")
    if mime not in GENERIC and kind not in GENERIC and mime != kind:
        archives = {"application/zip", "application/x-zip-compressed", "application/x-zip"}
        if not ({kind, mime} <= archives):
            raise PreserveError("桌面端与 Edge 文件类型不一致", "文件变化")


def check_download(part, dest, headers, expected=None):
    """Check the actual bytes before the final rename, including resumed downloads."""
    import zipfile

    ext = dest.suffix.lower()
    mime = headers.get("content-type", "").partition(";")[0].strip().lower()
    if expected:
        check_expected(headers, part.stat().st_size, expected)
    if ext in BINARY or expected:
        with part.open("rb") as source:
            start = source.read(4096)
        lead = start.removeprefix(b"\xef\xbb\xbf").lstrip().lower()
        if (ext in BINARY or (expected and not is_json(expected["mime"]) and ext != ".json")) and (
            lead.startswith((b"<!doctype html", b"<html"))
            or (lead.startswith((b"{", b"[")) and part.stat().st_size <= 1048576 and _json_document(part))
        ):
            raise PreserveError("下载内容为错误提示或网页，未生成成品", "校验失败")
        if (
            ext == ".zip"
            or (
                expected
                and expected["mime"]
                in {"application/zip", "application/x-zip-compressed", "application/x-zip"}
            )
            or mime in {"application/zip", "application/x-zip-compressed", "application/x-zip"}
        ):
            try:
                with zipfile.ZipFile(part) as archive:
                    archive.infolist()
            except (zipfile.BadZipFile, EOFError, NotImplementedError, ValueError, OverflowError) as exc:
                raise PreserveError("ZIP 文件目录无效，未生成成品", "校验失败") from exc
        if expected and ext == ".pdf" and b"%PDF-" not in start[:1024]:
            raise PreserveError("PDF 文件头无效", "校验失败")


def _json_document(path):
    try:
        return isinstance(json.loads(path.read_bytes()), (dict, list))
    except (ValueError, RecursionError):
        return False

