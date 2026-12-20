# -*- mode: python ; coding: utf-8 -*-
# Windows x64. Build from this checkout with a dedicated Python virtual environment.
import importlib.metadata as metadata
from pathlib import Path
import platform
import struct
import sys

from PyInstaller.utils.hooks.qt import pyside6_library_info
from PyInstaller.utils.win32.versioninfo import (
    FixedFileInfo, StringFileInfo, StringStruct, StringTable,
    VarFileInfo, VarStruct, VSVersionInfo,
)


ROOT = Path(SPECPATH).resolve()
if sys.platform != "win32" or struct.calcsize("P") != 8 or platform.machine().lower() not in {"amd64", "x86_64"}:
    raise SystemExit("The AeroGet spec is for Windows AMD64 only.")
for dist_name, expected in (
    ("PyInstaller", "6.22.3"),
    ("PySide6-Essentials", "6.12.1"),
    ("shiboken6", "6.12.1"),
):
    if metadata.version(dist_name) != expected:
        raise SystemExit(f"Build dependency must be {dist_name}=={expected}.")

package = ROOT / "myidm"
assets = sorted(p for p in (package / "assets").iterdir() if p.suffix.lower() in (".ico", ".png"))
if not (package / "assets" / "aeroget.ico").is_file() or not (package / "extension" / "manifest.json").is_file():
    raise SystemExit("Missing app icon or unchanged Edge extension files.")
datas = [(str(p), "myidm/assets") for p in assets]
for p in sorted((package / "extension").rglob("*")):
    if p.is_file() and p.suffix.lower() in (".js", ".json", ".html", ".png", ".md", ".css"):
        datas.append((str(p), p.parent.relative_to(ROOT).as_posix()))
datas.append((str(ROOT / "THIRD-PARTY-NOTICES.md"), "."))

# Copy the exact notices shipped by the installed artifacts; URLs in the
# standalone manifest describe versioned corresponding source and audit gaps.
notice_dir = "THIRD-PARTY-LICENSES"
cpython_notice = Path(sys.base_prefix) / "LICENSE.txt"
if not cpython_notice.is_file():
    raise SystemExit("This build requires a CPython installation with LICENSE.txt.")
datas.append((str(cpython_notice), f"{notice_dir}/CPython"))
for dist_name in ("PySide6-Essentials", "shiboken6", "PyInstaller"):
    d = metadata.distribution(dist_name)
    for f in sorted(d.files or (), key=str):
        if f.name.lower().startswith(("license", "copying", "notice")):
            real = Path(d.locate_file(f))
            if real.is_file() and real.suffix.lower() in ("", ".txt", ".md", ".rst"):
                datas.append((str(real), f"{notice_dir}/{dist_name}"))
# If exact-source GPL/LGPL copies are supplied by the build reviewer, keep them.
extra = ROOT / "license_texts"
if extra.is_dir():
    for p in sorted(extra.glob("*.txt")):
        if p.is_file():
            datas.append((str(p), f"{notice_dir}/Qt-source-licenses"))

platforms = {"qwindows.dll", "qoffscreen.dll"}
imageformats = {"qico.dll", "qjpeg.dll", "qsvg.dll"}
binaries = []
for category, wanted in (("platforms", platforms), ("imageformats", imageformats)):
    matched = [(src, dest) for src, dest in pyside6_library_info.collect_plugins(category)
               if Path(src).name.lower() in wanted]
    missing = wanted - {Path(src).name.lower() for src, _ in matched}
    if missing:
        raise SystemExit("Missing Qt plugins: " + ", ".join(sorted(missing)))
    binaries.extend(matched)

analysis = Analysis(
    [str(ROOT / "launch_aeroget.py")],
    pathex=[str(ROOT)],
    binaries=binaries,
    datas=datas,
    hiddenimports=[],
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=["PySide6.QtMultimedia", "PySide6.QtMultimediaWidgets",
              "PySide6.QtPdf", "PySide6.QtPdfWidgets", "PySide6.QtWebEngineCore",
              "PySide6.QtWebEngineWidgets", "PySide6.QtWebEngineQuick"],
    noarchive=False,
    optimize=0,
)
# Auto-hooks discover many optional UI plugins. Restrict those two categories;
# keeping native TLS backends and accessibility/style libraries is deliberate.
clean_binaries = []
for dst, src, typ in analysis.binaries:
    lower = "/" + dst.replace("\\", "/").lower()
    name = lower.rsplit("/", 1)[-1]
    if "/plugins/platforms/" in lower and name not in platforms:
        continue
    if "/plugins/imageformats/" in lower and name not in imageformats:
        continue
    if name in {"qt6pdf.dll", "qt6pdfwidgets.dll"}:
        continue
    if name.startswith(("ffmpeg", "ffprobe", "avcodec-", "avformat-", "avutil-", "swresample-", "swscale-", "qt6multimedia")):
        raise SystemExit(f"Forbidden optional media runtime in an otherwise standalone build: {dst}")
    clean_binaries.append((dst, src, typ))

version = VSVersionInfo(
    ffi=FixedFileInfo(filevers=(1, 0, 1, 0), prodvers=(1, 0, 1, 0),
                      mask=0x3F, flags=0, OS=0x40004, fileType=1, subtype=0, date=(0, 0)),
    kids=[StringFileInfo([StringTable("040904B0", [
        StringStruct("FileDescription", "AeroGet - Download Manager"),
        StringStruct("FileVersion", "1.0.1"),
        StringStruct("InternalName", "AeroGet"),
        StringStruct("OriginalFilename", "AeroGet.exe"),
        StringStruct("ProductName", "AeroGet"),
        StringStruct("ProductVersion", "1.0.1"),
    ])]), VarFileInfo([VarStruct("Translation", [0x0409, 1200])])],
)
pyz = PYZ(analysis.pure)
exe = EXE(pyz, analysis.scripts, [], exclude_binaries=True, name="AeroGet",
          debug=False, bootloader_ignore_signals=False, strip=False, upx=False,
          console=False, disable_windowed_traceback=False, contents_directory="_internal",
          icon=str(package / "assets" / "aeroget.ico"), version=version)
bundle = COLLECT(exe, clean_binaries, analysis.datas, strip=False, upx=False, name="AeroGet")
