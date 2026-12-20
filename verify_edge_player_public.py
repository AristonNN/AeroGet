"""External-site isolated probe. Existing network unchanged. Contains no credentials.
Use: python -B -u -X utf8 verify_edge_player_public.py
Reads openly licensed Big Buck Bunny/Sintel public fixtures only. A 403,
unsupported diagnostic, or pending report is not a passed end-to-end download.
"""

from pathlib import Path
from tempfile import TemporaryDirectory
from shutil import copy2
import os,re,subprocess,sys,time,site,json,argparse
from hashlib import file_digest, sha256
import asyncio
from concurrent.futures import ThreadPoolExecutor
from urllib.parse import urlsplit
from myidm.core.hls_manifest import parse_hls
from imageio_ffmpeg import get_ffmpeg_exe
from playwright.sync_api import sync_playwright,expect
from verify_edge_player_float import ROOT,EXT,PROFILE,wait_for,ffmpeg
from verify_edge_sandboxed import open_isolated_edge
EDGE=Path(os.environ["ProgramFiles(x86)"])/"Microsoft"/"Edge"/"Application"/"msedge.exe"
status_script="from myidm.media_ui import VideoDialog\nold=VideoDialog._finish\ndef observe(self,job,kind,payload):\n old(self,job,kind,payload)\n print('QA-STATUS',kind,payload.replace(chr(10),' '),flush=True)\nVideoDialog._finish=observe\nprogress=VideoDialog._progress_update\ndef observe_progress(self,job,done,total,written):\n progress(self,job,done,total,written)\n if done in (0,total) or (done and done%10==0):print('QA-PROGRESS',done,total,written,flush=True)\nVideoDialog._progress_update=observe_progress\nfrom myidm.ui import main\nmain()"
URLs=["https://samplelib.com/sample-mp4.html","https://www.w3schools.com/html/html5_video.asp"]
parser=argparse.ArgumentParser()
parser.add_argument("--only-hls", action="store_true")
parser.add_argument("--hls-wait", type=int, default=150)
parser.add_argument("--mp4-only", action="store_true", help="Fast public MP4 independent acceptance.")
parser.add_argument("--mp4-site", choices=("samplelib","w3schools"), help="Select one public direct MP4 page.")
parser.add_argument("--lowest-hls", action="store_true", help="Select lowest public BBB rendition using the demo's existing Hls API.")
args=parser.parse_args()
if args.only_hls and args.mp4_only: parser.error("Select one mode.")
if args.mp4_site:
    URLs=[u for u in URLs if args.mp4_site in u]
if args.only_hls: URLs=[]
mp4_passed=False
hls_passed=False
with TemporaryDirectory(prefix="ae-",ignore_cleanup_errors=True) as p, sync_playwright() as pw:
    tmp=Path(p);appdata=tmp/"appdata";home=tmp/"home";home.mkdir()
    exe=tmp/"ffmpeg.exe";copy2(get_ffmpeg_exe(),exe)
    with exe.open("rb") as f: digest=file_digest(f,"sha256").hexdigest()
    env={**os.environ,"APPDATA":str(appdata),"LOCALAPPDATA":str(appdata),"USERPROFILE":str(home),
         "HOME":str(home),"QT_QPA_PLATFORM":"offscreen",
         "PYTHONPATH":os.pathsep.join(x for x in (site.getusersitepackages(),os.environ.get("PYTHONPATH","")) if x),
         "AEROGET_HLS_LOCAL_FFMPEG":str(exe),"AEROGET_HLS_LOCAL_FFMPEG_SHA256":digest}
    log=tmp/"desktop.log"
    with log.open("wb") as fd:
        ae=subprocess.Popen([sys.executable,"-B","-u","-X","utf8","-c",status_script],cwd=ROOT,env=env,
            creationflags=subprocess.CREATE_NO_WINDOW,stdout=fd,stderr=fd)
        try:
            cfgfile=appdata/PROFILE/"api.json"
            def now(): return log.read_text(encoding="utf-8",errors="replace")
            def config():
                try:
                    cfg=json.loads(cfgfile.read_text(encoding="utf-8-sig"))
                    return cfg if cfg.get("port",0)>0 else None
                except (OSError,ValueError): return None
            cfg=wait_for(config,process=ae)
            with open_isolated_edge(pw,tmp,EXT) as (ctx,worker):
                ext=worker.url.split("/")[2]
                options=ctx.new_page();options.goto(f"chrome-extension://{ext}/options.html")
                options.locator("#port").fill(str(cfg["port"]));options.locator("#token").fill(cfg["token"]);options.locator("#save").click()
                options.wait_for_function("(port)=>chrome.storage.local.get('pairingVerifiedPort').then(x=>x.pairingVerifiedPort===port)",arg=cfg["port"])
                for url in URLs:
                    page=ctx.new_page()
                    try:
                        r=page.goto(url,wait_until="domcontentloaded",timeout=10000)
                        video=page.locator("video").first
                        video.scroll_into_view_if_needed(timeout=5000)
                        play=page.get_by_role("button",name="play()",exact=True)
                        if play.count(): play.click(timeout=4000)
                        else: video.evaluate("(v)=>{v.muted=true;return v.play()}")
                        page.wait_for_function("()=>document.querySelector('video')?.currentTime>.25",timeout=10000)
                        info=video.evaluate("(v)=>({src:v.currentSrc,time:v.currentTime,width:v.videoWidth,encrypted:!!v.mediaKeys})")
                        print("ACTUAL PAGE GET",r.status,url,info,flush=True)
                        if not info["src"].split("?")[0].endswith(".mp4") or info["encrypted"]:continue
                        overlay=page.locator('aside[aria-label="AeroGet \u64ad\u653e\u5668\u4e0b\u8f7d"]')
                        button=overlay.locator("button");expect(button).to_be_visible(timeout=8000)
                        v,b=video.bounding_box(),button.bounding_box()
                        assert v["x"]<=b["x"]+b["width"]<=v["x"]+v["width"]+2,(v,b)
                        print("PLAYER-ADJACENT BUTTON, pre-click desktop jobs:",now().count("QA-STATUS"),flush=True)
                        prior=now().count("QA-STATUS")
                        button.click()
                        expect(overlay.locator('[role="status"]')).to_contain_text("\u5df2\u63a5\u5355",timeout=8000)
                        print("ONE CLICK accepted",flush=True)
                        try:wait_for(lambda:now().count("QA-STATUS")>prior,seconds=18,process=ae)
                        except TimeoutError: print("Download still pending after 18 seconds",flush=True)
                        print("DESKTOP",next((line for line in reversed(now().splitlines()) if line.startswith("QA-STATUS")),"no completion"),flush=True)
                        videos=list((home/"Downloads").rglob("*.mp4"))
                        for output in videos:
                            with output.open('rb') as file: assert file.read(8)[4:]==b"ftyp"
                            ffmpeg("-f","mov","-i",output,"-map","0:v:0","-f","null","-")
                            audio=ffmpeg("-f","mov","-i",output,"-map","0:a:0","-f","s16le","-")
                            print("audio present/non-silent",bool(audio and any(audio)),flush=True)
                            if args.mp4_site=="w3schools":
                                from myidm.core import proxy
                                from myidm.core.hls_download import _CheckedRoute, _response
                                from myidm.core.hls_remux import _clear_mp4_tracks
                                canonical="https://www.w3schools.com/html/mov_bbb.mp4"
                                assert info["src"]==canonical and _clear_mp4_tracks(output)==(2,True)
                                async def public_original():
                                    async with _response(canonical,_CheckedRoute(proxy.Route(None),canonical),
                                            limit=8*1024**2,timeout=15,complete=True) as (_,parts):
                                        return b"".join([chunk async for chunk in parts])
                                with ThreadPoolExecutor(max_workers=1) as pool:
                                    original=pool.submit(lambda:asyncio.run(public_original())).result(timeout=22)
                                saved=output.read_bytes()
                                assert saved==original, "saved MP4 not byte-identical to the original response"
                                print("W3 MP4 byte-identical SHA256",sha256(saved).hexdigest(),flush=True)
                                for i in range(2):
                                    decoded=ffmpeg("-f","mov","-i",output,"-map",f"0:a:{i}","-f","s16le","-")
                                    assert any(decoded)
                                    print("W3 original audio",i,"decoded PCM bytes",len(decoded),
                                          "SHA256",sha256(decoded).hexdigest(),flush=True)
                                legacy=ffmpeg("-f","mov","-i",output,"-map","0:d:0","-c:d","copy","-f","data","-")
                                print("W3 exact legacy text-track packet bytes demuxed",len(legacy),
                                      "native data track was preserved, not converted",flush=True)
                            print("PUBLIC MP4 PASSED",output.name, output.stat().st_size,len(audio),flush=True)
                        if videos:
                            mp4_passed=True
                            break
                    except Exception as exc:
                        print("PUBLIC TEST ERROR",url,str(exc).splitlines()[0],flush=True)
                    finally: page.close()
                if args.mp4_only: raise SystemExit(0 if mp4_passed else 1)
                page=ctx.new_page()
                url="https://hlsjs.video-dev.org/demo/basic-usage.html"
                try:
                    r=page.goto(url,wait_until="domcontentloaded",timeout=10000)
                    v=page.locator("video").first
                    master="https://test-streams.mux.dev/x36xhzz/x36xhzz.m3u8"
                    selected=master
                    if args.lowest_hls:
                        txt=page.evaluate("""async url=>{
                          const response=await fetch(url,{credentials:"omit",referrerPolicy:"no-referrer"});
                          if(!response.ok)throw new Error("Public master HTTP "+response.status);
                          return response.text()
                        }""",master)
                        choices=parse_hls(txt.encode(),master).variants
                        assert choices and all(urlsplit(c).hostname=="test-streams.mux.dev" for c in choices)
                        selected=choices[-1]
                        v.evaluate("""(v,url)=>{
                          if(window.hls?.media!==v)throw new Error("Player mismatch before rendition selection");
                          window.hls.loadSource(url);
                        }""",selected)
                        page.wait_for_function("()=>window.hls?.levels?.length===1 && document.querySelector('video')?.readyState>=2",timeout=18000)
                        print("Selected normal public rendition in official demo",selected,flush=True)
                    expected=Path(urlsplit(selected).path).stem+".mp4"
                    v.evaluate("(v)=>{v.muted=true;return v.play()}")
                    page.wait_for_function("()=>document.querySelector('video')?.currentTime>.24",timeout=10000)
                    print("STOCK HLS DEMO",r.status,v.evaluate("(v)=>({src:v.currentSrc.split(':')[0],bound:!!v.getAttribute('data-hls-src'),time:v.currentTime,keys:!!v.mediaKeys})"))
                    overlay=page.locator('aside[aria-label="AeroGet \u64ad\u653e\u5668\u4e0b\u8f7d"]')
                    button=overlay.locator("button")
                    expect(button).to_be_visible(timeout=8000)
                    print("STOCK HLS exact binding exposed",v.evaluate("(v)=>({sameElement:window.hls?.media===v,manifest:window.hls?.url})"),flush=True)
                    prior=now().count("QA-STATUS")
                    assert v.evaluate("(v)=>window.hls?.media===v && window.hls.url",)==selected
                    print("HLS has no saved file before click",not list((home/"Downloads").rglob(expected)),flush=True)
                    button.click();expect(overlay.locator('[role="status"]')).to_contain_text("\u5df2\u63a5\u5355",timeout=8000)
                    try:wait_for(lambda:now().count("QA-STATUS")>prior,seconds=args.hls_wait,process=ae)
                    except TimeoutError:print("HLS download still pending after",args.hls_wait,"seconds",flush=True)
                    latest=[line for line in now().splitlines() if line.startswith("QA-STATUS")]
                    print("HLS DESKTOP",latest[-1] if len(latest)>prior else "no completion",flush=True)
                    for checkpoint in [line for line in now().splitlines() if line.startswith("QA-PROGRESS")][-8:]:
                        print(checkpoint,flush=True)
                    files=list((home/"Downloads").rglob(expected))
                    print("HLS actual files",list(p.name for p in files),flush=True)
                    for f in files:
                        with f.open("rb") as stream: assert stream.read(8)[4:]==b"ftyp"
                        cmd=[str(exe),"-v","error","-xerror","-i",str(f),"-map","0:v:0","-map","0:a:0","-f","null","-"]
                        subprocess.run(cmd,cwd=ROOT,creationflags=subprocess.CREATE_NO_WINDOW,check=True,timeout=180)
                        print("PUBLIC HLS PASSED",f.stat().st_size,"video and audio decoded",flush=True)
                        hls_passed=True
                    if not files: assert not list((home/"Downloads").rglob("*.m3u8"))
                except Exception as exc: print("HLS DEMO ERROR",str(exc).splitlines()[0],flush=True)
                finally: page.close()
        finally:
            ae.terminate()
            try:ae.wait(8)
            except subprocess.TimeoutExpired:ae.kill();ae.wait(3)

raise SystemExit(0 if (mp4_passed or args.only_hls) and hls_passed else 1)
