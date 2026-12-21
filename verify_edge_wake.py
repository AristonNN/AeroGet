"""Windows-only Edge smoke test with an isolated native host, local site and queue."""
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import io
import json
import zipfile
from pathlib import Path
import secrets
import shutil
import socket
import subprocess
import tempfile
import threading
import time

from playwright.sync_api import sync_playwright
import edge_wake

ROOT = Path(__file__).resolve().parent
def archive(size):
    buf=io.BytesIO()
    with zipfile.ZipFile(buf,"w") as z:
        z.writestr("fixture.bin",bytes(size - 98 - 2*len("fixture.bin")))
    assert len(buf.getvalue())==size
    return buf.getvalue()


PAYLOAD = archive(10_242_733)
DRIVER = r'''
import os, runpy, sys, time, traceback
from pathlib import Path
base = Path(__file__).resolve().parent
os.environ.update({k:str(base) for k in ("APPDATA","LOCALAPPDATA","HOME","USERPROFILE")})
os.environ.update(QT_QPA_PLATFORM="offscreen",NO_PROXY="localhost,127.0.0.1")
sys.path.insert(0,str(base))
try:
    with (base/"started").open("a") as log:
        print("start",file=log)
    from myidm import ui
    from PySide6.QtCore import QTimer
    class Isolated(ui.MainWindow):
        def __init__(self):
            super().__init__()
            assert self._queue_file().is_relative_to(base) and not self.items
            self.e_dir.setText(str(base/"received"))
            self.cb_cat.setChecked(False)
            self.timer=QTimer(self)
            self.timer.timeout.connect(self.stop)
            self.timer.start(200)
            self.sp_tasks.setValue(1)
            QTimer.singleShot(100000,self.close)
        def stop(self):
            if any(it.status=="排队" for it in self.edge_rows):
                (base/"queued").touch()
            if any(it.status=="准备" and it.task is None for it in self.edge_rows):
                (base/"preparing").touch()
            if (base/"minimize").exists() and not (base/"minimized").exists():
                self.showMinimized()
                if self.isMinimized(): (base/"minimized").touch()
            if self.edge_rows and not (base/"visible").exists():
                row=len(self.items)
                if (not self.table.isRowHidden(row) and not self.empty.isVisible()
                    and self.table.item(row,0).text()==self.edge_rows[0].dest.name
                    and self.table.item(row,5).text()=="下载中" and self.edge_rows[0].done>0):
                    (base/"visible").touch()
            if (base/"stop").exists(): self.close()
    ui.MainWindow=Isolated
    runpy.run_path(str(base/"launcher.py"),run_name="__main__")
except BaseException:
    (base/"exit").write_text(traceback.format_exc())
'''


class Site(BaseHTTPRequestHandler):
    def log_message(self,*args):
        pass

    def do_GET(self):
        if self.path=="/":
            self.send_response(200)
            self.send_header("Content-Type","text/html")
            self.end_headers()
            self.wfile.write(b'<a href="/get">first</a><a href="/fail">second</a>'
                             b'<a href="/warm">warm</a><a href="/min">mini</a>'
                             b'<a href="/burst1">one</a><a href="/burst2">two</a>')
            return
        if self.path=="/warm":
            self.send_response(302)
            self.send_header("Location","/archive")
            self.end_headers()
            return
        name = "fixture.xyz" if self.path=="/get" else self.path[1:]+".xyz"
        payload=PAYLOAD
        if self.path=="/archive":
            # Use a neutral attachment name on the local HTTP fixture. Still
            # validate the archive by MIME and exercise 206 range negotiation.
            name="delayed.xyz"
        if self.path=="/archive" and self.headers.get("Range"):
            a,b=map(int,self.headers["Range"].split("=")[1].split("-"))
            if a==b==0 and not getattr(self.server,"delayed",False):
                self.server.delayed=True
                time.sleep(4)
            self.send_response(206)
            self.send_header("Content-Range",f"bytes {a}-{b}/{len(PAYLOAD)}")
            payload=PAYLOAD[a:b+1]
        else:
            self.send_response(200)
        self.send_header("Content-Disposition",'attachment; filename="'+name+'"')
        self.send_header("Content-Type","application/zip" if self.path=="/archive" else "application/octet-stream")
        self.send_header("Content-Length",str(len(payload)))
        self.end_headers()
        try:
            for start in range(0,len(payload),81920):
                self.wfile.write(payload[start:start+81920])
                if "Edg/" in self.headers.get("User-Agent",""):
                    time.sleep(.035)
                elif self.path in ("/get","/burst1","/burst2"):
                    time.sleep(.016)
        except OSError:
            pass


def test(base, host):
    ext=base/"myidm/extension"
    shutil.copytree(ROOT/"myidm",base/"myidm",ignore=shutil.ignore_patterns("__pycache__"))
    wake=ext/"wake.js"
    wake.write_text(wake.read_text("utf8").replace('"com.aeroget.wake"',json.dumps(host)),"utf8")
    shutil.copyfile(ROOT/"Start-Integrated-Preview.py",base/"launcher.py")
    (base/"Start-Integrated-Preview.py").write_text(DRIVER,"utf8")
    (base/"received").mkdir()
    cfg=base/"AeroGet-1.2.0-Independent/Roaming/myidm-v120-independent/api.json"
    cfg.parent.mkdir(parents=True)
    with socket.socket() as sock:
        sock.bind(("127.0.0.1",0))
        port=sock.getsockname()[1]
    token=secrets.token_urlsafe(32)
    cfg.write_text(json.dumps(dict(port=port,token=token)),"utf8")
    binary,origin=edge_wake.install(base,base/"host",host)
    for msg,caller in [(b'{"action":"other"}',origin),(b'{"action":"wake"}',"chrome-extension://invalid/")]:
        r=subprocess.run([str(binary),caller],input=len(msg).to_bytes(4,"little")+msg,capture_output=True,timeout=5)
        assert r.returncode!=0 and not r.stdout and not (base/"started").exists()
    print("PASS invalid origin and command denied",flush=True)
    with ThreadingHTTPServer(("127.0.0.1",0),Site) as server,sync_playwright() as pw:
        threading.Thread(target=server.serve_forever,daemon=True).start()
        ctx=pw.chromium.launch_persistent_context(base/"browser",headless=True,accept_downloads=True,
            downloads_path=base/"native",executable_path=r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
            args=["--no-proxy-server","--disable-sync","--disable-background-networking","--no-first-run",
                  "--disable-extensions-except="+str(ext),"--load-extension="+str(ext)])
        try:
            worker=next(iter(ctx.service_workers),None) or ctx.wait_for_event("serviceworker",timeout=8000)
            assert worker.url.startswith(origin), (worker.url,origin)
            worker.evaluate("cfg=>chrome.storage.local.set(cfg)",dict(port=port,token=token,pairingVerifiedPort=port))
            popup=ctx.pages[0]
            popup.set_default_timeout(6000)
            popup.goto(origin+"popup.html")
            popup.click("#full")
            popup.get_by_text("全类型接管 · 自动唤醒",exact=False).wait_for()
            popup.goto(origin+"options.html")
            popup.wait_for_function("document.querySelector('#autoAll').checked")
            assert popup.is_checked("#autoEnabled") and popup.is_checked("#autoWake")
            assert popup.is_disabled("#autoTypes")
            popup.uncheck("#autoAll")
            assert popup.is_enabled("#autoTypes") and "zip" in popup.input_value("#autoTypes")
            popup.check("#autoAll")
            popup.click("#saveRules")
            popup.get_by_text("已保存普通下载规则",exact=False).wait_for()
            assert await_offline(worker)
            assert not (base/"started").exists()
            page=ctx.new_page()
            page.goto("http://127.0.0.1:"+str(server.server_port)+"/")
            def download(label):
                worker.evaluate("chrome.storage.session.remove('lastHandoff')")
                try:
                    with page.expect_download(timeout=7500) as dl:
                        page.get_by_text(label,exact=True).click()
                except Exception:
                    print("Download diagnostic",worker.evaluate("""async ()=>[
                        await chrome.storage.session.get("lastHandoff"),
                        (await chrome.downloads.search({})).map(x=>[x.state,x.danger,x.error,x.totalBytes])
                    ]"""),flush=True)
                    raise
                file=dl.value
                until=time.monotonic()+24
                last=None
                while time.monotonic()<until:
                    page.wait_for_timeout(220)
                    last=worker.evaluate("""async ()=>[
                       (await chrome.storage.session.get('lastHandoff')).lastHandoff,
                       (await chrome.downloads.search({})).map(x=>[x.state,x.paused,x.danger,x.error]),
                       Object.keys(await chrome.storage.local.get(null)).filter(k=>k.startsWith('aeroget.pending')).length
                    ]""")
                    if last[0] and not last[2] and all(row[0]!="in_progress" for row in last[1]):
                        break
                print(last,"launched:",(base/"started").exists(),flush=True)
                assert not last[2]
                return file
            first=download("first")
            # Playwright assigns a suffixless GUID in its temporary downloads directory.
            dest,=(base/"received").iterdir()
            assert first.suggested_filename=="fixture.xyz" and dest.read_bytes()==PAYLOAD
            assert (base/"visible").exists(), "active transfer missing from desktop list"
            assert worker.evaluate("(async ()=>(await chrome.downloads.search({}))[0].error)()")=="USER_CANCELED"
            assert (base/"started").read_text().splitlines()==["start"]
            print("PASS real Edge cold start, all types, byte comparison, no native duplicate",flush=True)
            worker.evaluate("chrome.storage.local.set({autoWake:false})")
            (base/"preparing").unlink(missing_ok=True)
            for count,label in enumerate(("warm","mini"),2):
                if label=="mini":
                    (base/"minimize").touch()
                    for _ in range(30):
                        if (base/"minimized").exists():break
                        page.wait_for_timeout(100)
                    assert (base/"minimized").exists()
                received=download(label)
                if label=="warm":
                    assert received.suggested_filename=="delayed.xyz" and server.delayed
                    assert (base/"preparing").exists()
                saved=list((base/"received").iterdir())
                assert len(saved)==count and all(f.read_bytes()==PAYLOAD for f in saved)
                assert (base/"started").read_text().splitlines()==["start"]
                print("PASS already running",label,"with wake disabled",flush=True)
            with page.expect_download():
                page.get_by_text("one",exact=True).click()
            page.wait_for_timeout(320)
            download("two")
            saved=list((base/"received").iterdir())
            assert len(saved)==5 and all(f.read_bytes()==PAYLOAD for f in saved),len(saved)
            assert (base/"queued").exists()
            print("PASS minimized burst with one available slot",flush=True)
            worker.evaluate("chrome.storage.local.set({autoWake:true})")
            (base/"stop").touch()
            for _ in range(55):
                if (base/"exit").exists():break
                page.wait_for_timeout(100)
            assert (base/"exit").exists()
            edge_wake.remove(base/"host",host)
            # Exercise the right-click entry with an unavailable host and no real downloads.
            worker.evaluate("""async () => {
                const send=chrome.runtime.sendNativeMessage;
                let calls=0;
                chrome.runtime.sendNativeMessage=async ()=>{
                    calls++;
                    await new Promise(resolve=>setTimeout(resolve,300));
                    return {started:false};
                };
                try {
                    const info={menuItemId:'aeroget-download',linkUrl:'https://example.invalid/test.zip'};
                    await Promise.all([handleContextDownload(info),handleContextDownload(info)]);
                    if(calls!==1) throw Error('wake count '+calls);
                    await chrome.storage.local.set({autoWake:false});
                    await handleContextDownload(info);
                    if(calls!==1) throw Error('ignored wake setting');
                } finally {
                    await chrome.storage.local.set({autoWake:true});
                    chrome.runtime.sendNativeMessage=send;
                }
            }""")
            print("PASS passive check, concurrent context clicks share one launch, wake off",flush=True)
            worker.evaluate("chrome.storage.session.clear()")
            second=download("second")
            assert set((base/"received").iterdir())==set(saved) and second.path().read_bytes()==PAYLOAD
            print("PASS missing host -> original Edge file completed",flush=True)
        finally:
            (base/"stop").touch()
            ctx.close()
            server.shutdown()


def await_offline(worker):
    return worker.evaluate("""async ()=>{
        try {await ensureDesktop(await getConfig(),false);return false;}
        catch(err){return err.message.includes('未运行');}
    }""")


if __name__=="__main__":
    host="com.aeroget.test_"+secrets.token_hex(6)
    with tempfile.TemporaryDirectory(dir=ROOT.parent,prefix="aero-wake-") as d:
        base=Path(d)
        try:
            test(base,host)
        finally:
            (base/"stop").touch()
            if (base/"started").exists():
                for _ in range(60):
                    if (base/"exit").exists():
                        if "SystemExit: 0" not in (base/"exit").read_text():
                            print((base/"exit").read_text()[-400:])
                        time.sleep(.5)
                        break
                    time.sleep(.1)
            edge_wake.remove(base/"host",host)
            assert edge_wake.registered(host) is None
