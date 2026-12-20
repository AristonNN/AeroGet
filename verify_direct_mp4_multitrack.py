"""Clear dual-audio + legacy-text direct MP4. Local fixtures only."""
from array import array
from hashlib import file_digest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Thread
from shutil import copy2
from subprocess import run, CREATE_NO_WINDOW
from unittest import IsolatedAsyncioTestCase, main
from unittest.mock import patch
import sys

from imageio_ffmpeg import get_ffmpeg_exe
from myidm.core.hls_download import download_clear_mp4, HLSDownloadError
from myidm.core.hls_remux import Remuxer, _clear_mp4_tracks, RemuxError
from myidm.core.net import HttpError

def ff(root,*args):
    r=run([get_ffmpeg_exe(),"-hide_banner","-nostdin","-loglevel","error","-xerror",*args],
          cwd=root,capture_output=True,creationflags=CREATE_NO_WINDOW,timeout=25)
    if r.returncode:
        raise RuntimeError(r.stderr.decode(errors="replace"))
    return r.stdout

def build_multitrack(root, extra=False):
    (root/"fixture.srt").write_text("1\n00:00:00,100 --> 00:00:00,800\nLegacy text from fixture\n",encoding="utf-8")
    name="triple.mp4" if extra else "actual.mp4"
    ff(root,"-f","lavfi","-i","testsrc2=s=64x48:r=10:d=2",
       "-f","lavfi","-i","sine=frequency=440:sample_rate=48000:duration=2",
       "-f","lavfi","-i","sine=frequency=880:sample_rate=48000:duration=2",
       "-i","fixture.srt","-map","0:v:0","-map","1:a:0","-map","2:a:0",
       *(("-map","2:a:0") if extra else ()),
       "-map","3:s:0","-c:v","libx264","-pix_fmt","yuv420p","-c:a","aac",
       "-metadata:s:a:0","language=eng","-metadata:s:a:1","language=fra",
       "-c:s","mov_text","-tag:s","text","-brand","mp42","-movflags","+faststart",
       "-f","mov",name)
    return root/name

def reject_replacements(data):
    # Container labels only: no encrypted target, key, or encryption attempt.
    sample_audio=data.index(b"mp4a")
    # Find actual legacy sample entry following its stsd (not a text payload).
    stsd=data.rfind(b"stsd")
    subtitle=stsd+16
    assert data[subtitle:subtitle+4]==b"text"
    handler=data.index(b"mhlrtext")+4
    return {
        "marked-audio.mp4":data[:sample_audio]+b"enca"+data[sample_audio+4:],
        "marked-text.mp4":data[:subtitle]+b"enct"+data[subtitle+4:],
        "unknown-text-handler.mp4":data[:handler]+b"sbtl"+data[handler+4:],
        "protected-metadata.mp4":data+b"\x00\x00\x00\x08pssh",
        "truncated.mp4":data[:-100],
        "nonmp4.mp4":b"this is not MP4 video",
    }

class TestClearMultitrack(IsolatedAsyncioTestCase):
    @classmethod
    def setUpClass(cls):
        cls.life=TemporaryDirectory(prefix="ae-",ignore_cleanup_errors=True)
        cls.addClassCleanup(cls.life.cleanup)
        cls.root=Path(cls.life.name)
        fixture=build_multitrack(cls.root)
        cls.data=fixture.read_bytes()
        cls.reject=reject_replacements(cls.data)
        cls.reject["three-audio.mp4"]=build_multitrack(cls.root,extra=True).read_bytes()
        executable=cls.root/"ffmpeg.exe"
        copy2(get_ffmpeg_exe(),executable)
        with executable.open("rb") as f: sha=file_digest(f,"sha256").hexdigest()
        cls.verify=Remuxer(executable,sha)
        routes={"/actual.mp4":cls.data, **{"/"+n:b for n,b in cls.reject.items()}}
        class Server(BaseHTTPRequestHandler):
            def log_message(self,*_): pass
            def do_GET(self):
                if self.path=="/denied.mp4":
                    self.send_error(403)
                    return
                data=routes.get(self.path)
                if data is None:self.send_error(404);return
                self.send_response(200)
                self.send_header("Content-Type","video/mp4")
                self.send_header("Content-Length",str(len(data)))
                self.end_headers()
                self.wfile.write(data)
        cls.http=ThreadingHTTPServer(("127.0.0.1",0),Server)
        thread=Thread(target=cls.http.serve_forever,daemon=True)
        thread.start()
        cls.addClassCleanup(thread.join,3)
        cls.addClassCleanup(cls.http.server_close)
        cls.addClassCleanup(cls.http.shutdown)
        cls.url=f"http://127.0.0.1:{cls.http.server_port}/"

    async def test_publish_original_bytes_distinct_language_audio_and_legacy_text(self):
        output=self.root/"download"/"kept.mp4"
        result=await download_clear_mp4(self.url+"actual.mp4",output,local_remux=self.verify)
        self.assertEqual(result,output)
        self.assertEqual(output.read_bytes(),self.data)
        self.assertEqual(_clear_mp4_tracks(output),(2,True))
        for i,hz in enumerate((440,880)):
            samples=array("h")
            samples.frombytes(ff(output.parent,"-i",output.name,"-map",f"0:a:{i}","-ac","1","-ar","48000","-f","s16le","-"))
            if sys.byteorder!="little":samples.byteswap()
            values=samples[4800:43200]
            measured=sum(a<0<=b for a,b in zip(values,values[1:]))/.8
            self.assertLess(abs(measured-hz),16)
        text=ff(output.parent,"-i",output.name,"-map","0:s:0","-f","srt","-")
        self.assertIn(b"Legacy text from fixture",text)
        # New downloads do not overwrite existing output.
        repeated=await download_clear_mp4(self.url+"actual.mp4",output,local_remux=self.verify)
        self.assertNotEqual(repeated,output)
        self.assertEqual(repeated.read_bytes(),self.data)

    async def test_denied_malformed_unknown_protection_and_too_many_tracks_never_publish(self):
        output=self.root/"rejected"/"result.mp4"
        for name in (*self.reject,"denied.mp4"):
            with self.subTest(name=name), self.assertRaises(HttpError if name=="denied.mp4" else HLSDownloadError):
                await download_clear_mp4(self.url+name,output,local_remux=self.verify)
            self.assertFalse(output.exists())
            self.assertEqual(list(output.parent.iterdir()),[])

    async def test_failure_in_second_audio_prevents_publication(self):
        import myidm.core.hls_remux as module
        original=module._proc
        calls=[]
        async def intercept(exe,cwd,args,on_line):
            mapping=args[args.index("-map")+1]
            calls.append(mapping)
            if mapping=="0:a:1":
                raise RemuxError("second track failed native decoding")
            await original(exe,cwd,args,on_line)
        output=self.root/"must-not-publish"/"result.mp4"
        with patch.object(module,"_proc",intercept), self.assertRaisesRegex(HLSDownloadError,"second track"):
            await download_clear_mp4(self.url+"actual.mp4",output,local_remux=self.verify)
        self.assertEqual(calls,["0:v:0","0:a:0","0:a:1"])
        self.assertEqual(list(output.parent.iterdir()),[])

if __name__=="__main__":
    main(verbosity=2)
