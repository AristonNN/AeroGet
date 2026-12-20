
"""Local-only acceptance of the real opt-in downloader entry."""
from hashlib import file_digest
from pathlib import Path
from shutil import copy2
from tempfile import TemporaryDirectory
from unittest.mock import patch
import asyncio
import math
import struct
import unittest

from imageio_ffmpeg import get_ffmpeg_exe
from verify_hls_media import ffmpeg, origin, sequence
from myidm.core.hls_download import HLSDownloadError, download_hls
from myidm.core.hls_remux import Remuxer

MASTER = b"#EXTM3U\n#EXT-X-STREAM-INF:PROGRAM-ID=1,BANDWIDTH=128,RESOLUTION=1920x880\nmedia.m3u8\n"


def media(items, protection=None):
    lines = ["#EXTM3U", "#EXT-X-TARGETDURATION:1", "#EXT-X-PLAYLIST-TYPE:VOD"]
    if protection:
        lines.append(protection)
    for n, name in enumerate(items):
        if n:
            lines.append("#EXT-X-DISCONTINUITY")
        lines.extend(("#EXTINF:1.0,", name))
    return ("\n".join(lines + ["#EXT-X-ENDLIST", ""])).encode()


class TestLocalOptIn(unittest.IsolatedAsyncioTestCase):
    @classmethod
    def setUpClass(cls):
        cls.root = Path(cls.enterClassContext(TemporaryDirectory(prefix="aeroget-remux-optin-test-")))
        exe = cls.root / "ffmpeg.exe"
        copy2(get_ffmpeg_exe(), exe)
        with exe.open("rb") as fd:
            cls.remuxer = Remuxer(exe, file_digest(fd, "sha256").hexdigest())
        cls.files = {}
        for n, (color, size) in enumerate((("red", "64x48"), ("lime", "64x48"),
                    ("blue", "64x48"), ("red", "80x48"))):
            f = cls.root / f"s{n}.ts"
            ffmpeg("-f", "lavfi", "-i", f"color=c={color}:s={size}:r=10:d=1",
                   "-c:v", "libx264", "-pix_fmt", "yuv420p", "-g", 10, "-f", "mpegts", f)
            cls.files["/" + f.name] = f.read_bytes()
        for n,(color,hz) in enumerate((("red",300),("lime",600),("blue",900))):
            f = cls.root / f"audio{n}.ts"
            ffmpeg("-f", "lavfi", "-i", f"color=c={color}:s=64x48:r=10:d=1",
                   "-f", "lavfi", "-i", f"sine=frequency={hz}:sample_rate=48000:duration=1",
                   "-c:v", "libx264", "-pix_fmt", "yuv420p", "-g", 10, "-c:a", "aac",
                   "-shortest", "-f", "mpegts", f)
            cls.files["/"+f.name]=f.read_bytes()
        cls.files["/audio.ts"]=cls.files["/audio0.ts"]

    def setUp(self):
        self.output = Path(self.enterContext(TemporaryDirectory(prefix="aeroget-remux-optin-output-")))
        self.enterContext(patch.dict("os.environ", NO_PROXY="127.0.0.1,localhost", HTTP_PROXY="", HTTPS_PROXY="", ALL_PROXY=""))

    def payload(self, *names, protection=None):
        return {"/index.m3u8": MASTER, "/media.m3u8": media(names, protection), **self.files}

    async def test_default_rejects_discontinuity_and_reads_no_segment(self):
        with origin(self.payload("s0.ts", "s1.ts")) as (base, hits, _):
            with self.assertRaisesRegex(HLSDownloadError, "拼接"):
                await download_hls(base + "/index.m3u8", self.output / "result.ts")
            self.assertEqual(hits, [("GET", "/index.m3u8"), ("GET", "/media.m3u8")])
            self.assertEqual(list(self.output.iterdir()), [])

    async def test_opt_in_preserves_all_three_video_epochs(self):
        with origin(self.payload("s0.ts", "s1.ts", "s2.ts")) as (base, hits, _):
            result = await asyncio.wait_for(download_hls(base + "/index.m3u8", self.output / "result.ts", local_remux=self.remuxer), 35)
            self.assertEqual(hits, [("GET", p) for p in ["/index.m3u8", "/media.m3u8", "/s0.ts", "/s1.ts", "/s2.ts"]])
            self.assertEqual(sequence(result), "R" * 10 + "G" * 10 + "B" * 10)
            self.assertEqual(list(self.output.iterdir()), [result])

    async def test_opt_in_keeps_aac_frames_and_color_order(self):
        names = ["audio0.ts", "audio1.ts", "audio2.ts"]
        with origin(self.payload(*names)) as (base, hits, _):
            result = await asyncio.wait_for(download_hls(base + "/index.m3u8", self.output / "av.ts", local_remux=self.remuxer), 35)
            self.assertEqual(hits, [("GET", p) for p in ["/index.m3u8", "/media.m3u8", *("/"+n for n in names)]])
        self.assertEqual(sequence(result), "R"*10+"G"*10+"B"*10)
        def audio(path):
            return ffmpeg("-protocol_whitelist","file","-i",path,"-map","0:a:0","-ar",48000,"-ac",1,"-f","s16le","-")
        blob = audio(result)
        self.assertEqual(len(blob), sum(len(audio(self.root/n)) for n in names))
        pcm = struct.unpack(f"<{len(blob)//2}h", blob)
        for at, expected in ((0.5,300),(1.5,600),(2.5,900)):
            start = int(at*48000)
            signal = pcm[start:start+2400]
            def magnitude(hz):
                s=sum(val*math.sin(2*math.pi*hz*i/48000) for i,val in enumerate(signal))
                c=sum(val*math.cos(2*math.pi*hz*i/48000) for i,val in enumerate(signal))
                return s*s+c*c
            peaks={hz:magnitude(hz) for hz in (300,600,900)}
            self.assertEqual(max(peaks,key=peaks.get),expected)
        self.assertEqual(list(self.output.iterdir()),[result])

    async def test_bad_sha_or_protection_never_retrieves_segments(self):
        for signed, protect in ((False,None), (True,'#EXT-X-KEY:METHOD=AES-128,URI="key"'),
                                (True,'#EXT-X-KEY:METHOD=SAMPLE-AES,KEYFORMAT="com.apple.streamingkeydelivery",URI="key"')):
            runner = self.remuxer if signed else Remuxer(self.remuxer.exe, "0" * 64)
            with self.subTest(signed=signed, protect=protect), origin(self.payload("s0.ts", "s1.ts", protection=protect)) as (base, hits, _):
                with self.assertRaises(HLSDownloadError):
                    await download_hls(base + "/index.m3u8", self.output / "result.ts", local_remux=runner)
                self.assertEqual(hits, [("GET", "/index.m3u8"), ("GET", "/media.m3u8")])
                self.assertEqual(list(self.output.iterdir()), [])

    async def test_resolution_change_audio_and_missing_segment_never_publish(self):
        for name in ("s3.ts", "audio.ts", "missing.ts"):
            with self.subTest(name=name), origin(self.payload("s0.ts", name)) as (base, hits, _):
                with self.assertRaises((HLSDownloadError, RuntimeError, OSError)) as caught:
                    await asyncio.wait_for(download_hls(base + "/index.m3u8", self.output / "result.ts", local_remux=self.remuxer), 25)
                self.assertNotIsInstance(caught.exception, TimeoutError)
                self.assertEqual(list(self.output.iterdir()), [])


if __name__ == "__main__":
    unittest.main(verbosity=2)

