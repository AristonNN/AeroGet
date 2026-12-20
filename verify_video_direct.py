"""Opt-in v0.9 direct-video smoke test. Only disposable Qt settings and loopback endpoints."""
import argparse
from concurrent.futures import ThreadPoolExecutor
import hashlib
import io
from fractions import Fraction
import os
from pathlib import Path
import re
import struct
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import tempfile
import threading
import time
from unittest.mock import patch


def self_created_mp4():
    """Encode our own moving color bars, then validate the container with a separate decode."""
    import av
    buf = io.BytesIO()
    with av.open(buf, "w", format="mp4") as container:
        video = container.add_stream("mpeg4", rate=12)
        video.width, video.height = 320, 180
        video.pix_fmt = "yuv420p"
        for i in range(18):
            frame = av.VideoFrame(320, 180, "rgb24")
            plane = frame.planes[0]
            pixels = bytearray(plane.buffer_size)
            stripe = 13 * i
            for y in range(180):
                row = bytearray([22 + y // 6, 46, 96]) * 320
                lo, hi = stripe % 260, stripe % 260 + 56
                row[lo*3:hi*3] = bytes([240, 143, 51]) * (hi - lo)
                pixels[y*plane.line_size:y*plane.line_size+len(row)] = row
            plane.update(pixels)
            frame.pts = i
            frame.time_base = Fraction(1, 12)
            for packet in video.encode(frame):
                container.mux(packet)
        for packet in video.encode():
            container.mux(packet)
    # An ordinary ISO BMFF free box lets pause/resume be observed on a fast loopback.
    padding = b"\0" * (3 * 1024 * 1024)
    data = buf.getvalue() + struct.pack(">I4s", len(padding) + 8, b"free") + padding
    with av.open(io.BytesIO(data)) as saved:
        stream = saved.streams.video[0]
        assert stream.codec_context.name == "mpeg4"
        frames = list(saved.decode(video=0))
        assert len(frames) == 18 and (frames[0].width, frames[0].height) == (320, 180)
    return data


class LocalFile(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, *args):
        pass

    def handle(self):
        try:
            super().handle()
        except OSError:
            pass

    def do_HEAD(self):
        self.respond(False)

    def do_GET(self):
        self.respond(True)

    def respond(self, body):
        srv = self.server
        raw = self.headers.get("Range")
        srv.requests.append((self.path, self.command, raw))
        if self.path != srv.expected:
            self.send_error(503 if srv.expected is None else 404)
            return
        lo = 0
        hi = len(srv.payload) - 1
        if raw:
            m = re.fullmatch(r"bytes=(\d+)-(\d*)", raw)
            if not m:
                self.send_error(416)
                return
            lo = int(m[1])
            hi = min(hi, int(m[2])) if m[2] else hi
            if lo > hi:
                self.send_error(416)
                return
        self.send_response(206 if raw else 200)
        if raw:
            self.send_header("Content-Range", f"bytes {lo}-{hi}/{len(srv.payload)}")
        self.send_header("Accept-Ranges", "bytes")
        self.send_header("Content-Length", str(hi - lo + 1))
        self.send_header("Content-Type", "video/mp4")
        self.send_header("Content-Disposition", "attachment; filename*=UTF-8''lab%20clip.mp4")
        self.send_header("ETag", '"aeroget-v09-self-made-mpeg4"')
        self.end_headers()
        if body:
            for p in range(lo, hi + 1, 32768):
                self.wfile.write(srv.payload[p:min(p + 32768, hi + 1)])
                if srv.throttle and raw != "bytes=0-0":
                    time.sleep(0.035)


def server(payload, expect=None):
    srv = ThreadingHTTPServer(("127.0.0.1", 0), LocalFile)
    srv.expected = expect
    srv.payload = payload
    srv.requests = []
    srv.throttle = True
    threading.Thread(target=srv.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True).start()
    return srv


def wait(app, condition, message, win, seconds=13):
    deadline = time.monotonic() + seconds
    while not condition():
        app.processEvents()
        if time.monotonic() >= deadline:
            raise AssertionError((message, [(x.status,x.error,x.done) for x in win.items]))
        time.sleep(0.009)
    app.processEvents()


def assert_extension_unchanged():
    tree = Path(__file__).resolve().parent
    former = tree.parent / "v0.8" / "myidm" / "extension"
    latest = tree / "myidm" / "extension"
    if not former.is_dir():
        print("EXTENSION BASELINE unavailable (sibling v0.8 not present)", flush=True)
        return
    digests = lambda base: {f.relative_to(base).as_posix():hashlib.sha256(f.read_bytes()).hexdigest()
                           for f in base.rglob("*") if f.is_file()}
    assert digests(latest) == digests(former), "extension differs from the unchanged v0.8 baseline"
    print("EXTENSION UNCHANGED", len(digests(latest)), "files and automatic default off in rules.js", flush=True)
    assert re.search(r"\bautoEnabled:\s*false\b", (latest/"rules.js").read_text(encoding="utf-8"))


def main():
    flags = argparse.ArgumentParser(description=__doc__)
    flags.add_argument("--fixture-only",action="store_true")
    args=flags.parse_args()
    data = self_created_mp4()
    sha = hashlib.sha256(data).hexdigest()
    print("VALID SELF-CREATED MP4",len(data),sha,"MPEG4 320x180 18 decoded frames",flush=True)
    if args.fixture_only:
        return
    from PySide6.QtCore import QSettings, QTimer
    from PySide6.QtWidgets import QApplication
    from myidm import ui
    from myidm.core import proxy as routes, recovery
    from myidm.media_ui import VideoDialog
    assert_extension_unchanged()
    with tempfile.TemporaryDirectory(prefix="aeroget-v09-direct-") as tmp:
        root=Path(tmp).resolve()
        os.environ.update(APPDATA=str(root), LOCALAPPDATA=str(root), HOME=str(root), USERPROFILE=str(root),
            QT_QPA_PLATFORM="offscreen", NO_PROXY="127.0.0.1,localhost")
        assert ui.api_config_path().resolve().is_relative_to(root)
        QSettings.setDefaultFormat(QSettings.IniFormat)
        QSettings.setPath(QSettings.IniFormat,QSettings.UserScope,tmp)
        QSettings.setPath(QSettings.IniFormat,QSettings.SystemScope,tmp)
        app = QApplication.instance() or QApplication([])
        with patch.object(ui, "load_or_create_api_config", return_value={"token":"v09-loopback-test", "port":0}):
            win=ui.MainWindow()
        origin=server(data)
        target=f"http://127.0.0.1:{origin.server_port}/link-name.mp4?source=self-made"
        forwarding=server(data,target)
        try:
            dest=root/"download";dest.mkdir()
            existing=dest/"lab clip.mp4";existing.write_bytes(b"fixture sentinel already here")
            win.show()
            win.e_dir.setText(str(dest))
            win.cb_cat.setChecked(False)
            win.sp_conns.setValue(1)
            win.e_checksum.setText(sha)
            win.proxy_mode.setCurrentIndex(win.proxy_mode.findData("http"))
            win.e_proxy.setText(f"127.0.0.1:{forwarding.server_port}")
            assert win._queue_file().resolve().is_relative_to(root) and not win.items
            print("ISOLATED UI", win.windowTitle(), "empty temporary queue, sent only to local proxy",flush=True)
            touched=[]
            fail=[]
            stop=time.monotonic()+6
            def fill_dialog():
                dialogs=[d for d in win.findChildren(VideoDialog) if d.isVisible()]
                if not dialogs:
                    if time.monotonic()<stop:
                        QTimer.singleShot(30,fill_dialog)
                    else: fail.append("No visible video dialog from MainWindow.open_video()")
                    return
                dlg=dialogs[-1]
                try:
                    dlg.url_field.setText(target)
                    assert dlg.start_button.isEnabled(),"direct MP4 was not accepted in video dialog"
                    touched.append(dlg)
                    dlg.start_button.click()
                except Exception as e:
                    fail.append(repr(e))
                    dlg.reject()
            QTimer.singleShot(30,fill_dialog)
            win.open_video()
            wait(app, lambda:len(win.items)>0 or fail, "VideoDialog did not enter queue",win)
            assert touched and not fail and len(win.items)==1, fail
            item=win.items[0]
            assert item.url==target and routes.mode_of(item.proxy)=="http" and item.checksum==sha
            wait(app, lambda: 65536<=item.done<len(data), "no partial progress before pause",win)
            win.do_pause_all()
            wait(app, lambda: item.atask is None, "pause did not settle",win)
            assert item.status=="\u5df2\u6682\u505c", (item.status,item.done)
            assert 0<item.done<len(data)
            assert item.dest.name=="lab clip (1).mp4",item.dest.name
            assert existing.read_bytes()==b"fixture sentinel already here"
            part, marker = recovery.sidecars(item.dest)[:2]
            assert part.is_file() and marker.is_file()
            paused=item.done
            before=len(forwarding.requests)
            assert not origin.requests
            # A change to the form for *new* downloads must not re-route the already added item.
            win.proxy_mode.setCurrentIndex(win.proxy_mode.findData("direct"))
            forwarding.throttle=False
            win.do_resume_all()
            wait(app, lambda:item.status=="\u5b8c\u6210" and item.atask is None, "resume did not complete",win)
            new_ranges=[rng for _,method,rng in forwarding.requests[before:] if method=="GET" and rng]
            assert any(re.search(r"^bytes=[1-9]\d*-",r) for r in new_ranges),new_ranges
            assert not origin.requests,origin.requests
            assert len(win.items)==1 and item.dest.name=="lab clip (1).mp4"
            assert existing.read_bytes()==b"fixture sentinel already here"
            assert item.done==len(data) and hashlib.sha256(item.dest.read_bytes()).hexdigest()==sha
            assert not part.exists() and not marker.exists()
            print("DIRECT ENTRY PASS: one queue item, paused",paused,"bytes, resume ranges",new_ranges,flush=True)
            print("NAMING PASS:",item.dest.name,"original collision preserved; SHA256",sha,flush=True)
            print("PROXY PASS: existing item pinned to test HTTP proxy; zero direct requests; real settings untouched",flush=True)
        finally:
            win.close()
            for srv in (origin,forwarding):
                srv.shutdown()
                srv.server_close()


if __name__=="__main__":
    main()

