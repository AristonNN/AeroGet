"""Offline HLS manifest policy and parser tests."""
import unittest

from .core.hls_manifest import Manifest, ManifestError, parse_hls


BASE = "https://media.example.test/a/b/list.m3u8"


def vod(*lines):
    return ("\n".join(("#EXTM3U", *lines, "#EXT-X-ENDLIST", ""))).encode()


class ManifestTests(unittest.TestCase):
    def test_relative_paths_real_vod_and_duplicate_segments_preserve_order(self):
        got = parse_hls(vod("#EXT-X-VERSION:3", "#EXT-X-TARGETDURATION:8",
                            "#EXT-X-MEDIA-SEQUENCE:37", "#EXT-X-PLAYLIST-TYPE:VOD",
                            "#EXT-X-KEY:METHOD=NONE", "#EXTINF:3.50,opening",
                            "seg-037.ts", "#EXTINF:2.50,", "../seg-038.TS",
                            "#EXTINF:2.50,again", "seg-037.ts"), BASE)
        self.assertEqual(got, Manifest(segments=(
            "https://media.example.test/a/b/seg-037.ts",
            "https://media.example.test/a/seg-038.TS",
            "https://media.example.test/a/b/seg-037.ts",
        )))

    def test_master_ranks_authoritative_dimensions_then_bandwidth(self):
        data = b"""#EXTM3U
#EXT-X-VERSION:6
#EXT-X-INDEPENDENT-SEGMENTS
#EXT-X-STREAM-INF:BANDWIDTH=2000000,RESOLUTION=1280x720,CODECS="avc1.4d401f,mp4a.40.2"
low.m3u8
#EXT-X-STREAM-INF:BANDWIDTH=6000000,RESOLUTION=1920x1080,CLOSED-CAPTIONS=NONE
https://cdn.example.test/high.m3u8
#EXT-X-STREAM-INF:BANDWIDTH=4000000,RESOLUTION=1280x720
other.m3u8
#EXT-X-STREAM-INF:BANDWIDTH=1090000,RESOLUTION=640x360
low.m3u8
"""
        got = parse_hls(data, BASE)
        self.assertEqual(got.variants, ("https://cdn.example.test/high.m3u8",
                                       "https://media.example.test/a/b/other.m3u8",
                                       "https://media.example.test/a/b/low.m3u8"))
        self.assertEqual(got.segments, ())

    def test_legacy_program_id_is_validated_without_changing_quality_order(self):
        data = b'''#EXTM3U
#EXT-X-STREAM-INF:PROGRAM-ID=1,BANDWIDTH=128,RESOLUTION=1920x880
2000k_1080/hls/index.m3u8
#EXT-X-STREAM-INF:PROGRAM-ID=999,BANDWIDTH=8000000,RESOLUTION=1280x720
other.m3u8
'''
        self.assertEqual(parse_hls(data, BASE).variants, (
            "https://media.example.test/a/b/2000k_1080/hls/index.m3u8",
            "https://media.example.test/a/b/other.m3u8",
        ))

    def test_legacy_name_does_not_select_a_url_or_allow_protection(self):
        template = '#EXTM3U\n#EXT-X-STREAM-INF:PROGRAM-ID=1,BANDWIDTH=128,{}\nstream.m3u8\n'
        result = parse_hls(template.format('NAME="720p Main"').encode(), BASE)
        self.assertEqual(result.variants, ("https://media.example.test/a/b/stream.m3u8",))
        for attr in ('NAME=720', 'NAME="https://private.test"', 'NAME="720",HDCP-LEVEL=TYPE-0',
                     'NAME="720",AUDIO="other"', 'NAME="720",X-UNKNOWN=1'):
            with self.subTest(attr=attr), self.assertRaises(ManifestError):
                parse_hls(template.format(attr).encode(), BASE)

    def test_legacy_program_id_does_not_loosen_security_checks(self):
        for suffix in ('PROGRAM-ID="1"', 'PROGRAM-ID=-1', 'PROGRAM-ID=1.0',
                       'PROGRAM-ID=1,PROGRAM-ID=2', 'PROGRAM-ID=https://key.example.test',
                       'PROGRAM-ID=1,X-UNKNOWN=1', 'PROGRAM-ID=1,HDCP-LEVEL=TYPE-0',
                       'PROGRAM-ID=1,AUDIO="other"'):
            data = f"#EXTM3U\n#EXT-X-STREAM-INF:BANDWIDTH=128,{suffix}\nother.m3u8\n".encode()
            with self.subTest(suffix=suffix), self.assertRaises(ManifestError):
                parse_hls(data, BASE)

    def test_discontinuities_default_off_opt_in_groups_and_bad_boundaries(self):
        base = ("#EXT-X-TARGETDURATION:2", "#EXTINF:1.0,", "one.ts",
                "#EXT-X-DISCONTINUITY", "#EXTINF:2.0,", "two.ts", "#EXTINF:1.0,", "three.ts")
        with self.assertRaises(ManifestError):
            parse_hls(vod(*base), BASE)
        self.assertEqual(parse_hls(vod(*base), BASE, allow_discontinuities=True).epochs,
                         ((0, 1.0), (1, 3.0)))
        for lines in (("#EXT-X-DISCONTINUITY", "#EXTINF:1.0,", "one.ts"),
                      ("#EXTINF:1.0,", "one.ts", "#EXT-X-DISCONTINUITY"),
                      ("#EXTINF:1.0,", "one.ts", "#EXT-X-DISCONTINUITY",
                       "#EXT-X-DISCONTINUITY", "#EXTINF:1.0,", "two.ts"),
                      ("#EXTINF:1.0,", "#EXT-X-DISCONTINUITY", "one.ts"),
                      ("#EXTINF:1.0,", "one.ts", "#EXT-X-DISCONTINUITY:1",
                       "#EXTINF:1.0,", "two.ts")):
            with self.subTest(lines=lines), self.assertRaises(ManifestError):
                parse_hls(vod(*lines), BASE, allow_discontinuities=True)

    def test_unsupported_media_matrix(self):
        unsupported = [
            '#EXT-X-KEY:METHOD=AES-128,URI="https://key.example.test/a"',
            '#EXT-X-KEY:METHOD=SAMPLE-AES,KEYFORMAT="com.apple.streamingkeydelivery"',
            '#EXT-X-KEY:METHOD=NONE,URI="https://key.example.test/a"',
            '#EXT-X-MAP:URI="init.mp4"',
            '#EXT-X-BYTERANGE:400@0',
            '#EXT-X-MEDIA:TYPE=AUDIO,GROUP-ID="a",URI="separate.m3u8"',
            '#EXT-X-SESSION-KEY:METHOD=AES-128,URI="key.bin"',
            '#EXT-X-DISCONTINUITY',
            '#EXT-X-PART:DURATION=1,URI="part.ts"',
            '#EXT-X-GAP',
            '#EXT-X-PLAYLIST-TYPE:EVENT',
            '#EXT-X-DEFINE:NAME="asset",VALUE="segment.ts"',
            '#EXT-X-UNKNOWN-NETWORK-RESOURCE:URI="resource.ts"',
        ]
        for tag in unsupported:
            with self.subTest(tag=tag), self.assertRaises(ManifestError):
                parse_hls(vod(tag, "#EXTINF:3.0,segment", "a.ts"), BASE)

    def test_alternate_groups_and_required_hdcp_never_fall_back(self):
        for field in ('AUDIO="split"', 'VIDEO="alt"', 'SUBTITLES="s"', 'HDCP-LEVEL=TYPE-0'):
            data = f"#EXTM3U\n#EXT-X-STREAM-INF:BANDWIDTH=100,{field}\na.m3u8\n".encode()
            with self.assertRaises(ManifestError):
                parse_hls(data, BASE)

    def test_incomplete_unknown_and_mixed_variants_are_rejected(self):
        for data in (b"#EXTM3U\n#EXTINF:3.0,\na.ts",
                     b"#EXTM3U\n#EXT-X-ENDLIST",
                     vod("#EXTINF:3.0,", "a.m4s"), vod("a.ts"), vod("#EXTINF:NaN,", "a.ts"),
                     b"#EXTM3U\n#EXT-X-STREAM-INF:BANDWIDTH=800\nmaster.m3u8\n#EXTINF:2,\na.ts\n",
                     vod("#EXTINF:3.0,"), vod("#EXTINF:3.0,", "a.ts", "#EXT-X-ENDLIST", "b.ts")):
            with self.subTest(data=data), self.assertRaises(ManifestError):
                parse_hls(data, BASE)

    def test_rejects_ambiguous_non_http_and_secret_reference_addresses(self):
        bad_urls = ("file:///x.ts", "data:video/MP2T,blob.ts", "//host.example/x.ts",
                    "https://user@host.example/x.ts", "https://host.example:0/seg.ts",
                    "https://host.example:99999/seg.ts", "seg.ts?key=secret", "seg.ts#frag",
                    "seg .ts", "seg\\part.ts", "%2e%2e/a.ts", "a%2fb.ts", "a%2500.ts",
                    "a%FF.ts", "https://127.1/a.ts", "https://127.0.0.0x01/a.ts", "https://[::g]/a.ts")
        for u in bad_urls:
            with self.subTest(u=u), self.assertRaises(ManifestError):
                parse_hls(vod("#EXTINF:3,", u), BASE)

    def test_ascii_encoded_path_and_ipv6_literal_with_port(self):
        got = parse_hls(vod("#EXTINF:1,", "a%20b.ts"), "http://[::1]:8080/folder/list.m3u8")
        self.assertEqual(got.segments, ("http://[::1]:8080/folder/a%20b.ts",))
        base = "https://cdn.example.test/a.m3u8?token=secret"
        with self.assertRaises(ManifestError):
            parse_hls(vod("#EXTINF:3,", "a.ts"), base)

    def test_encoding_and_manifest_size_caps(self):
        from .core.hls_manifest import MAX_MANIFEST_BYTES
        for data in (b"#EXTM3U\n\xff", b"#EXTM3U\rgarbage", b"#" * (MAX_MANIFEST_BYTES + 1)):
            with self.assertRaises(ManifestError):
                parse_hls(data, BASE)


if __name__ == "__main__":
    unittest.main()
