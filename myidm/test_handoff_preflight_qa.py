"""Authenticated loopback checks around the asynchronous handoff gate."""

import asyncio
import threading
from unittest.mock import patch

from . import handoff
from .core import proxy as routes
from .core import recovery
from .test_batch import Desktop


class PreflightGateQA(Desktop):
    def request(self, action, uid="a"):
        payload = {"ticket": uid * 32}
        if action == "prepare":
            payload["url"] = self.urls[0]
            payload["expected"] = self.metadata()
        return self.post("/handoff/" + action, payload)

    def pending(self, uid="a"):
        return self.win._queue_file().parent / "pending" / (uid * 32 + ".json")

    def test_unavailable_system_route_declines(self):
        with patch.object(
            routes, "windows_settings", side_effect=routes.Unavailable("Windows 系统代理未启用")
        ):
            self.win.proxy_mode.setCurrentIndex(self.win.proxy_mode.findData("system"))
            status, body = self.request("prepare")
            self.assertEqual(status, 409, body)
            self.assertFalse(body.get("ok"))
        self.assertFalse(self.win.items)
        self.assertFalse(self.pending().exists())

    def test_same_url_new_alien_identity_after_prepare_never_receives_started(self):
        self.assertEqual(self.request("prepare")[1]["status"], "accepted")
        self.assertTrue(self.pending().is_file())
        with patch.object(self.win, "_schedule") as schedule:
            code, reply = self.post(
                "/add",
                {
                    "url": self.urls[0],
                    "page_url": self.base + "/local-fixture",
                    "user_agent": "isolated-other-item",
                },
            )
            self.assertEqual(code, 200, reply)
            self.assertEqual(len(self.win.items), 1)
            other = self.win.items[0]
            self.assertEqual(other.headers.get("User-Agent"), "isolated-other-item")
            calls = schedule.call_count
            code, reply = self.request("start")
            self.assertEqual(code, 409, reply)
            self.assertIsNot(reply.get("ok"), True)
            self.assertNotEqual(reply.get("status"), "started")
            self.assertEqual(self.win.items, [other])
            self.assertEqual(schedule.call_count, calls)
            self.assertFalse(other.dest.exists())
        self.assertTrue(self.pending().is_file(), "resolved preflight should remain for safe retry")
        record, _ = recovery.read_record(self.pending(), "items")
        self.assertEqual(record["items"][0]["url"], self.urls[0])

    def test_timeout_no_late_worker_success_can_stage_or_start(self):
        attempted = threading.Event()

        async def slow_success(_url, _proxy):
            attempted.set()
            try:
                await asyncio.sleep(8)
            except asyncio.CancelledError:
                # Model an asynchronous operation that reports success at its
                # expiry anyway; the expired authorization must be ignored.
                return

        with (
            patch.object(handoff, "PREFLIGHT_TIMEOUT", 0.3),
            patch.object(handoff, "preflight", slow_success),
        ):
            code, body = self.request("prepare")
            self.assertEqual(code, 408, body)
            self.assertTrue(attempted.is_set())
            self.assertIsNot(body.get("ok"), True)
            self.assertEqual(self.request("start")[0], 400)
        self.assertFalse(self.pending().exists())
        self.assertFalse(self.win.items)

    def test_legacy_receipt_without_preflight_cannot_start(self):
        marker = self.pending()
        marker.parent.mkdir(parents=True, exist_ok=True)
        recovery.store(
            marker,
            {
                "items": [
                    {
                        "url": self.urls[0],
                        "dest": str(self.root / "legacy.zip"),
                        "conns": 1,
                        "limit_kb": 0,
                        "proxy": None,
                        "proxy_mode": "direct",
                    }
                ]
            },
            "items",
            rotate=False,
        )
        self.assertEqual(self.request("start")[0], 400)
        self.assertTrue(marker.is_file())
        self.assertFalse(self.win.items)

    def test_wrong_explicit_url_cannot_replace_a_ticket_preflight(self):
        self.assertEqual(self.request("prepare")[1]["status"], "accepted")
        code, body = self.post("/handoff/start", {"url": self.urls[1], "ticket": "a" * 32})
        self.assertEqual(code, 400, body)
        self.assertFalse(self.win.items)
        self.assertTrue(self.pending().is_file())
