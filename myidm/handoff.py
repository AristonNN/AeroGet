"""Two-phase Edge handoff. Network admission must precede irreversible browser cancellation."""

from __future__ import annotations

import asyncio
import hashlib
import math
import os
import re
import socket
import ssl
import threading
import time
from concurrent.futures import InvalidStateError
from dataclasses import dataclass, field
from pathlib import Path

from PySide6.QtCore import QTimer

from . import batch
from .core import net, recovery
from .core import proxy as routes
from .core.dl import RateLimiter, Task, safe_filename

# Allow a cold CDN connection and its range probe to finish before releasing Edge.
# The extension's prepare timeout includes extra time for the local response.
PREFLIGHT_TIMEOUT = 15.0
REPLY_GRACE = 0.25
# Slots are process-wide and are not recycled until the actual worker has stopped.
# In particular, an OS resolver that will not cancel cannot create an unbounded backlog.
_MAX_PREFLIGHTS = 3
_SLOTS = threading.BoundedSemaphore(_MAX_PREFLIGHTS)
_PROOF = "verified-file-v2"
_QUEUED = "\u6392\u961f"
_DONE = "\u5b8c\u6210"
_CANCELED = "\u5df2\u53d6\u6d88"


def _error(message, code):
    return {"ok": False, "error": message, "status_code": code}


def _reply(ticket, status):
    return {"ok": True, "protocol": 2, "status": status, "ticket": ticket}


def _settle(future, result):
    try:
        future.set_result(result)
        return True
    except InvalidStateError:
        return False


def _ticket(payload):
    ticket = payload.get("ticket")
    if not isinstance(ticket, str) or not re.fullmatch("[0-9a-f]{32}", ticket):
        raise ValueError("invalid handoff ticket")
    return ticket


def prepare_deadline(payload):
    now = time.monotonic()
    received = payload.get("_received_at")
    if not isinstance(received, (int, float)) or not math.isfinite(received) or received > now:
        received = now
    return received + PREFLIGHT_TIMEOUT


def _pending_path(win, ticket):
    return win._queue_file().parent / "pending" / (ticket + ".json")


def _same_identity(item, record):
    return item.proxy == record["proxy"] and not item.headers and not item.checksum


def _ongoing(item):
    return item.status in recovery.ACTIVE + (_QUEUED,) or (
        item.status in recovery.WAITING and bool(item.retry_at)
    )


def _related_rows(win, record):
    return [it for it in win.items if batch.key(it.url) == record["url"] and it.status != _CANCELED]


def _same_identity_matches(win, record):
    in_queue = [it for it in _related_rows(win, record) if it.status != _DONE]
    eligible = [it for it in in_queue if _ongoing(it) and _same_identity(it, record)]
    if in_queue and not eligible:
        raise ValueError("existing desktop task does not have the same active route and identity")
    return eligible


def _existing_completion(rows, record):
    expected = set(record.get("match_paths", []))
    for item in rows:
        if item.status != _DONE or str(item.dest) not in expected or not _same_identity(item, record):
            continue
        try:
            if (
                item.done == item.total
                and item.total == record["expected"]["size"]
                and item.dest.is_file()
                and item.dest.stat().st_size == item.total
            ):
                return True
        except OSError:
            pass
    return False


def _snapshot(win, payload, ticket):
    if win._queue_read_error:
        raise ValueError("desktop queue is unavailable")
    url = batch.canonical(payload.get("url"))
    path = _pending_path(win, ticket)
    data, _ = recovery.read_record(path, "items")
    if data:
        record = dict(data["items"][0])
        if record["url"] != url:
            raise ValueError("handoff ticket already refers to a different URL")
        proxy = routes.from_record(record)
    else:
        proxy = win.selected_proxy()
        item = win._incoming(url, proxy)
        record = {
            "url": url,
            "dest": str(item.dest),
            "conns": item.conns,
            "limit_kb": item.limit_kb,
            "proxy": proxy,
            "proxy_mode": routes.mode_of(proxy),
        }
    # Use the same fail-closed Route as a normal desktop download. A system
    # port change triggers revalidation rather than a switch to direct.
    if proxy and proxy != routes.SYSTEM and routes.parse(proxy).auth is not None:
        raise ValueError("automatic handoff requires an anonymous proxy")
    incoming = payload.get("expected")
    if not isinstance(incoming, dict) or incoming.get("protocol") != 2:
        raise ValueError("自动接管需要 1.0.1 扩展")
    size, name, mime = incoming.get("size"), incoming.get("name"), incoming.get("mime", "")
    if type(size) != int or not 0 < size < 2**53 or not isinstance(name, str) or not isinstance(mime, str):
        raise ValueError("文件信息不完整")
    if (
        not name
        or safe_filename(name) != name
        or len(name) > 240
        or getattr(os.path, "isreserved", lambda _: False)(name)
    ):
        raise ValueError("文件名不可用")
    expected = {"size": size, "mime": mime.partition(";")[0].strip().lower(), "name": name}
    if data:
        if any(record["expected"].get(k) != v for k, v in expected.items()) or record.get("ready"):
            raise ValueError("交接信息已变化")
    else:
        record["dest"] = str(win._unique_for_items(Path(record["dest"]).with_name(name)))
        record["expected"] = expected
    if ticket in win.handoff_gate.jobs:
        raise ValueError("交接进行中")
    _same_identity_matches(win, record)
    return url, proxy, path, record


async def preflight(url, proxy):
    """Use the same anonymous request, origin behavior and TLS checks as Task."""
    conn = net.Conn(url, proxy=proxy)
    try:
        size, ranges, headers = await conn.negotiate()
        if size <= 0 or headers.get("content-encoding", "identity").lower() not in ("identity", ""):
            raise ValueError("unverifiable response length or encoding")
        if headers.get("content-type", "").split(";", 1)[0].strip().lower() in (
            "text/html",
            "application/xhtml+xml",
        ):
            raise ValueError("expected a file but received a document")
        if not ranges:
            # negotiate() already verifies and consumes the requested byte for 206.
            # For ranged GETs answered with 200, confirm a real identity body byte.
            if headers.get("transfer-encoding") or conn.reader is None:
                raise ValueError("unverifiable response framing")
            await conn.reader.readexactly(1)
        return size, headers
    finally:
        conn.discard()


@dataclass(eq=False)
class _Request:
    ticket: str
    url: str
    proxy: str | None
    path: Path
    record: dict
    future: object
    deadline: float
    stop: threading.Event = field(default_factory=threading.Event)
    timer: QTimer | None = None


class PrepareGate:
    """GUI owns admissions and records; dedicated, bounded daemon workers only probe."""

    def __init__(self, win):
        self.win = win
        self.active = {}
        self.revoked = {}
        self.jobs = {}
        self.ready_at = {}
        self.preview = {}

    def dispatch(self):
        # Pending browser tasks keep receiving status polls without consuming
        # a transfer slot. Start them in admission order as slots become free.
        if self.win._closing:
            return
        free = min(_MAX_PREFLIGHTS, self.win.sp_tasks.value() - self.win._running_desktop()) - self.running_count()
        for job in self.jobs.values():
            if free <= 0:
                break
            if job.future is None and not job.stopped:
                job.phase = "准备"
                job.future = self.win.runner.submit(job.run())
                free -= 1

    def running_count(self):
        return sum(j.future is not None and not j.future.done() for j in self.jobs.values())

    def drop_preview(self, ticket):
        if self.preview.pop(ticket, None) is not None:
            self.win._finish_edge(ticket)

    def tick(self):
        now = time.monotonic()
        for ticket, deadline in list(self.preview.items()):
            if now >= deadline:
                self.drop_preview(ticket)
        for ticket, job in list(self.jobs.items()):
            if now - job.heartbeat > 25:
                self.abort(ticket)
                try:
                    _pending_path(self.win, ticket).unlink(missing_ok=True)
                except OSError:
                    pass
        # A lost browser acknowledgement must not leave a permanent active row.
        # Keep its verified file and receipt for a later idempotent start.
        for ticket, since in list(self.ready_at.items()):
            if now - since > 120:
                self.ready_at.pop(ticket)
                self.win._finish_edge(ticket)
        self.dispatch()
        if any(it.status == "排队" for it in self.win.items):
            self.win._schedule()
        for i, item in enumerate(self.win.edge_rows, len(self.win.items)):
            job = self.jobs.get(item.ticket)
            if job:
                task = job.task
                item.task = task
                item.done = min(item.total, task.done_bytes if task else 0)
                item.status = "校验中" if job.future is not None and job.future.done() else job.phase
                item.speed = job.speed if item.status == "下载中" else 0.0
                self.win._refresh_row(i)

    def mark_ready(self, ticket):
        self.ready_at[ticket] = time.monotonic()
        for i, item in enumerate(self.win.edge_rows, len(self.win.items)):
            if item.ticket == ticket:
                item.status, item.done, item.speed, item.task = "校验中", item.total, 0.0, None
                item.media_note = "文件校验通过，正在等待 Edge 确认交接。"
                self.win._refresh_row(i)
                break

    def abort(self, ticket):
        job = self.jobs.pop(ticket, None)
        self.preview.pop(ticket, None)
        self.ready_at.pop(ticket, None)
        self.win._finish_edge(ticket)
        if job:
            job.stopped = True

            def stop():
                if job.running:
                    job.running.cancel()
                else:
                    _clean(job.row, ticket)

            self.win.runner.loop.call_soon_threadsafe(stop)

    def _revoke(self, ticket):
        now = time.monotonic()
        self.revoked = {t: expiry for t, expiry in self.revoked.items() if expiry > now}
        if len(self.revoked) >= 256:
            self.revoked.pop(next(iter(self.revoked)))
        self.revoked[ticket] = now + 90

    def _detach(self, req):
        if self.active.get(req.ticket) is not req:
            return False
        self.active.pop(req.ticket)
        req.stop.set()
        if req.timer is not None:
            req.timer.stop()
            req.timer.deleteLater()
            req.timer = None
        return True

    def discard(self, ticket):
        self.abort(ticket)
        self._revoke(ticket)
        req = self.active.get(ticket)
        if req is not None and self._detach(req):
            _settle(req.future, _error("handoff preflight discarded", 409))

    def close(self):
        for ticket in list(self.preview):
            self.drop_preview(ticket)
        for ticket in list(self.jobs):
            self.abort(ticket)
        for ticket in list(self.ready_at):
            self.abort(ticket)
        for ticket in list(self.active):
            self.discard(ticket)

    def _expire(self, req):
        if self._detach(req):
            self.drop_preview(req.ticket)
            self._revoke(req.ticket)
            _settle(req.future, _error("handoff preflight timed out", 408))

    def begin(self, payload, future, deadline):
        # A queued Qt signal must not get a fresh timer budget.
        remaining = deadline - time.monotonic()
        if remaining <= 0 or future.done():
            _settle(future, _error("handoff preflight timed out", 408))
            return
        try:
            ticket = _ticket(payload)
            if self.revoked.get(ticket, 0) > time.monotonic() or ticket in self.active:
                _settle(future, _error("handoff ticket is already pending or discarded", 409))
                return
            if any(it.ticket == ticket for it in self.win.items):
                _settle(future, _error("handoff ticket was already committed", 409))
                return
            url, proxy, path, record = _snapshot(self.win, payload, ticket)
        except (ValueError, TypeError, KeyError, IndexError) as exc:
            # No credentials or request headers leave the app with this error.
            _settle(future, _error(str(exc), 400))
            return
        if not _SLOTS.acquire(blocking=False):
            _settle(future, _error("handoff preflight capacity is busy", 503))
            return
        req = _Request(ticket, url, proxy, path, record, future, deadline)
        self.active[ticket] = req
        try:
            timer = req.timer = QTimer(self.win)
            timer.setSingleShot(True)
            timer.timeout.connect(lambda: self._expire(req))
            timer.start(max(1, math.ceil((deadline - time.monotonic()) * 1000)))
            if (payload["expected"].get("paused") is True and not _related_rows_active(self.win,record)
                    and not any(it.url == url for it in self.win.edge_rows)):
                self.preview[ticket] = deadline + 25
                self.win._show_edge(ticket, record)
            threading.Thread(
                target=self._probe, args=(req,), name="aeroget-handoff-preflight", daemon=True
            ).start()
        except Exception:
            _SLOTS.release()
            self._detach(req)
            self.drop_preview(ticket)
            _settle(future, _error("handoff preflight unavailable", 503))

    def _probe(self, req):
        async def run():
            loop = asyncio.get_running_loop()

            def check_deadline():
                if req.stop.is_set() or time.monotonic() >= req.deadline:
                    raise TimeoutError("handoff preflight expired")

            async def resolve(host, port, *, family=0, type=0, proto=0, flags=0):
                # This loop belongs only to this worker. Use the ordinary OS resolver
                # here rather than enqueueing work that outlives a cancelled asyncio
                # DNS Future and bypasses the process-wide admission bound.
                check_deadline()
                endpoint = socket.getaddrinfo(host, port, family, type, proto, flags)
                check_deadline()
                return endpoint

            loop.getaddrinfo = resolve
            check_deadline()
            async with asyncio.timeout(max(0, req.deadline - time.monotonic())):
                metadata = await preflight(req.url, req.proxy)
                check_deadline()
                size, headers = metadata
                expected = req.record["expected"]
                recovery.check_expected(headers, size, expected)
                recovery.check_type(headers, Path(req.record["dest"]), req.url)
                tag = headers.get("etag", "")
                if tag.startswith('"') and tag.endswith('"'):
                    expected["etag"] = tag
            check_deadline()

        failure = None
        try:
            asyncio.run(run())
        except TimeoutError:
            failure = _error("handoff preflight timed out", 408)
        except net.HttpError as exc:
            failure = _error(f"desktop cannot download source (HTTP {exc.status})", 409)
        except ssl.SSLError:
            failure = _error("desktop TLS verification or connection failed", 409)
        except socket.gaierror:
            failure = _error("desktop could not resolve the download host", 409)
        except routes.Unavailable:
            failure = _error("desktop proxy could not reach the source", 409)
        except Exception:
            failure = _error("desktop could not verify the download source", 409)
        finally:
            _SLOTS.release()
        try:
            self.win.bridge.handoff_preflight.emit(req, failure)
        except RuntimeError:
            # Window already disposed while the OS resolver was blocked.
            pass

    def finish(self, req, failure):
        if not self._detach(req):
            return
        if self.win._closing or req.future.done() or time.monotonic() >= req.deadline:
            self.drop_preview(req.ticket)
            _settle(req.future, _error("handoff preflight expired", 408))
            return
        if failure is not None:
            self.drop_preview(req.ticket)
            reason = {408:"预检超时",503:"预检繁忙"}.get(failure.get("status_code"),"无法核对文件或连接来源")
            self.win._log("Edge 保留原下载 · " + reason + " · " + req.record["expected"]["name"])
            _settle(req.future, failure)
            return
        try:
            if self.win._queue_read_error:
                raise ValueError("desktop queue is unavailable")
            record = dict(req.record, preflight=_PROOF)
            checked_matches = _same_identity_matches(self.win, record)
            record["match_paths"] = sorted({str(item.dest) for item in checked_matches})
            record["already_present"] = bool(checked_matches)
            Path(record["dest"]).parent.mkdir(parents=True, exist_ok=True)
            req.path.parent.mkdir(parents=True, exist_ok=True)
            recovery.store(req.path, {"items": [record]}, "items", rotate=False)
            if time.monotonic() >= req.deadline or not _settle(req.future, _reply(req.ticket, "accepted")):
                # No late result can authorize a start after Edge continued natively.
                req.path.unlink(missing_ok=True)
                self.drop_preview(req.ticket)
                self._revoke(req.ticket)
                _settle(req.future, _error("handoff preflight expired", 408))
        except ValueError as exc:
            self.drop_preview(req.ticket)
            _settle(req.future, _error(str(exc), 400))
        except Exception:
            self.drop_preview(req.ticket)
            _settle(req.future, _error("handoff staging could not be persisted", 500))


def _file(row, ticket):
    dest = Path(row["dest"])
    return dest.parent / (".aeroget-" + ticket) / ("verified" + dest.suffix)


def _clean(row, ticket):
    # Never remove the user's destination or other files in the folder.
    target = _file(row, ticket)
    for name in (target, *recovery.sidecars(target)):
        try:
            name.unlink(missing_ok=True)
        except OSError:
            pass
    try:
        target.parent.rmdir()
    except OSError:
        pass


def _save(path, row):
    recovery.store(path, {"items": [row]}, "items", rotate=False)


class Stage:
    def __init__(self, win, row, ticket):
        self.row = row
        self.ticket = ticket
        self.target = _file(row, ticket)
        self.heartbeat = time.monotonic()
        self.stopped = False
        self.task = self.running = None
        self.speed = 0.0
        self.phase = "排队"
        self.policy = win.policy
        self.budget = win.budget
        self.pool = win.lane_pool
        self.limiter = RateLimiter(row["limit_kb"] * 1024) if row["limit_kb"] else win.global_limiter
        self.future = None

    def _progress(self, done, size, speed):
        self.speed = speed

    def _phase(self, phase):
        self.phase = phase

    async def run(self):
        self.running = asyncio.current_task()
        try:
            for attempt in range(3):
                if self.stopped:
                    raise asyncio.CancelledError
                proxy = routes.from_record(self.row)
                self.speed, self.phase = 0.0, "准备"
                self.task = Task(
                    self.row["url"],
                    self.target,
                    proxy=proxy,
                    conns=self.row["conns"],
                    expected=self.row["expected"],
                    pool=self.pool, fast_start=True,
                    budget=self.budget,
                    policy=self.policy,
                    limiter=self.limiter,
                    retries=1,
                    progress=self._progress,
                    phase=self._phase,
                )
                try:
                    result = await self.task.run()
                    if result != self.target:
                        raise ValueError("临时文件名冲突")
                    return
                except (OSError, asyncio.IncompleteReadError) as exc:
                    status, delay = self.policy.decide(exc, proxy, attempt)
                    if status != "等待代理" or attempt == 2:
                        raise
                    self.phase = "重试中"
                    await asyncio.sleep(max(0.4, delay))
        finally:
            self.running = None
            if self.stopped:
                _clean(self.row, self.ticket)


def _stage(win, action, ticket, path, row):
    gate = win.handoff_gate
    if row.get("ready"):
        if row.get("duplicate"):
            if not _existing_completion(_related_rows(win, row), row):
                return _error("已有任务的文件不可用", 409)
        elif not _identical(_file(row, ticket), row):
            return _error("暂存文件已变化", 409)
        return _reply(ticket, "ready")
    job = gate.jobs.get(ticket)
    if not job:
        if action != "stage" or row.get("staging"):
            raise ValueError("暂存已中断")
        if len(gate.jobs) >= 100:
            return _error("接管队列已满", 503)
        # Do not let a second request start another copy for the same URL.
        if any(it.url == row["url"] and it.ticket != ticket for it in win.edge_rows):
            return _error("同一文件正在交接", 409)
        if row.get("already_present"):
            if not _existing_completion(_related_rows(win, row), row):
                return _error("已有下载尚未完成", 409)
            row.update(ready=True, duplicate=True)
            _save(path, row)
            return _reply(ticket, "ready")
        if _related_rows_active(win, row):
            return _error("已有相同任务", 409)
        dest = _file(row, ticket)
        dest.parent.mkdir(exist_ok=False)
        row["staging"] = True
        try:
            _save(path, row)
            job = gate.jobs[ticket] = Stage(win, row, ticket)
            if gate.preview.pop(ticket, None) is None:
                win._show_edge(ticket, row)
            gate.dispatch()
        except Exception:
            if ticket in gate.jobs:
                gate.abort(ticket)
            else:
                _clean(row, ticket)
            raise
        win._log(f"Edge 暂停等待校验 · {row['expected']['name']}")
    job.heartbeat = time.monotonic()
    if job.future is None:
        return dict(_reply(ticket,"staging"), done=0, waiting=True)
    if not job.future.done():
        return dict(_reply(ticket, "staging"), done=job.task.done_bytes if job.task else 0)
    gate.jobs.pop(ticket, None)
    try:
        job.future.result()
        if _related_rows_active(win, row):
            raise ValueError("出现同名任务")
        stat = job.target.stat()
        if stat.st_size != row["expected"]["size"]:
            raise ValueError("文件长度发生变化")
        row.update(ready=True, file_id=[stat.st_dev, stat.st_ino, stat.st_size, stat.st_mtime_ns])
        _save(path, row)
        gate.mark_ready(ticket)
        return _reply(ticket, "ready")
    except Exception as exc:
        gate.abort(ticket)
        win._log(f"Edge 交接未完成，退回浏览器 · {type(exc).__name__}")
        _clean(row, ticket)
        path.unlink(missing_ok=True)
        return _error("下载或校验失败，请保留原生下载", 409)


def _related_rows_active(win, row):
    return any(it.status != _DONE for it in _related_rows(win, row))


def _identical(candidate, row):
    stat = candidate.stat()
    return [stat.st_dev, stat.st_ino, stat.st_size, stat.st_mtime_ns] == row["file_id"]


def _publish(win, path, row, ticket):
    source = _file(row, ticket)
    dest = Path(row.get("publishing") or row["dest"])
    if source.exists():
        if not _identical(source, row):
            raise ValueError("暂存文件已变化")
        dest = win._unique_for_items(dest)
        row["publishing"] = str(dest)
        _save(path, row)
        if os.name == "nt":
            os.rename(source, dest)
        else:
            os.link(source, dest)
            source.unlink()
    elif not row.get("publishing") or not _identical(dest, row):
        raise ValueError("交接文件无法确认")
    _clean(row, ticket)
    return dest


def receive(win, payload, item_type):
    action = payload["_operation"]
    ticket = _ticket(payload)
    path = _pending_path(win, ticket)
    folder = path.parent
    if action == "discard":
        if path.exists():
            data, _ = recovery.read_record(path, "items")
            old = data["items"][0]
            if old.get("publishing"):
                return _error("文件已交付，不能撤销", 409)
            if ticket not in win.handoff_gate.jobs and old.get("staging"):
                _clean(old, ticket)
        win.handoff_gate.discard(ticket)
        path.unlink(missing_ok=True)
        return _reply(ticket, "discarded")
    if win._queue_read_error:
        raise ValueError("desktop queue is unavailable")
    if action not in ("start", "stage", "status"):
        raise ValueError("handoff was not accepted")
    # The shipped extension sends only the high-entropy ticket on start.
    # If a client *does* send a URL, require its canonical identity to match.
    supplied = batch.canonical(payload["url"]) if "url" in payload else None
    committed = next((it for it in win.items if it.ticket == ticket), None)
    if committed is not None:
        if supplied is not None and supplied != batch.key(committed.url):
            raise ValueError("handoff URL does not match its ticket")
        path.unlink(missing_ok=True)
        return _reply(ticket, "started")
    data, _ = recovery.read_record(path, "items")
    # Duplicates have no new queue row to carry their idempotency key.
    receipts = folder.parent / "edge-duplicates.json"
    if not data:
        prior, _ = recovery.read_record(receipts, "items")
        bindings = (prior or {}).get("url_hashes", {})
        expected = bindings.get(ticket) if isinstance(bindings, dict) else None
        if isinstance(expected, str) and re.fullmatch("[0-9a-f]{64}", expected):
            if supplied is not None and hashlib.sha256(supplied.encode("utf-8")).hexdigest() != expected:
                raise ValueError("handoff URL does not match its ticket")
            return _reply(ticket, "started")
        raise ValueError("handoff was not accepted")
    row = data["items"][0]
    if row.get("preflight") != _PROOF or (supplied is not None and supplied != row["url"]):
        raise ValueError("handoff has no matching desktop preflight")
    if action != "start":
        return _stage(win, action, ticket, path, row)
    if _related_rows_active(win, row):
        return _error("仍有同地址任务，请稍后重试", 409)
    if not row.get("ready"):
        raise ValueError("文件尚未校验，不能提交")
    if row.get("duplicate"):
        if not _existing_completion(_related_rows(win, row), row):
            return _error("原任务未完成，保留交接", 409)
    else:
        dest = _publish(win, path, row, ticket)
        it = item_type(
            url=row["url"],
            dest=dest,
            proxy=routes.from_record(row),
            conns=row["conns"],
            limit_kb=row["limit_kb"],
            ticket=ticket,
            status=_DONE,
            total=row["expected"]["size"],
            done=row["expected"]["size"],
        )
        win.items.append(it)
        if not win._save_queue():
            win.items.pop()
            raise OSError("队列写入失败，保留交接记录")
        win.handoff_gate.ready_at.pop(ticket, None)
        win._finish_edge(ticket, it)
        win._log(f"Edge 下载校验通过 · {dest.name}")
    if row.get("duplicate"):
        prior, _ = recovery.read_record(receipts, "items")
        tickets = [t for t in (prior or {}).get("tickets", []) if t != ticket][-255:] + [ticket]
        previous = (prior or {}).get("url_hashes", {})
        bindings = {t: previous[t] for t in tickets if isinstance(previous, dict) and t in previous}
        # Preserve retry identity without retaining another copy of a possibly signed URL.
        bindings[ticket] = hashlib.sha256(row["url"].encode("utf-8")).hexdigest()
        recovery.store(
            receipts, {"items": [], "tickets": tickets, "url_hashes": bindings}, "items", rotate=False
        )
    path.unlink(missing_ok=True)
    return _reply(ticket, "started")
