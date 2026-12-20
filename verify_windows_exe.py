"""Isolated Windows EXE acceptance for the AeroGet 1.0 onedir candidate.

Run from this independent source root: python -B -X utf8 verify_windows_exe.py
The parent test harness uses Python; child EXE launches with no Python in PATH.
Only a temporary profile/local origin is used. Never pass the installed EXE.
"""
from __future__ import annotations

import argparse
import hashlib
import http.client
import io
import json
import os
import shutil
import struct
import subprocess
import tempfile
import threading
import time
import zipfile
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parent
EXPECTED = "1.0.1"
ARCH_X64 = 0x8664


def require(yes, why):
    if not yes:
        raise AssertionError(why)


def isolated_env(root):
    root = root.resolve()
    profile = root / "profile"
    roam = profile / "AppData" / "Roaming"
    local = profile / "AppData" / "Local"
    temp = root / "temp"
    for folder in (roam, local, temp, profile / "Downloads"):
        folder.mkdir(parents=True, exist_ok=True)
    windows = Path(os.environ.get("SystemRoot", r"C:\Windows"))
    system_paths = [str(windows / "System32")]
    omit = {"VIRTUAL_ENV", "CONDA_PREFIX", "HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "NO_PROXY",
            "QT_PLUGIN_PATH", "QML2_IMPORT_PATH", "QML_IMPORT_PATH"}
    env = {k: v for k, v in os.environ.items()
           if not k.upper().startswith(("PYTHON", "PYINSTALLER", "_PYI_", "QT_", "CONDA_"))
           and k.upper() not in omit}
    env.update(PATH=os.pathsep.join(system_paths), HOME=str(profile), USERPROFILE=str(profile),
               APPDATA=str(roam), LOCALAPPDATA=str(local), TEMP=str(temp), TMP=str(temp),
               HOMEDRIVE=profile.drive, HOMEPATH=str(profile)[len(profile.drive):],
               NO_PROXY="127.0.0.1,localhost")
    require(not any(shutil.which(name, path=env["PATH"]) for name in ("python.exe", "pythonw.exe", "py.exe")), "Python or its launcher is unexpectedly on the child PATH")
    return env


def peek_pe(path):
    with path.open("rb") as f:
        require(f.read(2) == b"MZ", "not a Windows executable")
        f.seek(0x3c)
        pe_offset = struct.unpack("<I", f.read(4))[0]
        f.seek(pe_offset)
        require(f.read(4) == b"PE\0\0", "invalid executable header")
        return struct.unpack("<H", f.read(2))[0]


def wait_for(fn, timeout, why):
    deadline = time.monotonic() + timeout
    last = None
    while time.monotonic() < deadline:
        try:
            result = fn()
            if result:
                return result
        except (OSError, ValueError, http.client.HTTPException) as exc:
            last = exc
        time.sleep(0.06)
    raise TimeoutError(f"{why}; last transient error: {type(last).__name__ if last else 'none'}")


def make_zip():
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("readme.txt", b"AeroGet 1.0 candidate fixture only.\n")
        z.writestr("bytes.bin", bytes(range(256)) * 700)
    return buffer.getvalue()


@contextmanager
def origin(payload):
    hits = []

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *_):
            pass

        def do_HEAD(self):
            self.respond(False)

        def do_GET(self):
            self.respond(True)

        def respond(self, sending):
            if self.path != "/qa-direct.zip":
                self.send_error(404)
                return
            range_header = self.headers.get("Range")
            hits.append((self.command, range_header))
            start, stop = 0, len(payload) - 1
            if range_header:
                try:
                    low, high = range_header.removeprefix("bytes=").split("-", 1)
                    start = int(low)
                    stop = min(stop, int(high)) if high else stop
                    require(0 <= start <= stop, "range outside archive")
                except (ValueError, AssertionError):
                    self.send_response(416)
                    self.send_header("Content-Range", f"bytes */{len(payload)}")
                    self.send_header("Content-Length", "0")
                    self.end_headers()
                    return
            self.send_response(206 if range_header else 200)
            if range_header:
                self.send_header("Content-Range", f"bytes {start}-{stop}/{len(payload)}")
            self.send_header("Accept-Ranges", "bytes")
            self.send_header("Content-Type", "application/zip")
            self.send_header("Content-Disposition", 'attachment; filename="qa-direct.zip"')
            self.send_header("Content-Length", str(stop - start + 1))
            self.send_header("ETag", '"qa-candidate-local-fixture-v1"')
            self.end_headers()
            if sending:
                try:
                    self.wfile.write(payload[start:stop+1])
                except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
                    pass

    with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as srv:
        th = threading.Thread(target=lambda: srv.serve_forever(poll_interval=0.03), daemon=True)
        th.start()
        try:
            yield f"http://127.0.0.1:{srv.server_port}/qa-direct.zip", hits
        finally:
            srv.shutdown()
            th.join(3)


def local_api(port, token, path, payload=None):
    connection = http.client.HTTPConnection("127.0.0.1", int(port), timeout=2)
    try:
        headers = {"X-AeroGet-Token": token, "Connection": "close"}
        body = None
        if payload is not None:
            headers["Content-Type"] = "application/json"
            body = json.dumps(payload).encode("utf-8")
        connection.request("GET" if payload is None else "POST", path, body, headers)
        response = connection.getresponse()
        return response.status, json.loads(response.read())
    finally:
        connection.close()


def monitor_windows(pid, env, *, close=False):
    win = Path(env.get("SystemRoot") or env.get("SYSTEMROOT") or r"C:\Windows") / "System32" / "WindowsPowerShell" / "v1.0" / "powershell.exe"
    action = ("[string]($p.CloseMainWindow())" if close else
              "[pscustomobject]@{ title=$p.MainWindowTitle; handle=[Int64]$p.MainWindowHandle; runtime=@($p.Modules | Where-Object { $_.ModuleName -like 'python3*.dll' } | ForEach-Object FileName) } | ConvertTo-Json -Compress")
    proc = subprocess.run(
        [str(win), "-NoProfile", "-NonInteractive", "-Command",
         f"$p=Get-Process -Id {int(pid)} -ErrorAction SilentlyContinue; if($p){{{action}}}"],
        capture_output=True, env=env, timeout=8, creationflags=subprocess.CREATE_NO_WINDOW,
    )
    raw = proc.stdout.decode(errors="replace").strip()
    if not raw:
        return None
    if close:
        return raw.lower() == "true"
    return json.loads(raw)


def execute(exe, *, offscreen=False):
    require(exe.is_file() and exe.is_relative_to(ROOT), "candidate must be under the independent v1.0 root")
    require(peek_pe(exe) == ARCH_X64, "Windows EXE is not x64")
    runtime = exe.parent / "_internal"
    require(runtime.is_dir(), "missing portable _internal folder")
    require(list(runtime.glob("python3*.dll")), "expected bundled Python DLL not found under _internal")
    with exe.open("rb") as candidate_file:
        identity = hashlib.file_digest(candidate_file, "sha256").hexdigest()
    print("PASS PE x64 + portable runtime; SHA-256", identity, flush=True)

    with tempfile.TemporaryDirectory(prefix="aeroget-v10-exe-qa-") as d:
        root = Path(d).resolve()
        env = isolated_env(root)
        cwd = root / "cwd"
        cwd.mkdir()
        probe = root / "selftest.json"
        rc = subprocess.run([str(exe), "--self-test", "--self-test-report", str(probe)],
                            cwd=cwd, env=env, creationflags=subprocess.CREATE_NO_WINDOW, timeout=32).returncode
        require(rc == 0 and probe.is_file(), f"bundled --self-test rc={rc}, JSON report missing or failed")
        selftest = json.loads(probe.read_text(encoding="utf-8-sig"))
        require(selftest.get("ok") is True, "bundled self-test reported a failure")
        require(EXPECTED in str(selftest.get("version", "")), "self-test did not report expected application version")
        require(not list(Path(env["APPDATA"]).glob("myidm*")), "self-test touched an app config")
        print("PASS frozen self-test, version", selftest["version"], "with Python absent from child PATH", flush=True)

        if offscreen:
            env["QT_QPA_PLATFORM"] = "offscreen"
        startup = subprocess.STARTUPINFO()
        startup.dwFlags |= subprocess.STARTF_USESHOWWINDOW
        startup.wShowWindow = 0 if offscreen else 7  # Native test starts minimized without activating.
        proc = subprocess.Popen([str(exe)], cwd=cwd, env=env, startupinfo=startup,
                                stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                creationflags=subprocess.CREATE_NO_WINDOW)
        profile = Path(env["APPDATA"]) / "myidm-v101-independent"
        profile_json = profile / "api.json"

        def ping_running():
            require(proc.poll() is None, f"native normal launch exited with returncode={proc.returncode}")
            api = json.loads(profile_json.read_text(encoding="utf-8-sig"))
            port = int(api.get("port", 0))
            if not 0 < port < 65536:
                return False
            status, obj = local_api(port, api["token"], "/ping")
            return api if status == 200 and obj.get("name") == "AeroGet" else False

        try:
            api = wait_for(ping_running, 30, "isolated candidate never became ready")
            print("PASS EXE normal entry created temporary config and its API replied", flush=True)
            modules = monitor_windows(proc.pid, env)
            loaded_python = modules.get("runtime", []) if modules else []
            require(loaded_python and all(Path(dll).resolve().is_relative_to(runtime) for dll in loaded_python),
                    "frozen process did not show a Python DLL loaded from the adjacent portable runtime")
            print("PASS running EXE loads its Python DLL from adjacent _internal, not globally installed Python", flush=True)
            native_window = False
            if not offscreen:
                def title_for():
                    record = monitor_windows(proc.pid, env)
                    return record if record and record.get("handle") and record.get("title") else False
                try:
                    title = wait_for(title_for, 6, "No Win32 window title/handle in the current desktop session")
                except TimeoutError:
                    print("UNVERIFIED native title and close: no Win32 window handle in this execution session", flush=True)
                else:
                    require(EXPECTED in title["title"], f"native main window wrong version: {title['title']!r}")
                    native_window = True
                    print("PASS real native window, title:", title["title"], flush=True)
            else:
                print("SKIP native window/title, offscreen fallback requested", flush=True)

            payload = make_zip()
            with origin(payload) as (url, hits):
                port = int(api["port"])
                status, body = local_api(port, api["token"], "/add", {"url": url})
                require(status == 200 and body.get("ok") is True, "Actual EXE did not accept the verified local receipt")
                downloads = Path(env["USERPROFILE"]) / "Downloads"
                final = wait_for(lambda: next((p for p in downloads.rglob("qa-direct.zip") if p.stat().st_size == len(payload)), None),
                                 16, "ordinary ZIP did not finish in isolated download folder")
                require(final.resolve().is_relative_to(root), "output escaped isolated folder")
                require(final.read_bytes() == payload, "download differs from origin")
                with zipfile.ZipFile(final) as z:
                    require(z.testzip() is None and len(z.namelist()) == 2, "downloaded ZIP failed CRC")
                require(any(verb == "GET" for verb, _ in hits), "origin did not see real download traffic")
                print("PASS EXE accepted a local file and downloaded identical, valid ZIP bytes; SHA-256",
                      hashlib.sha256(payload).hexdigest(), flush=True)

            native_close = native_window and monitor_windows(proc.pid, env, close=True)
            if native_close:
                require(proc.wait(timeout=8) == 0, "main-window close returned nonzero")
                require((profile / "queue.json").is_file(), "normal exit did not save isolated queue")
                print("PASS normal native window close and clean exit code 0", flush=True)
            elif offscreen:
                print("SKIP native graceful close, offscreen no-window fallback", flush=True)
            elif native_window:
                raise AssertionError("Native candidate did not receive a normal close request")
            else:
                raise AssertionError("Native window/title/close unverified; EXE API and download checks passed")
        finally:
            if proc.poll() is None:
                proc.terminate()
                proc.wait(timeout=8)
            require(not any((Path(env["APPDATA"]) / tag).exists() for tag in
                            ("myidm", "myidm-v08-dev", "myidm-v09-dev")),
                    "candidate touched a legacy profile name even inside isolation")


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--exe", type=Path, default=ROOT / "dist" / "AeroGet" / "AeroGet.exe")
    p.add_argument("--offscreen", action="store_true", help="API fallback only; no native shell or graceful-close claim")
    p.add_argument("--harness-only", action="store_true", help="test fixture/protection without launching a candidate")
    args = p.parse_args()
    if args.harness_only:
        body = make_zip()
        with origin(body) as (url, hits):
            port = url.split(":")[2].split("/")[0]
            c = http.client.HTTPConnection("127.0.0.1", int(port), timeout=2)
            c.request("GET", "/qa-direct.zip", headers={"Range": "bytes=3-19"})
            res = c.getresponse()
            require(res.status == 206 and res.read() == body[3:20] and hits == [("GET", "bytes=3-19")],
                    "isolated origin failed byte-exact range response")
            c.close()
        print("PASS fixture-only: local range and valid ZIP, no executable launched")
        return
    execute(args.exe.resolve(), offscreen=args.offscreen)


if __name__ == "__main__":
    main()

