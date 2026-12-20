"""Opt-in Edge smoke test with a temporary profile, loopback server and disposable Qt queue."""

import hashlib
import os
import re
import socket
import tempfile
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from myidm import ui
from playwright.sync_api import sync_playwright
from PySide6.QtWidgets import QApplication

DATA = bytes(range(256)) * 16384


class Server(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, *args):
        pass

    def handle(self):
        try:
            super().handle()
        except OSError:
            pass

    def do_GET(self):
        if self.path == "/":
            html = (
                "".join(f'<a download href="/file{n}.agt7">sample{n}</a>' for n in range(100))
                + '<a href="/file1.agt7#test">copy</a><a href="mailto:nobody@example.invalid">skip</a>'
            )
            data = html.encode()
            self.send_response(200)
            self.send_header("Content-Type", "text/html")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)
            return
        if self.path == "/favicon.ico":
            self.send_error(404)
            return
        rng = self.headers.get("Range")
        a, b = 0, len(DATA) - 1
        if rng:
            a, end = re.search(r"bytes=(\d+)-(\d*)", rng).groups()
            a, b = int(a), int(end) if end else b
        self.server.requests.append((self.path, rng, self.headers.get("User-Agent", "")[:30]))
        self.send_response(206 if rng else 200)
        if rng:
            self.send_header("Content-Range", f"bytes {a}-{b}/{len(DATA)}")
        self.send_header("Accept-Ranges", "bytes")
        self.send_header("Content-Type", "application/x-aeroget-test")

        self.send_header("Content-Length", str(b - a + 1))
        self.send_header("ETag", '"local"')
        self.end_headers()
        for j in range(a, b + 1, 65536):
            self.wfile.write(DATA[j : min(b + 1, j + 65536)])
            if not rng:
                time.sleep(0.025)


def drive(root, port, token, base):
    ext = str(Path(ui.__file__).resolve().parent / "extension")
    with sync_playwright() as pw:
        ctx = pw.chromium.launch_persistent_context(
            root / "profile",
            executable_path=r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
            headless=True,
            accept_downloads=True,
            downloads_path=root / "edge-files",
            timeout=15000,
            args=[
                "--disable-extensions-except=" + ext,
                "--load-extension=" + ext,
                "--no-first-run",
                "--no-default-browser-check",
                "--disable-background-networking",
                "--no-proxy-server",
            ],
        )
        try:
            worker = next(iter(ctx.service_workers), None) or ctx.wait_for_event(
                "serviceworker", timeout=8000
            )
            prefix = worker.url.rsplit("/", 1)[0]
            print(
                "Edge",
                ctx.browser.version,
                worker.evaluate("chrome.runtime.getManifest().version"),
                flush=True,
            )
            page = ctx.pages[0]
            ctx.new_cdp_session(page).send(
                "Browser.setDownloadBehavior",
                {"behavior": "allow", "downloadPath": str(root / "edge-files"), "eventsEnabled": True},
            )
            page.goto(base + "/")
            settings = ctx.new_page()
            settings.goto(prefix + "/options.html")
            settings.fill("#port", str(port))
            settings.fill("#token", token)
            settings.click("#save")
            settings.get_by_text("已保存").wait_for(timeout=4000)
            settings.click("#test")
            settings.get_by_text("连接成功").wait_for(timeout=4000)
            page.bring_to_front()
            popup = ctx.new_page()
            popup.goto(prefix + "/popup.html")
            page.bring_to_front()
            print(
                "popup active",
                popup.evaluate(
                    "async()=> (await chrome.tabs.query({active:true,currentWindow:true}))[0].url"
                ),
                flush=True,
            )
            popup.locator("#extract").evaluate("(button)=>button.click()")
            popup.get_by_text("已提取").wait_for(timeout=6000)
            result = popup.locator("#state").inner_text()
            print(result, flush=True)
            assert "100" in result, result
            popup.close()
            assert not settings.is_checked("#autoEnabled")

            def configure(**fields):
                for field, value in fields.items():
                    if field == "autoEnabled":
                        settings.locator("#autoEnabled").set_checked(value)
                    else:
                        settings.fill("#" + field, str(value))
                settings.click("#save")
                settings.get_by_text("已保存").wait_for(timeout=3000)
                page.wait_for_timeout(100)
                page.bring_to_front()

            def download(index, takeover=False):
                page.locator("a").nth(index).click(no_wait_after=True)
                url = base + f"/file{index}.agt7"
                until = time.monotonic() + 12
                while True:
                    info = worker.evaluate(
                        "async url => {const [d]=await chrome.downloads.search({url});return d && [d.state,d.error,d.paused]}",
                        url,
                    )
                    if info and info[0] != "in_progress":
                        break
                    if time.monotonic() > until:
                        raise TimeoutError((index, info))
                    page.wait_for_timeout(70)
                target = root / "edge-files" / f"file{index}.agt7"
                if takeover:
                    assert info[:2] == ["interrupted", "USER_CANCELED"] and not target.exists(), info
                else:
                    assert info[0] == "complete" and target.read_bytes() == DATA, (info, target)
                print(index, info, flush=True)

            # The native download must finish on every declined or unconfirmed handoff.
            download(2)
            configure(autoEnabled=True, autoTypes="agt7", autoMin=1, autoSites="127.0.0.1")
            download(1, True)
            configure(autoMin=10)
            download(3)
            configure(autoMin=1, autoExclude="127.0.0.1")
            download(4)
            configure(autoExclude="", autoTypes="zip")
            download(5)
            configure(autoTypes="agt7", token="invalid-test-token")
            download(6)
            with socket.socket() as closed:
                closed.bind(("127.0.0.1", 0))
                configure(token=token, port=closed.getsockname()[1])
                download(7)
            configure(port=port)
            # Rejected acknowledgement, failed cancellation and a lost start reply.
            worker.evaluate("""() => {
              globalThis.originalPost=postHandoff;
              postHandoff=async(...args)=>{
                 const result=await originalPost(...args);
                 if(args[1]==="prepare") throw Error("simulated lost acceptance");
                 return result;
              }
            }""")
            download(8)
            worker.evaluate("""() => {
                postHandoff=originalPost;
                globalThis.originalCancel=chrome.downloads.cancel;
                chrome.downloads.cancel=async()=>{throw Error("simulated cancellation failure")};
            }""")
            download(9)
            worker.evaluate("""() => {
              chrome.downloads.cancel=originalCancel;
              postHandoff=async(...args)=>{
                 const result=await originalPost(...args);
                 if(args[1]==="start"){postHandoff=originalPost; throw Error("simulated lost start reply");}
                 return result;
              }
            }""")
            download(10, True)
            page.wait_for_timeout(350)
            worker.evaluate("""() => {
                postHandoff=async(...args)=>{
                    if(args[1]==="start") throw Error("simulated desktop restart");
                    return originalPost(...args);
                };
            }""")
            download(12, True)
            page.wait_for_timeout(350)
            assert (
                worker.evaluate(
                    "async()=>Object.keys(await chrome.storage.local.get(null)).filter(k=>k.startsWith('aeroget.pending')).length"
                )
                == 1
            )
            worker.evaluate("async()=>{postHandoff=originalPost; await retryHandoffs()}")

            worker.evaluate(
                "url => handleContextDownload({menuItemId:'aeroget-download',linkUrl:url})",
                base + "/file11.agt7",
            )
            page.wait_for_timeout(500)
            assert not worker.evaluate(
                "async()=>Object.keys(await chrome.storage.local.get(null)).filter(k=>k.startsWith('aeroget.pending'))"
            )
        finally:
            ctx.close()


def run():
    with tempfile.TemporaryDirectory(prefix="aeroget-test-") as d:
        os.environ.update(APPDATA=d, QT_QPA_PLATFORM="offscreen")
        root = Path(d)
        app = QApplication.instance() or QApplication([])
        win = ui.MainWindow()
        win.show()
        win.e_dir.setText(str(root / "desktop"))
        assert win._queue_file().is_relative_to(root)
        server = ThreadingHTTPServer(("127.0.0.1", 0), Server)
        server.requests = []
        threading.Thread(target=server.serve_forever, daemon=True).start()
        base = f"http://127.0.0.1:{server.server_port}"
        reviewed = False
        try:
            with ThreadPoolExecutor(1) as pool:
                fut = pool.submit(drive, root, win.api_server.port, win.api_token, base)
                until = time.monotonic() + 100
                while not fut.done() or any(it.atask for it in win.items):
                    app.processEvents()
                    if win.batch_dialog is not None:
                        dlg = win.batch_dialog
                        assert not dlg.selected() and len(dlg.urls) == 100
                        dlg.table.item(0, 0).setCheckState(ui.Qt.Checked)
                        dlg.submit.click()
                        reviewed = True
                    if time.monotonic() > until:
                        raise TimeoutError
                    time.sleep(0.012)
                fut.result()
            app.processEvents()
            assert reviewed
            # Native-only cases must not have received a parallel request from AeroGet.
            for i in (2, 3, 4, 5, 6, 7, 8, 9):
                assert not any(
                    path == f"/file{i}.agt7" and rng == "bytes=0-0" for path, rng, _ in server.requests
                )
            print("desktop", [(it.dest.name, it.status) for it in win.items])
            assert win.items[0].status == "完成" and win.items[0].dest.read_bytes() == DATA
            assert sorted(it.dest.name for it in win.items) == sorted(
                ["file0.agt7", "file1.agt7", "file10.agt7", "file11.agt7", "file12.agt7"]
            )
            assert all(it.status == "完成" and it.dest.read_bytes() == DATA for it in win.items)
            assert not list((win._queue_file().parent / "pending").glob("*.json"))
            print("Edge integration passed", hashlib.sha256(DATA).hexdigest())
        finally:
            win.close()
            server.shutdown()
            server.server_close()


if __name__ == "__main__":
    run()
