"""Mixed download queue, media detection and shutdown tests."""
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
from . import media_ui as media
from .core import bilibili


class VideoQueueUI(unittest.TestCase):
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
        self.assertIn("v1.2.0", observed[0][0])
        self.assertTrue(observed[0][1].resolve().is_relative_to(self.root))
        win = self.window()
        self.assertEqual(media.classify("https://example.test/样片.m3u8")[1],"m3u8")
        self.assertFalse(hasattr(win,"btn_video") or hasattr(win,"video_dialog"))
        with patch.object(win,"_schedule"):
            for url in ("HTTPS://example.test/abc.MP4?version=2","https://example.test/a.m3u8?v=1",
                        "https://example.test/a.mpd","BV1Fb4111732",
                        "https://www.bilibili.com/video/BV1Fb4111732/?spm_id_from=source"):
                win.e_url.setText(url)
                win.btn_add.click()
            self.assertEqual([it.media for it in win.items],["","m3u8","mpd","bili"])
            self.assertEqual([it.dest.name for it in win.items],["abc.MP4","a.mp4","a (1).mp4","BV1Fb4111732.mp4"])
            self.assertEqual(win.table.rowCount(),4)
            self.assertNotIn("spm_id",win._queue_file().read_text("utf8"))
            win.do_pause_all()
        win.close()
        restored=self.window()
        self.assertEqual([it.media for it in restored.items],["","m3u8","mpd","bili"])

    def test_progress_failure_cleanup_and_retry(self):
        win=self.window()
        release=threading.Event()
        async def fake(url,dest,*,on_progress,**kwargs):
            on_progress(1,2,3_512_000_123)
            while not release.is_set():
                await asyncio.sleep(.01)
            raise ValueError("格式错误 https://example.org/hide-me")
        with patch.object(media.Remuxer,"from_environment",return_value=object()),patch.object(media,"download_hls",fake):
            win.e_url.setText("https://media.example.test/a.m3u8")
            win.btn_add.click()
            self.until(lambda:win.items[0].fraction==.5)
            self.assertEqual(win.items[0].done,3_512_000_123)
            self.assertEqual(win.table.item(0,2).data(Qt.UserRole),.5)
            release.set()
            self.until(lambda:win.items[0].status=="失败")
            self.assertNotIn("hide-me",win.items[0].error)
            self.assertIsNone(win.items[0].atask)
            self.assertFalse(win.items[0].dest.exists())
            self.assertFalse(win.items[0].fraction)

    def test_pause_releases_slot_resume_without_second_download(self):
        win=self.window()
        win.sp_tasks.setValue(1)
        release=threading.Event()
        calls=[]
        async def fake(url,dest,*,on_progress,**kwargs):
            calls.append(url)
            on_progress(1,2,42)
            if url.endswith("first.m3u8"):
                while not release.is_set():
                    await asyncio.sleep(.01)
                await on_progress.checkpoint()
            dest.write_bytes(b"ok")
            return dest
        with patch.object(media.Remuxer,"from_environment",return_value=object()),patch.object(media,"download_hls",fake):
            urls=["https://example.test/first.m3u8","https://example.test/other.m3u8"]
            self.assertEqual(win.enqueue_batch(urls),(2,0))
            self.until(lambda:win.items[0].done==42)
            self.assertEqual(win.items[1].status,"排队")
            win.table.selectRow(0)
            win.toggle_selected()
            release.set()
            self.until(lambda:win.items[1].status=="完成")
            self.assertEqual(win.items[0].status,"已暂停")
            win.toggle_selected()
            self.until(lambda:win.items[0].status=="完成")
            self.assertEqual(calls,urls)

    def test_closing_main_waits_for_runner_cleanup(self):
        win=self.window()
        started,cleaned=threading.Event(),threading.Event()
        async def slow(*args,**kwargs):
            started.set()
            try: await asyncio.sleep(100)
            finally:
                await asyncio.sleep(.08)
                cleaned.set()
        with patch.object(media.Remuxer,"from_environment",return_value=object()),patch.object(media,"download_hls",slow):
            win.e_url.setText("https://example.test/slow.m3u8")
            win.btn_add.click()
            self.until(started.is_set)
            win.close()
            self.assertTrue(cleaned.is_set())
            self.assertFalse(win.runner.isRunning())

    def test_automatic_response_detection(self):
        class Handler(BaseHTTPRequestHandler):
            def log_message(self,*args): pass
            def do_GET(self):
                self.send_response(200)
                self.send_header("Content-Type","application/vnd.apple.mpegurl")
                self.send_header("Content-Length","7")
                self.end_headers()
                self.wfile.write(b"#EXTM3U")
        origin=ThreadingHTTPServer(("127.0.0.1",0),Handler)
        self.addCleanup(origin.server_close)
        self.addCleanup(origin.shutdown)
        threading.Thread(target=origin.serve_forever,daemon=True).start()
        win=self.window()
        async def fake(url,dest,**kwargs):
            dest.write_bytes(b"ok")
            return dest
        with patch.object(media.Remuxer,"from_environment",return_value=object()),patch.object(media,"download_hls",fake):
            win.e_url.setText(f"http://127.0.0.1:{origin.server_port}/video")
            win.btn_add.click()
            self.until(lambda:win.items[0].status=="完成")
            self.assertEqual(win.table.rowCount(),1)
            self.assertEqual(win.items[0].media,"m3u8")
            self.assertEqual(win.items[0].dest.name,"video.mp4")

    def test_bili_parts_and_public_only(self):
        import json
        page=media.page_url("https://www.bilibili.com/video/BV1Fb4111732/?foo=123&p=2")
        self.assertEqual(page,"https://www.bilibili.com/video/BV1Fb4111732/?p=2")
        self.assertEqual(media.filename(page),"BV1Fb4111732-P2.mp4")
        info={"videoData":{"bvid":"BV1Fb4111732","pages":[{"cid":1,"page":1},{"cid":2,"page":2,"duration":5}]}}
        self.assertEqual(bilibili.page_info("window.__INITIAL_STATE__="+json.dumps(info),page),("BV1Fb4111732",2,5))
        self.assertFalse(media.page_url("https://bilibili.com.other.test/video/BV1Fb4111732/"))
        for url in ("https://127.0.0.1/music","https://bilivideo.com.other.test/1.m4s","http://v.bilivideo.com/v"):
            with self.assertRaises(bilibili.DashError):
                bilibili.cdn(url)
        for d in ({"code":-403},{"code":0,"data":{"is_preview":1}},{"code":0,"data":{"is_drm":1}}):
            with self.assertRaises(bilibili.DashError):
                bilibili.tracks(d,5)
