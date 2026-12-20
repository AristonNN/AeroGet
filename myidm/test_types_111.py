"""End-to-end batch downloads with inert, non-executable local samples."""

import re
import unittest
from pathlib import Path

from .core.file_types import PRESET, category, expanded_extensions
from .core.hls_manifest import parse_hls
from .core.media_url import public_query
from .test_batch import Desktop, contents


class FormatTests(Desktop):
    def test_all_user_types_and_volume_files(self):
        self.assertEqual(len(set(PRESET)), 119)
        rules = (Path(__file__).parent / "extension" / "rules.js").read_text("utf8")
        raw = re.search(r'autoTypes: "([^"]+)"', rules)[1]
        self.assertEqual(raw.split(", "), PRESET)
        exts = expanded_extensions()
        self.assertEqual(len(set(exts)), 137)
        targets = [self.base + "/sample-" + str(n) + "." + ext for n, ext in enumerate(exts)]
        for ext in exts:
            self.assertNotEqual(category("FILE." + ext.upper()), "其他")
        self.assertEqual(self.win.enqueue_batch(targets), (len(exts), 0))
        self.wait(lambda: all(i.status == "完成" for i in self.win.items), limit=95)
        for task in self.win.items:
            path = task.url[len(self.base) :]
            self.assertEqual(task.dest.name, path[1:])
            self.assertEqual(task.dest.read_bytes(), contents(path))


class MediaTests(unittest.TestCase):
    def test_no_false_positive_on_ordinary_names(self):
        for q in ("design=bright&monkey=23", "expires=1900000000&signature=unchanged", "wstime=123&fmt=2"):
            self.assertTrue(public_query(q))
            manifest = parse_hls(
                ("#EXTM3U\n#EXTINF:2,\nsegment?" + q + "\n#EXT-X-ENDLIST\n").encode(),
                "https://example.test/movie.m3u8",
            )
            self.assertEqual(manifest.segments, ("https://example.test/segment?" + q,))
        for q in ("password=a", "access_token=b", "sessionid=c", "key=private", "token=abcd", "a=%00"):
            self.assertFalse(public_query(q))
