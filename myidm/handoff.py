"""Two-phase Edge handoff. Network admission must precede irreversible browser cancellation."""

from __future__ import annotations

import asyncio
from concurrent.futures import InvalidStateError
from dataclasses import dataclass, field
import hashlib
import math
from pathlib import Path
import re
import socket
import ssl
import threading
import time

from PySide6.QtCore import QTimer

from . import batch
from .core import net
from .core import proxy as routes
from .core import recovery

PREFLIGHT_TIMEOUT = 2.2
REPLY_GRACE = 0.25
# Slots are process-wide and are not recycled until the actual worker has stopped.
# In particular, an OS resolver that will not cancel cannot create an unbounded backlog.
_MAX_PREFLIGHTS = 3
_SLOTS = threading.BoundedSemaphore(_MAX_PREFLIGHTS)
_PROOF = "anonymous-get-v1"
_QUEUED = "\u6392\u961f"
_DONE = "\u5b8c\u6210"
_CANCELED = "\u5df2\u53d6\u6d88"


def _error(message, code):
    return {"ok": False, "error": message, "status_code": code}


def _reply(ticket, status):
    return {"ok": True, "status": status, "ticket": ticket}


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
            if item.done == item.total and item.total > 0 and item.dest.is_file() and item.dest.stat().st_size == item.total:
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
            "url": url, "dest": str(item.dest), "conns": item.conns,
            "limit_kb": item.limit_kb, "proxy": proxy, "proxy_mode": routes.mode_of(proxy),
        }
    # A Task re-resolves the dynamic Windows route on launch; do not promise it
    # is identical to the preflight. Manual downloads retain their original behavior.
    if proxy == routes.SYSTEM or (proxy is not None and routes.parse(proxy).auth is not None):
        raise ValueError("automatic handoff requires direct or an anonymous fixed proxy")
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
            "text/html", "application/xhtml+xml",
        ):
            raise ValueError("expected a file but received a document")
        if not ranges:
            # negotiate() already verifies and consumes the requested byte for 206.
            # For ranged GETs answered with 200, confirm a real identity body byte.
            if headers.get("transfer-encoding") or conn.reader is None:
                raise ValueError("unverifiable response framing")
            await conn.reader.readexactly(1)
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
        self._revoke(ticket)
        req = self.active.get(ticket)
        if req is not None and self._detach(req):
            _settle(req.future, _error("handoff preflight discarded", 409))

    def close(self):
        for ticket in list(self.active):
            self.discard(ticket)

    def _expire(self, req):
        if self._detach(req):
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
            threading.Thread(target=self._probe, args=(req,), name="aeroget-handoff-preflight", daemon=True).start()
        except Exception:
            _SLOTS.release()
            self._detach(req)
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
                await preflight(req.url, req.proxy)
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
            failure = _error("desktop fixed proxy could not reach the source", 409)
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
            _settle(req.future, _error("handoff preflight expired", 408))
            return
        if failure is not None:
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
                self._revoke(req.ticket)
                _settle(req.future, _error("handoff preflight expired", 408))
        except ValueError as exc:
            _settle(req.future, _error(str(exc), 400))
        except Exception:
            _settle(req.future, _error("handoff staging could not be persisted", 500))


def receive(win, payload, item_type):
    action = payload["_operation"]
    ticket = _ticket(payload)
    path = _pending_path(win, ticket)
    folder = path.parent
    if action == "discard":
        win.handoff_gate.discard(ticket)
        path.unlink(missing_ok=True)
        return _reply(ticket, "discarded")
    if win._queue_read_error:
        raise ValueError("desktop queue is unavailable")
    if action != "start":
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
    related = _related_rows(win, row)
    equivalent_active = any(_ongoing(it) and _same_identity(it, row) for it in related)
    completed_match = _existing_completion(related, row)
    if not (equivalent_active or completed_match) and any(it.status != _DONE for it in related):
        # Edge may already be cancelled. Keep the staged attempt for recovery,
        # but never acknowledge a newly competing download of another identity.
        return _error("desktop has a conflicting task; verified handoff staging was retained", 409)
    if not (equivalent_active or completed_match):
        it = item_type(
            url=row["url"],
            dest=win._unique_for_items(Path(row["dest"])),
            proxy=routes.from_record(row),
            conns=row["conns"],
            limit_kb=row["limit_kb"],
            ticket=ticket,
        )
        win.items.append(it)
        if not win._save_queue():
            win.items.pop()
            raise OSError("desktop queue could not be saved; staging remains")
        win.table.insertRow(len(win.items) - 1)
        win._refresh_row(len(win.items) - 1)
        win._log(f"Edge handoff: {it.dest.name}")
        win._schedule()
    else:
        prior, _ = recovery.read_record(receipts, "items")
        tickets = [t for t in (prior or {}).get("tickets", []) if t != ticket][-255:] + [ticket]
        previous = (prior or {}).get("url_hashes", {})
        bindings = {t: previous[t] for t in tickets if isinstance(previous, dict) and t in previous}
        # Preserve retry identity without retaining another copy of a possibly signed URL.
        bindings[ticket] = hashlib.sha256(row["url"].encode("utf-8")).hexdigest()
        recovery.store(receipts, {"items": [], "tickets": tickets, "url_hashes": bindings}, "items", rotate=False)
    path.unlink(missing_ok=True)
    return _reply(ticket, "started")

