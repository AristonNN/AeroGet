"""Two-phase Edge handoff. Staging files are never scanned by the scheduler."""

from __future__ import annotations

import re
from pathlib import Path

from . import batch
from .core import proxy as routes
from .core import recovery


def receive(win, payload, item_type):
    action = payload["_operation"]
    ticket = payload.get("ticket")
    if not isinstance(ticket, str) or not re.fullmatch("[0-9a-f]{32}", ticket):
        raise ValueError("无效的交接编号")
    if win._queue_read_error:
        raise ValueError("队列异常，暂不接管")
    folder = win._queue_file().parent / "pending"
    path = folder / (ticket + ".json")

    def reply(status):
        return dict(ok=True, status=status, ticket=ticket)

    if action == "discard":
        path.unlink(missing_ok=True)
        return reply("discarded")
    if any(it.ticket == ticket for it in win.items):
        path.unlink(missing_ok=True)
        return reply("started")
    data, _ = recovery.read_record(path, "items")
    # Duplicates have no new queue row to carry their idempotency key.
    receipts = folder.parent / "edge-duplicates.json"
    if not data and action == "start":
        prior, _ = recovery.read_record(receipts, "items")
        if prior and ticket in prior.get("tickets", []):
            return reply("started")
    if action == "prepare":
        url = batch.canonical(payload.get("url"))
        if data:
            if data["items"][0]["url"] != url:
                raise ValueError("交接编号与链接不一致")
        else:
            proxy = win.selected_proxy()
            item = win._incoming(url, proxy)
            item.dest.parent.mkdir(parents=True, exist_ok=True)
            matches = [
                it for it in win.items if batch.key(it.url) == url and it.status not in ("完成", "已取消")
            ]
            if matches and not any(
                it.status in recovery.ACTIVE + recovery.WAITING + ("排队",) for it in matches
            ):
                raise ValueError("已有任务处于暂停或异常状态，保留 Edge 下载")
            record = dict(
                already_present=bool(matches),
                url=url,
                dest=str(item.dest),
                conns=item.conns,
                limit_kb=item.limit_kb,
                proxy=proxy,
                proxy_mode=routes.mode_of(proxy),
            )
            folder.mkdir(parents=True, exist_ok=True)
            recovery.store(path, {"items": [record]}, "items", rotate=False)
        return reply("accepted")
    if action != "start" or not data:
        raise ValueError("尚未确认接收")
    row = data["items"][0]
    if not row.get("already_present") and row["url"] not in win._existing():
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
            raise OSError("写入队列失败，暂存任务已保留")
        win.table.insertRow(len(win.items) - 1)
        win._refresh_row(len(win.items) - 1)
        win._log(f"Edge 已交接 · {it.dest.name}")
        win._schedule()
    else:
        prior, _ = recovery.read_record(receipts, "items")
        tickets = (prior or {}).get("tickets", [])
        recovery.store(receipts, {"items": [], "tickets": tickets[-255:] + [ticket]}, "items", rotate=False)
    path.unlink(missing_ok=True)
    return reply("started")
