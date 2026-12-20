"""Manual-video tests through the real AeroGet main window and its normal entry."""
from __future__ import annotations

import asyncio
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import os
from pathlib import Path
import runpy
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QSettings, Qt, QTimer
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication
from . import ui
from .core import local_api
from .media_ui import manual_video_link


class ManualVideoUI(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory(prefix="aeroget-v09-manual-"))).resolve()
        self.enterContext(patch.dict(os.environ, APPDATA=str(self.root), LOCALAPPDATA=str(self.root),
                                     HOME=str(self.root), USERPROFILE=str(self.root),
                                     NO_PROXY="localhost,127.0.0.1"))
        self.assertTrue(local_api.api_config_path().resolve().is_relative_to(self.root), "Non-isolated profile")
        QSettings.setDefaultFormat(QSettings.IniFormat)
        QSettings.setPath(QSettings.IniFormat, QSettings.UserScope, str(self.root))
        QSettings.setPath(QSettings.IniFormat, QSettings.SystemScope, str(self.root))
        self.app = QApplication.instance() or QApplication([])

    def until(self, check, secs=4.0):
        end = time.monotonic() + secs
        while not check() and time.monotonic() < end:
            self.app.processEvents()
            QTest.qWait(12)
        self.assertTrue(check())

    def window(self):
        win = ui.MainWindow()
        win.show()
        win.e_dir.setText(str(self.root))
        win.cb_cat.setChecked(False)
        win.proxy_mode.setCurrentIndex(win.proxy_mode.findData("direct"))

        def cleanup():
            if win.runner.isRunning():
                win.close()
                self.until(lambda: not win.runner.isRunning())
        self.addCleanup(cleanup)
        self.app.processEvents()
        return win

    def open_dialog(self, win):
        QTest.mouseClick(win.btn_video, Qt.MouseButton.LeftButton)
        self.app.processEvents()
        dlg = win.video_dialog
        self.assertIsNotNone(dlg)
        self.assertTrue(dlg.isVisible())
        return dlg

    def test_real_entry_and_direct_routes_into_original_queue(self):
        observed = []
        main_class = ui.MainWindow

        class AutoClose(main_class):
            def __init__(win):
                super().__init__()
                observed.append((win.windowTitle(), win._queue_file()))
                QTimer.singleShot(100, win.close)

        with patch.object(ui, "MainWindow", AutoClose), self.assertRaises(SystemExit) as exit_code:
            runpy.run_module("myidm", run_name="__main__")
        self.assertEqual(exit_code.exception.code, 0)
        self.assertEqual(len(observed), 1)
        self.assertIn("v1.1.0", observed[0][0])
        self.assertTrue(observed[0][1].resolve().is_relative_to(self.root))
        win = self.window()
        dlg = self.open_dialog(win)
        # Keep the real queue and item naming, but don't send any network traffic.
        with patch.object(win, "_schedule") as schedule:
            dlg.url_field.setText("HTTPS://example.test/abc.MP4?version=2")
            QTest.mouseClick(dlg.start_button, Qt.MouseButton.LeftButton)
            self.assertEqual(win.items[0].dest.name, "abc.MP4")
            self.assertEqual(win.items[0].url, "https://example.test/abc.MP4?version=2")
            self.assertEqual(win.items[0].status, "排队")
            self.assertFalse(dlg.isVisible())
            schedule.assert_called_once()
        self.assertEqual(manual_video_link("http://example.test/a.webm")[1], ".webm")
        with self.assertRaises(ValueError):
            manual_video_link("https://example.test/article.html")

    def test_confirmation_large_count_and_failure_cleanup(self):
        win = self.window()
        dlg = self.open_dialog(win)
        progress_release = threading.Event()
        calls = []
        main_thread = threading.get_ident()

        async def sample(url, dest, *, proxy, on_progress):
            calls.append((threading.get_ident(), dest, proxy))
            on_progress(1, 2, 3_512_000_123)
            while not progress_release.is_set():
                await asyncio.sleep(.015)
            raise ValueError("invalid stream https://example.test/private?token=hide-me")

        dlg._downloader = sample
        dlg.url_field.setText("https://example.test/test.m3u8")
        self.assertTrue(dlg.consent.isVisible())
        dlg.start_button.click()
        self.assertEqual(calls, [])
        self.assertIn("尚未发起网络请求", dlg.status_line.text())
        dlg.consent.setChecked(True)
        dlg.start_button.click()
        self.until(lambda: "3,512,000,123" in dlg.status_line.text())
        self.assertNotEqual(calls[0][0], main_thread)
        self.assertEqual(calls[0][1], self.root/"test.ts")
        self.assertIsNone(calls[0][2])
        self.assertEqual(dlg.progress.value(), 500)
        progress_release.set()
        self.until(lambda: not dlg.running)
        self.assertIn("HLS 下载失败", dlg.status_line.text())
        self.assertNotIn("hide-me", dlg.status_line.text())
        self.assertFalse(dlg.consent.isChecked())

    def test_closing_main_waits_for_runner_cleanup(self):
        win = self.window()
        dlg = self.open_dialog(win)
        started, cleaned = threading.Event(), threading.Event()
        part = self.root/"fixture.ts.test-part"

        async def slow(url, dest, *, proxy, on_progress):
            part.write_bytes(b"partial")
            started.set()
            try:
                await asyncio.sleep(1000)
            finally:
                await asyncio.sleep(.13)  # model asynchronous closing/cleanup
                part.unlink(missing_ok=True)
                cleaned.set()

        dlg._downloader = slow
        dlg.url_field.setText("http://127.0.0.1:9/fixture.m3u8")
        dlg.consent.setChecked(True)
        dlg.start_button.click()
        self.until(started.is_set)
        win.close()
        self.assertTrue(win.isVisible())
        self.assertTrue(win.runner.isRunning())
        self.until(lambda: not win.runner.isRunning())
        self.assertTrue(cleaned.is_set())
        self.assertFalse(part.exists())
        self.assertFalse(win.isVisible())

    def test_real_hls_download_loopback_through_manual_dialog(self):
        data1 = (b"\x47\x01\x00\x10" + b"\x00"*184)*2
        data2 = (b"\x47\x01\x01\x10" + b"\x02"*184)*2
        manifest = b"#EXTM3U\n#EXT-X-TARGETDURATION:2\n#EXTINF:2.0,\none.ts\n#EXTINF:2.0,\ntwo.ts\n#EXT-X-ENDLIST\n"
        responses = {"/manual.m3u8": (manifest, "application/vnd.apple.mpegurl"),
                     "/one.ts": (data1, "video/mp2t"), "/two.ts": (data2, "video/mp2t")}
        observations = []

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass
            def do_GET(self):
                observations.append(self.path)
                body, media_type = responses.get(self.path, (b"", "text/plain"))
                self.send_response(200 if body else 404)
                self.send_header("Content-Type", media_type)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

        origin = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.addCleanup(origin.server_close)
        self.addCleanup(origin.shutdown)
        threading.Thread(target=origin.serve_forever, daemon=True).start()
        win = self.window()
        dlg = self.open_dialog(win)
        dlg.url_field.setText(f"http://127.0.0.1:{origin.server_port}/manual.m3u8")
        dlg.start_button.click()
        self.assertEqual(observations, [])
        dlg.consent.setChecked(True)
        dlg.start_button.click()
        self.until(lambda: not dlg.running)
        self.assertIn("已保存", dlg.status_line.text())
        output = self.root/"manual.ts"
        self.assertEqual(output.read_bytes(), data1+data2)
        self.assertEqual(observations, ["/manual.m3u8", "/one.ts", "/two.ts"])
        self.assertFalse(list(self.root.glob(".aeroget-hls-*")))
        self.assertEqual(win.items, [])  # This is intentionally a one-shot dialogue.


if __name__ == "__main__":
    unittest.main()
