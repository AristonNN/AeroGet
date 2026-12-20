"""Desktop categories and ordinary Edge downloads. Types describe filenames, not codecs."""

import re
from pathlib import Path

PRESET = """3GP 7Z AAC ACE AI AIF ALZ APK APP ARC ARJ ASF AVI BH BIN BR BUNDLE BZ BZ2 CDA CSV DIF DLL DMG DOC DOCX EGG EPS EXE FLV GZ GZIP IMG IPA ISO ISZ JAR KEXT LHA LZ LZH LZMA M4A M4V MDB MID MKV MOV MP3 MP4 MPA MPE MPEG MPG MSI MSU MUI OGG OGV PDF PKG PPT PPTX PSD PST PUB QT R0* R1* RA RAR RM RMVB RTF SEA SIT SITX SLDM SLDX TAR TBZ TBZ2 TGZ TIF TIFF TLZ TXZ UDF VOB VSD VSDM VSDX VSS VSSM VST VSTM VSTX WAR WAV WBK WIM WKS WMA WMD WMS WMV WMZ WP5 WPD WPS XLS XLSX XPS XZ Z ZIP ZIPX ZPAQ ZSTD""".lower().split()
GROUPS = {
    "图片": "ai eps psd tif tiff jpg jpeg webp png bmp gif svg avif",
    "视频": "3gp asf avi flv m4v mkv mov mp4 mpe mpeg mpg ogv qt rm rmvb vob wmv webm ts m3u8 mpd",
    "音频": "aac aif cda m4a mid mp3 mpa ogg ra wav wma wmd wms wmz flac",
    "程序": "apk app bundle dll dmg exe ipa jar kext msi msu mui pkg war deb",
    "压缩包": "7z ace alz arc arj bh bin br bz bz2 egg gz gzip img iso isz lha lz lzh lzma rar sea sit sitx tar tbz tbz2 tgz tlz txz udf wim xz z zip zipx zpaq zstd",
    "文档": "csv dif doc docx mdb pdf ppt pptx pst pub rtf sldm sldx vsd vsdm vsdx vss vssm vst vstm vstx wbk wks wp5 wpd wps xls xlsx xps txt md",
}
CATEGORIES = {ext: group for group, words in GROUPS.items() for ext in words.split()}


def category(name):
    ext = Path(name).suffix.lower()[1:]
    if re.fullmatch(r"r[0-9]{2,}", ext):
        return "压缩包"
    return CATEGORIES.get(ext, "其他")


def expanded_extensions():
    return [ext for ext in PRESET if not ext.endswith("*")] + [f"r{i:02}" for i in range(20)]
