
"""Offscreen real desktop Manual Video path with silent and AAC fixtures."""
import os
os.environ["QT_QPA_PLATFORM"] = "offscreen"
import unittest
from unittest.mock import patch

from PySide6.QtCore import Qt
from PySide6.QtTest import QTest
from myidm.test_media_ui_v09 import ManualVideoUI
from myidm.core.hls_remux import ENV_EXE, ENV_SHA256
from verify_hls_media import ffmpeg, origin, sequence
from verify_hls_remux_optin import TestLocalOptIn


class ActualGUI(ManualVideoUI):
    def test_actual_silent_and_aac(self):
        TestLocalOptIn.setUpClass()
        self.addCleanup(TestLocalOptIn.doClassCleanups)
        fixture = TestLocalOptIn()
        self.enterContext(patch.dict("os.environ", {
            ENV_EXE: str(fixture.remuxer.exe), ENV_SHA256: fixture.remuxer.sha256,
        }))
        win = self.window()
        for kind, names in (("silent", ("s0.ts","s1.ts","s2.ts")),
                             ("aac", ("audio0.ts","audio1.ts","audio2.ts"))):
            with self.subTest(kind=kind):
                dlg = self.open_dialog(win) if not getattr(win, "video_dialog", None) else win.video_dialog
                with origin(fixture.payload(*names)) as (base, hits, _):
                    dlg.url_field.setText(base+"/index.m3u8")
                    QTest.mouseClick(dlg.start_button, Qt.MouseButton.LeftButton)
                    self.assertEqual(hits, [])
                    dlg.consent.setChecked(True)
                    QTest.mouseClick(dlg.start_button, Qt.MouseButton.LeftButton)
                    self.until(lambda: not dlg.running, secs=35)
                    self.assertIn("已保存", dlg.status_line.text())
                    self.assertEqual(hits, [("GET", p) for p in ["/index.m3u8","/media.m3u8",*("/"+n for n in names)]])
                output = self.root / ("index.ts" if kind=="silent" else "index (1).ts")
                self.assertEqual(sequence(output), "R"*10+"G"*10+"B"*10)
                if kind == "aac":
                    audio = ffmpeg("-protocol_whitelist","file","-i",output,"-map","0:a:0","-ar",48000,"-ac",1,"-f","s16le","-")
                    self.assertEqual(len(audio)//2,147456)
                self.assertFalse(list(self.root.glob(".aeroget-hls-*")))
        print("PASS: real Manual Video dialog → silent + AAC HLS files, 30 video frames each, AAC 147456 samples, no leftovers or overwrite")


if __name__ == "__main__":
    result = unittest.TextTestRunner(verbosity=2).run(unittest.TestSuite([ActualGUI("test_actual_silent_and_aac")]))
    raise SystemExit(0 if result.wasSuccessful() else 1)

