"""Windows E2E acceptance: real isolated Edge + isolated desktop + loopback clear MP4 and HLS.
No daily profile, credentials, remote media or installation. Source test by default.
Usage: python -B -X utf8 verify_edge_mp4_oneclick.py [plain|aac]
"""
import argparse
from hashlib import file_digest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import io
import re
import zipfile
import os
from pathlib import Path
from shutil import copy2
import site
import subprocess
import sys
from tempfile import TemporaryDirectory
from threading import Thread
import time
from urllib.parse import urlsplit

from imageio_ffmpeg import get_ffmpeg_exe
from playwright.sync_api import expect, sync_playwright
from verify_hls_media import EXPECTED, ffmpeg, make_segments, sequence

ROOT = Path(__file__).resolve().parent
EXT = ROOT / "edge-hls-oneclick-preview"
PROFILE = "myidm-v101-edge-mp4-preview"
EDGE = Path(os.environ["ProgramFiles(x86)"]) / "Microsoft" / "Edge" / "Application" / "msedge.exe"
ALLOWED_HOST = "127.0.0.1"


def wait_for(get, seconds=20, process=None):
    start = time.monotonic()
    while time.monotonic() < start + seconds:
        if process is not None and process.poll() is not None:
            raise RuntimeError("isolated desktop terminated")
        value = get()
        if value:
            return value
        time.sleep(.10)
    raise TimeoutError("isolated QA did not reach expected state")


def build_fixture(root, audio):
    direct = root / "direct-source.mp4"
    ffmpeg("-f", "lavfi", "-i", "color=c=yellow:s=64x48:r=10:d=2",
           "-f", "lavfi", "-i", "sine=frequency=330:sample_rate=48000:duration=2",
           "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac", "-shortest",
           "-movflags", "+faststart", "-f", "mp4", direct)
    master = b"#EXTM3U\n#EXT-X-STREAM-INF:PROGRAM-ID=1,BANDWIDTH=1000,RESOLUTION=64x48\nclip-media.m3u8\n"
    if audio:
        files = []
        for i, color in enumerate(["red", "lime", "blue"]):
            f = root / f"segment-{i:03}.ts"
            ffmpeg("-f", "lavfi", "-i", f"color=c={color}:s=64x48:r=10:d=1",
                   "-f", "lavfi", "-i", f"sine=frequency={550+110*i}:sample_rate=48000:duration=1",
                   "-c:v", "libx264", "-pix_fmt", "yuv420p", "-g", "10",
                   "-c:a", "aac", "-shortest", "-f", "mpegts", f)
            files.append(f)
    else:
        files = make_segments(root)
    media = "#EXTM3U\n#EXT-X-TARGETDURATION:1\n#EXT-X-PLAYLIST-TYPE:VOD\n"
    for i, f in enumerate(files):
        if audio and i:
            media += "#EXT-X-DISCONTINUITY\n"
        media += f"#EXTINF:1.0,\n{f.name}\n"
    media += "#EXT-X-ENDLIST\n"
    protected = media.replace("#EXTINF:1.0,", '#EXT-X-KEY:METHOD=AES-128,URI="do-not-fetch"\n#EXTINF:1.0,',1)
    z=io.BytesIO()
    with zipfile.ZipFile(z,"w") as archive:
        archive.writestr("local-only.txt","AeroGet isolated ZIP acceptance.\n"*2000)
    return {
        "/file.zip": z.getvalue(),
        "/direct.mp4": direct.read_bytes(), "/other.mp4": direct.read_bytes(), "/auto.mp4": direct.read_bytes(),
        "/fake.mp4": b"\x00\x00\x00\x18ftyp" + b"not-a-video" * 10,
        "/": b'<html lang="en"><a href="/clip.m3u8">local sample</a><a href="/direct.mp4">direct clip</a><a href="/other.mp4">other clip</a><a href="/fake.mp4">fake MP4</a><a href="/failed.mp4">missing direct</a><a href="/protected.m3u8">protected sample</a><a href="/failed.m3u8">missing sample</a></html>',
        "/clip.m3u8":master, "/clip-media.m3u8":media.encode(), "/protected.m3u8":protected.encode(),
        **{"/"+f.name:f.read_bytes() for f in files}
    }


def verify(audio):
    hits = []
    with TemporaryDirectory(prefix="aeroget-hls-edge-qa-") as temp:
        tmp = Path(temp)
        fixture = build_fixture(tmp,audio)
        class Handler(BaseHTTPRequestHandler):
            def log_message(self,*_):
                pass
            def do_HEAD(self):
                self.respond(False)
            def do_GET(self):
                self.respond(True)
            def respond(self, send_body):
                path=urlsplit(self.path).path
                hits.append((path, bool(self.headers.get("Cookie")),bool(self.headers.get("Referer"))))
                if path in ("/failed.m3u8","/failed.mp4"):
                    self.send_error(403);return
                data=fixture.get(path)
                if data is None: self.send_error(404);return
                content="video/mp4" if path.endswith(".mp4") else "application/zip" if path.endswith(".zip") else "text/html" if path=="/" else "application/vnd.apple.mpegurl" if path.endswith(".m3u8") else "video/mp2t"
                range_header=self.headers.get("Range","")
                selected=re.fullmatch(r"bytes=(\d+)-(\d*)",range_header) if path.endswith(".zip") else None
                self.send_response(206 if selected else 200);self.send_header("Content-Type",content)
                if path.endswith(".zip"):
                    self.send_header("Accept-Ranges","bytes")
                    self.send_header("Content-Disposition",'attachment; filename="file.zip"')
                    if selected:
                        a=int(selected[1]);b=int(selected[2]) if selected[2] else len(data)-1
                        self.send_header("Content-Range",f"bytes {a}-{b}/{len(data)}")
                        data=data[a:b+1]
                self.send_header("Content-Length",str(len(data)));self.end_headers()
                if send_body: self.wfile.write(data)

        with ThreadingHTTPServer((ALLOWED_HOST,0),Handler) as origin:
            serve=Thread(target=origin.serve_forever,daemon=True);serve.start()
            url=f"http://{ALLOWED_HOST}:{origin.server_port}"
            appdata=tmp/"appdata"; home=tmp/"home"; home.mkdir()
            env={**os.environ,"APPDATA":str(appdata),"LOCALAPPDATA":str(appdata),"USERPROFILE":str(home),
                 "HOME":str(home),"QT_QPA_PLATFORM":"offscreen","NO_PROXY":"127.0.0.1,localhost",
                 "HTTP_PROXY":"","HTTPS_PROXY":"","ALL_PROXY":"",
                 "PYTHONPATH":os.pathsep.join(x for x in (site.getusersitepackages(),os.environ.get("PYTHONPATH","")) if x)}
            exe=tmp/"ffmpeg.exe";copy2(get_ffmpeg_exe(),exe)
            with exe.open("rb") as file: digest=file_digest(file,"sha256").hexdigest()
            env.update(AEROGET_HLS_LOCAL_FFMPEG=str(exe),AEROGET_HLS_LOCAL_FFMPEG_SHA256=digest)
            with (tmp/"desktop.log").open("wb") as log:
                ae=subprocess.Popen([sys.executable,"-B","-X","utf8",str(ROOT/"launch_aeroget.py")],cwd=ROOT,
                     env=env,creationflags=subprocess.CREATE_NO_WINDOW,stdout=log,stderr=log)
                try:
                    ap=appdata/PROFILE/"api.json"
                    def port_config():
                        if not ap.is_file():return None
                        try: cfg=json.loads(ap.read_text(encoding="utf-8"))
                        except (ValueError,OSError): return None
                        return cfg if cfg.get("port",0)>0 else None
                    try:
                        cfg=wait_for(port_config,process=ae)
                    except (TimeoutError, RuntimeError) as exc:
                        detail=(tmp/"desktop.log").read_text(encoding="utf-8", errors="replace")[-3200:]
                        raise RuntimeError("Temporary desktop did not start: "+str(ae.poll())+chr(10)+detail) from exc
                    with sync_playwright() as playwright:
                        ctx=playwright.chromium.launch_persistent_context(str(tmp/"edge-profile"),headless=True,
                            executable_path=str(EDGE),ignore_default_args=["--disable-extensions"],
                            args=["--no-first-run","--disable-background-networking",
                                  "--disable-component-update","--disable-sync","--no-default-browser-check",
                                  "--no-proxy-server","--host-resolver-rules=MAP * ~NOTFOUND,EXCLUDE 127.0.0.1",
                                  "--disable-extensions-except="+str(EXT),"--load-extension="+str(EXT)])
                        try:
                            worker=ctx.service_workers[0] if ctx.service_workers else ctx.wait_for_event("serviceworker",timeout=15000)
                            ext=worker.url.split("/")[2]
                            options=ctx.new_page();options.goto(f"chrome-extension://{ext}/options.html")
                            wait_for(lambda: options.locator("#status").inner_text(),3)
                            options.locator("#port").fill(str(cfg["port"]));options.locator("#token").fill(cfg["token"])
                            options.locator("#save").click()
                            options.wait_for_function("(port)=>chrome.storage.local.get('pairingVerifiedPort').then(x=>x.pairingVerifiedPort===port)",arg=cfg["port"])
                            target=ctx.new_page();target.goto(url)
                            popup=ctx.new_page();popup.goto(f"chrome-extension://{ext}/popup.html")
                            # Headless opens the popup URL as a tab: supply the same fixture tab
                            # that a real toolbar popup receives as active; production code is untouched.
                            popup.evaluate("""target=>{const q=chrome.tabs.query.bind(chrome.tabs);
                              Object.defineProperty(chrome.tabs,'query',{value:opts=>opts.active?q({}).then(t=>t.filter(x=>x.url===target)):q(opts)});}""",url+"/")
                            popup.locator("#scan").click()
                            clip=popup.locator("li").filter(has_text="127.0.0.1").filter(has_text="/clip.m3u8")
                            clip.locator(".aeroget-oneclick-hls").wait_for(timeout=11000)
                            assert not any(path.endswith(".m3u8") for path,*_ in hits),hits
                            clip.locator(".aeroget-oneclick-hls").click()
                            expect(popup.locator("#scan-state")).to_contain_text("已接单",timeout=9500)
                            outdir=home/"Downloads"
                            videos=lambda: [p for p in outdir.rglob("*.mp4") if not any(x.startswith(".") for x in p.relative_to(outdir).parts)]
                            output=wait_for(videos,process=ae)
                            assert len(output)==1,output
                            with output[0].open("rb") as stream:
                                assert stream.read(8)[4:] == b"ftyp", "output is not MP4"
                            ffmpeg("-f", "mov", "-i", output[0], "-map","0:v:0", "-f","null","-")
                            assert not list(outdir.rglob("*.ts")), "unexpected TS result"
                            assert sequence(output[0])==EXPECTED, "full color/frame sequence not preserved"
                            if audio:
                                pcm=ffmpeg("-i",output[0],"-map","0:a:0","-ac","1","-ar","48000","-f","s16le","-")
                                seconds=len(pcm)/96000
                                assert 2.85<=seconds<=3.15,seconds
                                assert any(pcm), "AAC decoded to silence"
                                print(f"AAC audio decoded {seconds:.3f}s, video 3.000s")
                            assert not any(c or r for path,c,r in hits if path.endswith((".m3u8",".ts"))),hits
                            for name in ("/protected.m3u8","/failed.m3u8"):
                                row=popup.locator("li").filter(has_text=name)
                                row.locator(".aeroget-oneclick-hls").click()
                                expect(popup.locator("#scan-state")).to_contain_text("已接单",timeout=9500)
                                wait_for(lambda: any(path==name for path,*_ in hits),process=ae)
                                time.sleep(.45)
                                assert videos()==output, "rejected input must not create output"
                            assert not any(path=="/do-not-fetch" for path,*_ in hits),hits
                            assert [path for path,*_ in hits if path.endswith(".ts")]==[f"/segment-{i:03}.ts" for i in range(3)],hits
                            wait_for(lambda:not any(p.name.startswith(".aeroget-hls") for p in outdir.rglob("*")),10,process=ae)
                            assert not any(p.suffix in (".m3u8",".part") for p in outdir.rglob("*")), "unexpected staged files"
                            # Invoke the genuine context-menu callback in the running real Edge
                            # worker. Native menu clicks are not available to headless automation.
                            worker.evaluate("""url=>handleContextDownload({menuItemId:"aeroget-download",linkUrl:url,pageUrl:url})""",url+"/file.zip")
                            zip_paths=wait_for(lambda:list(outdir.rglob("file.zip")),process=ae)
                            assert len(zip_paths)==1 and zip_paths[0].read_bytes()==fixture["/file.zip"], zip_paths
                            print("PASS real Edge normal context-menu handler -> desktop ZIP, byte-identical")
                            def click_direct(address):
                                row = popup.locator("li").filter(has_text=address)
                                row.locator(".aeroget-oneclick-mp4").click()
                                expect(popup.locator("#scan-state")).to_contain_text("已接单",timeout=9500)
                                wait_for(lambda: any(path==address for path,*_ in hits), process=ae)
                            assert not any(path.endswith(".mp4") for path,*_ in hits),hits
                            click_direct("/direct.mp4")
                            direct_out=wait_for(lambda: list(outdir.rglob("direct.mp4")),process=ae)
                            assert len(direct_out)==1 and direct_out[0].read_bytes()==fixture["/direct.mp4"]
                            assert any(ffmpeg("-f","mov","-i",direct_out[0],"-map","0:a:0","-f","s16le","-"))
                            for path in ("/fake.mp4", "/failed.mp4"):
                                click_direct(path)
                                time.sleep(.5)
                                assert sorted(videos())==sorted(output+direct_out), videos()
                            assert not any(path=="/other.mp4" for path,*_ in hits),hits
                            assert not any(c or r for path,c,r in hits if path.endswith(".mp4")),hits
                            assert not any(p.name.startswith(".aeroget-direct-mp4") for p in outdir.rglob("*"))
                            print("PASS direct MP4 via the selected Edge row: byte-identical with audio; fake/403/unselected output none")
                            popup.locator("#watch").click()
                            overlay=target.locator('aside[aria-label="AeroGet 网页下载候选"]')
                            overlay.get_by_role("button",name="查看候选").click()
                            target.evaluate("""() => {
                                const link=document.createElement("a");
                                link.href="/auto.mp4";
                                link.textContent="new direct video after enabling sniff";
                                document.body.append(link);
                            }""")
                            row=overlay.locator("li").filter(has_text="/auto.mp4")
                            row.locator(".aeroget-oneclick-mp4").wait_for()
                            assert not any(path=="/auto.mp4" for path,*_ in hits), hits
                            row.locator(".aeroget-oneclick-mp4").click()
                            auto_out=wait_for(lambda:list(outdir.rglob("auto.mp4")),process=ae)
                            assert len(auto_out)==1 and auto_out[0].read_bytes()==fixture["/auto.mp4"]
                            overlay.get_by_role("button",name="停止嗅探").click()
                            expect(overlay).to_have_count(0)
                            print("PASS real Edge on-page sniff detects a newly inserted direct MP4 and downloads only after click")
                            print("PASS real isolated Edge click -> authenticated desktop -> 30 ordered playable frames. Protected/403 left no output.")
                        finally:
                            ctx.close()
                finally:
                    ae.terminate()
                    try:ae.wait(8)
                    except subprocess.TimeoutExpired:ae.kill();ae.wait(3)
                    origin.shutdown()
                    serve.join(3)


if __name__=="__main__":
    parser=argparse.ArgumentParser()
    parser.add_argument("mode",nargs="?",choices=("plain","aac"),default="plain")
    verify(parser.parse_args().mode=="aac")

