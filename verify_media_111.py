"""Local fixtures only. Run with -B -X utf8. --edge also starts an isolated headless Edge."""

import asyncio
import os
import runpy
import subprocess
import sys
import tempfile
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest.mock import patch

from myidm.core import proxy
from myidm.core.dash import DashError, download_dash, parse_mpd
from myidm.core.hls_download import download_clear_mp4, download_hls
from myidm.core.hls_remux import Remuxer
from myidm.core.local_api import LocalApiServer

ROOT = Path(__file__).resolve().parent
launcher = runpy.run_path(str(ROOT / "Start-Integrated-Preview.py"))


class Files(SimpleHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_GET(self):
        self.server.hits.append(self.path)
        if self.server.relay:
            assert self.path.startswith(self.server.origin + "/"), self.path
            self.path = self.path[len(self.server.origin) :]
        path = self.path.partition("?")[0]
        if path in ("/opaque", "/stream", "/piece", "/denied"):
            if path == "/denied":
                self.send_error(403)
                return
            if path == "/stream":
                raw = b"#EXTM3U\n#EXT-X-TARGETDURATION:4\n#EXTINF:3,\npiece?design=bright&expires=1800000000&signature=test-value\n#EXT-X-ENDLIST\n"
                mime = "application/vnd.apple.mpegurl"
            else:
                raw = (
                    Path(self.directory) / ("movie180.mp4" if path == "/opaque" else "clip90.ts")
                ).read_bytes()
                mime = "video/mp4" if path == "/opaque" else "video/mp2t"
            self.send_response(200)
            self.send_header("Content-Type", mime)
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)
            return
        super().do_GET()


def fixture(root, exe):
    def run(*args):
        subprocess.run(
            [str(exe), "-hide_banner", "-loglevel", "error", "-nostdin", *args],
            check=True,
            cwd=root,
            creationflags=subprocess.CREATE_NO_WINDOW,
            timeout=25,
        )

    for height in ([90, 180, 1080] if "--edge" in sys.argv else [90, 180]):
        run(
            "-f",
            "lavfi",
            "-i",
            f"testsrc2=size={height * 16 // 9}x{height}:rate=24",
            "-t",
            "3",
            "-c:v",
            "libx264",
            "-bf",
            "0",
            "-g",
            "24",
            "-pix_fmt",
            "yuv420p",
            f"v{height}.mp4",
        )
    run("-f", "lavfi", "-i", "sine=frequency=440:sample_rate=48000", "-t", "3", "-c:a", "aac", "a.m4a")
    for h in (90, 180):
        run("-i", f"v{h}.mp4", "-i", "a.m4a", "-c", "copy", "-movflags", "+faststart", f"movie{h}.mp4")
        run("-i", f"movie{h}.mp4", "-c", "copy", "-f", "mpegts", f"clip{h}.ts")
        (root / f"sub{h}.m3u8").write_text(
            f"#EXTM3U\n#EXT-X-TARGETDURATION:4\n#EXTINF:3,\nclip{h}.ts?v=5\n#EXT-X-ENDLIST\n", "ascii"
        )
    (root / "main.m3u8").write_text(
        "#EXTM3U\n#EXT-X-STREAM-INF:BANDWIDTH=500000,RESOLUTION=320x180\nsub180.m3u8\n#EXT-X-STREAM-INF:BANDWIDTH=200000,RESOLUTION=160x90\nsub90.m3u8?v=2\n",
        "ascii",
    )
    (root / "main.mpd").write_text(
        """<MPD xmlns="urn:mpeg:dash:schema:mpd:2011" mediaPresentationDuration="PT3S" type="static">
      <Period><AdaptationSet mimeType="video/mp4" codecs="avc1.64001e">
      <Representation id="hi" height="180" bandwidth="500000"><BaseURL>v180.mp4</BaseURL></Representation>
      <Representation id="lo" height="90" bandwidth="200000"><BaseURL>v90.mp4?v=2</BaseURL></Representation>
      </AdaptationSet><AdaptationSet mimeType="audio/mp4" codecs="mp4a.40.2">
      <Representation id="a" bandwidth="64000"><BaseURL>a.m4a</BaseURL></Representation>
      </AdaptationSet></Period></MPD>""",
        "ascii",
    )
    run(
        "-i",
        "movie180.mp4",
        "-c",
        "copy",
        "-f",
        "dash",
        "-seg_duration",
        "1",
        "-use_timeline",
        "1",
        "fragmented.mpd",
    )
    (root / "two.html").write_text(
        '<video style="margin-top:64px" width="420" muted autoplay loop src="/opaque?v=4"></video><br><video width="390" muted autoplay loop src="/movie90.mp4"></video>',
        "ascii",
    )
    (root / "only-blob.html").write_text(
        """<video width="480" muted autoplay loop></video>
<script>fetch('/movie90.mp4').then(r=>r.blob()).then(b=>{document.querySelector('video').src=URL.createObjectURL(b);});</script>""",
        "ascii",
    )
    (root/"extra.m4v").write_bytes((root/"movie90.mp4").read_bytes())
    (root/"extra.html").write_text('<video width="520" src="/extra.m4v" muted autoplay loop></video>',"ascii")
    (root / "resources.html").write_text('<script>fetch("/stream?v=7");fetch("/denied");</script>', "ascii")
    (root / "index.html").write_text(
        '<iframe style="width:680px;height:440px" src="/frame.html"></iframe><script>fetch("/main.mpd?v=1");fetch("/main.m3u8?v=2");fetch("/ignore.mp4?token=secret")</script>',
        "ascii",
    )
    (root / "frame.html").write_text(
        '<video style="margin-top:64px" controls muted autoplay loop width="560" src="/movie180.mp4?v=4"></video>', "ascii"
    )
    (root / "variants.html").write_text(
        '<video width="520" autoplay muted loop><source src="/alt180.mp4" size="180">'
        '<source src="/alt90.mp4" label="90p"></video>', "ascii")
    for h in (90, 180):
        (root / f"alt{h}.mp4").write_bytes((root / f"movie{h}.mp4").read_bytes())
    for ext, attr in (("mpd", "dash"), ("m3u8", "hls")):
        (root / f"hover.{ext}").write_bytes((root / f"main.{ext}").read_bytes())
        (root / f"{ext}.html").write_text(
            f'<video width="520" autoplay muted loop data-{attr}-src="/hover.{ext}"></video>'
            '<script>fetch("/movie180.mp4").then(r=>r.blob()).then(b=>document.querySelector("video").src=URL.createObjectURL(b))</script>', "ascii")


def inspect(exe, path, height):
    result = subprocess.run(
        [str(exe), "-hide_banner", "-protocol_whitelist", "file", "-i", str(path), "-f", "null", "-"],
        capture_output=True,
        timeout=12,
        creationflags=subprocess.CREATE_NO_WINDOW,
    )
    assert (
        result.returncode == 0
        and b"Video: h264" in result.stderr
        and b"Audio: aac" in result.stderr
        and f"{height * 16 // 9}x{height}".encode() in result.stderr
    ), result.stderr[-1100:]


async def integration(root, web, source, exe, remuxer, origin):
    async def choose(labels):
        assert len(labels) == 2 and "90p" in labels[1], labels
        return 1

    for task, name, params, h in [
        (download_clear_mp4, "movie180.mp4?v=4", {}, 180),
        (download_hls, "main.m3u8?v=2", dict(choose=choose), 90),
        (download_dash, "main.mpd?v=1", dict(choose=choose), 90),
        (download_dash, "fragmented.mpd", {}, 180),
    ]:
        target = root / (name.split("?")[0] + ".mp4")
        await task(source + "/" + name, target, local_remux=remuxer, **params)
        inspect(exe, target, h)
        print("PASS", name, h, "H.264 + AAC", flush=True)
    assert "/clip90.ts?v=5" in origin.hits and "/clip180.ts?v=5" not in origin.hits
    broken = (web / "main.mpd").read_text("utf8").replace("PT3S", "PT10S")
    (web / "short.mpd").write_text(broken, "utf8")
    from myidm.core.hls_remux import RemuxError

    try:
        await download_dash(source + "/short.mpd", root / "short.mp4", local_remux=remuxer)
    except RemuxError:
        pass
    else:
        raise AssertionError("accepted short movie")
    assert not (root / "short.mp4").exists() and not list(root.glob(".aeroget-*"))
    print("PASS short movie rejected and temporary files cleaned", flush=True)
    path = await download_hls(source + "/stream?expires=1800000000", root / "stream.mp4", local_remux=remuxer)
    inspect(exe, path, 90)
    assert "/piece?design=bright&expires=1800000000&signature=test-value" in origin.hits
    print("PASS exact media parameters, extensionless MPEG-TS", flush=True)
    from myidm.core.net import HttpError
    from myidm.media_ui import safe_error

    try:
        await download_hls(source + "/denied", root / "denied.mp4", local_remux=remuxer)
    except HttpError as exc:
        assert "403" in safe_error(exc) and "入口清单" in safe_error(exc)
    else:
        raise AssertionError("403 must fail")
    assert not (root / "denied.mp4").exists()
    print("PASS actual server 403 respected", flush=True)
    for stage, playlist in [
        ("所选画质的子清单", "#EXT-X-STREAM-INF:BANDWIDTH=80000\ndenied"),
        ("第 2 个视频分片", "#EXTINF:3,\nclip90.ts\n#EXTINF:3,\ndenied\n#EXT-X-ENDLIST"),
    ]:
        (web / "reject.m3u8").write_text("#EXTM3U\n" + playlist + "\n", "ascii")
        try:
            await download_hls(source + "/reject.m3u8", root / "reject.mp4", local_remux=remuxer)
        except HttpError as exc:
            assert stage in safe_error(exc) and "403" in safe_error(exc) and source not in safe_error(exc)
        else:
            raise AssertionError("403 must fail")
        assert not (root / "reject.mp4").exists() and not list(root.glob(".aeroget-*"))
    print("PASS HTTP 403 stage, no URL leakage, no partial file", flush=True)
    mark = "#EXT-X-DISCONTINUITY\n"
    chunk = "#EXTINF:3,\nclip90.ts\n"
    (web / "breaks.m3u8").write_text("#EXTM3U\n" + mark + chunk + mark * 2 + chunk + mark + "#EXT-X-ENDLIST\n", "ascii")
    path = await download_hls(source + "/breaks.m3u8", root / "breaks.mp4", local_remux=remuxer)
    inspect(exe, path, 90)
    print("PASS discontinuities with two H.264/AAC epochs", flush=True)
    before = len(origin.hits)
    with ThreadingHTTPServer(("127.0.0.1", 0), partial(Files, directory=str(web))) as proxyserver:
        proxyserver.hits = []
        proxyserver.relay = True
        proxyserver.origin = source
        threading.Thread(target=proxyserver.serve_forever, daemon=True).start()
        try:
            with patch.object(
                proxy,
                "windows_settings",
                return_value=proxy.WindowsSettings(f"127.0.0.1:{proxyserver.server_port}"),
            ):
                saved = await download_dash(
                    source + "/main.mpd", root / "proxy.mp4", proxy="system", local_remux=remuxer
                )
                inspect(exe, saved, 180)
                assert len(proxyserver.hits) == 3 and len(origin.hits) == before, proxyserver.hits
        finally:
            proxyserver.shutdown()
    with patch.object(proxy, "windows_settings", side_effect=proxy.Unavailable("offline")):
        try:
            await download_dash(
                source + "/main.mpd", root / "offline.mp4", proxy="system", local_remux=remuxer
            )
        except proxy.Unavailable:
            pass
        else:
            raise AssertionError
    assert len(origin.hits) == before and not (root / "offline.mp4").exists()
    print("PASS system proxy manifest + both tracks, disabled never direct", flush=True)
    raw = (web / "main.mpd").read_bytes()
    for bad in (
        raw.replace(b"<Period>", b"<Period><ContentProtection/>"),
        raw.replace(b"static", b"dynamic"),
        b"<!DOCTYPE MPD>" + raw,
    ):
        try:
            parse_mpd(bad, source + "/bad.mpd")
        except DashError:
            pass
        else:
            raise AssertionError
    requests = []
    service = LocalApiServer(
        "test", 0, lambda _: None, on_video=lambda u, r, k: requests.append(u) or (202, dict(accepted=True))
    )
    data = dict(url=source + "/main.mpd?q=720", kind="mpd", request_id="a" * 32)
    assert service.accept_video(data)[0] == 202 and service.accept_video(data)[1]["duplicate"]
    assert service.accept_video({**data, "url": source + "/main.mpd?token=secret"})[0] == 400
    assert service.accept_video({**data, "headers": {}})[0] == 400 and len(requests) == 1
    print("PASS protected/dynamic/DTD MPD rejected, duplicate and credential guards", flush=True)


def edge(root, web, source, exe, digest):
    from playwright.sync_api import sync_playwright
    from PySide6.QtWidgets import QApplication

    from myidm import ui

    browser_env = dict(os.environ)
    os.environ.update(
        HOME=str(root),
        USERPROFILE=str(root),
        APPDATA=str(root),
        LOCALAPPDATA=str(root),
        QT_QPA_PLATFORM="offscreen",
        AEROGET_HLS_LOCAL_FFMPEG=str(exe),
        AEROGET_HLS_LOCAL_FFMPEG_SHA256=digest,
    )
    app = QApplication.instance() or QApplication([])
    win = ui.MainWindow()
    win.show()
    dest = root / "received"
    dest.mkdir()
    assert win._queue_file().is_relative_to(root) and not win.items
    win.e_dir.setText(str(dest))
    win.cb_cat.setChecked(False)
    ext = ROOT / "myidm" / "extension"
    port, token = win.api_server.port, win.api_token

    def drive():
        with sync_playwright() as pw:
            ctx = pw.chromium.launch_persistent_context(
                root / "edge",
                headless=True,
                env=browser_env,
                executable_path=r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
                args=[
                    "--no-first-run",
                    "--disable-sync",
                    "--no-default-browser-check",
                    "--disable-background-networking",
                    "--no-proxy-server",
                    "--disable-extensions-except=" + str(ext),
                    "--load-extension=" + str(ext),
                ],
                timeout=20000,
            )
            try:
                agent = next(iter(ctx.service_workers), None) or ctx.wait_for_event(
                    "serviceworker", timeout=8000
                )
                prefix = agent.url.rsplit("/", 1)[0]
                opts = ctx.pages[0]
                opts.set_default_timeout(5000)
                opts.goto(prefix + "/options.html")
                assert not opts.is_checked("#autoEnabled")
                opts.fill("#autoTypes", "zip")
                opts.click("#restoreTypes")
                assert "119" in opts.inner_text("#typeCount")
                assert opts.input_value("#autoMin") == "0"
                print("PASS 119 file rules, optional capture off", flush=True)
                opts.fill("#port", str(port))
                opts.fill("#token", token)
                opts.click("#save")
                opts.get_by_text("配对已保存", exact=False).wait_for()
                print("PASS paired Edge", ctx.browser.version, flush=True)
                page = ctx.new_page()
                page.set_default_timeout(6500)
                page.goto(source + "/")
                frame = page.frames[-1]
                frame.locator("video").evaluate("(v)=>v.play()")
                trigger = frame.locator('aside[aria-label="AeroGet 播放器下载"]')
                trigger.wait_for(state="visible")
                assert not list(dest.iterdir())

                def check_position(el, trigger):
                    r = el.bounding_box()
                    b = trigger.bounding_box()
                    assert (
                        abs((r["x"] + r["width"]) - (b["x"] + b["width"])) < 2
                        and abs(b["y"] + b["height"] + 5 - r["y"]) < 2
                    ), (r, b)

                check_position(frame.locator("video"), trigger)
                trigger.click()

                def await_result(name):
                    until = time.monotonic() + 14
                    while time.monotonic() < until:
                        target = dest / name
                        if target.exists():
                            return target
                        page.wait_for_timeout(100)
                    raise AssertionError((name, [x.name for x in dest.iterdir()]))

                result = await_result("movie180.mp4")
                assert result.read_bytes() == (web / result.name).read_bytes()
                print("PASS iframe click -> desktop exact MP4", flush=True)
                popup = ctx.new_page()
                popup.set_default_timeout(6000)
                popup.goto(prefix + "/popup.html")
                page.bring_to_front()
                popup.evaluate('document.getElementById("rescan").click()')
                popup.locator("#sources li").nth(2).wait_for()
                popup.bring_to_front()
                titles = popup.locator("#sources li").all_inner_texts()
                assert len(titles) == 3 and not any("ignore.mp4" in t or "secret" in t for t in titles), (
                    titles
                )
                print("PASS popup MP4 + HLS + DASH, token source excluded", flush=True)
                popup.locator("#sources li").filter(has_text="main.mpd").get_by_role("button").click()
                popup.get_by_text("已接单", exact=False).first.wait_for()
                inspect(exe, await_result("main.mp4"), 90)
                print("PASS Edge popup -> desktop quality selector -> DASH 90p with AAC", flush=True)
                page.bring_to_front()
                page.goto(source + "/two.html")
                mounts = page.locator('aside[aria-label="AeroGet 播放器下载"]:visible')
                page.wait_for_function("document.querySelectorAll('aside:not([hidden])').length===2")
                assert mounts.count() == 2
                first = min(mounts.all(), key=lambda m: m.bounding_box()["y"])
                check_position(page.locator("video").first, first)
                first.click()
                assert await_result("opaque.mp4").read_bytes() == (web / "movie180.mp4").read_bytes()
                print(
                    "PASS 2 player buttons, upper-right placement, extensionless MP4 via HTTP type",
                    flush=True,
                )
                page.goto(source + "/only-blob.html")
                mounts.first.wait_for()
                video=page.locator("video").bounding_box()
                assert mounts.first.bounding_box()["x"] >= video["x"]+video["width"]
                mounts.first.click()
                page.wait_for_timeout(250)
                assert not (dest / "movie90.mp4").exists()
                box = mounts.first.bounding_box()
                assert box["height"] > 80, box
                page.mouse.click(box["x"] + box["width"] / 2, box["y"] + box["height"] - 23)
                assert await_result("movie90.mp4").read_bytes() == (web / "movie90.mp4").read_bytes()
                print("PASS Blob player, explicit candidate selection", flush=True)
                def hover_low(target, offset=22, height=90):
                    page.mouse.move(1,1)
                    mounts.first.hover()
                    page.wait_for_function("document.querySelector('aside:not([hidden])').getBoundingClientRect().height>122")
                    page.mouse.move(1,1)
                    page.wait_for_function("document.querySelector('aside:not([hidden])').getBoundingClientRect().height<60")
                    assert not (dest/target).exists()
                    mounts.first.hover()
                    page.wait_for_function("document.querySelector('aside:not([hidden])').getBoundingClientRect().height>122")
                    box=mounts.first.bounding_box()
                    page.mouse.click(box["x"]+box["width"]/2,box["y"]+box["height"]-offset)
                    inspect(exe,await_result(target),height)
                for fixture_name, target in (("variants","alt90.mp4"),("m3u8","hover.mp4"),("mpd","hover (1).mp4")):
                    page.goto(source + "/" + fixture_name + ".html")
                    mounts.first.wait_for()
                    hover_low(target)
                    print("PASS hover -> lower resolution",fixture_name,flush=True)
                page.goto(source + "/resources.html")
                page.wait_for_timeout(550)
                popup.evaluate('document.getElementById("rescan").click()')
                popup.locator("#sources li").filter(has_text="stream").wait_for()
                popup.bring_to_front()
                assert popup.locator("#sources li").count() == 1
                popup.locator("#sources button").click()
                inspect(exe, await_result("stream.mp4"), 90)
                print("PASS extensionless HLS via response, denied URL excluded", flush=True)
                opts.bring_to_front()
                page.bring_to_front()
                page.goto(source+"/extra.html")
                mounts.first.wait_for()
                mounts.first.click()
                assert await_result("extra.m4v").read_bytes()==(web/"extra.m4v").read_bytes()
                print("PASS ordinary media keeps original bytes and extension",flush=True)
                # Synthetic browser fixtures only. Intercept the save dialog so that
                # this test never creates files via the user's default Downloads.
                fake="https://fd.aigei.com/demo.mp4?e=1900000000&token=fixture"
                def mock_card(route):
                    if route.request.url==fake:
                        route.fulfill(status=200,content_type="video/mp4",body=(web/"movie90.mp4").read_bytes())
                    elif route.request.url=="https://www.aigei.com/card":
                        route.fulfill(content_type="text/html",body=(
                            '<div style="position:relative;width:350px" onmouseleave="this.remove()">'
                            f'<video src="{fake}" width="350" autoplay muted loop></video></div>'))
                    else:
                        route.abort()
                page.route("https://**/*",mock_card)
                agent.evaluate("""() => {globalThis.savedPreview=null;
                  globalThis.downloadOriginal=chrome.downloads.download;
                  chrome.downloads.download=async opt=>{globalThis.savedPreview=opt; return 23;};}""")
                page.mouse.move(25,25)
                page.goto("https://www.aigei.com/card")
                mounts.first.wait_for()
                mounts.first.hover()
                mounts.first.click()
                page.wait_for_timeout(450)
                saved=agent.evaluate("globalThis.savedPreview")
                assert saved and saved["url"]==fake and saved["saveAs"] and saved["filename"]=="Aigei-preview.mp4"
                assert not (dest/"demo.mp4").exists()
                agent.evaluate("() => {chrome.downloads.download=globalThis.downloadOriginal;}")
                page.locator("video").evaluate("v=>v.controlsList.add('nodownload')")
                page.evaluate("window.dispatchEvent(new Event('resize'))")
                mounts.first.wait_for(state="hidden")
                print("PASS hover preview -> Edge Save As call only, nodownload respected",flush=True)
                from myidm.core import bilibili
                from myidm.core.dash import Track
                from myidm.core.hls_download import _CheckedRoute
                fakepage="https://www.bilibili.com/video/BV1Fb4111732/?p=2"
                def mock_bili(route):
                    if route.request.url.startswith(fakepage):
                        route.fulfill(content_type="text/html",body=(
                            '<div id="bilibili-player" style="padding-top:92px"><video src="/fixture.mp4" width="580" autoplay muted loop></video></div>'))
                    else:
                        route.fulfill(status=200,content_type="video/mp4",body=(web/"movie90.mp4").read_bytes())
                account_hits = []
                def account_api(route):
                    account_hits.append(route.request.url.split("?")[0])
                    if "/x/web-interface/view?" in route.request.url:
                        time.sleep(.55)  # Allow the old hover dismissal timer to fire during loading.
                        data = dict(bvid="BV1Fb4111732",pages=[{},dict(page=2,cid=321,duration=3)])
                    else:
                        data = dict(timelength=3000,accept_quality=[116,80,64],dash=dict(
                            video=[dict(height=1080,bandwidth=2000000,codecs="avc1.640028",
                                        baseUrl="https://invalid.example.test/ignored",
                                        backupUrl=["https://example.bilivideo.com/video.m4s"])],
                            audio=[dict(codecs="mp4a.40.2",baseUrl="https://example.bilivideo.com/audio.m4s")]))
                    route.fulfill(json=dict(code=0,data=data),headers={
                        "Access-Control-Allow-Origin":"https://www.bilibili.com","Access-Control-Allow-Credentials":"true"})
                async def fake_resolve(url,base,selection=None):
                    assert url==fakepage
                    route=_CheckedRoute(base,source)
                    route.page=fakepage
                    if selection:
                        assert selection.video.height==1080 and selection.cid==321
                        assert selection.video.urls==("https://example.bilivideo.com/video.m4s",)
                        return route,([Track(selection.video.label,(source+"/v1080.mp4",),2000000,1080)],
                                      Track("AAC",(source+"/a.m4a",),50000,0),3)
                    return route,([Track("180p",(source+"/v180.mp4",),800000,180),
                                   Track("90p",(source+"/v90.mp4",),500000,90)],
                                  Track("AAC",(source+"/a.m4a",),50000,0),3)
                with patch.object(bilibili,"resolve",fake_resolve):
                    page.route("https://www.bilibili.com/**",mock_bili)
                    page.route("https://api.bilibili.com/**",account_api)
                    page.set_viewport_size({"width":700,"height":620})
                    page.goto(fakepage+"&spm_id_from=tracking")
                    mounts.first.wait_for()
                    check_position(page.locator("video"),mounts.first)
                    hover_low("BV1Fb4111732-P2.mp4",57)
                    assert not account_hits
                    print("PASS Bilibili P2 Edge click -> main queue -> merged local audio/video",flush=True)
                    page.mouse.move(1,1)
                    page.reload()
                    def login_menu():
                        mounts.first.hover()
                        page.wait_for_function("document.querySelector('aside:not([hidden])').getBoundingClientRect().height>160")
                        box=mounts.first.bounding_box()
                        page.mouse.click(box["x"]+box["width"]/2, box["y"]+box["height"]-23)
                        page.mouse.move(2,2)
                        page.wait_for_function("()=>{const h=document.querySelector('aside:not([hidden])').getBoundingClientRect().height;return h>122 && h<160}")
                        page.wait_for_timeout(650)
                        box=mounts.first.bounding_box()
                        assert 122 < box["height"] < 160, box
                        return box
                    login_menu()
                    page.keyboard.press("Escape")
                    assert mounts.first.bounding_box()["height"]<60
                    login_menu()
                    page.mouse.click(2,2)
                    assert mounts.first.bounding_box()["height"]<60
                    # No external space (e.g. theatre mode). The trigger must remain clickable.
                    page.set_viewport_size({"width":600,"height":620})
                    page.locator("#bilibili-player").evaluate("el=>el.style.paddingTop='0'")
                    page.wait_for_function("document.querySelector('aside').getBoundingClientRect().top<35")
                    video=page.locator("video").bounding_box()
                    trigger=mounts.first.bounding_box()
                    assert video["x"] < trigger["x"] and trigger["x"]+trigger["width"] <= video["x"]+video["width"]
                    page.locator("#bilibili-player").evaluate("el=>el.style.paddingTop='92px'")
                    page.set_viewport_size({"width":1080,"height":620})
                    page.wait_for_timeout(150)
                    check_position(page.locator("video"),mounts.first)
                    closed=mounts.first.bounding_box()
                    mounts.first.hover()
                    page.wait_for_function("document.querySelector('aside:not([hidden])').getBoundingClientRect().height>126")
                    box=mounts.first.bounding_box()
                    assert box["width"] > closed["width"]+240 and box["x"]==closed["x"]
                    page.mouse.move(closed["x"]+closed["width"]+2,closed["y"]+14)
                    page.wait_for_timeout(380)
                    assert mounts.first.bounding_box()["width"]==box["width"]
                    x=box["x"]+box["width"]-120
                    page.mouse.click(x,box["y"]+box["height"]-23)
                    page.mouse.move(2,2)
                    page.wait_for_function("()=>{const h=document.querySelector('aside:not([hidden])').getBoundingClientRect().height;return h>90 && h<126}")
                    page.wait_for_timeout(650)
                    box=mounts.first.bounding_box()
                    assert 90 < box["height"] < 126 and box["x"]==closed["x"]
                    assert len(account_hits)==6
                    print("PASS delayed login menu stays open, Escape/outside dismiss, wide layout outside player",flush=True)
                    page.mouse.click(x,box["y"]+box["height"]-58)
                    inspect(exe,await_result("BV1Fb4111732-P2 (1).mp4"),1080)
                    assert "example.bilivideo.com" not in win._queue_file().read_text("utf8")
                    print("PASS opt-in Edge 1080p + AAC, no track URLs saved",flush=True)
                opts.bring_to_front()
                opts.uncheck("#playerFloatEnabled")
                page.bring_to_front()
                page.goto(source + "/two.html")
                page.wait_for_timeout(800)
                assert not mounts.count()
                print("PASS toggle disables floating buttons", flush=True)
            finally:
                ctx.close()

    try:
        with ThreadPoolExecutor(1) as pool:
            job = pool.submit(drive)
            shown = set()
            selected = False
            while not job.done():
                app.processEvents()
                dialog = win.quality_picker.dialog
                if dialog and dialog.isVisible() and not selected:
                    assert dialog.options.count()==2 and dialog.options.itemText(1).startswith("90p")
                    dialog.options.setCurrentIndex(1)
                    dialog.download.click()
                    selected = True
                for it in win.items:
                    if it.error and it.error not in shown:
                        shown.add(it.error)
                        print("desktop",it.error,flush=True)
                time.sleep(0.01)
            job.result()
            assert selected and not win.quality_picker.pending
    finally:
        win.close()
        app.processEvents()


def main():
    with tempfile.TemporaryDirectory(dir=ROOT.parent, prefix="aeroget-test-") as temp:
        root = Path(temp).resolve()
        web = root / "web"
        web.mkdir()
        binary, digest, _ = launcher["ffmpeg_source"](None, None)
        exe = launcher["private_ffmpeg"](root, binary, digest)
        fixture(web, exe)
        with ThreadingHTTPServer(("127.0.0.1", 0), partial(Files, directory=str(web))) as origin:
            origin.hits = []
            origin.relay = False
            threading.Thread(target=origin.serve_forever, daemon=True).start()
            source = "http://127.0.0.1:" + str(origin.server_port)
            try:
                if "--edge" in sys.argv:
                    edge(root, web, source, exe, digest)
                else:
                    asyncio.run(integration(root, web, source, exe, Remuxer(exe, digest), origin))
            finally:
                origin.shutdown()


if __name__ == "__main__":
    main()
