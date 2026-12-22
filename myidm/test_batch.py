"""Real Qt controls and loopback API with a disposable queue."""

import hashlib
import http.client
import json
import os
import re
import tempfile
import threading
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest.mock import patch

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QApplication

from . import batch, ui
from .core import recovery


def contents(path):
    data = hashlib.sha256(path.encode()).digest() * 1024
    if path.endswith(".zip"):
        import io
        import zipfile

        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w") as archive:
            archive.writestr(zipfile.ZipInfo("sample.dat", (2024, 1, 1, 0, 0, 0)), data)
        return buf.getvalue()
    return data


class Files(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, *args):
        pass

    def do_GET(self):
        data = contents(self.path)
        a, b = map(int, re.search(r"bytes=(\d+)-(\d+)", self.headers["Range"]).groups())
        b = min(b, len(data) - 1)
        self.send_response(206)
        self.send_header("Content-Length", str(b - a + 1))
        self.send_header("Content-Range", f"bytes {a}-{b}/{len(data)}")
        self.send_header("ETag", '"batch"')
        self.end_headers()
        self.wfile.write(data[a : b + 1])


class Desktop(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.dict(os.environ, APPDATA=str(self.root), QT_QPA_PLATFORM="offscreen"))
        self.app = QApplication.instance() or QApplication([])
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Files)
        threading.Thread(
            target=self.server.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True
        ).start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)
        self.base = f"http://127.0.0.1:{self.server.server_port}"
        self.urls = [self.base + f"/file-{i}." + ("pdf" if i % 2 else "zip") for i in range(100)]
        self.open_window()
        self.addCleanup(lambda: self.win.close())
        self.pool = self.enterContext(ThreadPoolExecutor(2))

    def open_window(self):
        self.win = ui.MainWindow()
        self.win.show()
        self.win.e_dir.setText(str(self.root))
        self.win.sp_tasks.setValue(3)
        self.assertTrue(self.win._queue_file().is_relative_to(self.root))
        self.app.processEvents()

    def wait(self, check, limit=40):
        until = time.monotonic() + limit
        while not check():
            self.app.processEvents()
            time.sleep(0.005)
            if time.monotonic() > until:
                self.fail([(i.status, i.error) for i in self.win.items][:5])
        self.app.processEvents()

    def post(self, path, payload, token=None):
        port = self.win.api_server.port
        headers = {
            "X-AeroGet-Token": self.win.api_token if token is None else token,
            "Content-Type": "application/json",
        }

        def request():
            c = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
            try:
                c.request("POST", path, json.dumps(payload), headers)
                r = c.getresponse()
                return r.status, json.loads(r.read())
            finally:
                c.close()

        future = self.pool.submit(request)
        self.wait(future.done)
        return future.result()

    def metadata(self, index=0):
        name = self.urls[index].split("/")[-1]
        return dict(protocol=2, size=len(contents("/" + name)), mime="application/zip", name=name)

    def stage(self, uid="a"):
        payload = {"ticket": uid * 32}
        code, result = self.post("/handoff/stage", payload)
        self.assertEqual(code, 200, result)
        limit = time.monotonic() + 10
        while result["status"] == "staging" and time.monotonic() < limit:
            code, result = self.post("/handoff/status", payload)
            self.assertEqual(code, 200, result)
        self.assertEqual(result["status"], "ready", result)


class BatchTests(Desktop):
    def test_hundred_real_downloads(self):
        self.win.btn_batch.click()
        dlg = self.win.batch_dialog
        dlg.input.setPlainText(
            "\n".join(
                self.urls + [u + "#copy" for u in self.urls[:20]] + ["http://:bad", "javascript:void(0)"]
            )
        )
        self.assertEqual(len(dlg.urls), 100)
        self.assertEqual(dlg.duplicates, 20)
        dlg.types.setCurrentText("文档")
        self.assertEqual(len(dlg.selected()), 50)
        dlg.none_button.click()
        self.assertFalse(dlg.submit.isEnabled())
        dlg.types.setCurrentIndex(0)
        self.assertEqual(len(dlg.selected()), 50)
        dlg.all_button.click()
        dlg.submit.click()
        self.assertEqual(len(self.win.items), 100)
        self.assertEqual(sum(i.status == "排队" for i in self.win.items), 97)
        saved, _ = recovery.read_record(self.win._queue_file(), "items")
        self.assertEqual(len(saved["items"]), 100)
        self.assertEqual(self.win.enqueue_batch(self.urls), (0, 100))
        self.wait(lambda: all(i.status == "完成" for i in self.win.items))
        for it in self.win.items:
            self.assertEqual(it.dest.read_bytes(), contents(it.url[len(self.base) :]))

    def test_multiple_input_and_page_review(self):
        self.win.e_url.setText(" ".join(self.urls[:2]))
        self.win.btn_add.click()
        self.assertEqual(len(self.win.batch_dialog.selected()), 2)
        self.win.batch_dialog.reject()
        self.assertEqual(self.post("/batch", {"urls": self.urls}, token="wrong")[0], 401)
        self.assertEqual(self.post("/batch", {"urls": ["file:///something"]})[0], 400)
        status, data = self.post("/batch", {"urls": self.urls + self.urls[:5]})
        self.assertEqual((status, data["count"]), (200, 100))
        dlg = self.win.batch_dialog
        self.assertFalse(dlg.selected())
        self.assertFalse(self.win.items)
        dlg.types.setCurrentText("压缩包")
        dlg.table.item(0, 0).setCheckState(Qt.Checked)
        dlg.submit.click()
        self.wait(lambda: self.win.items[0].status == "完成")
        self.assertEqual(len(self.win.items), 1)
        self.assertEqual(self.win.items[0].url, self.urls[0])

    def test_atomic_queue_error_and_proxy(self):
        self.win.proxy_mode.setCurrentIndex(self.win.proxy_mode.findData("http"))
        with self.assertRaises(ValueError):
            self.win.enqueue_batch(self.urls)
        self.win.e_proxy.setText("127.0.0.1:55555")
        with patch.object(self.win, "_save_queue", return_value=False), self.assertRaises(OSError):
            self.win.enqueue_batch(self.urls[:3])
        self.assertFalse(self.win.items)
        with patch.object(self.win, "_schedule"):
            self.win.enqueue_batch([self.base + "/x/item.zip", self.base + "/y/item.zip"])
            self.assertEqual({i.proxy for i in self.win.items}, {"http://127.0.0.1:55555"})
            self.assertEqual(len({i.dest for i in self.win.items}), 2)

    def test_duplicate_rules(self):
        urls, count, _ = batch.collect("HTTP://HOST:80/a?x=2#A http://host/a?x=2 http://host/a?x=3")
        self.assertEqual((len(urls), count), (2, 1))
        with self.assertRaises(ValueError):
            batch.collect(" ".join(self.base + "/" + str(i) for i in range(batch.MAX_LINKS + 1)))
