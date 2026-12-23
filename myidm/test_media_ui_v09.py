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
        self.assertIn("v1.4.0", observed[0][0])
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

    def test_serial_quality_prompts_and_shutdown(self):
        win = self.window()
        win.sp_tasks.setValue(3)
        chosen = []

        async def fake(url, dest, *, choose, **kwargs):
            index = await choose(("1080p · 2500 kbps", "720p · 1200 kbps"))
            chosen.append((dest.name, index))
            dest.write_bytes(b"ok")
            return dest

        with patch.object(media.Remuxer, "from_environment", return_value=object()), \
             patch.object(media, "download_hls", fake):
            for name in ("one", "two", "three"):
                win.e_url.setText(f"https://example.test/{name}.m3u8")
                win.btn_add.click()
            picker = win.quality_picker
            self.until(lambda: len(picker.pending) == 3)
            self.assertFalse(chosen)
            self.assertEqual(win.table.item(0, 5).text(), "待选画质")
            first, second, third = [item for item, _ in picker.pending.values()]
            picker.dialog.reject()
            self.until(lambda: first.status == "已取消" and len(picker.pending) == 2)
            self.assertFalse(first.dest.exists())
            picker.dialog.options.setCurrentIndex(1)
            picker.dialog.download.click()
            self.until(lambda: second.status == "完成" and len(picker.pending) == 1)
            self.assertEqual(chosen, [(second.dest.name, 1)])
            win.close()
            self.assertFalse(win.runner.isRunning())
            self.assertFalse(picker.pending or third.dest.exists())

    def test_quality_receipts_and_stale_selection(self):
        from .core.media_url import quality_index
        calls = []
        service = local_api.LocalApiServer(
            "test", 0, lambda p: {},
            on_qualities=lambda url, kind: ["720p", "360p"],
            on_video=lambda *args: (calls.append(args) or (202, {"accepted": True})),
        )
        req = dict(url="https://example.test/master.m3u8", kind="m3u8")
        self.assertEqual(service.qualities(req), (200, {"qualities": ["720p", "360p"]}))
        self.assertFalse(calls)
        self.assertEqual(service.qualities(dict(req, headers={}))[0], 400)
        data = dict(req, request_id="a" * 32, quality="360p")
        self.assertEqual(service.accept_video(data)[0], 202)
        self.assertTrue(service.accept_video(data)[1]["duplicate"])
        self.assertEqual(service.accept_video(dict(data, quality="720p"))[0], 409)
        self.assertEqual(service.accept_video(dict(data, quality="https://example.test/"))[0], 400)
        self.assertEqual(len(calls), 1)
        self.assertEqual(calls[0][-1], "360p")
        self.assertEqual(quality_index(["360p","720p"], "720p"), 1)
        with self.assertRaises(ValueError):
            quality_index(["1080p", "720p"], "360p")

    def test_bili_public_backups_do_not_suppress_valid_qualities(self):
        primary = "https://example.edge.mountaintoys.cn:4483/main.m4s"
        v1, v2, audio = ["https://media.bilivideo.com/" + name for name in ("v1", "v2", "audio")]
        stream = dict(codecs="avc1.64001F", baseUrl=primary, bandwidth=710000)
        data = dict(timelength=3000, accept_quality=[116, 80, 64, 32, 16], dash=dict(
            video=[dict(stream, height=1080), dict(stream, height=720, drm=True, backupUrl=[v1]),
                   dict(stream, height=360, backupUrl=[None, "bad", v2]),
                   dict(stream, height=480, backup_url=[v1, v1, v2])],
            audio=[dict(codecs="mp4a.40.2", base_url=primary, backupUrl=[audio])]))
        videos, sound, _ = bilibili.tracks(dict(code=0, data=data), 3)
        self.assertEqual([t.height for t in videos], [480, 360])
        self.assertEqual(videos[0].urls, (v1,))
        self.assertEqual(videos[0].mirrors, (v2,))
        self.assertEqual(sound.urls, (audio,))

    def test_bili_edge_selection_rejects_mismatch_and_extra_fields(self):
        from .core.hls_download import HLSDownloadError
        item = dict(cid=2, duration=5, height=1080, video=["https://media.bilivideo.com/v.m4s"],
                    audio=["https://media.bilivideo.com/a.m4s"])
        label = "1080p · 2000 kbps"
        pick = bilibili.edge_selection(item, label)
        self.assertNotIn("bilivideo", repr(pick))
        for bad in (dict(item, height=480), dict(item, headers={}), dict(item, audio=[]),
                    dict(item, video=["https://not.bilivideo.com.example.com/a"]),
                    dict(item, video=["https://x.bilivideo.com/a?token=test"])):
            with self.assertRaises((ValueError, HLSDownloadError)):
                bilibili.edge_selection(bad, label)
        page = media.page_url("BV1Fb4111732")
        with patch.object(bilibili, "metadata", return_value=""), \
                patch.object(bilibili, "page_info", return_value=("BV1Fb4111732", 1, 5)):
            with self.assertRaises(bilibili.DashError):
                asyncio.run(bilibili.resolve(page, media.Route(None), pick))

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
