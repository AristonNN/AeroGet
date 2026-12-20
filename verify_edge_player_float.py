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
from verify_edge_sandboxed import open_isolated_edge

ROOT = Path(__file__).resolve().parent
EXT = ROOT / "edge-hls-oneclick-preview"
PROFILE = "myidm-v101-player-float-preview"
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



PAGE = b'''<!doctype html><meta charset="utf-8"><style>video{width:260px;height:156px}section{display:inline-block;margin:25px}</style>
<a href="/protected.m3u8">decoy first playlist</a><a href="/other.mp4">decoy other file</a><a href="/failed.m3u8">bad link</a>
<section><button id="playA">play A</button><br><video id="a" preload="none" muted src="/direct.mp4"></video></section>
<section><button id="playB">play B</button><br><video id="b" preload="none" muted src="/other.mp4"></video></section>
<section><button id="playC">play C</button><br><video id="c" preload="none" muted loop></video></section>
<script>
const a=document.querySelector("#a"), b=document.querySelector("#b"), c=document.querySelector("#c");
const d=id=>document.querySelector(id);
const play=v=>{[a,b,c].filter(x=>x!==v).forEach(x=>x.pause());v.play()};
d("#playA").onclick=()=>play(a);d("#playB").onclick=()=>play(b);
d("#playC").onclick=async()=>{if(!c.src)c.src=URL.createObjectURL(new Blob([Uint8Array.from(atob("__PLAYER_FIXTURE__"),ch=>ch.charCodeAt(0))],{type:"video/mp4"}));
play(c)};
</script>'''


def check_float(ctx,url,outdir,process,hits,fixture,audio,options):
    target=ctx.new_page()
    target.goto(url)
    overlay=target.locator('aside[aria-label="AeroGet \u64ad\u653e\u5668\u4e0b\u8f7d"]')
    button=overlay.locator("button")
    expect(overlay).to_have_count(0)
    target.locator("#playA").click()
    expect(button).to_be_visible(timeout=10000)
    a=target.locator("#a").bounding_box(); b=button.bounding_box()
    assert a["x"] <= b["x"] + b["width"] <= a["x"] + a["width"]+2,(a,b)
    assert not outdir.exists() or not list(outdir.rglob("*.mp4"))
    assert not any(path.endswith(".m3u8") for path,*_ in hits),hits
    # A scripted click is untrusted and may not submit.
    button.evaluate("(element)=>element.click()")
    assert button.is_enabled()
    button.click()
    expect(overlay.locator('[role="status"]')).to_contain_text("\u5df2\u63a5\u5355",timeout=10000)
    direct=wait_for(lambda: list(outdir.rglob("direct.mp4")),process=process)
    assert len(direct)==1 and direct[0].read_bytes()==fixture["/direct.mp4"]
    assert any(ffmpeg("-f","mov","-i",direct[0],"-map","0:a:0","-f","s16le","-"))
    target.locator("#playB").click()
    expect(button).to_be_enabled()
    a=target.locator("#b").bounding_box(); b=button.bounding_box()
    assert a["x"] <= b["x"] + b["width"] <= a["x"] + a["width"]+2,(a,b)
    button.click()
    secondary=wait_for(lambda: list(outdir.rglob("other.mp4")),process=process)
    assert len(secondary)==1 and secondary[0].read_bytes()==fixture["/other.mp4"]
    # When a browser decoder is fed a blob, an explicitly attached clear HLS
    # source demonstrates the adapter contract; absence of that binding is unsupported.
    target.locator("#playC").click()
    try:
        target.wait_for_function("()=>document.querySelector('#c').currentTime>.08",timeout=9000)
    except Exception as exc:
        detail=target.locator("#c").evaluate("(v)=>({error:v.error?.message,network:v.networkState,ready:v.readyState,source:v.currentSrc,paused:v.paused})")
        raise AssertionError((detail,[h[0] for h in hits])) from exc
    expect(overlay.locator('[role="status"]')).to_contain_text("\u65e0\u6cd5\u786e\u8ba4",timeout=10000)
    expect(button).to_be_hidden()
    # A discoverable but unrelated global instance is not a match.
    target.evaluate("""() => {
      window.Hls=class Hls{constructor(media,url){this.media=media;this.url=url}};
      window.hls=new window.Hls(document.querySelector("#b"),"/protected.m3u8");
    }""")
    target.locator("#c").evaluate("(v)=>{v.pause();return v.play()}")
    expect(button).to_be_hidden()
    target.locator("#c").evaluate("""v=>{
      window.hls=new window.Hls(v,"/clip.m3u8"); v.pause(); return v.play()
    }""")
    expect(button).to_be_visible(timeout=10000)
    assert not any(path.endswith(".m3u8") for path,*_ in hits), hits
    assert not list(outdir.rglob("clip.mp4"))
    button.click()
    expect(overlay.locator('[role="status"]')).to_contain_text("\u5df2\u63a5\u5355",timeout=10000)
    clip=wait_for(lambda:list(outdir.rglob("clip.mp4")),process=process)
    assert len(clip)==1
    with clip[0].open("rb") as file: assert file.read(8)[4:]==b"ftyp"
    assert sequence(clip[0])==EXPECTED
    if audio:
        pcm=ffmpeg("-i",clip[0],"-map","0:a:0","-ac","1","-ar","48000","-f","s16le","-")
        assert any(pcm) and 2.85<=len(pcm)/96000<=3.15
        from array import array
        samples=array("h")
        samples.frombytes(pcm)
        if sys.byteorder!="little": samples.byteswap()
        # Tone identity of each HLS epoch, not merely presence of an audio track.
        for second,expect_hz in enumerate((550,660,770)):
            tone_window=samples[int((second+.15)*48000):int((second+.80)*48000)]
            measured=sum(a<0<=b for a,b in zip(tone_window,tone_window[1:]))/.65
            assert abs(measured-expect_hz)<30,(second,measured,expect_hz)
    assert set(path for path,*_ in hits if path.endswith(".m3u8"))=={"/clip.m3u8","/clip-media.m3u8"},hits
    assert not any(c or r for path,c,r in hits if path.endswith((".m3u8",".ts"))),hits
    assert not list(outdir.rglob("*.m3u8")) and not list(outdir.rglob("*.ts"))
    # Rebinding to an explicit protected-marked manifest cannot leave a result.
    target.locator("#c").evaluate("""v=>{
      window.hls=new window.Hls(v,"/protected.m3u8");v.pause();return v.play()
    }""")
    expect(button).to_be_enabled()
    button.click()
    wait_for(lambda:any(path=="/protected.m3u8" for path,*_ in hits),process=process)
    assert not any(path=="/do-not-fetch" for path,*_ in hits)
    assert not list(outdir.rglob("protected.mp4"))
    options.locator("#playerFloatEnabled").uncheck()
    expect(overlay).to_have_count(0)
    target.locator("#playA").click()
    expect(overlay).to_have_count(0)
    options.locator("#playerFloatEnabled").check()
    expect(button).to_be_visible(timeout=10000)
    print("PASS two distinct playing elements get the correct adjacent control and matching byte-identical MP4")
    print("PASS explicit HLS binding => real MP4, correct 30 frames" + (" and original AAC audio" if audio else ""))
    print("PASS blob-only unsupported; no decoy or pre-click media fetch from desktop; opt-out hides control")

def verify(audio):
    hits = []
    with TemporaryDirectory(prefix="ae-",ignore_cleanup_errors=True) as temp:
        tmp = Path(temp)
        fixture = build_fixture(tmp,audio)
        secondary=tmp / "secondary-source.mp4"
        ffmpeg("-f","lavfi","-i","color=c=magenta:s=64x48:r=10:d=4","-c:v","libx264","-pix_fmt","yuv420p",
               "-movflags","+faststart",secondary)
        fixture["/other.mp4"]=secondary.read_bytes()
        # Play a local browser-supported MP4 built from the exact same TS segments;
        # it represents the blob that an HLS adapter exposes to the media element.
        paths = sorted(tmp.glob("segment-*.ts"))
        assert len(paths)==3
        joining = tmp / "playback.ffconcat"
        with joining.open("w",encoding="utf-8",newline="\n") as f:
            f.write("ffconcat version 1.0\n" + "".join(
                f"file {p.name}\nduration 1\n" for p in paths))
        playback = tmp / "from-same-hls.mp4"
        # FFmpeg resolves playlist paths as URLs: a Windows AppContainer temp
        # path can contain '#'. Use names relative to the already-isolated cwd.
        fixture_mux = subprocess.run([
            get_ffmpeg_exe(),"-hide_banner","-nostdin","-loglevel","error","-xerror",
            "-f","concat","-safe","1","-i",joining.name,"-map","0:v:0","-an",
            "-vf","setpts=N/(10*TB)","-c:v","libx264","-pix_fmt","yuv420p",
            "-movflags","+faststart","-f","mp4",playback.name,
        ],cwd=tmp, capture_output=True, timeout=20, creationflags=subprocess.CREATE_NO_WINDOW)
        if fixture_mux.returncode:
            raise RuntimeError(fixture_mux.stderr.decode("utf-8",errors="replace"))
        assert sequence(playback)==EXPECTED
        from base64 import b64encode
        fixture["/"] = PAGE.replace(b"__PLAYER_FIXTURE__",b64encode(playback.read_bytes()))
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
                content="video/mp4" if path.endswith((".mp4",".bin")) else "application/zip" if path.endswith(".zip") else "text/html" if path=="/" else "application/vnd.apple.mpegurl" if path.endswith(".m3u8") else "video/mp2t"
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
                        with open_isolated_edge(playwright,tmp,EXT,local_only=True) as (ctx,worker):
                            ext=worker.url.split("/")[2]
                            options=ctx.new_page();options.goto(f"chrome-extension://{ext}/options.html")
                            wait_for(lambda: options.locator("#status").inner_text(),3)
                            options.locator("#port").fill(str(cfg["port"]));options.locator("#token").fill(cfg["token"])
                            options.locator("#save").click()
                            options.wait_for_function("(port)=>chrome.storage.local.get('pairingVerifiedPort').then(x=>x.pairingVerifiedPort===port)",arg=cfg["port"])
                            check_float(ctx,url,home/"Downloads",ae,hits,fixture,audio,options)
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

