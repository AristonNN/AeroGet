"""Qt queue integration, simulated Windows settings, disposable loopback endpoints."""

import hashlib
import os
import re
import tempfile
import threading
import time
import unittest
from concurrent.futures import Future
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest.mock import patch

from PySide6.QtWidgets import QApplication

from . import ui
from .core import proxy as p
from .core import recovery

DATA = bytes(range(251)) * 18001


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, *args):
        pass

    def handle(self):
        try:
            super().handle()
        except OSError:
            pass

    def do_GET(self):
        srv = self.server
        srv.requests.append((self.path, self.headers["Range"]))
        if srv.action == "offline":
            self.close_connection = True
            return
        a, b = map(int, re.search(r"bytes=(\d+)-(\d+)", self.headers["Range"]).groups())
        self.send_response(206)
        self.send_header("Content-Length", str(b - a + 1))
        self.send_header("Content-Range", f"bytes {a}-{b}/{len(DATA)}")
        self.send_header("ETag", '"test"')
        self.end_headers()
        for offset in range(a, b + 1, 65536):
            if srv.action == "offline":
                self.close_connection = True
                break
            self.wfile.write(DATA[offset : min(b + 1, offset + 65536)])
            if srv.action == "slow":
                time.sleep(0.03)


class ProxyWindow(unittest.TestCase):
    def server(self, action):
        srv = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        srv.requests = []
        srv.action = action
        threading.Thread(target=srv.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True).start()
        self.addCleanup(srv.server_close)
        self.addCleanup(srv.shutdown)
        return srv

    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.dict(os.environ, APPDATA=str(self.root), QT_QPA_PLATFORM="offscreen"))
        self.app = QApplication.instance() or QApplication([])
        self.origin = self.server("ok")
        self.first = self.server("slow")
        self.second = self.server("ok")
        self.url = f"http://127.0.0.1:{self.origin.server_port}/sample.bin"
        self.active = self.first

        def settings():
            if self.active is None:
                raise p.Unavailable("系统代理未启用")
            return p.WindowsSettings(f"127.0.0.1:{self.active.server_port}")

        self.enterContext(patch.object(p, "windows_settings", settings))
        self.enterContext(
            patch.object(
                ui, "load_or_create_api_config", return_value=dict(token="test-only-token", port=0)
            )
        )
        self.window()
        self.addCleanup(lambda: self.win.close())

    def window(self):
        self.win = ui.MainWindow()
        self.win.show()
        self.win.e_dir.setText(str(self.root))
        self.win.sp_conns.setValue(1)
        self.win.e_checksum.setText(hashlib.sha256(DATA).hexdigest())
        self.assertTrue(self.win._queue_file().is_relative_to(self.root))

    def choose(self, mode):
        combo = self.win.proxy_mode
        combo.setCurrentIndex(combo.findData(mode))

    def wait(self, what):
        until = time.monotonic() + 12
        while not what():
            self.app.processEvents()
            if time.monotonic() > until:
                self.fail([(it.status, it.error, it.done) for it in self.win.items])
            time.sleep(0.012)

    def add(self):
        self.win.e_url.setText(self.url)
        self.win.do_add()
        return self.win.items[-1]

    def complete(self, it):
        self.wait(lambda: it.status == "完成")
        self.assertEqual(it.dest.read_bytes(), DATA)
        self.assertFalse(self.origin.requests)
        self.assertFalse(it.dest.with_name("sample.bin.idmstate").exists())

    def test_node_drop_same_port(self):
        self.choose("system")
        it = self.add()
        self.wait(lambda: it.done > 0)
        self.first.action = "offline"
        self.wait(lambda: it.status == "等待代理" and it.attempt >= 2)
        self.assertIn("代理", it.error)
        self.assertGreater(it.done, 0)
        self.first.action = "ok"
        self.complete(it)
        self.assertTrue(
            any(
                offer.startswith("bytes=") and not offer.startswith("bytes=0-")
                for _, offer in self.first.requests
            )
        )
        self.assertFalse(self.second.requests)

    def test_disable_resume_new_port(self):
        self.choose("system")
        self.assertIn("跟随系统代理", self.win.bottom_note.text())
        it = self.add()
        self.choose("direct")
        self.wait(lambda: it.done > 0)
        self.active = None
        self.wait(lambda: it.status == "等待代理" and "未启用" in it.error)
        self.assertGreater(it.done, 0)
        saved, _ = recovery.read_record(self.win._queue_file(), "items")
        self.assertEqual(saved["items"][0]["proxy_mode"], "system")
        self.assertFalse(self.origin.requests)
        it.retry_at = time.time() + 60
        self.win._network_tick()
        self.active = self.second
        self.complete(it)
        self.assertTrue(self.second.requests)
        self.assertTrue(all(target == self.url for target, _ in self.second.requests))

    def test_manual_pause_reopen_pinned(self):
        self.choose("http")
        self.win.e_proxy.setText(f"127.0.0.1:{self.first.server_port}")
        it = self.add()
        self.wait(lambda: it.done > 0)
        self.win.do_pause_all()
        self.wait(lambda: it.atask is None)
        self.choose("system")
        self.active = self.second
        self.win.close()
        self.window()
        self.assertEqual(self.win.selected_proxy(), p.SYSTEM)
        it = self.win.items[0]
        self.assertEqual(it.status, "已暂停")
        self.assertEqual(p.mode_of(it.proxy), "http")
        self.first.action = "ok"
        self.win.do_start_all()
        self.complete(it)
        self.assertFalse(self.second.requests)

    def test_explicit_port_repair(self):
        self.choose("http")
        self.win.e_proxy.setText(f"127.0.0.1:{self.first.server_port}")
        it = self.add()
        self.wait(lambda: it.done > 0)
        self.win.do_pause_all()
        self.wait(lambda: it.atask is None)
        self.win.table.selectRow(0)
        old = it.proxy
        self.choose("direct")
        with patch.object(ui.QMessageBox, "warning"):
            self.win.replace_proxy()
        self.assertEqual(it.proxy, old)
        self.choose("http")
        self.win.e_proxy.setText(f"127.0.0.1:{self.second.server_port}")
        with patch.object(ui.QMessageBox, "question", return_value=ui.QMessageBox.Yes):
            self.win.replace_proxy()
        self.assertEqual(it.proxy, self.win.selected_proxy())
        self.win.do_start_all()
        self.complete(it)
        self.assertTrue(self.second.requests)

    def test_invalid_manual_blocked(self):
        self.choose("socks5")
        response = Future()
        self.win._on_external_add({"url": self.url}, response)
        self.assertEqual(response.result()["status_code"], 400)
        with patch.object(ui.QMessageBox, "warning") as warning:
            self.win.e_url.setText(self.url)
            self.win.do_add()
            warning.assert_called_once()
        self.assertFalse(self.win.items)
        self.assertFalse(self.origin.requests)
