"""Final Edge gate: ordinary same-origin links from static files, never a real user profile."""
import hashlib, io, json, os, sys, tempfile, threading, time, zipfile
from concurrent.futures import ThreadPoolExecutor
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest.mock import patch

from playwright.sync_api import sync_playwright

START=time.monotonic()
TOTAL_S=100
EDGE=Path(r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe")
KINDS=("zip","pdf")
CASES=("native","default","manual","auto","reject")
NAME=lambda case,kind:f"{case}.{kind}"
SUM=lambda data:hashlib.sha256(data).hexdigest()

def cap(seconds):
    remaining=START+TOTAL_S-time.monotonic()
    if remaining<0.8:raise TimeoutError("100-second suite deadline")
    return max(250,int(1000*min(seconds,remaining)))

def files():
    z=io.BytesIO()
    text=b"Self-authored AeroGet static-source test archive.\n"*43000
    with zipfile.ZipFile(z,"w") as out:
        out.writestr(zipfile.ZipInfo("self-authored.txt",(2026,1,1,0,0,0)),text,compress_type=zipfile.ZIP_STORED)
    zipdata=z.getvalue()
    with zipfile.ZipFile(io.BytesIO(zipdata)) as check:
        assert check.testzip() is None and check.read("self-authored.txt")==text
    data=bytearray(b"%PDF-1.4\n")
    stream=b"BT /F1 13 Tf 25 65 Td (Self-authored AeroGet static-source test document) Tj ET\n"
    objs=[b"<< /Type /Catalog /Pages 2 0 R >>",b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
          b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 360 100] /Resources << /Font << /F1 5 0 R >> >> /Contents 4 0 R >>",
          b"<< /Length "+str(len(stream)).encode()+b" >>\nstream\n"+stream+b"endstream",
          b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>"]
    positions=[]
    for i,obj in enumerate(objs,1):
        positions.append(len(data))
        data.extend(str(i).encode()+b" 0 obj\n"+obj+b"\nendobj\n")
    data.extend(b"% static document padding to exercise attachment transfers\n"*32000)
    xref=len(data)
    data.extend(b"xref\n0 6\n0000000000 65535 f \n")
    for p in positions:data.extend(f"{p:010d} 00000 n \n".encode())
    data.extend(b"trailer\n<< /Root 1 0 R /Size 6 >>\nstartxref\n"+str(xref).encode()+b"\n%%EOF\n")
    assert data[xref:xref+4]==b"xref"
    return {"zip":zipdata,"pdf":bytes(data)}

class Static(SimpleHTTPRequestHandler):
    extensions_map={**SimpleHTTPRequestHandler.extensions_map,".zip":"application/zip",".pdf":"application/pdf"}
    def log_message(self,*args): pass
    def send_head(self):
        if self.path.rsplit("/",1)[-1] in self.server.names:
            self.server.request_log.append((self.path,self.command,self.headers.get("Range")))
        return super().send_head()
    def copyfile(self, source, outputfile):
        # Native controls use the stock static copy. Slow only the auto-handoff cases so
        # onCreated has time to act; do not change response semantics or browser policies.
        if self.path not in ("/auto.zip","/auto.pdf"):return super().copyfile(source,outputfile)
        try:
            while True:
                chunk=source.read(32768)
                if not chunk:break
                outputfile.write(chunk);time.sleep(.025)
        except OSError: pass
    def handle(self):
        try:super().handle()
        except OSError:pass

def fresh_context(pw,profile,download_to,extension=None):
    assert EDGE.is_file()
    args=["--no-first-run","--no-default-browser-check","--disable-background-networking","--no-proxy-server"]
    if extension:args+=["--disable-extensions-except="+str(extension),"--load-extension="+str(extension)]
    return pw.chromium.launch_persistent_context(profile,executable_path=str(EDGE),headless=True,
                   accept_downloads=True,downloads_path=download_to,args=args,timeout=cap(15))

def native(root,base,data):
    outcomes={}
    with sync_playwright() as pw:
        with fresh_context(pw,root/"native-profile",root/"native-edge-files") as ctx:
            assert not ctx.service_workers, "native control unexpectedly loaded an extension"
            page=ctx.pages[0]
            for k in KINDS:
                name=NAME("native",k)
                try:
                    page.goto(base+"/",timeout=cap(5))
                    with page.expect_download(timeout=cap(12)) as event:
                        page.locator("#native-"+k).click(timeout=cap(4),no_wait_after=True)
                    item=event.value
                    content=item.path().read_bytes()
                    assert item.suggested_filename==name and content==data[k],(item.suggested_filename,len(content))
                    outcomes[k]=("pass",SUM(content))
                except Exception as exc:
                    outcomes[k]=("fail",str(exc).splitlines()[0])
                print("NATIVE WITHOUT EXTENSION",k,outcomes[k],flush=True)
    return outcomes

def extension(root,base,data,apport,token):
    results={}
    ext=Path(__file__).resolve().parent/"myidm"/"extension"
    with sync_playwright() as pw:
        with fresh_context(pw,root/"extension-profile",root/"extension-edge-files",ext) as ctx:
            worker=next(iter(ctx.service_workers),None) or ctx.wait_for_event("serviceworker",timeout=cap(8))
            prefix=worker.url.rsplit("/",1)[0]
            print("EXTENSION ENGINE",ctx.browser.version,worker.evaluate("chrome.runtime.getManifest().version"),flush=True)
            opts=ctx.new_page();opts.set_default_timeout(cap(5));opts.goto(prefix+"/options.html",timeout=cap(5))
            opts.wait_for_function("document.querySelector('#autoTypes').value.length>0",timeout=cap(5))
            assert not opts.is_checked("#autoEnabled")
            page=ctx.pages[0]
            ctx.new_cdp_session(page).send("Browser.setDownloadBehavior",{"behavior":"allow","downloadPath":str(root/"extension-edge-files"),"eventsEnabled":True})
            def config(auto,t):
                opts.fill("#port",str(apport));opts.fill("#token",t)
                opts.fill("#autoTypes","zip, pdf");opts.fill("#autoMin","1");opts.fill("#autoSites","127.0.0.1")
                opts.locator("#autoEnabled").set_checked(auto);opts.click("#save")
                until=time.monotonic()+cap(3)/1000
                while time.monotonic()<until:
                    if worker.evaluate("""async ([a,t,p])=>{const s=await chrome.storage.local.get(null);
                          return s.autoEnabled===a&&s.token===t&&s.port===p&&s.autoTypes==='zip, pdf'}""",[auto,t,apport]):return
                    page.wait_for_timeout(25)
                raise AssertionError("options not saved")
            def native_or_takeover(case,k):
                name=NAME(case,k);url=base+"/"+name
                page.goto(base+"/",timeout=cap(5));page.bring_to_front()
                page.locator("#"+case+"-"+k).click(no_wait_after=True,timeout=cap(4))
                until=time.monotonic()+cap(12)/1000
                entries=[]
                while time.monotonic()<until:
                    entries=worker.evaluate("async u=>(await chrome.downloads.search({url:u})).map(x=>[x.state,x.error])",url)
                    if entries and all(x[0]!="in_progress" for x in entries):break
                    page.wait_for_timeout(60)
                dest=root/"extension-edge-files"/name
                if case=="auto":
                    assert entries==[["interrupted","USER_CANCELED"]] and not dest.exists(), entries
                else:
                    assert entries==[["complete",None]] and dest.read_bytes()==data[k], entries
                return ("pass",entries)
            def check(case,k):
                try:
                    results[(case,k)]=native_or_takeover(case,k)
                except Exception as e:
                    results[(case,k)]=("fail",str(e).splitlines()[0])
                print("EXTENSION",case,k,results[(case,k)],flush=True)
            config(False,token)
            for k in KINDS:check("default",k)
            assert worker.evaluate("chrome.contextMenus.onClicked.hasListener(handleContextDownload)")
            for k in KINDS:
                try:
                    cap(5)
                    url=base+"/"+NAME("manual",k)
                    worker.evaluate("async u=>await handleContextDownload({menuItemId:'aeroget-download',linkUrl:u})",url)
                    assert not worker.evaluate("async u=>(await chrome.downloads.search({url:u})).length",url)
                    results[("manual",k)]=("handler accepted","not a physical menu click; pending desktop checksum")
                except Exception as e:
                    results[("manual",k)]=("fail",str(e).splitlines()[0])
                print("EXTENSION manual",k,results[("manual",k)],flush=True)
            config(True,token)
            for k in KINDS:check("auto",k)
            config(True,"fixture-denied-token")
            for k in KINDS:check("reject",k)
    return results

def app_run(root,base,data):
    os.environ.update(APPDATA=str(root/"sandbox-app"),QT_QPA_PLATFORM="offscreen",NO_PROXY="127.0.0.1,localhost")
    from myidm import ui
    from PySide6.QtCore import QSettings
    from PySide6.QtWidgets import QApplication
    QSettings.setDefaultFormat(QSettings.IniFormat)
    QSettings.setPath(QSettings.IniFormat,QSettings.UserScope,str(root))
    QSettings.setPath(QSettings.IniFormat,QSettings.SystemScope,str(root))
    assert ui.api_config_path().resolve().is_relative_to(root)
    app=QApplication.instance() or QApplication([])
    with patch.object(ui,"load_or_create_api_config",return_value={"token":"static-test-only","port":0}):
        win=ui.MainWindow()
    win.e_dir.setText(str(root/"app-downloads"))
    win.cb_cat.setChecked(False)
    assert win._queue_file().resolve().is_relative_to(root) and not win.items
    try:
        with ThreadPoolExecutor(1) as pool:
            running=pool.submit(extension,root,base,data,win.api_server.port,win.api_token)
            while (not running.done() or any(x.atask for x in win.items)) and time.monotonic()<START+TOTAL_S:
                app.processEvents();time.sleep(.011)
            evidence=running.result(timeout=1)
        checks={}
        names=[x.dest.name for x in win.items]
        for case in ("manual","auto"):
            for k in KINDS:
                name=NAME(case,k)
                matches=[x for x in win.items if x.dest.name==name]
                checks[name]=bool(len(matches)==1 and matches[0].dest.is_file() and matches[0].dest.read_bytes()==data[k])
        print("DESKTOP HASH/ONE COPY",checks,"queue",names,flush=True)
        done=(all(checks.values()) and len(names)==4 and all(x[0] in ("pass","handler accepted") for x in evidence.values()))
        return done
    finally:win.close()

with tempfile.TemporaryDirectory(prefix="aeroget-v10-edge-static-") as d:
    root=Path(d).resolve()
    home=root/"static";home.mkdir()
    data=files()
    names=[NAME(case,k) for case in CASES for k in KINDS]
    for n in names:(home/n).write_bytes(data[n.split(".")[-1]])
    html="".join(f'<a download href="/{n}" id="{n.replace(".","-")}">{n}</a><br>' for n in names)
    (home/"index.html").write_text(html,encoding="utf-8")
    srv=ThreadingHTTPServer(("127.0.0.1",0),partial(Static,directory=str(home)))
    srv.names=set(names);srv.request_log=[]
    threading.Thread(target=srv.serve_forever,kwargs={"poll_interval":.1},daemon=True).start()
    try:
        base=f"http://127.0.0.1:{srv.server_port}"
        from urllib.request import urlopen
        for k in KINDS:
            with urlopen(base+"/"+NAME("native",k),timeout=3) as r:
                content=r.read()
                assert r.status==200 and content==data[k] and r.headers["Content-Type"]==Static.extensions_map["."+k]
                print("STANDARD STATIC HTTP",k,r.headers["Content-Type"],len(content),SUM(content),flush=True)
        allowed=native(root,base,data)
        print("NATIVE SUMMARY",allowed,flush=True)
        final=app_run(root,base,data)
        gate_passed=final and all(s[0]=="pass" for s in allowed.values())
        print("FINAL GATE PASS" if gate_passed else "FINAL GATE NOT PASSED",flush=True)
        if not gate_passed: raise SystemExit(1)
    finally:srv.shutdown();srv.server_close()

