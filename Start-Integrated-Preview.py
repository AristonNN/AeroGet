"""One-click isolated desktop preview using verified, already-installed dependencies."""
from __future__ import annotations

import argparse
import base64
from contextlib import ExitStack
import hashlib
from importlib import metadata
import os
from pathlib import Path
import re
import shutil
import tempfile

PINNED_WHEEL = "0.8.1"
PINNED_FFMPEG = "3256173f3f8bffd7df12227c68adf68025edb1832273a9530688a7bb1ed8edec"
WHEEL_BINARY = "imageio_ffmpeg/binaries/ffmpeg-win-x86_64-v9.0.2.exe"
PROFILE = "AeroGet-OneClick-Integrated-Preview"

def digest(path: Path) -> str:
    with path.open("rb") as fd:
        return hashlib.file_digest(fd, "sha256").hexdigest()

def local_path(value: str) -> Path:
    if not isinstance(value, str) or not re.match(r"^[A-Za-z]:\\", value):
        raise ValueError("只允许本机盘符路径。")
    return Path(value).resolve(strict=True)

def verified(path: Path, expected: str) -> None:
    if not re.fullmatch(r"[A-Fa-f0-9]{64}", expected):
        raise ValueError("SHA-256 必须是 64 位十六进制。")
    if not path.is_file() or not 1 <= path.stat().st_size <= 256 * 1024**2 or digest(path) != expected.lower():
        raise ValueError("FFmpeg 文件找不到或 SHA-256 不匹配；未启动。")

def ffmpeg_source(path: str | None, sha: str | None):
    if (path is None) != (sha is None):
        raise ValueError("显式 FFmpeg 必须同时提供 --ffmpeg 与 --sha256。")
    if path is not None:
        root = local_path(path)
        if root.name.lower() != "ffmpeg.exe":
            raise ValueError("显式文件必须名为 ffmpeg.exe。")
        verified(root, sha)
        return root, sha.lower(), "explicit"
    try:
        wheel = metadata.distribution("imageio-ffmpeg")
        matches = [p for p in wheel.files or () if p.as_posix()==WHEEL_BINARY]
        if wheel.version != PINNED_WHEEL or len(matches) != 1:
            raise ValueError("unsupported installed wheel")
        info = matches[0]
        rec = base64.urlsafe_b64encode(bytes.fromhex(PINNED_FFMPEG)).decode().rstrip("=")
        if not info.hash or info.hash.mode!="sha256" or info.hash.value!=rec:
            raise ValueError("metadata does not match pinned digest")
        source = local_path(os.fspath(wheel.locate_file(info)))
        verified(source,PINNED_FFMPEG)
    except (metadata.PackageNotFoundError, ValueError, OSError):
        raise ValueError("本机没有本预览已验证的 FFmpeg。不会自动下载或安装；可用 --ffmpeg 和 --sha256 显式指定可信本机 ffmpeg.exe。") from None
    return source, PINNED_FFMPEG, "installed-wheel"

def child(root: Path, name: str) -> Path:
    p = root / name
    p.mkdir(exist_ok=True)
    if p.resolve(strict=True) != p:
        raise ValueError("隔离配置路径不能重定向。")
    return p

def private_ffmpeg(root: Path, source: Path, expected: str) -> Path:
    tools_dir=child(root,"Tools")
    target=tools_dir/"ffmpeg.exe"
    if not target.exists():
        with tempfile.NamedTemporaryFile(prefix="ffmpeg-stage-",dir=tools_dir,delete=False) as out:
            staged=Path(out.name)
            with source.open("rb") as f:
                shutil.copyfileobj(f,out)
        try:
            verified(staged,expected)
            try:
                staged.rename(target)  # on Windows never replaces an existing target
            except FileExistsError:
                pass
        finally:
            staged.unlink(missing_ok=True)
    if target.resolve(strict=True) != target:
        raise ValueError("隔离 FFmpeg 路径不能重定向。")
    verified(target,expected)
    return target

def main() -> int:
    p=argparse.ArgumentParser(description="AeroGet 独立试玩，不操作日常 Edge 或 Maker")
    p.add_argument("--ffmpeg",help="可信本机 ffmpeg.exe")
    p.add_argument("--sha256",help="可信来源给出的 SHA-256")
    p.add_argument("--check",action="store_true",help="在一次性隔离环境无界面地启动并退出，不会打开 Edge")
    a=p.parse_args()
    try:
        if os.name != "nt":
            raise ValueError("本预览只支持 Windows。")
        source,expected,origin=ffmpeg_source(a.ffmpeg,a.sha256)
        with ExitStack() as stack:
            if a.check:
                base=local_path(stack.enter_context(tempfile.TemporaryDirectory(prefix="aeg-start-check-")))
                os.environ["QT_QPA_PLATFORM"]="offscreen"
            else:
                base=local_path(os.environ.get("LOCALAPPDATA",""))
            root=child(base,PROFILE)
            exe=private_ffmpeg(root,source,expected)
            for key,dir_name in (("APPDATA","Roaming"),("LOCALAPPDATA","Local"),("USERPROFILE","Home"),("HOME","Home")):
                os.environ[key]=str(child(root,dir_name))
            os.environ["AEROGET_HLS_LOCAL_FFMPEG"]=str(exe)
            os.environ["AEROGET_HLS_LOCAL_FFMPEG_SHA256"]=expected
            try:
                from myidm import ui
                from myidm.core import local_api
                from myidm.core.hls_remux import Remuxer
            except ImportError:
                raise ValueError("缺少本机 AeroGet 运行依赖（PySide6 / shiboken6）；未自动安装。") from None
            if not a.check:
                return ui.main()
            from PySide6.QtCore import QTimer
            window_type=ui.MainWindow
            results=[]
            class Probe(window_type):
                def __init__(self):
                    super().__init__()
                    try:
                        assert self._queue_file().resolve().is_relative_to(root)
                        assert local_api.api_config_path().resolve().is_relative_to(root)
                        assert Path.home().resolve().is_relative_to(root)
                        assert not self.items
                        assert self.api_server is not None and self.api_server.port > 0
                        assert Remuxer.from_environment().checked_exe()==exe
                        results.append(self)
                    finally:
                        QTimer.singleShot(0,self.close)
            ui.MainWindow=Probe
            try:
                code=ui.main()
            finally:
                ui.MainWindow=window_type
            assert code==0 and len(results)==1 and not results[0].runner.isRunning()
            print("PREVIEW START PASS: local Qt/loopback service, fresh empty profile, verified FFmpeg mode "+origin+", closed",flush=True)
            return 0
    except (OSError,ValueError) as exc:
        print(f"AeroGet 未启动：{exc}",flush=True)
        return 2

if __name__=="__main__":
    raise SystemExit(main())
