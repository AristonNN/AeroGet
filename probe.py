import json
import subprocess
import sys
import tempfile
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from verify_windows_exe import isolated_env, local_api, make_zip, wait_for

exe = Path(sys.argv[1] if len(sys.argv) > 1 else "dist101/AeroGet/AeroGet.exe").resolve()
payload = make_zip()


class Local(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def do_GET(self):
        raw = payload
        kind = "application/zip"
        n = self.server.counts.get(self.path, 0)
        self.server.counts[self.path] = n + 1
        if self.path == "/report.zip":
            raw = b'{"error":"document not available"}'
            kind = "application/json"
        if self.path == "/single.zip" and n:
            self.send_error(403)
            return
        self.send_response(200)
        self.send_header("Content-Type", kind)
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)


def test(r):
    env = isolated_env(r)
    env["QT_QPA_PLATFORM"] = "offscreen"
    home = Path(env["APPDATA"]) / "myidm-v101-independent"
    dest = Path(env["USERPROFILE"]) / "Downloads"

    def queue():
        return json.loads((home / "queue.json").read_text("utf8"))["items"]

    def launch():
        p = subprocess.Popen([str(exe)], env=env, cwd=r, creationflags=subprocess.CREATE_NO_WINDOW)
        children.append(p)

        def boot():
            api = json.loads((home / "api.json").read_text("utf8"))
            if api.get("port") and children[-1].poll() is None:
                s, obj = local_api(api["port"], api["token"], "/ping")
                if s == 200:
                    print("new process ready; ping version:", obj.get("version"), flush=True)
                    return api

        api = wait_for(boot, 9, "No separate second process")
        ports.append(api["port"])
        return lambda path, body: local_api(api["port"], api["token"], path, body)

    first = launch()
    assert first("/ping", None)[1]["version"] == "1.0.1"
    assert first("/add", {"url": url + "report.zip"})[0] == 200
    wait_for(
        lambda: any(
            i["url"] == url + "report.zip"
            and i["status"] not in ["准备", "下载中", "排队", "校验中", "完成"]
            for i in queue()
        ),
        10,
        "error body accepted",
    )
    assert not (dest / "report.zip").exists()
    print("JSON rejected", queue()[0]["status"], flush=True)
    for name in ["test-A.zip", "test-B.zip"]:
        assert first("/add", {"url": url + name})[0] == 200
        wait_for(
            lambda: (
                (dest / name).exists()
                and (dest / name).read_bytes() == payload
                and any(Path(i["dest"]).name == name and i["status"] == "完成" for i in queue())
            ),
            8,
            "not saved",
        )
        other = subprocess.Popen([str(exe)], env=env, cwd=r, creationflags=subprocess.CREATE_NO_WINDOW)
        children.append(other)
        assert other.wait(timeout=6) == 0
        assert json.loads((home / "api.json").read_text("utf8"))["port"] == ports[0]
        assert first("/ping", None)[0] == 200
    assert len(queue()) == 3
    print("duplicate launches did not replace port or queue", flush=True)
    children[0].terminate()
    children[0].wait(timeout=5)
    again = launch()
    assert again("/ping", None)[0] == 200 and len(queue()) == 3
    print("restart after forced shutdown OK")


with (
    tempfile.TemporaryDirectory(dir=Path.cwd()) as d,
    ThreadingHTTPServer(("127.0.0.1", 0), Local) as server,
):
    server.counts = {}
    threading.Thread(target=server.serve_forever, daemon=True).start()
    children = []
    ports = []
    url = f"http://127.0.0.1:{server.server_port}/"
    try:
        test(Path(d))
    finally:
        for p in children:
            if p.poll() is None:
                p.terminate()
            p.wait(timeout=8)
        server.shutdown()
