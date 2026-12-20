"""PySide6 图形界面：多任务队列 + 分段下载（IDM 风格 v0.3.0）。"""

from __future__ import annotations

import asyncio
from concurrent.futures import Future
import json
import os
import subprocess
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Optional
from urllib.parse import unquote, urlsplit

from PySide6.QtCore import QObject, Qt, QThread, QTimer, Signal
from PySide6.QtGui import QClipboard, QColor, QGuiApplication, QIcon, QPainter
from PySide6.QtCore import QRectF
from PySide6.QtWidgets import (
    QAbstractItemView,
    QApplication,
    QCheckBox,
    QDialog,
    QFileDialog,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QMainWindow,
    QMessageBox,
    QPlainTextEdit,
    QPushButton,
    QSpinBox,
    QStyledItemDelegate,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from .core.dl import RateLimiter, Task, safe_filename
from .core.local_api import LocalApiServer, api_config_path, load_or_create_api_config

_ICON_PATH = Path(__file__).resolve().parent / "assets" / "aeroget.ico"


class ProgressDelegate(QStyledItemDelegate):
    """IDM 风格进度条：圆角底槽 + 蓝色填充 + 居中百分比。"""

    def paint(self, painter: QPainter, option, index) -> None:
        frac = index.data(Qt.UserRole)
        painter.save()
        if frac is None:
            painter.setPen(QColor("#7d8797"))
            painter.drawText(option.rect, Qt.AlignCenter, "-")
            painter.restore()
            return
        try:
            frac = max(0.0, min(1.0, float(frac)))
        except Exception:  # noqa: BLE001
            frac = 0.0
        rect = option.rect.adjusted(6, 8, -6, -8)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor("#2a303a"))
        painter.drawRoundedRect(rect, 4, 4)
        if frac > 0:
            fill = QRectF(rect.left(), rect.top(), rect.width() * frac, rect.height())
            painter.setBrush(QColor("#22c55e" if frac >= 1.0 else "#3b82f6"))
            painter.drawRoundedRect(fill, 4, 4)
        painter.setPen(QColor("#ffffff"))
        painter.drawText(option.rect, Qt.AlignCenter, f"{frac * 100:.1f}%")
        painter.restore()

QSS = """
QWidget { background: #1b1e24; color: #d7dae0; font-family: "Microsoft YaHei UI", sans-serif; font-size: 13px; }
QLabel#title { font-size: 15px; font-weight: 600; color: #ffffff; }
QLineEdit, QSpinBox { background: #23272f; border: 1px solid #323844; border-radius: 6px; padding: 6px 8px; }
QLineEdit:focus, QSpinBox:focus { border-color: #4a9eff; }
QPushButton { background: #2a2f39; border: 1px solid #333a46; border-radius: 6px; padding: 7px 14px; }
QPushButton:hover { background: #333945; }
QPushButton#primary { background: #3b82f6; border-color: #3b82f6; color: #ffffff; font-weight: 600; }
QPushButton#primary:hover { background: #4f8ef7; }
QPushButton#danger { color: #ff8a8a; }
QTableWidget { background: #191c22; border: 1px solid #2a2f39; gridline-color: #262b34; }
QHeaderView::section { background: #23272f; border: 0; padding: 6px; color: #9aa3b2; }
QPlainTextEdit { background: #15181d; border: 1px solid #2a2f39; font-family: Consolas, monospace; font-size: 12px; }
"""


def fmt_bytes(n: float) -> str:
    n = float(n or 0)
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if abs(n) < 1024 or unit == "TB":
            return f"{n:.1f} {unit}"
        n /= 1024
    return f"{n:.1f} TB"


def fmt_speed(n: float) -> str:
    return fmt_bytes(n) + "/s"


def fmt_eta(seconds: float) -> str:
    if seconds <= 0 or seconds != seconds or seconds > 10 * 365 * 86400:
        return "-"
    seconds = int(seconds)
    if seconds < 60:
        return f"{seconds}s"
    if seconds < 3600:
        return f"{seconds // 60}m{seconds % 60:02d}s"
    if seconds < 86400:
        return f"{seconds // 3600}h{(seconds % 3600) // 60:02d}m"
    return f"{seconds // 86400}d{(seconds % 86400) // 3600:02d}h"


def _category(name: str) -> str:
    ext = Path(name).suffix.lower()
    if ext in {".mp4", ".mkv", ".avi", ".mov", ".wmv", ".flv", ".webm", ".m4v", ".ts"}:
        return "视频"
    if ext in {".mp3", ".flac", ".wav", ".aac", ".ogg", ".m4a", ".wma"}:
        return "音频"
    if ext in {".zip", ".rar", ".7z", ".tar", ".gz", ".bz2", ".xz", ".iso"}:
        return "压缩包"
    if ext in {".exe", ".msi", ".apk", ".dmg", ".deb"}:
        return "程序"
    if ext in {".pdf", ".doc", ".docx", ".xls", ".xlsx", ".ppt", ".pptx", ".txt", ".md", ".csv"}:
        return "文档"
    return "其他"


@dataclass
class Item:
    url: str
    dest: Path
    conns: int
    proxy: Optional[str]
    headers: dict[str, str] = field(default_factory=dict)
    checksum: str = ""
    limit_kb: int = 0
    task: Optional[Task] = None
    atask: Optional[asyncio.Task] = None
    status: str = "排队"
    total: int = 0
    done: int = 0
    speed: float = 0.0
    error: str = ""
    started: float = 0.0
    delete_on_cancel: bool = False


class Bridge(QObject):
    progress = Signal(int, object, object, float)   # row, done, total, speed
    state = Signal(int, str, str)                   # row, status, error
    renamed = Signal(int, str)                      # row, new dest
    log = Signal(str)
    external_added = Signal(object, object)         # payload, Future


class Runner(QThread):
    def __init__(self) -> None:
        super().__init__()
        self.loop = asyncio.new_event_loop()
        self.ready = threading.Event()

    def run(self) -> None:
        asyncio.set_event_loop(self.loop)
        self.ready.set()
        self.loop.run_forever()

    def submit(self, coro):
        self.ready.wait(5)
        return asyncio.run_coroutine_threadsafe(coro, self.loop)

    def stop(self) -> None:
        self.loop.call_soon_threadsafe(self.loop.stop)


class MainWindow(QMainWindow):
    def __init__(self) -> None:
        super().__init__()
        self.setWindowTitle("AeroGet · 多线程下载器 v0.3.0")
        self.setWindowIcon(QIcon(str(_ICON_PATH)))
        self.resize(1280, 800)
        self.runner = Runner()
        self.runner.start()
        self.bridge = Bridge()
        self.items: list[Item] = []
        self.download_dir = Path.home() / "Downloads"
        self.global_limiter = RateLimiter(0)
        self._build()
        self.bridge.progress.connect(self._on_progress)
        self.bridge.state.connect(self._on_state)
        self.bridge.renamed.connect(self._on_renamed)
        self.bridge.log.connect(self._log)
        self.bridge.external_added.connect(self._on_external_add)
        self.e_dir.setText(str(self.download_dir))
        self._load_queue()
        self.api_config = load_or_create_api_config()
        self.api_token: str = str(self.api_config["token"])
        self.api_server: Optional[LocalApiServer] = LocalApiServer(
            token=self.api_token,
            port=int(self.api_config.get("port", 8998)),
            on_add=self._external_add,
            logger=lambda msg: self.bridge.log.emit(msg),
        )
        try:
            port = self.api_server.start()
            self.bridge.log.emit(f"AeroGet 本地接收服务已启动：127.0.0.1:{port}")
        except Exception as exc:  # noqa: BLE001
            self.api_server = None
            self.bridge.log.emit(f"AeroGet 本地接收服务启动失败：{exc}")
        self._timer = QTimer(self)
        self._timer.timeout.connect(self._save_queue)
        self._timer.start(2000)

    # ---------- UI ----------
    def _build(self) -> None:
        root = QWidget()
        self.setCentralWidget(root)
        outer = QVBoxLayout(root)
        outer.setContentsMargins(16, 14, 16, 12)
        outer.setSpacing(8)

        title = QLabel("AeroGet · Fast Multi-Thread Downloader v0.3.0")
        title.setObjectName("title")
        outer.addWidget(title)

        row1 = QHBoxLayout()
        self.e_url = QLineEdit()
        self.e_url.setPlaceholderText("粘贴下载链接（http/https，支持 Range 的站点才能多线程）")
        self.e_url.returnPressed.connect(self.do_add)
        btn_add = QPushButton("添加")
        btn_add.setObjectName("primary")
        btn_add.clicked.connect(self.do_add)
        btn_paste = QPushButton("从剪贴板添加")
        btn_paste.clicked.connect(self.do_paste)
        row1.addWidget(self.e_url, 1)
        row1.addWidget(btn_add)
        row1.addWidget(btn_paste)
        outer.addLayout(row1)

        row2 = QHBoxLayout()
        row2.addWidget(QLabel("连接数"))
        self.sp_conns = QSpinBox()
        self.sp_conns.setRange(1, 32)
        self.sp_conns.setValue(32)
        row2.addWidget(self.sp_conns)
        row2.addSpacing(10)
        row2.addWidget(QLabel("同时任务"))
        self.sp_tasks = QSpinBox()
        self.sp_tasks.setRange(1, 20)
        self.sp_tasks.setValue(5)
        row2.addWidget(self.sp_tasks)
        row2.addSpacing(10)
        row2.addWidget(QLabel("代理"))
        self.e_proxy = QLineEdit()
        self.e_proxy.setPlaceholderText("如 socks5://127.0.0.1:7890（留空 = 直连）")
        self.e_proxy.setMinimumWidth(200)
        row2.addWidget(self.e_proxy, 1)
        row2.addSpacing(10)
        row2.addWidget(QLabel("保存到"))
        self.e_dir = QLineEdit()
        row2.addWidget(self.e_dir, 1)
        btn_dir = QPushButton("浏览")
        btn_dir.clicked.connect(self.do_pick_dir)
        row2.addWidget(btn_dir)
        outer.addLayout(row2)

        row3 = QHBoxLayout()
        self.e_cookie = QLineEdit()
        self.e_cookie.setPlaceholderText("Cookie（可留空）")
        self.e_referer = QLineEdit()
        self.e_referer.setPlaceholderText("Referer（可留空）")
        self.e_ua = QLineEdit()
        self.e_ua.setPlaceholderText("User-Agent（可留空）")
        self.e_headers = QLineEdit()
        self.e_headers.setPlaceholderText("其他 Header：Key: Value; Key2: Value2")
        row3.addWidget(self.e_cookie, 1)
        row3.addWidget(self.e_referer, 1)
        row3.addWidget(self.e_ua, 1)
        row3.addWidget(self.e_headers, 1)
        outer.addLayout(row3)

        row4 = QHBoxLayout()
        row4.addWidget(QLabel("全局限速 KB/s"))
        self.sp_limit = QSpinBox()
        self.sp_limit.setRange(0, 10000000)
        self.sp_limit.setValue(0)
        self.sp_limit.valueChanged.connect(self._on_limit_changed)
        row4.addWidget(self.sp_limit)
        row4.addSpacing(10)
        row4.addWidget(QLabel("单任务限速 KB/s"))
        self.sp_task_limit = QSpinBox()
        self.sp_task_limit.setRange(0, 10000000)
        self.sp_task_limit.setValue(0)
        row4.addWidget(self.sp_task_limit)
        row4.addSpacing(10)
        self.e_checksum = QLineEdit()
        self.e_checksum.setPlaceholderText("SHA256/MD5（可留空）")
        row4.addWidget(self.e_checksum, 1)
        self.cb_cat = QCheckBox("按类型分类")
        self.cb_cat.setChecked(False)
        row4.addWidget(self.cb_cat)
        outer.addLayout(row4)

        self.table = QTableWidget(0, 7)
        self.table.setHorizontalHeaderLabels(["文件", "大小", "进度", "速度", "剩余", "状态", "错误"])
        self.table.verticalHeader().setVisible(False)
        self.table.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.table.cellDoubleClicked.connect(self.do_detail)
        self.table.setItemDelegateForColumn(2, ProgressDelegate(self.table))
        hh = self.table.horizontalHeader()
        hh.setSectionResizeMode(0, QHeaderView.Stretch)
        for c, width in ((1, 96), (2, 180), (3, 110), (4, 84), (5, 92)):
            hh.setSectionResizeMode(c, QHeaderView.Fixed)
            self.table.setColumnWidth(c, width)
        hh.setSectionResizeMode(6, QHeaderView.Stretch)
        outer.addWidget(self.table, 1)

        row5 = QHBoxLayout()
        self.btn_start = QPushButton("开始全部")
        self.btn_start.setObjectName("primary")
        self.btn_start.clicked.connect(self.do_start_all)
        self.btn_pause = QPushButton("暂停全部")
        self.btn_pause.clicked.connect(self.do_pause_all)
        self.btn_resume = QPushButton("继续全部")
        self.btn_resume.clicked.connect(self.do_resume_all)
        self.btn_cancel = QPushButton("取消选中")
        self.btn_cancel.clicked.connect(self.do_cancel_selected)
        self.btn_retry = QPushButton("重试选中")
        self.btn_retry.clicked.connect(self.do_retry_selected)
        self.btn_remove = QPushButton("移除选中")
        self.btn_remove.setObjectName("danger")
        self.btn_remove.clicked.connect(self.do_remove)
        self.btn_open = QPushButton("打开目录")
        self.btn_open.clicked.connect(self.do_open_dir)
        self.btn_open_task = QPushButton("打开选中文件夹")
        self.btn_open_task.clicked.connect(self.do_open_selected_dir)
        self.btn_browser = QPushButton("浏览器扩展")
        self.btn_browser.clicked.connect(self.do_browser_settings)
        for b in (self.btn_start, self.btn_pause, self.btn_resume, self.btn_cancel, self.btn_retry, self.btn_remove):
            row5.addWidget(b)
        row5.addStretch(1)
        row5.addWidget(self.btn_browser)
        row5.addWidget(self.btn_open_task)
        row5.addWidget(self.btn_open)
        outer.addLayout(row5)

        self.log = QPlainTextEdit()
        self.log.setReadOnly(True)
        self.log.setFixedHeight(130)
        outer.addWidget(self.log)

    # ---------- queue persistence ----------
    def _queue_file(self) -> Path:
        base = os.environ.get("APPDATA") or str(Path.home())
        return Path(base) / "myidm" / "queue.json"

    def _load_queue(self) -> None:
        p = self._queue_file()
        if not p.exists():
            return
        try:
            data = json.loads(p.read_text("utf-8-sig"))
        except Exception:  # noqa: BLE001
            return
        for rec in data.get("items", []):
            try:
                status = rec.get("status", "已暂停")
                if status in ("准备", "下载中"):
                    status = "已暂停"
                item = Item(
                    url=rec["url"],
                    dest=Path(rec["dest"]),
                    conns=int(rec.get("conns", 32)),
                    proxy=rec.get("proxy") or None,
                    headers=dict(rec.get("headers") or {}),
                    checksum=rec.get("checksum", ""),
                    limit_kb=int(rec.get("limit_kb", 0)),
                    status=status,
                    error=rec.get("error", ""),
                )
                self._restore_progress(item)
                self.items.append(item)
                self.table.insertRow(len(self.items) - 1)
                self._refresh_row(len(self.items) - 1)
            except Exception:  # noqa: BLE001
                continue

    def _restore_progress(self, item: Item) -> None:
        try:
            state = item.dest.with_name(item.dest.name + ".idmstate")
            part = item.dest.with_name(item.dest.name + ".part")
            if state.exists():
                data = json.loads(state.read_text("utf-8-sig"))
                item.total = int(data.get("size", 0))
                item.done = sum(int(b) - int(a) + 1 for a, b in data.get("done", []))
            elif part.exists():
                item.done = part.stat().st_size
                item.total = item.done
        except Exception:  # noqa: BLE001
            pass

    def _save_queue(self) -> None:
        try:
            p = self._queue_file()
            p.parent.mkdir(parents=True, exist_ok=True)
            items = []
            for it in self.items:
                items.append({
                    "url": it.url,
                    "dest": str(it.dest),
                    "conns": it.conns,
                    "proxy": it.proxy,
                    "headers": it.headers,
                    "checksum": it.checksum,
                    "limit_kb": it.limit_kb,
                    "status": it.status,
                    "error": it.error,
                })
            tmp = p.with_suffix(".tmp")
            tmp.write_text(json.dumps({"items": items}, ensure_ascii=False, indent=1), "utf-8")
            os.replace(tmp, p)
        except Exception:  # noqa: BLE001
            pass

    # ---------- helpers ----------
    def _log(self, text: str) -> None:
        self.log.appendPlainText(f"[{time.strftime('%H:%M:%S')}] {text}")

    def _unique_for_items(self, dest: Path) -> Path:
        def used(cand: Path) -> bool:
            if cand.exists() or cand.with_name(cand.name + ".part").exists() or cand.with_name(cand.name + ".idmstate").exists():
                return True
            return any(it.dest == cand for it in self.items)

        if not used(dest):
            return dest
        stem, suffix = dest.stem, dest.suffix
        for i in range(1, 100000):
            cand = dest.with_name(f"{stem} ({i}){suffix}")
            if not used(cand):
                return cand
        return dest

    def _parse_headers(self) -> dict[str, str]:
        h: dict[str, str] = {}
        if self.e_cookie.text().strip():
            h["Cookie"] = self.e_cookie.text().strip()
        if self.e_referer.text().strip():
            h["Referer"] = self.e_referer.text().strip()
        if self.e_ua.text().strip():
            h["User-Agent"] = self.e_ua.text().strip()
        raw = self.e_headers.text().strip()
        if raw:
            for part in raw.replace("\n", ";").split(";"):
                if ":" in part:
                    k, v = part.split(":", 1)
                    k = k.strip()
                    if k:
                        h[k] = v.strip()
        return h

    def _on_limit_changed(self) -> None:
        self.global_limiter.rate = self.sp_limit.value() * 1024.0

    def _refresh_row(self, row: int) -> None:
        if row < 0 or row >= len(self.items):
            return
        it = self.items[row]
        if it.task is not None and it.task.dest != it.dest:
            it.dest = it.task.dest
        name = it.dest.name
        pct = (it.done * 100.0 / it.total) if it.total else 0.0
        eta = ((it.total - it.done) / it.speed) if (it.speed and it.total and it.done < it.total) else 0
        vals = [
            name,
            fmt_bytes(it.total) if it.total else "-",
            "",
            fmt_speed(it.speed) if it.status == "下载中" else "-",
            fmt_eta(eta),
            it.status,
            it.error,
        ]
        for c, v in enumerate(vals):
            cell = self.table.item(row, c)
            if cell is None:
                cell = QTableWidgetItem(v)
                self.table.setItem(row, c, cell)
            else:
                cell.setText(v)
        pcell = self.table.item(row, 2)
        if pcell is not None:
            pcell.setData(Qt.UserRole, (it.done / it.total) if it.total else None)

    # ---------- actions ----------
    def do_pick_dir(self) -> None:
        d = QFileDialog.getExistingDirectory(self, "选择保存目录", str(self.download_dir))
        if d:
            self.download_dir = Path(d)
            self.e_dir.setText(d)

    def do_open_dir(self) -> None:
        d = self.e_dir.text().strip() or str(self.download_dir)
        Path(d).mkdir(parents=True, exist_ok=True)
        os.startfile(d)  # noqa: S606

    def do_open_selected_dir(self) -> None:
        """打开选中任务所在的文件夹；文件已存在时在资源管理器中选中它。"""
        rows = self._selected_rows()
        if not rows:
            self.do_open_dir()
            return
        it = self.items[rows[0]]
        folder = it.dest.parent
        try:
            folder.mkdir(parents=True, exist_ok=True)
            if it.dest.exists() and os.name == "nt":
                subprocess.Popen(f'explorer /select,"{it.dest}"')
            else:
                os.startfile(str(folder))  # noqa: S606
        except Exception as exc:  # noqa: BLE001
            QMessageBox.warning(self, "打开失败", f"无法打开文件夹：\n{folder}\n{exc}")

    def do_paste(self) -> None:
        cb: QClipboard = QGuiApplication.clipboard()
        text = cb.text().strip()
        if text.startswith("http"):
            self.e_url.setText(text)
            self.do_add()
        else:
            QMessageBox.information(self, "提示", "剪贴板里没有 http 链接")

    def _external_add(self, payload: dict) -> dict:
        """由本地 API 的后台线程调用；转到 Qt 主线程并等待结果。"""
        fut: Future = Future()
        self.bridge.external_added.emit(payload, fut)
        return fut.result(timeout=10)

    def _on_external_add(self, payload: dict, fut: Future) -> None:
        if fut.done():
            return
        try:
            url = str(payload.get("url") or "").strip()
            if not (url.startswith("http://") or url.startswith("https://")):
                fut.set_result({"ok": False, "error": "only http/https allowed", "status_code": 400})
                return
            for row, it in enumerate(self.items):
                if it.url == url and it.status in ("排队", "准备", "下载中", "已暂停"):
                    fut.set_result({"ok": True, "id": row + 1, "duplicate": True})
                    return
            name = safe_filename(unquote(urlsplit(url).path.rsplit("/", 1)[-1]) or "download.bin")
            base = Path(self.e_dir.text().strip() or str(self.download_dir))
            if self.cb_cat.isChecked():
                base = base / _category(name)
            dest = self._unique_for_items(base / name)
            headers = self._parse_headers()
            page_url = payload.get("page_url")
            if isinstance(page_url, str) and (page_url.startswith("http://") or page_url.startswith("https://")):
                headers["Referer"] = page_url
            user_agent = payload.get("user_agent")
            if isinstance(user_agent, str) and user_agent.strip():
                headers["User-Agent"] = user_agent.strip()
            item = Item(
                url=url,
                dest=dest,
                conns=self.sp_conns.value(),
                proxy=self.e_proxy.text().strip() or None,
                headers=headers,
                checksum=self.e_checksum.text().strip(),
                limit_kb=self.sp_task_limit.value(),
                status="排队",
            )
            self.items.append(item)
            self.table.insertRow(len(self.items) - 1)
            self._refresh_row(len(self.items) - 1)
            self._log(f"浏览器添加：{name}  ← {url[:90]}")
            self._save_queue()
            self._schedule()
            fut.set_result({"ok": True, "id": len(self.items), "status": "queued"})
        except Exception as exc:  # noqa: BLE001
            fut.set_result({"ok": False, "error": f"{type(exc).__name__}: {exc}", "status_code": 500})

    def do_browser_settings(self) -> None:
        dlg = QDialog(self)
        dlg.setWindowTitle("浏览器扩展（Edge）")
        dlg.resize(600, 380)
        layout = QVBoxLayout(dlg)
        layout.addWidget(QLabel("AeroGet 本地接收服务只在 AeroGet 运行时监听 127.0.0.1，不是独立后台服务。"))
        if self.api_server is not None and self.api_server.port:
            layout.addWidget(QLabel(f"状态：运行中，端口 {self.api_server.port}"))
        else:
            layout.addWidget(QLabel("状态：未启动（端口被占用或启动失败）"))
        layout.addWidget(QLabel(f"配置文件：{api_config_path()}"))

        row = QHBoxLayout()
        row.addWidget(QLabel("Token"))
        e_token = QLineEdit(self.api_token)
        e_token.setReadOnly(True)
        row.addWidget(e_token, 1)
        btn_copy = QPushButton("复制 Token")

        def copy_token() -> None:
            QGuiApplication.clipboard().setText(self.api_token)
            self._log("已复制扩展 Token")

        btn_copy.clicked.connect(copy_token)
        row.addWidget(btn_copy)
        layout.addLayout(row)

        layout.addWidget(QLabel(
            "安装步骤：\n"
            "1. 在 Edge 打开 edge://extensions，开启“开发人员模式”\n"
            f"2. 点“加载已解压的扩展”，选择 {Path(__file__).resolve().parent / 'extension'} 文件夹\n"
            "3. 打开扩展选项，填入上面的端口和 Token，点“测试连接”\n"
            "4. 网页上右键链接、图片、视频或音频 → “用 AeroGet 下载”"
        ))
        layout.addStretch(1)
        btn_close = QPushButton("关闭")
        btn_close.clicked.connect(dlg.accept)
        layout.addWidget(btn_close, 0, Qt.AlignRight)
        dlg.exec()

    def do_add(self) -> None:
        url = self.e_url.text().strip()
        if not url.startswith("http"):
            QMessageBox.warning(self, "提示", "请填写 http/https 链接")
            return
        name = safe_filename(unquote(urlsplit(url).path.rsplit("/", 1)[-1]) or "download.bin")
        base = Path(self.e_dir.text().strip() or str(self.download_dir))
        if self.cb_cat.isChecked():
            base = base / _category(name)
        dest = self._unique_for_items(base / name)
        item = Item(
            url=url,
            dest=dest,
            conns=self.sp_conns.value(),
            proxy=self.e_proxy.text().strip() or None,
            headers=self._parse_headers(),
            checksum=self.e_checksum.text().strip(),
            limit_kb=self.sp_task_limit.value(),
            status="排队",
        )
        self.items.append(item)
        self.table.insertRow(len(self.items) - 1)
        self._refresh_row(len(self.items) - 1)
        self.e_url.clear()
        self._log(f"添加：{name}  ← {url[:90]}")
        self._save_queue()
        self._schedule()

    def _schedule(self) -> None:
        max_tasks = self.sp_tasks.value()
        running = sum(1 for it in self.items if it.atask is not None and it.status in ("准备", "下载中"))
        for row, it in enumerate(self.items):
            if running >= max_tasks:
                break
            if it.status == "排队" and it.atask is None:
                self._start(row)
                running += 1

    def _start(self, row: int) -> None:
        item = self.items[row]
        if item.atask is not None:
            return
        item.started = time.monotonic()
        item.status = "准备"
        item.error = ""
        item.speed = 0.0
        self._refresh_row(row)
        limiter = RateLimiter(item.limit_kb * 1024.0) if item.limit_kb > 0 else self.global_limiter

        def progress(done: int, total: int, speed: float) -> None:
            self.bridge.progress.emit(row, done, total, speed)

        def log_msg(msg: str) -> None:
            self.bridge.log.emit(f"[{item.dest.name}] {msg}")

        task = Task(
            url=item.url,
            dest=item.dest,
            conns=item.conns,
            proxy=item.proxy,
            headers=item.headers,
            progress=progress,
            log=log_msg,
            checksum=item.checksum,
            limiter=limiter,
            renamed=lambda p: self.bridge.renamed.emit(row, str(p)),
        )
        item.task = task

        async def run() -> None:
            try:
                await task.run()
                item.dest = task.dest
                self.bridge.state.emit(row, "完成", "")
                self.bridge.log.emit(f"完成：{item.dest}")
            except asyncio.CancelledError:
                if item.delete_on_cancel:
                    try:
                        task.part_path.unlink(missing_ok=True)
                        task.state_path.unlink(missing_ok=True)
                    except Exception:  # noqa: BLE001
                        pass
                    self.bridge.state.emit(row, "已取消", "")
                elif item.status == "已暂停":
                    self.bridge.state.emit(row, "已暂停", "")
                else:
                    self.bridge.state.emit(row, "已取消", "")
            except Exception as e:  # noqa: BLE001
                self.bridge.state.emit(row, "失败", f"{type(e).__name__}: {e}")
                self.bridge.log.emit(f"失败：{item.dest.name} → {e}")

        item.atask = self.runner.submit(run())

    def _on_progress(self, row: int, done, total, speed: float) -> None:
        if row >= len(self.items):
            return
        it = self.items[row]
        it.done = int(done)
        it.total = int(total)
        it.speed = float(speed)
        if it.status in ("准备", "下载中"):
            if it.done > 0:
                it.status = "下载中"
        self._refresh_row(row)

    def _on_state(self, row: int, status: str, err: str) -> None:
        if row >= len(self.items):
            return
        it = self.items[row]
        it.status = status
        it.error = err
        if status == "完成" and it.total:
            it.done = it.total
            it.speed = 0.0
        if status in ("完成", "失败", "已取消", "已暂停"):
            it.atask = None
            it.speed = 0.0
        self._refresh_row(row)
        self._save_queue()
        if status in ("完成", "失败", "已取消", "已暂停"):
            self._schedule()

    def _on_renamed(self, row: int, dest: str) -> None:
        if row < 0 or row >= len(self.items):
            return
        self.items[row].dest = Path(dest)
        self._refresh_row(row)
        self._log(f"文件名已更新：{Path(dest).name}")

    def do_start_all(self) -> None:
        for row, it in enumerate(self.items):
            if it.status in ("排队", "已暂停", "失败", "已取消") and it.atask is None:
                it.status = "排队"
                it.error = ""
                it.task = None
                it.delete_on_cancel = False
                self._refresh_row(row)
        self._schedule()

    def do_pause_all(self) -> None:
        for row, it in enumerate(self.items):
            if it.atask is not None:
                it.status = "已暂停"
                if it.task is not None:
                    it.task.pause()
                it.atask.cancel()
                self._refresh_row(row)
            elif it.status == "排队":
                it.status = "已暂停"
                self._refresh_row(row)
        self._save_queue()

    def do_resume_all(self) -> None:
        for row, it in enumerate(self.items):
            if it.status in ("已暂停", "失败", "已取消") and it.atask is None:
                it.status = "排队"
                it.error = ""
                it.task = None
                it.delete_on_cancel = False
                self._refresh_row(row)
        self._schedule()

    def _selected_rows(self) -> list[int]:
        return sorted({idx.row() for idx in self.table.selectedIndexes()}, reverse=True)

    def do_cancel_selected(self) -> None:
        for row in self._selected_rows():
            it = self.items[row]
            if it.status == "完成":
                continue
            it.delete_on_cancel = True
            it.status = "已取消"
            if it.task is not None:
                it.task.pause()
            if it.atask is not None:
                it.atask.cancel()
            else:
                try:
                    it.dest.with_name(it.dest.name + ".part").unlink(missing_ok=True)
                    it.dest.with_name(it.dest.name + ".idmstate").unlink(missing_ok=True)
                except Exception:  # noqa: BLE001
                    pass
            self._refresh_row(row)
        self._save_queue()

    def do_retry_selected(self) -> None:
        for row in self._selected_rows():
            it = self.items[row]
            if it.status in ("失败", "已取消", "已暂停") and it.atask is None:
                it.status = "排队"
                it.error = ""
                it.task = None
                it.delete_on_cancel = False
                self._refresh_row(row)
        self._schedule()

    def do_remove(self) -> None:
        for row in self._selected_rows():
            it = self.items[row]
            if it.atask is not None:
                it.delete_on_cancel = True
                if it.task is not None:
                    it.task.pause()
                it.atask.cancel()
            elif it.status != "完成":
                try:
                    it.dest.with_name(it.dest.name + ".part").unlink(missing_ok=True)
                    it.dest.with_name(it.dest.name + ".idmstate").unlink(missing_ok=True)
                except Exception:  # noqa: BLE001
                    pass
            self.items.pop(row)
            self.table.removeRow(row)
        self._save_queue()
        self._schedule()

    def do_detail(self, row: int, _col: int) -> None:
        if row < 0 or row >= len(self.items):
            return
        it = self.items[row]
        eta = ((it.total - it.done) / it.speed) if (it.speed and it.total and it.done < it.total) else 0
        text = (
            f"URL: {it.url}\n"
            f"文件: {it.dest}\n"
            f"状态: {it.status}\n"
            f"连接数: {it.conns}\n"
            f"代理: {it.proxy or '直连'}\n"
            f"已下载/总大小: {fmt_bytes(it.done)} / {fmt_bytes(it.total)}\n"
            f"速度: {fmt_speed(it.speed)}\n"
            f"剩余: {fmt_eta(eta)}\n"
            f"请求头: {it.headers}\n"
            f"校验: {it.checksum or '无'}\n"
            f"错误: {it.error or '-'}"
        )
        QMessageBox.information(self, "任务详情", text)

    def closeEvent(self, event) -> None:  # noqa: N802
        for it in self.items:
            if it.atask is not None:
                if it.task is not None:
                    it.task.pause()
                it.atask.cancel()
        self._save_queue()
        if self.api_server is not None:
            try:
                self.api_server.stop()
            except Exception:  # noqa: BLE001
                pass
        self.runner.stop()
        super().closeEvent(event)


def main() -> int:
    if os.name == "nt":
        try:
            import ctypes

            ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("AeroGet.Downloader")
        except Exception:  # noqa: BLE001
            pass
    app = QApplication.instance() or QApplication([])
    app.setStyleSheet(QSS)
    app.setWindowIcon(QIcon(str(_ICON_PATH)))
    win = MainWindow()
    win.show()
    return app.exec()


if __name__ == "__main__":
    raise SystemExit(main())
