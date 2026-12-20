"""Edge preflight acceptance with two loopback servers and a temporary profile.

Run on Windows: python -B -X utf8 verify_edge_preflight.py
Uses installed Edge and Playwright; does not touch real settings or any site.
"""
from __future__ import annotations

import hashlib
import io
import os
import sys
import re
import tempfile
import threading
import time
import zipfile
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack, contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlsplit

from playwright.sync_api import sync_playwright
from PySide6.QtCore import QSettings, QTimer
from PySide6.QtWidgets import QApplication

from myidm import ui


CONTROL = "--control-suffix" in sys.argv[1:]
SUFFIX = "agt7" if CONTROL else "zip"
FILES = tuple(f"{name}.{SUFFIX}" for name in ("blocked", "slow", "allowed"))
EDGE = Path(os.environ.get("ProgramFiles(x86)", r"C:\Program Files (x86)")) / "Microsoft/Edge/Application/msedge.exe"


def fixture():
    from verify_edge_common import fixtures
    return fixtures()["zip"]


class FixtureHTTP(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, *_):
        pass

    def handle(self):
        try:
            super().handle()
        except (OSError, ConnectionError):
            pass

    def reply(self, code, data, headers=None, *, native=False):
        self.send_response(code)
        if not native:
            self.send_header("Connection", "close")
        self.send_header("Content-Length", str(len(data)))
        for key, value in (headers or {}).items():
            self.send_header(key, value)
        self.end_headers()
        if self.command == "HEAD":
            return
        if not native:
            self.close_connection = True
            self.wfile.write(data)
            return
        for i in range(0, len(data), 32768):
            self.wfile.write(data[i:i+32768])
            self.wfile.flush()
            time.sleep(.027)

    def do_HEAD(self):
        self.do_GET()

    def do_GET(self):
        url = urlsplit(self.path)
        name = url.path.lstrip("/")
        if not self.server.is_proxy and not name:
            links = "".join(f'<a id="{n.split(".")[0]}" download="{n}" href="/{n}">{n}</a><br>' for n in FILES)
            self.reply(200, links.encode("ascii"), {"Content-Type": "text/html; charset=utf-8"})
            return
        if name not in FILES:
            self.reply(404, b"")
            return
        request = dict(name=name, target=self.path, range=self.headers.get("Range"),
                       agent=self.headers.get("User-Agent", ""), when=time.monotonic(),
                       cookie=self.headers.get("Cookie"), auth=self.headers.get("Authorization"))
        self.server.requests.append(request)
        data = self.server.fixture
        native = not self.server.is_proxy
        if not native:
            if url.scheme != "http" or url.netloc != self.server.expected_netloc:
                self.reply(502, b"test proxy refuses non-fixture target")
                return
            if name == FILES[0]:
                self.reply(403, b"desktop access disallowed", {"Content-Type":"text/plain"})
                return
            if name == FILES[1]:
                self.server.slow_started.set()
                self.server.release.wait(8)
                return
        headers = {"Content-Type":"application/zip", "Accept-Ranges":"bytes", "ETag":'"local"'}
        if native and CONTROL:
            headers["Content-Type"]="application/octet-stream"
        else:
            presented = name if native else "allowed.zip"
            headers["Content-Disposition"]=f"attachment; filename={presented}"
        if request["range"]:
            match = re.fullmatch(r"bytes=(\d+)-(\d*)", request["range"])
            if not match:
                self.reply(416, b"", {"Content-Range":f"bytes */{len(data)}"})
                return
            first, last = match.groups()
            first, last = int(first), int(last) if last else len(data)-1
            if last >= len(data) or first > last:
                self.reply(416, b"", {"Content-Range":f"bytes */{len(data)}"})
                return
            headers["Content-Range"] = f"bytes {first}-{last}/{len(data)}"
            self.reply(206, data[first:last+1], headers, native=native)
            return
        self.reply(200, data, headers, native=native)

@contextmanager
def listener(data, *, proxy=False, target=None):
    server = ThreadingHTTPServer(("127.0.0.1", 0), FixtureHTTP)
    server.daemon_threads = True
    server.fixture = data
    server.is_proxy, server.expected_netloc = proxy, target
    server.requests = []
    server.release, server.slow_started = threading.Event(), threading.Event()
    thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval":.05}, daemon=True)
    thread.start()
    try:
        yield server
    finally:
        server.release.set()
        server.shutdown()
        server.server_close()
        thread.join(1)


def drive_edge(root, desktop_port, desktop_token, origin, sha, want_switch, switched, browser_env):
    assert EDGE.is_file(), EDGE
    extension = Path(ui.__file__).resolve().parent / "extension"
    saves = root / "edge-files"
    saves.mkdir()
    with sync_playwright() as pw:
        context = pw.chromium.launch_persistent_context(
            root / "edge-profile", executable_path=str(EDGE), headless=True,
            accept_downloads=True, downloads_path=saves, timeout=15000, env=browser_env,
            args=["--disable-extensions-except="+str(extension), "--load-extension="+str(extension),
                  "--no-first-run", "--no-default-browser-check", "--disable-background-networking",
                  "--no-proxy-server"],
        )
        try:
            worker = next(iter(context.service_workers), None) or context.wait_for_event("serviceworker", timeout=8000)
            prefix = worker.url.rsplit("/", 1)[0]
            page = context.pages[0]
            context.add_cookies([{"name":"qa_native","value":"isolated-fixture-only","url":origin}])
            context.new_cdp_session(page).send("Browser.setDownloadBehavior", {
                "behavior":"allow", "downloadPath":str(saves), "eventsEnabled":True})
            downloads = []
            page.on('download', lambda d: downloads.append((d.url, d.suggested_filename)))
            page.goto(origin + "/")
            opts = context.new_page()
            opts.goto(prefix + "/options.html")
            assert not opts.is_checked("#autoEnabled"), "takeover should remain default off"
            opts.fill("#port", str(desktop_port))
            opts.fill("#token", desktop_token)
            opts.locator("#autoEnabled").check()
            opts.fill("#autoTypes", SUFFIX)
            opts.fill("#autoMin", "1")
            opts.fill("#autoSites", "127.0.0.1")
            opts.click("#save")
            opts.get_by_text("已保存").wait_for(timeout=4000)
            rule_ok = worker.evaluate("""async ([port, suffix]) => {
              const x = await chrome.storage.local.get({...AUTO_DEFAULTS,...DEFAULTS});
              return x.autoEnabled===true && Number(x.port)===port && x.autoTypes===suffix &&
                     Number(x.autoMin)===1 && x.autoSites==="127.0.0.1" && !!x.token;
            }""", [desktop_port,SUFFIX])
            assert rule_ok, "isolated Edge test preferences did not save"
            worker.evaluate("""() => {
              globalThis.preflightAudit=[];
              globalThis.preflightQaRelease=false;
              const saved = postHandoff;
              postHandoff = async (cfg, stage, ticket, url, metadata) => {
                const started = performance.now();
                let ok = false;
                let result;
                try { result = await saved(cfg, stage, ticket, url, metadata); ok = true; }
                finally { preflightAudit.push({stage, url, ticket, ok, elapsed:performance.now()-started}); }
                if (stage === "prepare" && (url.endsWith("/allowed.zip") || url.endsWith("/allowed.agt7"))) {
                  const until=performance.now()+2100;
                  while (!preflightQaRelease && performance.now()<until) await new Promise(resolve=>setTimeout(resolve,25));
                  if (!preflightQaRelease) throw Error("isolated settings-change gate did not open");
                }
                return result;
              };
            }""")
            page.bring_to_front()
            summary = {}
            exercised_switch = False
            for filename in FILES:
                url = origin + "/" + filename
                page.locator("#" + filename.split(".")[0]).click(no_wait_after=True)
                deadline = time.monotonic() + 13
                samples = []
                while time.monotonic() < deadline:
                    info = worker.evaluate("""async url => {
                        const [d] = await chrome.downloads.search({url});
                        const known = new Set(globalThis.preflightAudit.filter(row=>row.url===url).map(row=>row.ticket));
                        const audit = globalThis.preflightAudit.filter(row=>known.has(row.ticket));
                        return {download:d&&[d.state,d.error,d.paused], audit,
                                eligibility:d&&[d.danger,d.totalBytes,d.filename,d.byExtensionId]};
                    }""", url)
                    stat = info.get("eligibility")
                    if stat and stat not in samples and len(samples)<12:
                        samples.append(stat)
                    if (filename == FILES[2] and not exercised_switch
                            and any(e["stage"] == "prepare" and e["ok"] for e in info["audit"])):
                        want_switch.set()
                        assert switched.wait(1.7), "Qt did not process the isolated proxy change"
                        exercised_switch = True
                        worker.evaluate("() => {globalThis.preflightQaRelease=true;}")
                    terminal = info["download"] and info["download"][0] != "in_progress"
                    if terminal and any(a["stage"] in ("start", "discard") for a in info["audit"]):
                        break
                    page.wait_for_timeout(60)
                else:
                    observed = worker.evaluate("async () => (await chrome.downloads.search({})).map(d=>[d.url,d.finalUrl,d.state,d.error,d.danger])")
                    raise TimeoutError((filename, info, observed, downloads, page.url, samples))
                prep = [event for event in info["audit"] if event["stage"] == "prepare"]
                assert len(prep) == 1, (filename, info)
                if filename == FILES[2]:
                    assert info["download"][:2] == ["interrupted", "USER_CANCELED"], info
                    assert prep[0]["ok"] and sum(a["stage"] == "start" and a["ok"] for a in info["audit"]) == 1, info
                    assert next(a for a in info["audit"] if a["stage"] == "start").get("url") is None
                    assert not (saves / filename).exists(), "duplicate native completed file"
                else:
                    assert info["download"][0] == "complete", info
                    assert not prep[0]["ok"] and not any(a["stage"] == "start" for a in info["audit"]), info
                    target = saves / filename
                    assert target.is_file() and hashlib.sha256(target.read_bytes()).hexdigest() == sha, filename
                    if filename == FILES[1]:
                        assert 850 <= prep[0]["elapsed"] <= 3150, "failure must be a bounded server-side preflight timeout"
                summary[filename] = (info["download"][0], round(prep[0]["elapsed"]), prep[0]["ticket"])
                print("EDGE PREFLIGHT", filename, summary[filename][:2], flush=True)
            assert exercised_switch, "pinned-route test did not run"
            return summary
        finally:
            context.close()


def main():
    data = fixture()
    sha = hashlib.sha256(data).hexdigest()
    with tempfile.TemporaryDirectory(prefix="aeroget-edge-preflight-") as temp:
        profile = Path(temp).resolve()
        # Edge's Windows profile broker needs native shell variables. Its
        # user data directory is still the fresh explicit Playwright path.
        browser_env = {**os.environ, "APPDATA": str(profile)}
        os.environ.update(APPDATA=str(profile), LOCALAPPDATA=str(profile), USERPROFILE=str(profile), HOME=str(profile),
                          NO_PROXY="localhost,127.0.0.1", QT_QPA_PLATFORM="offscreen")
        QSettings.setDefaultFormat(QSettings.IniFormat)
        QSettings.setPath(QSettings.IniFormat, QSettings.UserScope, str(profile))
        app = QApplication.instance() or QApplication([])
        with ExitStack() as stack:
            origin = stack.enter_context(listener(data))
            origin_name = "127.0.0.1:" + str(origin.server_port)
            proxy = stack.enter_context(listener(data, proxy=True, target=origin_name))
            alternate = stack.enter_context(listener(data, proxy=True, target=origin_name))
            desktop = profile / "desktop"
            desktop.mkdir()
            window = ui.MainWindow()
            try:
                window.show()
                config_parent = window._queue_file().resolve().parent
                assert config_parent.is_relative_to(profile), config_parent
                assert not window.items, "test must have an empty queue"
                window.e_dir.setText(str(desktop))
                window.cb_cat.setChecked(False)
                window.proxy_mode.setCurrentIndex(window.proxy_mode.findData("http"))
                window.e_proxy.setText("127.0.0.1:" + str(proxy.server_port))
                expected_proxy = f"http://127.0.0.1:{proxy.server_port}"
                assert window.selected_proxy() == expected_proxy
                markers = []
                timer = QTimer(window)
                timer.setInterval(45)
                timer.timeout.connect(lambda: markers.append(time.monotonic()))
                timer.start()
                non_allowed = []
                want_switch, switched = threading.Event(), threading.Event()
                with ThreadPoolExecutor(1) as pool:
                    result = pool.submit(drive_edge, profile, window.api_server.port,
                                         window.api_token, "http://" + origin_name, sha, want_switch, switched, browser_env)
                    deadline = time.monotonic() + 48
                    while not result.done() or any(it.atask is not None for it in window.items):
                        app.processEvents()
                        if want_switch.is_set() and not switched.is_set():
                            window.e_proxy.setText("127.0.0.1:" + str(alternate.server_port))
                            switched.set()
                        non_allowed.extend(it.url for it in window.items
                                            if urlsplit(it.url).path.lstrip("/") != FILES[2])
                        if time.monotonic() > deadline:
                            raise TimeoutError("isolated Edge or the desktop queue did not finish")
                        time.sleep(.009)
                    try:
                        summary = result.result()
                    except BaseException:
                        print('LOOPBACK HTTP REQUESTS', [(r['name'],r['range']) for r in origin.requests], [(r['name'],r['range']) for r in proxy.requests], flush=True)
                        raise
                timer.stop()
                assert not non_allowed, non_allowed
                assert len(window.items) == 1, [(it.dest.name, it.status) for it in window.items]
                item = window.items[0]
                assert item.ticket == summary[FILES[2]][2] and item.proxy == expected_proxy
                assert switched.is_set() and not alternate.requests, alternate.requests
                assert window.selected_proxy() != expected_proxy, "the temporary proxy did not actually change"
                assert item.dest.name == FILES[2] and item.dest.parent == desktop
                assert item.dest.read_bytes() == data
                assert list(desktop.iterdir()) == [item.dest]
                assert not list((config_parent / "pending").glob("*.json")), "preflight left a pending receipt"
                for filename in FILES:
                    origin_requests = [r for r in origin.requests if r["name"] == filename]
                    proxy_requests = [r for r in proxy.requests if r["name"] == filename]
                    assert origin_requests and all("Edg/" in r["agent"] for r in origin_requests), origin_requests
                    assert all("qa_native=isolated-fixture-only" in (r["cookie"] or "") for r in origin_requests), origin_requests
                    assert proxy_requests and proxy_requests[0]["range"] == "bytes=0-0", proxy_requests
                    assert all(r["cookie"] is None and r["auth"] is None for r in proxy_requests), "browser credentials copied"
                    if filename != FILES[2]:
                        assert len(proxy_requests) == 1, "a failed preflight triggered another desktop transfer"
                    else:
                        assert len(proxy_requests) >= 2, "allowed content did not transfer via the same proxy"
                slow_at = next(r["when"] for r in proxy.requests if r["name"] == FILES[1])
                heartbeats = [tick for tick in markers if slow_at+.12 <= tick <= slow_at+.80]
                assert len(heartbeats) >= 8, ("Qt event loop stalled during stalled preflight", heartbeats)
                print("PREFLIGHT FAIL-CLOSED PASS", "native SHA256", sha,
                      "desktop unique", item.dest.name, "Qt ticks during pending probe", len(heartbeats), flush=True)
            finally:
                window.close()
                app.processEvents()


if __name__ == "__main__":
    main()

