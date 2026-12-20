"""Isolated Edge QA. Browser sandbox stays on; no daily profile or settings."""
from __future__ import annotations
from contextlib import contextmanager, suppress
from pathlib import Path
from tempfile import TemporaryDirectory
import os
import re
import json
import subprocess
import time

from playwright.sync_api import sync_playwright


def _wait_row(path, seconds):
    start = time.monotonic()
    while time.monotonic() - start < seconds:
        try:
            rows = path.read_text(encoding="ascii").splitlines()
            if (len(rows) == 2 and rows[0].isdigit() and 1 <= int(rows[0]) <= 65535
                    and re.fullmatch(r"/devtools/browser/[a-f0-9-]{36}", rows[1])):
                return rows[0], rows[1]
        except (OSError, UnicodeError):
            pass
        time.sleep(.12)
    raise TimeoutError(f"Isolated Edge did not open a loopback DevTools endpoint in {seconds:g}s.")


@contextmanager
def open_isolated_edge(playwright, root, extension, *, timeout=15, local_only=False):
    root = Path(root).resolve(strict=True)
    extension = Path(extension).resolve(strict=True)
    edge = Path(os.environ["ProgramFiles(x86)"]) / "Microsoft" / "Edge" / "Application" / "msedge.exe"
    profile = root / "ep"
    log = root / "edge-boot.log"
    if profile.exists():
        raise RuntimeError("Fresh temporary browser profile required.")
    if not (extension/"manifest.json").is_file() or not edge.is_file():
        raise RuntimeError("Candidate extension or Microsoft Edge not found.")
    args = [str(edge),"--headless=new","--no-first-run","--disable-sync",
            "--disable-component-update","--no-default-browser-check",
            "--disable-background-networking","--remote-debugging-address=127.0.0.1",
            "--remote-debugging-port=0",f"--user-data-dir={profile}",
            f"--disable-extensions-except={extension}",f"--load-extension={extension}",
            "--enable-logging=stderr"]
    if local_only:
        args += ["--no-proxy-server","--host-resolver-rules=MAP * ~NOTFOUND,EXCLUDE 127.0.0.1"]
    args.append("about:blank")
    browser = None
    with log.open("wb") as fd:
        proc = subprocess.Popen(args,stdin=subprocess.DEVNULL,stdout=fd,stderr=fd,
                                creationflags=subprocess.CREATE_NO_WINDOW)
        try:
            try:
                port, path = _wait_row(profile/"DevToolsActivePort",timeout)
                browser = playwright.chromium.connect_over_cdp("ws://127.0.0.1:"+port+path,timeout=5_000)
                context = browser.contexts[0]
                expected=json.loads((extension/"manifest.json").read_text(encoding="utf-8"))
                start=time.monotonic(); worker=None; checked=set()
                # Edge can start built-in component workers first. They are not the
                # unpacked AeroGet candidate and must never be used for pairing.
                while worker is None and time.monotonic()-start<9:
                    for candidate in context.service_workers:
                        if not candidate.url.endswith("/background.js") or candidate.url in checked:continue
                        checked.add(candidate.url)
                        try:
                            manifest=candidate.evaluate("({name:chrome.runtime.getManifest().name,version:chrome.runtime.getManifest().version})")
                        except Exception:
                            continue
                        if manifest=={k:expected[k] for k in ("name","version")}:
                            worker=candidate;break
                    if not worker: context.pages[0].wait_for_timeout(100)
                if worker is None:
                    raise RuntimeError("The expected unpacked AeroGet candidate worker did not start within 9s.")
            except Exception as exc:
                detail = log.read_text(encoding="utf-8",errors="replace").splitlines()[-5:]
                raise RuntimeError("EDGE PREFLIGHT FAILED: "+str(exc)+"\n"+"\n".join(detail)) from exc
            yield context, worker
        finally:
            if browser is not None:
                with suppress(Exception):
                    browser.new_browser_cdp_session().send("Browser.close")
                with suppress(Exception):
                    browser.close()
            if proc.poll() is None:
                try:
                    proc.wait(3)
                except subprocess.TimeoutExpired:
                    proc.terminate()
                    try:
                        proc.wait(3)
                    except subprocess.TimeoutExpired:
                        proc.kill()
                        proc.wait(3)


if __name__ == "__main__":
    with TemporaryDirectory(prefix="ae-",ignore_cleanup_errors=True) as root, sync_playwright() as pw:
        ext=Path(__file__).resolve().parent / "edge-hls-oneclick-preview"
        with open_isolated_edge(pw,root,ext) as (context,worker):
            print("EDGE PREFLIGHT PASS: fresh headless Edge, standard sandbox, loopback-only CDP, extension",
                  worker.evaluate("chrome.runtime.getManifest().version"),flush=True)
