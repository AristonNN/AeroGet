"""Authenticated desktop acceptance, queue durability and pinned network settings."""

from unittest.mock import patch

from .core import proxy as routes
from .core import recovery
from .test_batch import Desktop, Files, contents


class HandoffTests(Desktop):
    def request(self, action, uid="a", index=0):
        return self.post("/handoff/" + action, {"url": self.urls[index], "ticket": uid * 32})

    def test_prepare_never_runs_without_start(self):
        self.assertEqual(self.request("start")[0], 400)
        self.assertEqual(self.request("prepare")[1]["status"], "accepted")
        self.assertEqual(self.request("prepare")[1]["status"], "accepted")
        self.assertEqual(self.request("prepare", index=1)[0], 400)
        self.win.do_start_all()
        self.assertFalse(self.win.items)
        self.assertEqual(self.request("discard")[1]["status"], "discarded")
        self.assertEqual(self.request("start")[0], 400)
        self.assertFalse(self.win.items)

    def test_commit_survives_restart_with_pinned_proxy(self):
        import threading
        from http.server import ThreadingHTTPServer
        from urllib.parse import urlsplit

        class OriginMustNotReceive(Files):
            def do_GET(req):
                req.server.requests.append(req.path)
                req.send_error(502, "fixture must go through the pinned proxy")

        class FixedProxy(Files):
            def do_GET(req):
                req.server.requests.append((req.path, req.headers.get("Range")))
                if req.path != req.server.expected_url:
                    req.send_error(502, "foreign target")
                    return
                req.path = urlsplit(req.path).path
                super().do_GET()

        self.server.requests = []
        self.server.RequestHandlerClass = OriginMustNotReceive
        proxy = ThreadingHTTPServer(("127.0.0.1", 0), FixedProxy)
        proxy.requests, proxy.expected_url = [], self.urls[0]
        self.addCleanup(proxy.server_close)
        self.addCleanup(proxy.shutdown)
        threading.Thread(target=proxy.serve_forever, kwargs={"poll_interval":.05}, daemon=True).start()
        addr = f"127.0.0.1:{proxy.server_port}"
        self.win.proxy_mode.setCurrentIndex(self.win.proxy_mode.findData("http"))
        self.win.e_proxy.setText(addr)
        self.assertEqual(self.request("prepare")[1]["status"], "accepted")
        self.assertEqual(proxy.requests, [(self.urls[0], "bytes=0-0")])
        self.assertFalse(self.win.items)

        self.win.proxy_mode.setCurrentIndex(self.win.proxy_mode.findData("direct"))
        self.win.close()
        self.open_window()
        self.assertFalse(self.win.items)
        self.assertEqual(self.post("/handoff/start", {"ticket": "a" * 32})[1]["status"], "started")
        it = self.win.items[0]
        self.assertEqual(it.proxy, "http://" + addr)
        self.wait(it.dest.is_file)
        self.assertEqual(it.dest.read_bytes(), contents("/file-0.zip"))
        self.assertTrue(any(rng != "bytes=0-0" for _, rng in proxy.requests))
        self.assertEqual(self.server.requests, [])
        self.assertEqual(self.post("/handoff/start", {"ticket": "a" * 32})[1]["status"], "started")
        self.assertEqual(len(self.win.items), 1)

    def test_replay_and_persist_failure(self):
        with patch.object(recovery, "store", side_effect=OSError("simulated disk failure")):
            self.assertEqual(self.request("prepare")[0], 500)
        self.assertFalse(self.win.items)
        self.assertEqual(self.request("prepare")[0], 200)
        with patch.object(self.win, "_save_queue", return_value=False):
            self.assertEqual(self.request("start")[0], 500)
            self.assertFalse(self.win.items)
        self.assertEqual(self.request("start")[0], 200)
        self.wait(lambda: self.win.items[0].status == "完成")
        self.assertEqual(self.win.items[0].dest.read_bytes(), contents("/file-0.zip"))
        self.win.close()
        self.open_window()
        self.assertEqual(self.request("start")[1]["status"], "started")
        self.assertEqual(len(self.win.items), 1)

    def test_invalid_ticket_and_token(self):
        self.assertEqual(self.post("/handoff/prepare", {"ticket": "../bad", "url": self.urls[0]})[0], 400)
        self.assertEqual(
            self.post("/handoff/prepare", {"ticket": "c" * 32, "url": self.urls[0]}, "bad")[0], 401
        )
        self.assertEqual(self.post("/handoff/prepare", {"ticket": "c" * 32, "url": "file:///test"})[0], 400)
        self.assertFalse(self.win.items)

    def test_legacy_right_click_and_duplicates(self):
        with patch.object(self.win, "_schedule"):
            data = dict(url=self.urls[1], page_url=self.base + "/", user_agent="test-only")
            self.assertTrue(self.post("/add", data)[1]["ok"])
            self.assertTrue(self.post("/add", data)[1]["duplicate"])
            self.assertEqual(
                self.win.items[0].headers, {"Referer": self.base + "/", "User-Agent": "test-only"}
            )
            self.assertEqual(self.win.enqueue_batch([data["url"]]), (0, 1))
            self.assertEqual(len(self.win.items), 1)

    def test_duplicate_start_reply_is_idempotent(self):
        with patch.object(self.win, "_schedule"):
            self.win.enqueue_batch(self.urls[:1])
            self.assertEqual(self.request("prepare")[0], 200)
            self.assertEqual(self.request("start")[0], 200)
            self.assertEqual(self.request("start")[0], 200)
            self.assertEqual(len(self.win.items), 1)
            self.win.do_pause_all()
            self.assertEqual(self.request("prepare", "b")[0], 400)
