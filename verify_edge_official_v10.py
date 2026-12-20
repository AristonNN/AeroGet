"""Official W3C HTTPS A/B, using only disposable profile and app queue."""
from concurrent.futures import ThreadPoolExecutor
import hashlib, io, os, tempfile, time, zipfile
from pathlib import Path
from unittest.mock import patch
from urllib.request import build_opener, ProxyHandler
from playwright.sync_api import sync_playwright

ORIGIN="https://www.w3.org/TR/2002/REC-xhtml1-20020801"
LICENSES=("https://www.w3.org/Consortium/Legal/copyright-documents-19990405",
          "https://www.w3.org/Consortium/Legal/copyright-software-19980720")
LINK={"zip":"ZIP archive","pdf":"PDF version"}
START=time.monotonic()
EDGE=Path(r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe")
DIGEST=lambda data:hashlib.sha256(data).hexdigest()
def err(e):return str(e).splitlines()[0]
def url(kind):return f"{ORIGIN}/xhtml1.{kind}"
def ms(s):
    remaining=START+260-time.monotonic()
    if remaining<2: raise TimeoutError("global evidence deadline")
    return round(1000*min(s,remaining))
def check(kind,b):
    assert len(b)<=2_000_000
    if kind=="zip":
        with zipfile.ZipFile(io.BytesIO(b)) as z:
            assert z.testzip() is None
            visible=[n for n in z.namelist() if n.lower().endswith(".dtd")]
            assert visible
            return visible[:3]
    assert b.startswith(b"%PDF-")
    return ["PDF signature"]
def preflight(kind):
    try:
        with build_opener(ProxyHandler({})).open(url(kind),timeout=10) as r:
            assert r.geturl()==url(kind)
            b=r.read(2_000_001)
            contents=check(kind,b)
            print("OFFICIAL HTTPS",kind,r.status,r.headers.get("Content-Type"),r.headers.get("Content-Disposition"),len(b),DIGEST(b),contents,flush=True)
            return kind,DIGEST(b)
    except Exception as e:
        print("OFFICIAL HTTPS NOT OBSERVED",kind,type(e).__name__,err(e),flush=True)
        return kind,None
def context(pw,path,downloads,ext=None):
    opts=["--no-first-run","--no-default-browser-check","--disable-background-networking","--no-proxy-server"]
    if ext: opts += ["--disable-extensions-except="+str(ext),"--load-extension="+str(ext)]
    return pw.chromium.launch_persistent_context(path,executable_path=str(EDGE),headless=True,accept_downloads=True,downloads_path=downloads,args=opts,timeout=ms(16))
def official_link(page,kind):
    response=page.goto(ORIGIN+"/",wait_until="domcontentloaded",timeout=ms(12))
    if not response or not response.ok or not page.url.startswith(ORIGIN+"/"):
        raise RuntimeError("official page unavailable; status "+str(response.status if response else "none"))
    link=page.get_by_role("link",name=LINK[kind],exact=True)
    href=link.evaluate("(node)=>node.href",timeout=ms(8))
    assert href==url(kind),(kind,href)
    return link
def native(root,expected):
    observed={}
    with sync_playwright() as pw:
        with context(pw,root/"unextended-profile",root/"unextended-downloads") as ctx:
            assert not ctx.service_workers
            print("EDGE WITHOUT EXTENSION",ctx.browser.version,flush=True)
            for k in LINK:
                page=ctx.new_page()
                info=[]
                page.on("response",lambda r,k=k:info.append((r.status,r.headers.get("content-type"),r.headers.get("content-disposition"))) if r.url==url(k) else None)
                try:
                    link=official_link(page,k)
                    try:
                        with page.expect_download(timeout=ms(12)) as evt:
                            link.click(timeout=ms(6),no_wait_after=True)
                    except Exception as e:
                        if info and page.url==url(k) and any((m or '').startswith("application/pdf") for _,m,_ in info):
                            print("OFFICIAL NATIVE INLINE ONLY",k,info,flush=True)
                            continue
                        raise e
                    dl=evt.value
                    b=dl.path().read_bytes()
                    contents=check(k,b)
                    observed[k]=DIGEST(b)
                    if expected.get(k):assert expected[k]==observed[k]
                    print("OFFICIAL NATIVE PASS",k,dl.suggested_filename,len(b),observed[k],contents,flush=True)
                except Exception as e:print("OFFICIAL NATIVE NOT PROVEN",k,type(e).__name__,err(e),info,flush=True)
                finally:page.close()
    return observed
def extended(root,port,token,eligible):
    extension=Path(__file__).resolve().parent/"myidm"/"extension"
    observations={}
    with sync_playwright() as pw:
        dst=root/"extended-downloads"
        with context(pw,root/"extended-profile",dst,extension) as ctx:
            worker=next(iter(ctx.service_workers),None) or ctx.wait_for_event("serviceworker",timeout=ms(8))
            settings=ctx.new_page()
            settings.set_default_timeout(ms(6))
            settings.goto(worker.url.rsplit("/",1)[0]+"/options.html",timeout=ms(8))
            settings.wait_for_function("document.querySelector('#autoTypes').value.length>0",timeout=ms(5))
            assert not settings.is_checked("#autoEnabled")
            settings.fill("#port",str(port)); settings.fill("#token",token)
            settings.fill("#autoTypes",", ".join(eligible))
            settings.fill("#autoMin","0")
            settings.fill("#autoSites","www.w3.org")
            settings.locator("#autoEnabled").set_checked(True)
            settings.click("#save")
            end=time.monotonic()+4
            while not worker.evaluate("async()=> (await chrome.storage.local.get({autoEnabled:false})).autoEnabled"):
                if time.monotonic()>end:raise AssertionError("isolated auto settings were not saved")
                settings.wait_for_timeout(30)
            for kind,sha in eligible.items():
                page=ctx.new_page()
                ctx.new_cdp_session(page).send("Browser.setDownloadBehavior",{"behavior":"allow","downloadPath":str(dst),"eventsEnabled":True})
                try:
                    link=official_link(page,kind)
                    link.click(timeout=ms(6),no_wait_after=True)
                    end=time.monotonic()+ms(14)/1000
                    native_states=[]
                    while time.monotonic()<end:
                        native_states=worker.evaluate("async u=>(await chrome.downloads.search({url:u})).map(d=>[d.state,d.error,d.danger])",url(kind))
                        if native_states and all(x[0]!="in_progress" for x in native_states):break
                        page.wait_for_timeout(60)
                    files=list(dst.glob("*."+kind))
                    browser_hashes=[DIGEST(p.read_bytes()) for p in files if p.is_file()]
                    observations[kind]=(native_states,browser_hashes)
                    print("AUTO-ON OBSERVATION",kind,native_states,browser_hashes,"expected",sha,flush=True)
                except Exception as e: print("AUTO-ON NOT PROVEN",kind,err(e),flush=True)
                finally:page.close()
    return observations
def app(root,eligible):
    os.environ.update(APPDATA=str(root/"aeroget-qa"),QT_QPA_PLATFORM="offscreen")
    from myidm import ui
    from PySide6.QtCore import QSettings
    from PySide6.QtWidgets import QApplication
    QSettings.setDefaultFormat(QSettings.IniFormat)
    QSettings.setPath(QSettings.IniFormat,QSettings.UserScope,str(root))
    QSettings.setPath(QSettings.IniFormat,QSettings.SystemScope,str(root))
    assert ui.api_config_path().resolve().is_relative_to(root)
    app=QApplication.instance() or QApplication([])
    with patch.object(ui,"load_or_create_api_config",return_value={"token":"official-qa-only","port":0}):
        win=ui.MainWindow()
    win.e_dir.setText(str(root/"app-downloads"))
    win.cb_cat.setChecked(False)
    combo=win.proxy_mode
    combo.setCurrentIndex(combo.findData("direct"))
    assert win._queue_file().resolve().is_relative_to(root) and not win.items
    try:
        with ThreadPoolExecutor(1) as threads:
            f=threads.submit(extended,root,win.api_server.port,win.api_token,eligible)
            while not f.done() or any(x.atask for x in win.items):
                ms(1);app.processEvents();time.sleep(.012)
            browser=f.result()
        result={}
        for kind,sha in eligible.items():
            rows=[i for i in win.items if i.url==url(kind)]
            sums=[DIGEST(i.dest.read_bytes()) for i in rows if i.dest.is_file()]
            states,bsums=browser.get(kind,([],[]))
            fine=len(rows)==1 and sums==[sha] and not bsums and len(states)==1 and states[0][:2]==["interrupted","USER_CANCELED"]
            result[kind]=fine
            print("OFFICIAL AUTO ASSESSMENT",kind,"PASS" if fine else "NOT PROVEN",states,"browser hashes",bsums,"desktop hits",len(rows),"desktop hashes",sums,flush=True)
        return result
    finally:win.close()

print("OFFICIAL SOURCES",ORIGIN,LICENSES,flush=True)
with ThreadPoolExecutor() as threads:
    expected=dict(threads.map(preflight,LINK))
with tempfile.TemporaryDirectory(prefix="aeroget-v10-official-qa-") as d:
    root=Path(d).resolve()
    eligible=native(root,expected)
    if not eligible:
        print("AUTO-ON NOT RUN: neither genuine file had a verified native attachment baseline",flush=True)
        raise SystemExit(1)
    result=app(root,eligible)
    passed=set(eligible)==set(LINK) and all(result.values())
    print("OFFICIAL A/B GATE","PASS" if passed else "NOT PASSED",flush=True)
    raise SystemExit(0 if passed else 1)

