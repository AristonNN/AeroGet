"""Manual, user-authorized direct video/file and clear MPEG-TS HLS entry."""

from __future__ import annotations

import asyncio
import re
from concurrent.futures import CancelledError as FutureCancelled
from pathlib import Path, PurePosixPath
from threading import Event
from urllib.parse import unquote, urlsplit

from PySide6.QtCore import Qt, QTimer, Signal
from PySide6.QtWidgets import (
    QComboBox,
    QDialog,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QProgressBar,
    QPushButton,
    QVBoxLayout,
)

from .core.net import HttpError


def manual_video_link(text: str, media_kind=None) -> tuple[str, str]:
    """Classify by the path suffix only; never fetch a page to discover videos."""
    url = text.strip()
    if not url or any(c.isspace() or ord(c) < 32 for c in url):
        raise ValueError("请输入一条完整的视频链接。")
    try:
        parsed = urlsplit(url)
        host = parsed.hostname
        _ = parsed.port
    except ValueError as exc:
        raise ValueError("链接地址无法识别。") from exc
    if parsed.scheme.casefold() not in ("http", "https") or not host:
        raise ValueError("只接受 HTTP / HTTPS 视频链接。")
    if parsed.username is not None or parsed.password is not None:
        raise ValueError("请勿在链接中填写用户名或密码。")
    suffix = PurePosixPath(unquote(parsed.path)).suffix.casefold()
    if media_kind in ("mp4", "m3u8", "mpd"):
        suffix = "." + media_kind
    if suffix not in (".mp4", ".webm", ".m3u8", ".mpd"):
        raise ValueError("请输入 MP4、WebM 或未加密 M3U8、MPD 的直接链接，不支持网页链接。")
    return parsed.scheme.casefold() + url[url.index(":") :], suffix


def safe_error(exc: Exception) -> str:
    if isinstance(exc, TimeoutError):
        return "请求或处理超时。本次未保存文件。"
    if isinstance(exc, HttpError):
        stage = getattr(exc, "media_stage", "") or "媒体文件"
        if exc.status == 403:
            return (f"服务器拒绝访问{stage}（HTTP 403）。请刷新网页并重新播放，再选择最新来源。"
                    "如仍被拒绝，请使用网站提供的下载入口。本次未保存文件。")
        reason = {
            401: "网站要求登录或认证",
            404: "找不到媒体资源",
            410: "链接已失效",
            429: "网站限制了请求频率",
        }.get(exc.status, "服务器未返回可用媒体")
        return f"{reason}（HTTP {exc.status}）。本次未保存文件。"
    text = re.sub(r"(?i)\b(?:https?|socks5)://[^\s]+", "[地址已隐藏]", str(exc))
    text = " ".join(text.split())[:320]
    return text or type(exc).__name__


class _HlsJob:
    """Lifetime independent of the Qt dialog. Task.cancel is dispatched on Runner.loop."""

    def __init__(self, runner, url, dest, proxy, download, progress):
        self.runner = runner
        self.url, self.dest, self.proxy = url, dest, proxy
        self.download, self.progress = download, progress
        self.cancelled = Event()
        self.task = None

    async def run(self):
        self.task = asyncio.current_task()  # only read/written on Runner.loop
        try:
            if self.cancelled.is_set():
                raise asyncio.CancelledError
            return await self.download(self.url, self.dest, proxy=self.proxy, on_progress=self.progress)
        finally:
            self.task = None

    def request_cancel(self):
        if self.cancelled.is_set():
            return
        self.cancelled.set()

        def on_loop():
            if self.task is not None and not self.task.done():
                self.task.cancel()

        self.runner.loop.call_soon_threadsafe(on_loop)


class VideoDialog(QDialog):
    direct_requested = Signal(str)
    _progress_signal = Signal(object, object, object, object)
    _quality_signal = Signal(object, object, object)
    _result_signal = Signal(object, object, object)

    def __init__(self, parent, runner, destination_for, *, downloader=None):
        super().__init__(parent)
        self._runner, self._destination_for = runner, destination_for
        self._downloader = downloader
        self._job = None
        self._close_dialog_after_cleanup = False
        self._close_parent_after_cleanup = False
        self._last_url_text = ""
        self._selection = None
        self.setWindowTitle("AeroGet · 视频下载")
        self.setMinimumWidth(465)
        self.setModal(False)
        box = QVBoxLayout(self)
        box.setContentsMargins(20, 17, 20, 17)
        box.setSpacing(10)
        desc = QLabel(
            "支持公开 MP4 和 WebM 直链、明文 HLS 与静态 DASH。多档画质可在此选择，分段视频暂不支持暂停续传。"
        )
        desc.setWordWrap(True)
        box.addWidget(desc)
        self.url_field = QLineEdit()
        self.url_field.setObjectName("manual-video-url")
        self.url_field.setAccessibleName("视频直接链接")
        self.url_field.setPlaceholderText("视频直链或播放清单 · MP4 / WebM / M3U8 / MPD")
        self.url_field.setClearButtonEnabled(True)
        self.url_field.textChanged.connect(self._sync_url)
        self.url_field.returnPressed.connect(lambda: self._start())
        box.addWidget(self.url_field)
        choice = QHBoxLayout()
        self.quality = QComboBox()
        self.quality.setAccessibleName("清单提供的画质")
        self.quality.hide()
        self.confirm_quality = QPushButton("下载所选画质")
        self.confirm_quality.hide()
        self.confirm_quality.clicked.connect(self._confirm_quality)
        choice.addWidget(self.quality, 1)
        choice.addWidget(self.confirm_quality)
        box.addLayout(choice)
        self._quality_signal.connect(self._show_quality, Qt.ConnectionType.QueuedConnection)
        self.progress = QProgressBar()
        self.progress.setAccessibleName("HLS 分段下载进度")
        self.progress.setVisible(False)
        box.addWidget(self.progress)
        self.status_line = QLabel("")
        self.status_line.setTextFormat(Qt.TextFormat.PlainText)
        self.status_line.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self.status_line.setWordWrap(True)
        self.status_line.setAccessibleName("视频下载状态")
        box.addWidget(self.status_line)
        row = QHBoxLayout()
        row.addStretch()
        self.stop_button = QPushButton("取消下载")
        self.stop_button.setVisible(False)
        self.stop_button.clicked.connect(self._cancel)
        row.addWidget(self.stop_button)
        self.start_button = QPushButton("开始")
        self.start_button.setObjectName("primary")
        self.start_button.setDefault(True)
        self.start_button.clicked.connect(lambda: self._start())
        row.addWidget(self.start_button)
        self.close_button = QPushButton("关闭")
        self.close_button.clicked.connect(self.reject)
        row.addWidget(self.close_button)
        box.addLayout(row)
        self._progress_signal.connect(self._progress_update, Qt.ConnectionType.QueuedConnection)
        self._result_signal.connect(self._finish, Qt.ConnectionType.QueuedConnection)

    def _show_quality(self, job, labels, selection):
        if self._job is not job or job.cancelled.is_set() or selection.done():
            return
        self._selection = selection
        self.quality.clear()
        self.quality.addItems(labels)
        self.quality.show()
        self.confirm_quality.show()
        self.progress.hide()
        self.status_line.setText("发现多个画质，请选择后继续。")

    def _confirm_quality(self):
        selection = self._selection
        if not selection or selection.done():
            return
        idx = self.quality.currentIndex()
        if idx < 0:
            return
        self._selection = None
        self.quality.hide()
        self.confirm_quality.hide()
        self.progress.show()
        self.status_line.setText("正在获取所选画质…")

        def resolve():
            if not selection.done():
                selection.set_result(idx)

        self._runner.loop.call_soon_threadsafe(resolve)

    @property
    def running(self):
        return self._job is not None

    def _sync_url(self, text):
        if self.running or text == self._last_url_text:
            return
        self._last_url_text = text
        self.progress.hide()
        self.status_line.clear()
        try:
            _, suffix = manual_video_link(text)
        except ValueError:
            suffix = ""
        self.start_button.setText({".mpd": "下载 DASH", ".m3u8": "下载 HLS"}.get(suffix, "加入队列"))

    def _set_running(self, busy):
        for widget in (self.url_field, self.start_button):
            widget.setEnabled(not busy)
        if busy:
            self.progress.setRange(0, 0)
            self.progress.show()
        self.stop_button.setVisible(busy)
        self.stop_button.setEnabled(busy)

    def _start(self, *, from_extension=False, media_kind=None):
        if self.running:
            return
        try:
            url, suffix = manual_video_link(self.url_field.text(), media_kind)
        except ValueError as exc:
            self.status_line.setText(str(exc))
            return
        if suffix not in (".m3u8", ".mpd") and not from_extension:
            self.accept()
            self.direct_requested.emit(url)
            return

        async def choose(labels):
            pick = asyncio.get_running_loop().create_future()
            self._quality_signal.emit(job, list(labels), pick)
            return await pick

        try:
            dest, proxy = (
                self._destination_for(url, ".mp4")
                if from_extension or suffix == ".mpd"
                else self._destination_for(url)
            )
            download = self._downloader
            if download is None:
                from functools import partial

                from .core.hls_download import download_clear_mp4, download_hls
                from .core.hls_remux import Remuxer

                remux = Remuxer.from_environment()
                if from_extension and remux is None:
                    raise ValueError("一键保存 MP4 需要经校验的本机 FFmpeg。")
                if suffix == ".mpd":
                    from .core.dash import download_dash

                    download = partial(download_dash, local_remux=remux, choose=choose)
                elif from_extension and suffix == ".mp4":
                    download = partial(
                        download_clear_mp4, local_remux=remux, response_hint=media_kind == "mp4"
                    )
                else:
                    download = partial(download_hls, local_remux=remux, choose=choose)
        except ImportError:
            self.status_line.setText("视频下载组件未就绪。未发起网络请求。")
            return
        except Exception as exc:
            self.status_line.setText("无法开始：" + safe_error(exc))
            return

        def progress(done, total, written):
            self._progress_signal.emit(job, done, total, written)

        job = _HlsJob(self._runner, url, Path(dest), proxy, download, progress)
        job.media_suffix = suffix
        self._job = job
        self._set_running(True)
        self.status_line.setText("正在检查视频与来源…")
        coro = job.run()
        try:
            future = self._runner.submit(coro)
        except Exception as exc:
            coro.close()
            self._finish(job, "error", safe_error(exc))
            return

        def completed(future):
            try:
                result = future.result()
            except (asyncio.CancelledError, FutureCancelled):
                self._result_signal.emit(job, "cancelled", "")
            except Exception as exc:
                self._result_signal.emit(job, "error", safe_error(exc))
            else:
                self._result_signal.emit(job, "done", str(result))

        future.add_done_callback(completed)

    def _progress_update(self, job, done, total, written):
        if self._job is not job or job.cancelled.is_set():
            return
        if type(done) is not int or type(total) is not int or total < 1 or not 0 <= done <= total:
            return
        # Segment completion is not file completion: remux, validate, then publish.
        if done == total:
            self.progress.setRange(0, 0)
            stage = "正在转换并校验 MP4" if job.dest.suffix.lower() == ".mp4" else "正在检查并保存文件"
            self.status_line.setText(f"已收齐 {total} 段，{stage}…")
            return
        # Keep the Qt progress bar range safe even if the input data is very large.
        self.progress.setRange(0, 1000)
        self.progress.setValue(done * 1000 // total)
        written = written if type(written) is int and written >= 0 else 0
        self.status_line.setText(f"已下载 {done} / {total} 段 · {written:,} 字节")

    def _cancel(self):
        if not self.running:
            return
        self.stop_button.setEnabled(False)
        self.status_line.setText("正在取消并清理临时文件…")
        self._job.request_cancel()

    def _finish(self, job, kind, payload):
        if self._job is not job:
            return
        self._job = None
        self._selection = None
        self.quality.hide()
        self.confirm_quality.hide()
        self._set_running(False)
        if kind == "done":
            self.progress.setRange(0, 1000)
            self.progress.setValue(1000)
            self.status_line.setText("已保存：" + payload)
        elif kind == "cancelled":
            self.progress.hide()
            self.status_line.setText("已取消视频下载。")
        else:
            self.progress.hide()
            kind_name = {".mp4": "MP4", ".mpd": "DASH", ".m3u8": "HLS"}.get(job.media_suffix, "视频")
            self.status_line.setText(kind_name + " 下载失败：" + payload)
        close_parent = self._close_parent_after_cleanup
        close_dialog = self._close_dialog_after_cleanup
        self._close_parent_after_cleanup = self._close_dialog_after_cleanup = False
        if close_parent:
            QTimer.singleShot(0, self.parentWidget().close)
        elif close_dialog:
            QTimer.singleShot(0, self.reject)

    def defer_parent_close(self):
        """Before stopping Runner, let the active downloader finish its cleanup."""
        if not self.running:
            return False
        self._close_parent_after_cleanup = True
        self._cancel()
        return True

    def reject(self):
        if self.running:
            self._close_dialog_after_cleanup = True
            self._cancel()
        else:
            super().reject()

    def closeEvent(self, event):
        if self.running:
            self._close_dialog_after_cleanup = True
            self._cancel()
            event.ignore()
        else:
            super().closeEvent(event)
