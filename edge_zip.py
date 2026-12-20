import json
import subprocess
import sys
import tempfile
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from playwright.sync_api import sync_playwright

from verify_edge_common import fixtures
from verify_windows_exe import isolated_env, local_api, wait_for

exe = Path(sys.argv[1] if len(sys.argv) > 1 else "dist101/AeroGet/AeroGet.exe").resolve()
ext = exe.parent / "_internal" / "myidm" / "extension"
KIND = "pdf" if "--pdf" in sys.argv else "zip"
STANDARD = "--standard" in sys.argv
SUFFIX = "." + KIND if STANDARD else ".agt7"
DATA = fixtures()[KIND]
print("fixture size:", len(DATA))


CASES = ("normal",) if KIND == "pdf" else ("normal", "blocked", "expired", "error", "disguised")


class Files(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_GET(self):
        if self.path == "/":
            raw = b"".join(
                f'<a download="{i}.{KIND}" id="{i}" href="/{i}{SUFFIX}">{i}</a><br>'.encode() for i in CASES
            )
            self.send_response(200)
            self.send_header("Content-Type", "text/html")
            self.end_headers()
            self.wfile.write(raw)
            return
        if not self.path.endswith(SUFFIX):
            self.send_error(404)
            return
        browser = "Edg/" in self.headers.get("User-Agent", "")
        name = self.path[1:].split(".")[0]
        mime = "application/" + KIND if STANDARD else "application/octet-stream"
        body = DATA
        if not browser:
            self.server.counts[name] = self.server.counts.get(name, 0) + 1
            if name == "blocked" or (name == "expired" and self.server.counts[name] > 1):
                self.send_error(403)
                return
            if name == "disguised" and self.server.counts[name] > 1:
                body = b'{"error":"unavailable"}'.ljust(len(DATA))
                mime = "application/" + KIND
            elif name == "error":
                body = b'{"error":"download unavailable"}'
                mime = "application/json"
            else:
                mime = "application/" + KIND
        self.send_response(200)
        self.send_header("Content-Type", mime)
        self.send_header("Content-Length", str(len(body)))
        if STANDARD or not browser:
            self.send_header("Content-Disposition", 'attachment; filename="' + name + "." + KIND + '"')
        self.end_headers()
        try:
            for i in range(0, len(body), 32768):
                self.wfile.write(body[i : i + 32768])
                if browser:
                    time.sleep(0.03)
        except OSError:
            pass


def test(root, server):
    env = isolated_env(root)
    env["QT_QPA_PLATFORM"] = "offscreen"
    profile = Path(env["APPDATA"]) / "myidm-v101-independent"
    dest = Path(env["USERPROFILE"]) / "Downloads"
    manual = None
    if "--flclash" in sys.argv:
        from myidm.core import proxy

        endpoint = proxy.windows_settings().endpoint("https://example.invalid/")
        assert endpoint.host == "127.0.0.1" and endpoint.kind == "http" and not endpoint.auth
        address = f"127.0.0.1:{endpoint.port}"
        manual = "http://" + address
        profile.mkdir()
        (profile / "appearance.ini").write_text(
            "[network]\nmode=http\naddress=" + address + "\n", encoding="utf8"
        )
        print("Isolated app route", manual)
    proc = subprocess.Popen([str(exe)], cwd=root, env=env, creationflags=subprocess.CREATE_NO_WINDOW)
    try:

        def boot():
            cfg = json.loads((profile / "api.json").read_text("utf8"))
            if cfg["port"] and local_api(cfg["port"], cfg["token"], "/ping")[0] == 200:
                return cfg

        cfg = wait_for(boot, 12, "desktop startup")
        origin = "http://127.0.0.1:" + str(server.server_port)
        folder = root / "edge-files"
        folder.mkdir()
        with sync_playwright() as pw:
            ctx = pw.chromium.launch_persistent_context(
                root / "edge",
                executable_path=r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
                headless=True,
                accept_downloads=True,
                downloads_path=folder,
                timeout=16000,
                args=[
                    "--disable-extensions-except=" + str(ext),
                    "--load-extension=" + str(ext),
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
                print("Edge:", ctx.browser.version)
                page = ctx.pages[0]
                ctx.new_cdp_session(page).send(
                    "Browser.setDownloadBehavior",
                    {"behavior": "allow", "downloadPath": str(folder), "eventsEnabled": True},
                )
                page.goto(origin + "/")
                opts = ctx.new_page()
                opts.goto(worker.url.rsplit("/", 1)[0] + "/options.html")
                opts.fill("#port", str(cfg["port"]))
                opts.fill("#token", cfg["token"])
                opts.check("#autoEnabled")
                opts.fill("#autoTypes", KIND)
                opts.fill("#autoMin", "1")
                opts.fill("#autoSites", "127.0.0.1")
                opts.click("#save")
                opts.get_by_text("已保存").wait_for(timeout=5000)
                page.bring_to_front()
                for name in CASES:
                    page.locator("#" + name).click(no_wait_after=True)
                    target = origin + "/" + name + SUFFIX

                    def finished():
                        state = worker.evaluate(
                            r"async u=>{const [d]=await chrome.downloads.search({url:u});return d&&[d.state,d.error,/\.(zip|pdf)$/i.test(d.filename)]}",
                            target,
                        )
                        if state and state[0] != "in_progress":
                            return state

                    state = wait_for(finished, 9, "native download")
                    page.wait_for_timeout(900)
                    rows = json.loads((profile / "queue.json").read_text("utf8"))["items"]
                    native = folder / (name + "." + KIND)
                    files = list(dest.glob(name + ".*"))
                    print(
                        name,
                        "Edge",
                        state,
                        "Edge complete:",
                        native.is_file() and native.read_bytes() == DATA,
                        "AeroGet",
                        [i["status"] for i in rows if i["url"] == target],
                        "desktop files:",
                        [(p.name, p.stat().st_size, p.read_bytes() == DATA) for p in files],
                        "requests",
                        server.counts.get(name),
                        flush=True,
                    )
                    if name == "normal":
                        assert state[:2] == ["interrupted", "USER_CANCELED"] and not native.exists()
                        assert (
                            len(rows) == 1
                            and rows[0]["status"] == "完成"
                            and rows[0].get("proxy") == manual
                        )
                        assert len(files) == 1 and files[0].read_bytes() == DATA
                    else:
                        assert state[0] == "complete" and native.read_bytes() == DATA and not files
                        assert not any(i["url"] == target for i in rows)
                        assert server.counts[name] >= (2 if name in ("expired", "disguised") else 1)
                assert not list(dest.glob(".aeroget-*"))
            finally:
                ctx.close()
    finally:
        if proc.poll() is None:
            proc.terminate()
        proc.wait(timeout=6)


with (
    tempfile.TemporaryDirectory(dir=Path.cwd()) as d,
    ThreadingHTTPServer(("127.0.0.1", 0), Files) as server,
):
    server.counts = {}
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        test(Path(d), server)
    finally:
        server.shutdown()
