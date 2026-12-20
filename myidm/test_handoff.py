"""Authenticated desktop acceptance, queue durability and pinned network settings."""

from unittest.mock import patch

from .core import proxy as routes
from .core import recovery
from .test_batch import Desktop, Files, contents


class HandoffTests(Desktop):
    def request(self, action, uid="a", index=0):
        return self.post(
            "/handoff/" + action,
            {"url": self.urls[index], "ticket": uid * 32, "expected": self.metadata(index)},
        )

    def test_prepare_never_runs_without_start(self):
        self.assertEqual(self.request("start")[0], 400)
        self.assertEqual(self.request("prepare")[1]["status"], "accepted")
        self.assertEqual(self.request("prepare")[1]["status"], "accepted")
        self.assertEqual(self.request("prepare", index=1)[0], 400)
        self.assertEqual(self.request("start")[0], 400)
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
        threading.Thread(target=proxy.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True).start()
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
        self.stage()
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
        self.stage()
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
            self.assertEqual(self.request("stage")[0], 409)
        self.win._schedule()
        self.wait(lambda: self.win.items[0].status == "完成")
        self.stage()
        self.assertEqual(self.request("start")[0], 200)
        self.assertEqual(self.request("start")[0], 200)
        self.assertEqual(len(self.win.items), 1)
        with patch.object(self.win, "_schedule"):
            self.win.enqueue_batch(self.urls[2:3])
            self.win.do_pause_all()
            self.assertEqual(self.request("prepare", "b", 2)[0], 400)

    def test_legacy_client_and_mismatch_preserve_edge(self):
        req = {"ticket": "c" * 32, "url": self.urls[0]}
        self.assertEqual(self.post("/handoff/prepare", req)[0], 400)
        for change in [dict(size=100), dict(mime="text/html", size=1)]:
            req["expected"] = {**self.metadata(), **change}
            self.assertEqual(self.post("/handoff/prepare", req)[0], 409)
        self.assertFalse(self.win.items)

    def test_discard_verified_and_recover_ready_after_restart(self):
        for uid in ("d", "e"):
            self.assertEqual(self.request("prepare", uid)[0], 200)
            self.stage(uid)
            self.assertFalse(self.win.items)
            self.assertFalse((self.root / "file-0.zip").exists())
            if uid == "d":
                self.assertEqual(self.request("discard", uid)[0], 200)
                self.assertFalse(list(self.root.rglob(".aeroget-*")))
        self.win.close()
        self.open_window()
        self.assertEqual(self.request("start", "e")[0], 200)
        self.assertEqual(self.win.items[0].dest.read_bytes(), contents("/file-0.zip"))

    def test_flclash_system_port_change_never_direct(self):
        import threading
        from http.server import ThreadingHTTPServer
        from urllib.parse import urlsplit

        class Relay(Files):
            def do_GET(req):
                req.server.seen.append(req.path)
                req.path = urlsplit(req.path).path
                super().do_GET()

        class Forbidden(Files):
            def do_GET(req):
                req.server.direct.append(req.path)
                req.send_error(502)

        self.server.direct = []
        self.server.RequestHandlerClass = Forbidden
        ports = []
        for _ in range(2):
            server = ThreadingHTTPServer(("127.0.0.1", 0), Relay)
            server.seen = []
            ports.append(server)
            self.addCleanup(server.server_close)
            self.addCleanup(server.shutdown)
            threading.Thread(
                target=server.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True
            ).start()

        def settings(i):
            return routes.WindowsSettings("127.0.0.1:" + str(ports[i].server_port))

        with patch.object(routes, "windows_settings", return_value=settings(0)) as get:
            self.win.proxy_mode.setCurrentIndex(self.win.proxy_mode.findData("system"))
            self.assertEqual(self.request("prepare")[0], 200)
            get.return_value = settings(1)
            self.stage()
            self.assertEqual(self.request("start")[0], 200)
            self.assertEqual(self.win.items[0].proxy, routes.SYSTEM)
            self.assertEqual(self.win.items[0].dest.read_bytes(), contents("/file-0.zip"))
            self.assertEqual(ports[0].seen, [self.urls[0]])
            self.assertIn(self.urls[0], ports[1].seen)
            self.assertEqual(self.server.direct, [])

    def test_system_temporarily_missing_while_staging(self):
        import threading
        from http.server import ThreadingHTTPServer
        from urllib.parse import urlsplit

        class Relay(Files):
            def do_GET(req):
                req.path = urlsplit(req.path).path
                req.server.hits += 1
                super().do_GET()

        server = ThreadingHTTPServer(("127.0.0.1", 0), Relay)
        server.hits = 0
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True).start()
        settings = routes.WindowsSettings(f"127.0.0.1:{server.server_port}")
        offline = threading.Event()

        def restarting():
            if not offline.is_set() and threading.current_thread() != threading.main_thread():
                offline.set()
                raise routes.Unavailable("FlClash restarting")
            return settings

        with patch.object(routes, "windows_settings", return_value=settings) as get:
            self.win.proxy_mode.setCurrentIndex(self.win.proxy_mode.findData("system"))
            self.assertEqual(self.request("prepare")[0], 200)
            get.side_effect = restarting
            self.stage()
            self.assertTrue(offline.is_set())
            self.assertGreaterEqual(server.hits, 3)
            self.assertEqual(self.request("start")[0], 200)
            self.assertEqual(self.win.items[0].dest.read_bytes(), contents("/file-0.zip"))

    def test_disguised_errors_and_real_json(self):
        part = self.root / "data.part"
        headers = {"content-type": "application/octet-stream"}
        part.write_bytes(b'{"error":"expired"}')
        for name in ["test.zip", "test.pdf", "test.exe"]:
            with self.assertRaises(recovery.PreserveError):
                recovery.check_download(part, self.root / name, headers)
        json_headers = {"content-type": "application/json"}
        recovery.check_type(json_headers, self.root / "test.json", self.base + "/test.json")
        recovery.check_download(part, self.root / "test.json", json_headers)
        part.write_bytes(b"PK\x03\x04" + b"A" * 700)
        with self.assertRaises(recovery.PreserveError):
            recovery.check_download(part, self.root / "test.zip", headers)
        with self.assertRaises(recovery.PreserveError):
            recovery.check_expected({"etag": '"B"'}, 12, dict(size=12, etag='"A"', mime="application/zip"))
        with self.assertRaises(recovery.PreserveError):
            recovery.check_expected(
                {"content-type": "application/pdf"}, 12, dict(size=12, mime="application/zip")
            )

    def test_publish_does_not_overwrite_new_local_file(self):
        self.assertEqual(self.request("prepare")[0], 200)
        self.stage()
        collision = self.root / "file-0.zip"
        collision.write_bytes(b"local")
        self.assertEqual(self.request("start")[0], 200)
        self.assertEqual(collision.read_bytes(), b"local")
        self.assertEqual(self.win.items[0].dest.read_bytes(), contents("/file-0.zip"))
