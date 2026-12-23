"""PySide6 图形界面：多任务队列、分段下载与浏览器接管。"""

from __future__ import annotations

import asyncio
import os
import subprocess
import threading
import time
from collections import Counter
from concurrent.futures import Future
from dataclasses import dataclass, field
from pathlib import Path
from typing import Optional
from urllib.parse import unquote, urlsplit

from PySide6.QtCore import (
    QCoreApplication,
    QEvent,
    QObject,
    QSettings,
    QSize,
    Qt,
    QThread,
    QTimer,
    Signal,
)
from PySide6.QtGui import (
    QClipboard,
    QGuiApplication,
    QIcon,
    QKeySequence,
    QShortcut,
)
from PySide6.QtWidgets import (
    QAbstractItemView,
    QApplication,
    QButtonGroup,
    QStackedWidget,
    QComboBox,
    QDialog,
    QFileDialog,
    QFrame,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QMainWindow,
    QMenu,
    QMessageBox,
    QPlainTextEdit,
    QPushButton,
    QScrollArea,
    QSpinBox,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from . import DESKTOP_VERSION, batch, handoff
from .settings_panel import SettingsPanel, Switch, mark_navigation
from .appearance import LABELS, ThemeController, appearance_stylesheet
from . import media_ui as media
from .quality import QualityPicker
from .speed_panel import SegmentPanel, SpeedChart
from .core import proxy as routes
from .core import recovery
from .core.dl import LanePool, RateLimiter, Task, safe_filename
from .core.local_api import (
    LocalApiServer,
    api_config_path,
    load_or_create_api_config,
    remember_port,
)
from .recovery_ui import RecoveryControls
from .visuals import DARK, LIGHT, CellDelegate, glyph, number_font, style

_ICON_PATH = Path(__file__).resolve().parent / "assets" / "aeroget.ico"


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
    from .core.file_types import category
    return category(name)


@dataclass(eq=False)
class Item:
    url: str
    dest: Path
    conns: int
    proxy: Optional[str]
    headers: dict[str, str] = field(default_factory=dict)
    checksum: str = ""
    limit_kb: int = 0
    task: Task | media.MediaTask | None = None
    atask: Optional[Future] = None
    status: str = "排队"
    total: int = 0
    done: int = 0
    speed: float = 0.0
    error: str = ""
    started: float = 0.0
    delete_on_cancel: bool = False
    attempt: int = 0
    retry_at: float = 0
    resume_on_open: bool = False
    done_at_start: int = 0
    ticket: str = ""
    media: str = ""
    fraction: float = 0.0
    media_note: str = ""
    preferred_quality: str = ""
    bili_selection: object = field(default=None, repr=False)  # In memory only.


class Bridge(QObject):
    progress = Signal(object, object, object, float)  # item, done, total, speed
    state = Signal(object, str, str)  # item, status, error
    renamed = Signal(object, str)  # item, new dest
    failed = Signal(object, object)
    phase = Signal(object, str)
    log = Signal(str)
    external_added = Signal(object, object)  # payload, Future
    video_requested = Signal(str, str, str, object, object)
    probe_requested = Signal(str, str, object)
    media_progress = Signal(object, object)
    handoff_preflight = Signal(object, object)  # request, failure


class Runner(QThread):
    def __init__(self) -> None:
        super().__init__()
        self.loop = asyncio.new_event_loop()
        self.ready = threading.Event()

    def run(self) -> None:
        asyncio.set_event_loop(self.loop)
        self.ready.set()
        self.loop.run_forever()
        pending = asyncio.all_tasks(self.loop)
        if pending:
            self.loop.run_until_complete(asyncio.gather(*pending, return_exceptions=True))
        self.loop.run_until_complete(self.loop.shutdown_asyncgens())
        self.loop.run_until_complete(self.loop.shutdown_default_executor())
        self.loop.close()

    def submit(self, coro):
        self.ready.wait(5)
        return asyncio.run_coroutine_threadsafe(coro, self.loop)

    def stop(self) -> None:
        self.loop.call_soon_threadsafe(self.loop.stop)


class MainWindow(RecoveryControls, QMainWindow):
    def __init__(self) -> None:
        super().__init__()
        self.setWindowTitle(f"AeroGet · 下载管理器 v{DESKTOP_VERSION}")
        self.setWindowIcon(QIcon(str(_ICON_PATH)))
        self._screen_hooked = False
        self._fit_available_screen(self.screen(), initial=True)
        self._closing = False
        self._saved = None
        self._queue_read_error = False
        self.runner = Runner()
        self.runner.start()
        self.bridge = Bridge()
        self.quality_picker = QualityPicker(self)
        self.items: list[Item] = []
        # Edge still owns these downloads until it acknowledges cancellation.
        # Render them after the durable queue, outside its scheduler and save path.
        self.edge_rows: list[Item] = []
        self.download_dir = Path.home() / "Downloads"
        self.global_limiter = RateLimiter(0)
        self.lane_pool = LanePool()
        self._build()
        self.init_recovery()
        self.bridge.phase.connect(self._on_phase)
        self.bridge.failed.connect(self._on_failure)
        self.bridge.progress.connect(self._on_progress)
        self.bridge.media_progress.connect(self._on_media_progress)
        self.bridge.state.connect(self._on_state)
        self.bridge.renamed.connect(self._on_renamed)
        self.bridge.log.connect(self._log)
        self.handoff_gate = handoff.PrepareGate(self)
        self.bridge.handoff_preflight.connect(self._on_handoff_preflight, Qt.QueuedConnection)
        self.bridge.external_added.connect(self._on_external_add)
        self.bridge.video_requested.connect(self._on_video_request, Qt.QueuedConnection)
        self.bridge.probe_requested.connect(self._on_probe_request, Qt.QueuedConnection)
        self.e_dir.setText(str(self.download_dir))
        self._load_queue()
        self._pulse = QTimer(self)
        self._pulse.timeout.connect(self.handoff_gate.tick)
        self._pulse.timeout.connect(self._sample_if_active)
        self._pulse.timeout.connect(lambda: self.recover_due())
        self._pulse.start(500)
        self.summary()
        self.api_config = load_or_create_api_config()
        self.api_token: str = str(self.api_config["token"])
        self.api_server: Optional[LocalApiServer] = LocalApiServer(
            token=self.api_token,
            port=int(self.api_config.get("port", 0)),
            on_add=self._external_add,
            on_video=self._external_video,
            on_qualities=self._external_qualities,
            logger=lambda msg: self.bridge.log.emit(msg),
        )
        try:
            port = self.api_server.start()
            try:
                remember_port(self.api_config, port)
            except (ValueError, OSError):
                self._log("无法保存本地端口，下次启动请重新核对扩展设置")
            self.bridge.log.emit(f"AeroGet 本地接收服务已启动：127.0.0.1:{port}")
        except Exception as exc:  # noqa: BLE001
            self.api_server = None
            self.bridge.log.emit(f"AeroGet 本地接收服务启动失败：{exc}")
        self._timer = QTimer(self)
        self._timer.timeout.connect(self._save_if_active)
        self._timer.start(2000)
        QTimer.singleShot(0, self.recovery_boot)

    # ---------- UI ----------
    def _fit_available_screen(self, screen, *, initial=False):
        if screen is None:
            return
        room = screen.availableGeometry()
        limit_w = max(1, room.width() - 26)
        limit_h = max(1, room.height() - 54)
        self.setMinimumSize(min(920, limit_w), min(540, limit_h))
        if initial:
            self.resize(min(1220, limit_w), min(760, limit_h))
        elif not self.isMaximized() and not self.isFullScreen():
            self.resize(min(self.width(), limit_w), min(self.height(), limit_h))

    def showEvent(self, event):
        super().showEvent(event)
        handle = self.windowHandle()
        if not self._screen_hooked and handle is not None:
            handle.screenChanged.connect(self._fit_available_screen)
            self._screen_hooked = True

    def icon_pix(self, name, tint="muted", size=18):
        key = name, tint, size
        if key not in self._icons:
            self._icons[key] = glyph(name, self.colors.get(tint, tint), size)
        return self._icons[key]

    def _label(self, text, role="dim"):
        label = QLabel(text)
        label.setObjectName(role)
        return label

    def _btn(self, label, symbol, callback, role="", tip="", tint="muted"):
        btn = QPushButton(label)
        btn.setObjectName(role)
        btn.setCursor(Qt.PointingHandCursor)
        btn.setIconSize(QSize(18, 18))
        btn.setAccessibleName(tip or label.strip())
        btn.setToolTip(tip or label.strip())
        btn.clicked.connect(callback)
        self._buttons.append((btn, symbol, tint))
        return btn

    def _set_theme(self):
        self.colors = DARK if self.dark else LIGHT
        self._icons = {}
        self.setStyleSheet(appearance_stylesheet(style(self.colors), self.dark))
        for btn, symbol, tint in self._buttons:
            if btn is self.btn_theme:
                symbol = "sun" if self.dark else "moon"
                btn.setToolTip("主题：" + self.appearance.description())
            if btn in self.nav:
                tint = "accent" if btn.isChecked() else "muted"
            btn.setIcon(QIcon(self.icon_pix(symbol, tint)))
        for label in (self.speed_label, self.tasks_label, self.conn_label, self.done_label,
                      self.peak_label, *self.badges):
            label.setFont(number_font(label.font()))
        self.find_action.setIcon(QIcon(self.icon_pix("search")))
        self.theme_choice.setCurrentIndex(self.theme_choice.findData(self.appearance.mode))
        self.options.refresh_theme()
        self._fit_navigation()
        self.link_action.setIcon(QIcon(self.icon_pix("link", "accent")))
        self.empty_icon.setPixmap(self.icon_pix("download", "accent", 42))
        self.graph.update()
        self.update_buttons()
        self.table.viewport().update()

    def toggle_theme(self):
        self.appearance.show_menu(self.btn_theme)

    def _appearance_changed(self, dark: bool):
        self.dark = dark
        self._set_theme()

    def _build(self):
        self._buttons = []
        self.prefs = QSettings(str(self._queue_file().parent / "appearance.ini"), QSettings.IniFormat)
        self.appearance = ThemeController(self.prefs, self)
        self.dark = self.appearance.is_dark
        self.colors = DARK if self.dark else LIGHT
        self._icons = {}
        root = QWidget()
        root.setObjectName("base")
        root.setMinimumSize(920, 540)
        layout = QHBoxLayout(root)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)

        rail = QWidget()
        rail.setObjectName("rail")
        rail.setFixedWidth(208)
        left = QVBoxLayout(rail)
        left.setContentsMargins(16, 24, 16, 16)
        left.setSpacing(4)
        logo = QHBoxLayout()
        logo.setContentsMargins(6, 0, 1, 0)
        logo.setSpacing(8)
        img = QLabel()
        img.setPixmap(QIcon(str(_ICON_PATH)).pixmap(36, 36))
        logo.addWidget(img)
        logo.addWidget(self._label("AeroGet", "brand"))
        logo.addStretch()
        left.addLayout(logo)
        left.addSpacing(12)
        self.search = QLineEdit()
        self.search.setClearButtonEnabled(True)
        self.search.setPlaceholderText("搜索文件名   Ctrl+F")
        self.search.setObjectName("search")
        self.search.setMaximumWidth(300)
        self.search.setAccessibleName("搜索文件名")
        self.find_action = self.search.addAction(QIcon(), QLineEdit.LeadingPosition)
        self.search.textChanged.connect(self.filter_all)
        left.addWidget(self.search)
        left.addSpacing(8)
        self.nav = []
        self.badges = []
        self.section = 0
        self.views = [
            ("全部任务", "all", ()),
            ("下载队列", "download", recovery.ACTIVE + ("排队",)),
            ("等待恢复", "retry", recovery.WAITING),
            ("已暂停", "paused", ("已暂停",)),
            ("已完成", "done", ("完成",)),
            ("需要处理", "alert", recovery.ISSUES),
        ]
        for i, (label, icon, _) in enumerate(self.views):
            btn = self._btn("  " + label, icon, lambda _, j=i: self.select_view(j), "nav")
            btn.setCheckable(True)
            btn.setChecked(i == 0)
            btn.setFixedHeight(36)
            if i == 5:
                btn.setToolTip("链接失效、版本变化、失败或已取消的任务")
            box = QHBoxLayout(btn)
            box.setContentsMargins(0, 0, 14, 0)
            mark_navigation(btn, box)
            box.addStretch()
            count = self._label("0", "muted")
            count.setAttribute(Qt.WA_TransparentForMouseEvents)
            box.addWidget(count)
            self.nav.append(btn)
            self.badges.append(count)
            left.addWidget(btn)
        left.addStretch()
        self.btn_browser = self._btn("  浏览器扩展", "browser", self.do_browser_settings, "nav")
        self.btn_log = self._btn("  下载日志", "log", self.show_logs, "nav")
        self.btn_restore = self._btn("  稳定性与恢复", "retry", self.show_recovery, "nav")
        self.btn_config = self._btn("  下载设置", "settings", self.show_options, "nav")
        for b in (self.btn_browser, self.btn_log, self.btn_restore, self.btn_config):
            b.setFixedHeight(36)
            left.addWidget(b)
        left.addSpacing(8)
        identity = QFrame()
        identity.setObjectName("identity")
        foot = QHBoxLayout(identity)
        foot.setContentsMargins(8, 8, 0, 0)
        foot.addWidget(self._label(f"v{DESKTOP_VERSION}", "version"))
        foot.addStretch()
        self.btn_theme = self._btn("", "sun", self.toggle_theme, tip="切换主题")
        foot.addWidget(self.btn_theme)
        left.addWidget(identity)
        layout.addWidget(rail)

        body = self.body_layout = QVBoxLayout()
        body.setContentsMargins(24, 24, 24, 8)
        body.setSpacing(16)
        layout.addLayout(body, 1)
        top = QHBoxLayout()
        self.heading = self._label("全部任务", "title")
        top.addWidget(self.heading)
        top.addStretch()
        body.addLayout(top)
        summary = QFrame()
        summary.setObjectName("card")
        stats = self.stats_layout = QHBoxLayout(summary)
        stats.setSpacing(16)
        stats.setContentsMargins(24, 16, 24, 16)
        vel = QVBoxLayout()
        vel.setSpacing(2)
        vel.addWidget(self._label("下载速度", "dim"))
        self.speed_label = self._label("0.0", "speed")
        self.unit_label = self._label("KB/s", "smallblue")
        num = QHBoxLayout()
        num.setSpacing(8)
        num.addWidget(self.speed_label)
        num.addWidget(self.unit_label, 0, Qt.AlignBaseline)
        num.addStretch()
        vel.addLayout(num)
        self.peak_label = self._label("峰值  0 KB/s", "muted")
        vel.addWidget(self.peak_label)
        velocity = QWidget()
        velocity.setLayout(vel)
        vel.setContentsMargins(0, 0, 0, 0)
        velocity.setMinimumWidth(155)
        stats.addWidget(velocity)
        curve = QVBoxLayout()
        curve.setSpacing(2)
        self.graph = SpeedChart(self)
        self._live_speed = None
        self.graph.format_speed = fmt_speed
        curve.addWidget(self.graph, 1)
        times = QHBoxLayout()
        times.addWidget(self._label("60 秒前", "muted"))
        times.addStretch()
        times.addWidget(self._label("现在", "muted"))
        curve.addLayout(times)
        stats.addLayout(curve, 1)
        line = QFrame()
        line.setObjectName("line")
        line.setFixedWidth(1)
        line.setFixedHeight(64)
        stats.addWidget(line)
        for attr, label in (
            ("tasks_label", "正在下载"),
            ("conn_label", "活动连接"),
            ("done_label", "已完成"),
        ):
            group = QVBoxLayout()
            group.setSpacing(4)
            group.addStretch()
            group.addWidget(self._label(label, "dim"), 0, Qt.AlignCenter)
            value = self._label("0", "number")
            value.setMinimumWidth(70)
            value.setAlignment(Qt.AlignCenter)
            group.addWidget(value)
            group.addStretch()
            setattr(self, attr, value)
            stats.addLayout(group)
        body.addWidget(summary)

        self._make_options()
        entry = QHBoxLayout()
        entry.setSpacing(8)
        self.e_url = QLineEdit()
        self.e_url.setClearButtonEnabled(True)
        self.e_url.setObjectName("url")
        self.e_url.setPlaceholderText("粘贴文件链接、视频地址或 BV 号，按 Enter 下载")
        self.link_action = self.e_url.addAction(QIcon(), QLineEdit.LeadingPosition)
        self.e_url.returnPressed.connect(self.do_add)
        self.btn_paste = self._btn(" 粘贴下载", "clipboard", self.do_paste, "secondary", "从剪贴板添加并下载")
        self.batch_dialog = None
        self.btn_batch = self._btn(
            " 批量下载",
            "all",
            lambda: self.open_batch(self.e_url.text()),
            "secondary",
            "粘贴多个链接并选择下载文件",
        )
        self.btn_add = self._btn(" 添加下载", "add", self.do_add, "primary", "添加下载", "#FFFFFF")
        for w in (self.e_url, self.btn_paste, self.btn_batch, self.btn_add):
            w.setProperty("entry", True)
            w.setFixedHeight(40)
            entry.addWidget(w, 1 if w is self.e_url else 0)
        body.addLayout(entry)

        self.card = QFrame()
        self.card.setObjectName("card")
        queue = QVBoxLayout(self.card)
        queue.setContentsMargins(0, 0, 0, 8)
        queue.setSpacing(0)
        self.action_pages = QStackedWidget()
        self.action_pages.setFixedHeight(56)
        browsing, selecting = QWidget(), QWidget()
        self.action_pages.addWidget(browsing)
        self.action_pages.addWidget(selecting)
        queue.addWidget(self.action_pages)
        toolbar = QHBoxLayout(selecting)
        toolbar.setContentsMargins(16, 8, 8, 8)
        toolbar.setSpacing(4)
        self.btn_start = self._btn("全部开始", "play", self.do_start_all, tint="accent")
        self.btn_pause = self._btn("全部暂停", "pause", self.do_pause_all)
        self.btn_resume = self._btn("继续", "play", self.toggle_selected, tip="暂停或继续所选任务")
        self.btn_retry = self._btn("重试", "retry", self.do_retry_selected, tip="重试所选任务")
        self.btn_cancel = self._btn("取消下载", "cancel", self.confirm_cancel, tip="取消所选任务并删除临时文件")
        self.btn_remove = self._btn("移除", "trash", self.confirm_remove, "danger", "从列表移除所选任务")
        self.btn_open_task = self._btn("定位文件", "folder", self.do_open_selected_dir)
        self.btn_more = self._btn(
            "恢复操作", "link", self.more_actions, tip="更新地址、核实文件、更改代理或保存位置"
        )
        self.btn_detail = self._btn("详情", "info", self.show_selected)
        top.addWidget(self.btn_start)
        top.addWidget(self.btn_pause)
        self.selection_label = self._label("", "selection")
        toolbar.addWidget(self.selection_label)
        self.btn_clear = self._btn("", "cancel", lambda: self.table.clearSelection(), tip="取消选择 (Esc)")
        toolbar.addWidget(self.btn_clear)
        toolbar.addStretch()
        self.selection_actions = (self.btn_resume, self.btn_retry, self.btn_more, self.btn_detail,
                                  self.btn_open_task, self.btn_cancel, self.btn_remove)
        for button in self.selection_actions:
            toolbar.addWidget(button)
        filters = QHBoxLayout(browsing)
        filters.setContentsMargins(12, 8, 16, 8)
        filters.setSpacing(4)
        self.type_filter = QComboBox()
        self.type_filter.setObjectName("task-type-filter")
        self.type_filter.setAccessibleName("按文件类型筛选")
        for label in ("全部类型", "图片", "视频", "音频", "压缩包", "程序", "文档", "其他"):
            self.type_filter.addItem(label, "" if label == "全部类型" else label)
        self.task_sort = QComboBox()
        self.task_sort.setObjectName("task-sort")
        self.task_sort.setAccessibleName("改变任务显示顺序")
        self.task_sort.setToolTip("只改变列表显示顺序，不影响下载队列")
        for label, mode in (
            ("队列顺序", "queue"),
            ("最近添加", "recent"),
            ("文件名 A → Z", "name-asc"),
            ("文件名 Z → A", "name-desc"),
            ("大小：大到小", "size-desc"),
            ("大小：小到大", "size-asc"),
        ):
            self.task_sort.addItem(label, mode)
        self.category_group = QButtonGroup(self)
        self.category_strip = QWidget()
        strip = QHBoxLayout(self.category_strip)
        strip.setContentsMargins(0, 0, 0, 0)
        strip.setSpacing(4)
        for i in range(self.type_filter.count()):
            tab = QPushButton(self.type_filter.itemText(i) if i else "全部")
            tab.setObjectName("category")
            tab.setCursor(Qt.PointingHandCursor)
            tab.setCheckable(True)
            tab.setAccessibleName(self.type_filter.itemText(i))
            self.category_group.addButton(tab, i)
            strip.addWidget(tab)
        self.category_group.button(0).setChecked(True)
        self.category_group.idClicked.connect(self.type_filter.setCurrentIndex)
        self.type_filter.currentIndexChanged.connect(lambda i: self.category_group.button(i).setChecked(True))
        filters.addWidget(self.category_strip)
        filters.addWidget(self.type_filter)
        self.type_filter.hide()
        filters.addStretch()
        filters.addWidget(self.task_sort)
        self.visible_tasks = self._label("显示 0 项", "muted")
        self.visible_tasks.setAccessibleName("当前显示任务数量")
        top.insertSpacing(1, 8)
        top.insertWidget(2, self.visible_tasks)
        self.table = QTableWidget(0, 6)
        self.table.setSortingEnabled(False)
        self._visual_sort_timer = QTimer(self)
        self._visual_sort_timer.setSingleShot(True)
        self._visual_sort_timer.setInterval(120)
        self._visual_sort_timer.timeout.connect(self._apply_visual_order)
        self.task_sort.currentIndexChanged.connect(self._apply_visual_order)
        self.type_filter.currentIndexChanged.connect(self.filter_all)
        self.table.model().rowsInserted.connect(self._queue_visual_sort)
        self.table.model().rowsRemoved.connect(self._queue_visual_sort)
        self.table.setHorizontalHeaderLabels(["  文件名称", "大小", "下载进度", "速度", "剩余时间", "状态"])
        self.table.verticalHeader().hide()
        self.table.verticalHeader().setDefaultSectionSize(56)
        self.table.setAccessibleName("下载任务表")
        self.table.setShowGrid(False)
        self.table.setMouseTracking(True)
        self.table.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.ExtendedSelection)
        self.table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.table.cellDoubleClicked.connect(self.do_detail)
        self.table.itemSelectionChanged.connect(self.update_buttons)
        self.table.setItemDelegate(CellDelegate(self))
        self.table.setContextMenuPolicy(Qt.CustomContextMenu)
        self.table.customContextMenuRequested.connect(self.context_menu)
        hh = self.table.horizontalHeader()
        hh.setDefaultAlignment(Qt.AlignVCenter | Qt.AlignLeft)
        hh.setMinimumSectionSize(65)
        hh.setFixedHeight(36)
        hh.setSectionResizeMode(0, QHeaderView.Stretch)
        for col, width in ((1, 98), (2, 174), (3, 116), (4, 92), (5, 99)):
            self.table.setColumnWidth(col, width)
        queue.addWidget(self.table, 1)
        self.empty = QWidget(self.table.viewport())
        self.empty.setAttribute(Qt.WA_TransparentForMouseEvents)
        self.table.viewport().installEventFilter(self)
        place = QVBoxLayout(self.empty)
        place.setContentsMargins(0, 0, 0, 0)
        place.setSpacing(9)
        place.addStretch()
        self.empty_icon = QLabel()
        self.empty_text = self._label("还没有下载任务", "strong")
        self.empty_hint = self._label("粘贴链接或拖到这里，即可开始下载", "dim")
        for v in (self.empty_icon, self.empty_text, self.empty_hint):
            place.addWidget(v, 0, Qt.AlignCenter)
        place.addStretch()
        body.addWidget(self.card, 1)
        bottom = QHBoxLayout()
        self.btn_open = self._btn("", "folder", self.do_open_dir, "path", "打开保存目录")
        self.btn_open.setMaximumWidth(440)
        self.e_dir.textChanged.connect(self.update_path)
        bottom.addWidget(self.btn_open)
        bottom.addStretch()
        self.bottom_note = self._label("", "muted")
        bottom.addWidget(self.bottom_note)
        body.addLayout(bottom)
        self.logs = QDialog(self)
        self.logs.setWindowTitle("下载日志")
        self.logs.resize(760, 420)
        log_layout = QVBoxLayout(self.logs)
        self.log = QPlainTextEdit()
        self.log.setReadOnly(True)
        self.log.setMaximumBlockCount(1000)
        log_layout.addWidget(self.log)
        self.setAcceptDrops(True)
        for seq, act in (
            ("Ctrl+F", self.search.setFocus),
            ("Ctrl+L", self.e_url.setFocus),
            ("Delete", self.confirm_remove),
            ("Esc", self.table.clearSelection),
        ):
            key = QShortcut(QKeySequence(seq), self.table if seq == "Delete" else self)
            if seq == "Delete":
                key.setContext(Qt.WidgetShortcut)
            key.activated.connect(act)
        # Keep the desktop layout; when a high-DPI work area is smaller,
        # use the two outer scrollbars rather than losing controls off-screen.
        self.workspace_scroll = QScrollArea(self)
        self.workspace_scroll.setObjectName("download-workspace")
        self.workspace_scroll.setAccessibleName("下载管理工作区")
        self.workspace_scroll.setFrameShape(QFrame.Shape.NoFrame)
        self.workspace_scroll.setWidgetResizable(True)
        self.workspace_scroll.setWidget(root)
        self.setCentralWidget(self.workspace_scroll)
        self.appearance.changed.connect(self._appearance_changed)
        self._set_theme()
        self.e_url.setFocus()

    def resizeEvent(self, event):
        super().resizeEvent(event)
        if not hasattr(self, "workspace_scroll"):
            return
        self._fit_navigation()
        short = self.height() < 660
        if short != getattr(self, "_short", None):
            self._short = short
            self.body_layout.setSpacing(8 if short else 16)
            self.body_layout.setContentsMargins(24, 12 if short else 24, 24, 8)
            inset = 8 if short else 16
            self.stats_layout.setContentsMargins(24, inset, 24, inset)
            self.action_pages.setFixedHeight(48 if short else 56)
            self.table.verticalHeader().setDefaultSectionSize(44 if short else 56)
        compact = self.width() < 1080
        if compact == getattr(self, "_compact", None):
            return
        self._compact = compact
        self.type_filter.setVisible(compact)
        self.category_strip.setVisible(not compact)
        self.e_url.setPlaceholderText("粘贴链接或 BV 号，按 Enter 下载" if compact else
                                      "粘贴文件链接、视频地址或 BV 号，按 Enter 下载")
        for btn, caption in ((self.btn_more, "恢复操作"), (self.btn_detail, "详情"),
                             (self.btn_open_task, "定位文件")):
            btn.setText("" if compact else caption)
        for col, normal, narrow in ((1, 98, 87), (2, 174, 130), (3, 116, 95), (4, 92, 75)):
            self.table.setColumnWidth(col, narrow if compact else normal)

    def _fit_navigation(self):
        height = max(32, min(44, (self.height() - 224) // 10))
        for btn in (*self.nav, self.btn_browser, self.btn_log, self.btn_restore, self.btn_config):
            btn.setFixedHeight(height)

    def _make_options(self):
        panel = self.options = SettingsPanel(self)
        general = panel.group(0, "外观", "深色 浅色 跟随系统")
        self.theme_choice = QComboBox()
        for mode, label in LABELS.items():
            self.theme_choice.addItem(label, mode)
        self.theme_choice.setMinimumWidth(164)
        self.theme_choice.setCurrentIndex(self.theme_choice.findData(self.appearance.mode))
        self.theme_choice.activated.connect(lambda _: self.appearance.set_mode(self.theme_choice.currentData()))
        panel.row(general, "主题", "选择桌面端的显示风格", self.theme_choice)
        files = panel.group(0, "文件保存", "路径 目录 文件夹")
        self.e_dir = QLineEdit()
        self.e_proxy = QLineEdit()
        self.e_proxy.setPlaceholderText("主机:端口，例如 127.0.0.1:7890")
        self.proxy_mode = QComboBox()
        for key, label in routes.MODES.items():
            self.proxy_mode.addItem(label, key)
        index = self.proxy_mode.findData(self.prefs.value("network/mode", "direct"))
        self.proxy_mode.setCurrentIndex(index if index >= 0 else self.proxy_mode.findData(routes.SYSTEM))
        self.e_proxy.setText(self.prefs.value("network/address", ""))
        self.route_note = self._label("", "dim")
        self.route_note.setTextFormat(Qt.PlainText)
        self.route_note.setWordWrap(True)
        self.proxy_mode.currentIndexChanged.connect(self._mode_changed)
        self.e_proxy.textChanged.connect(self._mode_changed)
        self.proxy_warning = self._label("代理账号密码随任务明文保存在本机队列中。", "muted")
        self._mode_changed()
        self.network_timer = QTimer(self)
        self._waiting_settings = None
        self.network_timer.timeout.connect(self._network_tick)
        self.network_timer.start(1000)
        pick = self._btn("浏览", "folder", self.do_pick_dir, "secondary")
        pick.setAutoDefault(False)
        panel.row(files, "保存位置", "", self.e_dir, pick)
        self.cb_cat = Switch("按文件类型自动分类")
        panel.row(files, "自动分类", "按文件类型保存到对应的子文件夹", self.cb_cat)
        network = panel.group(0, "网络", "代理 直连 HTTP SOCKS5 系统 FlClash")
        self.proxy_mode.setMinimumWidth(164)
        panel.row(network, "新任务网络", "仅影响之后添加的任务", self.e_proxy, self.proxy_mode)
        network.addWidget(self.route_note)
        network.addSpacing(14)
        network.addWidget(self.proxy_warning)
        network.addSpacing(6)
        parallel = panel.group(1, "并发下载", "线程 分段 速度")
        self.sp_conns = QSpinBox()
        self.sp_tasks = QSpinBox()
        self.sp_limit = QSpinBox()
        self.sp_task_limit = QSpinBox()
        self.sp_conns.setToolTip("每个任务的并发上限。实际连接数由下载引擎动态调整。")
        for label, detail, w, minimum, maximum, value in (
            ("连接上限", "每个任务的最大连接数，下载时动态调整", self.sp_conns, 1, 32, 32),
            ("同时任务", "达到上限后，其他任务进入队列等待", self.sp_tasks, 1, 20, 5),
            ("全局限速", "所有下载任务共用的速度上限", self.sp_limit, 0, 10_000_000, 0),
            ("单任务限速", "分别限制每个新任务的下载速度", self.sp_task_limit, 0, 10_000_000, 0),
        ):
            w.setRange(minimum, maximum)
            w.setValue(value)
            if minimum == 0:
                w.setSpecialValueText("不限速")
                w.setSuffix(" KB/s")
            w.setButtonSymbols(QSpinBox.NoButtons)
            w.setAlignment(Qt.AlignCenter)
            w.setAccessibleName(label)
            group = QWidget()
            group.setFixedWidth(206)
            controls = QHBoxLayout(group)
            controls.setContentsMargins(0, 0, 0, 0)
            controls.setSpacing(4)
            for symbol, handler in (("−", w.stepDown), ("+", w.stepUp)):
                step = QPushButton(symbol)
                step.setObjectName("step")
                step.setFixedSize(28, 34)
                step.setAccessibleName(label + symbol)
                step.setAutoRepeat(True)
                step.setAutoDefault(False)
                step.clicked.connect(handler)
                controls.addWidget(step)
                if symbol == "−":
                    controls.addWidget(w, 1)
            if w is self.sp_limit:
                parallel = panel.group(1, "带宽限制", "限速 速度 KB/s")
            panel.row(parallel, label, detail, group)
        self.sp_limit.valueChanged.connect(self._on_limit_changed)
        request = panel.group(2, "新任务请求头", "Header")
        self.e_cookie, self.e_referer, self.e_ua, self.e_headers, self.e_checksum = (
            QLineEdit() for _ in range(5)
        )
        self.e_cookie.setEchoMode(QLineEdit.Password)
        self.e_headers.setEchoMode(QLineEdit.PasswordEchoOnEdit)
        for title, edit, tip in (
            ("Cookie", self.e_cookie, "可选"),
            ("Referer", self.e_referer, "来源页面地址"),
            ("User-Agent", self.e_ua, "可选"),
            ("其他请求头", self.e_headers, "Key: Value"),
            ("文件校验", self.e_checksum, "SHA-256 或 MD5 校验值"),
        ):
            if edit is self.e_checksum:
                request.addWidget(self._label("请求头随任务明文保存在本机队列中，请谨慎填写。", "muted"))
                request.addSpacing(12)
                request = panel.group(2, "完整性", "SHA-256 MD5 哈希")
            edit.setPlaceholderText(tip)
            panel.row(request, title, "", edit)
        panel.select(0)

    def selected_proxy(self):
        return routes.selection(self.proxy_mode.currentData(), self.e_proxy.text())

    def _mode_changed(self):
        mode = self.proxy_mode.currentData()
        manual = mode in ("http", "socks5")
        self.e_proxy.setVisible(manual)
        self.proxy_warning.setVisible(manual)
        address = self.e_proxy.text().strip()
        self.prefs.setValue("network/mode", mode)
        self.e_proxy.setEchoMode(QLineEdit.PasswordEchoOnEdit if "@" in address else QLineEdit.Normal)
        try:
            valid = routes.parse(address).auth is None
        except routes.ConfigurationError:
            valid = False
        self.prefs.setValue("network/address", address if valid else "")
        self._network_preview()
        if hasattr(self, "bottom_note"):
            self.update_path()

    def _network_tick(self):
        if self.route_note.isVisible() and not self.isMinimized():
            self._network_preview()
        waiting = [
            it for it in self.items if it.proxy == routes.SYSTEM and it.status == "等待代理" and it.retry_at
        ]
        if not waiting:
            self._waiting_settings = None
            return
        try:
            current = routes.windows_settings()
        except routes.Unavailable:
            current = False
        previous, self._waiting_settings = self._waiting_settings, current
        # 仅唤醒等待系统代理的任务，保留手动暂停和其他任务各自的退避时间。
        if current and previous is not None and current != previous:
            for it in waiting:
                it.retry_at = time.time()
            self.recover_due()

    def _network_preview(self):
        if not self.options.isVisible() and hasattr(self, "bottom_note"):
            return
        try:
            value = self.selected_proxy()
            if value is None:
                text = "直接连接下载站点，不使用代理。"
            elif value == routes.SYSTEM:
                try:
                    settings = routes.windows_settings()
                    text = (
                        "Windows  ·  " + settings.servers
                        if "@" not in settings.servers
                        else "Windows  ·  已配置代理"
                    )
                except routes.Unavailable as e:
                    text = str(e)
                text += "\n跟随系统端口变化。代理不可用时保留进度，禁止直连。"
            else:
                text = routes.describe(value, "") + "  ·  仅使用此代理，失败时禁止直连。"
        except routes.ConfigurationError as e:
            text = str(e)
        self.route_note.setText(text)

    def show_options(self):
        QTimer.singleShot(0, self._network_preview)
        self.options.exec()
        self.update_path()
        if any(t.atask is not None for t in self.items):
            self._schedule()

    def show_logs(self):
        self.logs.show()
        self.logs.raise_()

    def update_path(self):
        path = self.e_dir.text().strip() or str(self.download_dir)
        elided = self.btn_open.fontMetrics().elidedText(path, Qt.ElideMiddle, min(380, self.width() // 3))
        self.btn_open.setText("  " + elided)
        self.btn_open.setToolTip("打开保存目录\n" + path)
        self.bottom_note.setText(
            f"新任务 · {self.proxy_mode.currentText()}    /    最多 {self.sp_conns.value()} 路    /    同时 {self.sp_tasks.value()} 个任务"
        )

    def eventFilter(self, obj, event):
        if event.type() == QEvent.Resize and hasattr(self, "empty") and obj == self.table.viewport():
            self.empty.setGeometry(obj.rect())
        return super().eventFilter(obj, event)

    def dragEnterEvent(self, event):
        if event.mimeData().text().strip().startswith(("http://", "https://")):
            event.acceptProposedAction()

    def dropEvent(self, event):
        text = event.mimeData().text()
        if len(batch.LINK.findall(text)) > 1:
            self.open_batch(text)
            event.acceptProposedAction()
            return
        url = text.strip()
        if url.startswith(("http://", "https://")):
            self.e_url.setText(url)
            self.do_add()
            event.acceptProposedAction()

    def select_view(self, index):
        self.section = index
        self.heading.setText(self.views[index][0])
        for i, b in enumerate(self.nav):
            b.setChecked(i == index)
            b.setIcon(QIcon(self.icon_pix(self.views[i][1], "accent" if i == index else "muted")))
        self.filter_all()

    def _row_item(self, row):
        if row < len(self.items):
            return self.items[row]
        return self.edge_rows[row - len(self.items)]

    def _show_edge(self, ticket, record):
        item = Item(url=record["url"], dest=Path(record["dest"]), ticket=ticket,
                    conns=record["conns"], proxy=routes.from_record(record),
                    limit_kb=record["limit_kb"], total=record["expected"]["size"], status="准备",
                    media_note="Edge 正在等待交接，校验通过后保存文件。")
        self.edge_rows.append(item)
        row = len(self.items) + len(self.edge_rows) - 1
        self.table.insertRow(row)
        self._refresh_row(row)
        self.summary()
        if not self.table.isRowHidden(row) and not self.table.selectedItems():
            self.table.scrollToItem(self.table.item(row, 0))

    def _finish_edge(self, ticket, committed=None):
        # The completed item has already been saved. Reuse its visible cells
        # when possible, including the usual case of one active handoff.
        index = next((i for i, it in enumerate(self.edge_rows) if it.ticket == ticket), None)
        row = len(self.items) - int(committed is not None)
        if index is not None:
            item = self.edge_rows.pop(index)
            item.speed, item.task = 0.0, None
            if committed is None:
                item.status, item.media_note = "已撤回", "交接未完成，请查看 Edge 下载列表。"
                self.table.removeRow(row + index)
                self.summary()
                return
            item.dest, item.status, item.done = committed.dest, committed.status, committed.done
            item.media_note = ""
            self.items[row] = item
            if index:
                self.table.removeRow(row + index)
        if committed is not None:
            if index != 0:
                self.table.insertRow(row)
            self._refresh_row(row)
            self.summary()

    def filter_row(self, row):
        it = self._row_item(row)
        group = self.views[self.section][2]
        category = self.type_filter.currentData()
        hide = bool(
            (group and it.status not in group)
            or (category and _category(it.dest.name) != category)
            or self.search.text().strip().casefold() not in it.dest.name.casefold()
        )
        if self.table.isRowHidden(row) != hide:
            self.table.setRowHidden(row, hide)

    def filter_all(self):
        self.table.clearSelection()
        for row in range(len(self.items) + len(self.edge_rows)):
            self.filter_row(row)
        self.update_buttons()
        self.summary()

    def _queue_visual_sort(self, *_):
        if not self._closing and self.task_sort.currentData() != "queue" and not self._visual_sort_timer.isActive():
            self._visual_sort_timer.start()

    def _apply_visual_order(self, *_):
        self._visual_sort_timer.stop()
        displayed = self.items + self.edge_rows
        if self.table.rowCount() != len(displayed):
            return
        mode = self.task_sort.currentData()
        desired = list(range(len(displayed)))
        if mode == "recent":
            desired.reverse()
        elif mode in ("name-asc", "name-desc"):
            desired.sort(key=lambda r: displayed[r].dest.name.casefold(), reverse=(mode == "name-desc"))
        elif mode in ("size-asc", "size-desc"):
            sign = 1 if mode == "size-asc" else -1
            desired.sort(
                key=lambda r: (
                    not (displayed[r].total or displayed[r].status == "完成"),
                    sign * displayed[r].total,
                )
            )
        # Table rows equal queue indexes throughout download, recovery and remove paths.
        # Moving vertical header sections preserves these logical row indexes.
        header = self.table.verticalHeader()
        if all(header.logicalIndex(pos) == row for pos, row in enumerate(desired)):
            return
        updates = self.table.updatesEnabled()
        self.table.setUpdatesEnabled(False)
        try:
            for pos, row in enumerate(desired):
                current = header.visualIndex(row)
                if current != pos:
                    header.moveSection(current, pos)
        finally:
            self.table.setUpdatesEnabled(updates)

    def _save_if_active(self):
        if any(it.atask is not None for it in self.items):
            self._save_queue()

    def _sample_if_active(self):
        if self.edge_rows or any(it.atask is not None for it in self.items):
            self._last_activity = time.monotonic()
        elif time.monotonic() - getattr(self, "_last_activity", 0) > 61:
            return
        if self.isMinimized() or not self.isVisible():
            self.graph.sample_tasks(it.task for it in self.items + self.edge_rows
                                    if it.task and it.status in ("准备", "下载中"))
            return
        self.summary(True)

    def summary(self, tick=False):
        displayed = self.items + self.edge_rows
        counts = Counter(it.status for it in displayed)
        live = [it for it in displayed if it.status in ("准备", "下载中")]
        for i, (_, _, states) in enumerate(self.views):
            n = len(displayed) if not i else sum(counts[s] for s in states)
            self.badges[i].setText(str(n))
        self.tasks_label.setText(str(len(live)))
        self.done_label.setText(str(counts["完成"]))
        self.conn_label.setText(str(sum(x.task.connections for x in live if x.task)))
        if tick:
            self._live_speed = self.graph.sample_tasks(it.task for it in live if it.task is not None)
        if not live:
            self._live_speed = None
        value, unit = fmt_speed(self._live_speed).split() if self._live_speed is not None else ("—", "KB/s")
        self.speed_label.setText(value)
        self.unit_label.setText(unit)
        peak = max(self.graph.values)
        self.peak_label.setText("峰值   " + (fmt_speed(peak) if peak else "—"))
        row_count = self.table.rowCount()
        visible = sum(not self.table.isRowHidden(i) for i in range(row_count))
        show = visible == 0
        count_text = f"{visible} / {row_count} 项" if visible != row_count else f"{visible} 项"
        if self.visible_tasks.text() != count_text:
            self.visible_tasks.setText(count_text)
        self.empty.setVisible(show)
        if show:
            if self.search.text().strip():
                self.empty_text.setText("没有匹配的文件")
                self.empty_hint.setText("换个关键词，或清空搜索框")
            elif self.type_filter.currentData():
                self.empty_text.setText("此文件类型暂无任务")
                self.empty_hint.setText("选择「全部类型」查看当前状态下的任务")
            elif self.section:
                self.empty_text.setText("这一分类暂无任务")
                self.empty_hint.setText("点击左侧「全部任务」查看完整列表")
            else:
                self.empty_text.setText("还没有下载任务")
                self.empty_hint.setText("粘贴链接或拖到这里，即可开始下载")
        self.btn_start.setEnabled(any(it.status in ("排队", "已暂停", "失败") + recovery.WAITING for it in self.items))
        self.btn_pause.setEnabled(
            any(it.status in recovery.ACTIVE + recovery.WAITING + ("排队",) for it in self.items)
        )
        self.update_buttons()

    @staticmethod
    def _suspended(it):
        return bool(it.media and it.task and it.task.paused and it.atask is not None and it.status in ("排队","已暂停") and not it.delete_on_cancel)

    def update_buttons(self):
        rows = self._selected_rows()
        selected = [self.items[r] for r in rows if r < len(self.items)]
        active = any(it.status in recovery.ACTIVE + recovery.WAITING + ("排队",) and not (it.media and it.status=="校验中") for it in selected)
        self.btn_resume.setText("暂停" if active else "继续")
        self.btn_resume.setAccessibleName("暂停所选任务" if active else "继续所选任务")
        self.btn_resume.setIcon(QIcon(self.icon_pix("pause" if active else "play")))
        self.btn_resume.setToolTip(self.btn_resume.accessibleName())
        self.btn_resume.setEnabled(
            active or any(it.status == "已暂停" and (it.atask is None or self._suspended(it)) for it in selected)
        )
        self.btn_retry.setEnabled(
            any(it.status in recovery.ISSUES + recovery.WAITING and it.atask is None for it in selected)
        )
        count = len(self._selected_rows(include_edge=True))
        self.btn_more.setEnabled(count == 1 and bool(self._one_stopped()))
        self.btn_more.setToolTip(
            "更新地址、核实文件、更改代理或保存位置"
            if self.btn_more.isEnabled()
            else "请选择一项已停止的未完成任务"
        )
        self.btn_cancel.setEnabled(any(it.status not in ("完成", "已取消") for it in selected))
        self.btn_remove.setEnabled(bool(selected))
        self.btn_detail.setEnabled(count == 1)
        self.btn_open_task.setEnabled(count == 1)
        self.action_pages.setCurrentIndex(int(count > 0))
        if count:
            edge_count = count - len(rows)
            message = f"已选 {count} 项"
            if edge_count and count > 1:
                message += f" · {edge_count} 项由 Edge 管理"
            self.selection_label.setText(message)
        for button in self.selection_actions:
            button.setVisible(count > 0 and button.isEnabled())

    def toggle_selected(self):
        indices = self._selected_rows()
        if any(self.items[r].status in recovery.ACTIVE + recovery.WAITING + ("排队",) for r in indices):
            self._pause_rows(indices)
        else:
            for r in indices:
                it = self.items[r]
                if it.status == "已暂停" and (it.atask is None or self._suspended(it)):
                    it.status = "排队"
                    it.attempt = 0
                    if it.atask is None:
                        it.task = None
                    self._refresh_row(r)
        self._schedule()
        self._save_queue()

    def confirm_cancel(self):
        if (
            self._selected_rows()
            and QMessageBox.question(
                self,
                "取消下载",
                "取消选中的下载并删除对应的临时文件？已完成的文件会保留。",
                QMessageBox.Yes | QMessageBox.No,
                QMessageBox.No,
            )
            == QMessageBox.Yes
        ):
            self.do_cancel_selected()

    def confirm_remove(self):
        if (
            self._selected_rows()
            and QMessageBox.question(
                self,
                "移除任务",
                "从列表移除所选任务？未完成的临时文件会删除，已下载的文件会保留。",
                QMessageBox.Yes | QMessageBox.No,
                QMessageBox.No,
            )
            == QMessageBox.Yes
        ):
            self.do_remove()

    def context_menu(self, point):
        if not self.table.indexAt(point).isValid():
            return
        menu = QMenu(self)
        for button in (
            self.btn_resume,
            self.btn_retry,
            self.btn_detail,
            self.btn_open_task,
            self.btn_cancel,
            self.btn_remove,
        ):
            action = menu.addAction(button.icon(), button.text())
            action.setEnabled(button.isEnabled())
            action.triggered.connect(button.click)
        menu.addSeparator()
        self.add_recovery_actions(menu)
        menu.exec(self.table.viewport().mapToGlobal(point))
        menu.deleteLater()

    def replace_proxy(self):
        it = self._one_stopped()
        if not it:
            return
        try:
            value = self.selected_proxy()
            if value is None:
                raise routes.ConfigurationError(
                    "请先在下载设置选择系统或手动代理。此操作不会将任务改为直连。"
                )
        except routes.ConfigurationError as e:
            QMessageBox.warning(self, "代理未更改", str(e))
            return
        question = (
            f"将所选任务改用 {routes.describe(value, it.url)}？\n任务会暂停，点击继续时重新核实断点。"
        )
        if (
            QMessageBox.question(self, "更改任务代理", question) != QMessageBox.Yes
            or self._one_stopped() is not it
        ):
            return
        old = it.proxy, it.status, it.error, it.task, it.attempt, it.retry_at
        it.proxy, it.status, it.error, it.task, it.attempt, it.retry_at = value, "已暂停", "", None, 0, 0
        if not self._save_queue():
            it.proxy, it.status, it.error, it.task, it.attempt, it.retry_at = old
            QMessageBox.warning(self, "代理未更改", "队列写入失败")
        self._refresh_row(self.items.index(it))
        self.summary()

    def add_recovery_actions(self, menu):
        for label, func in (
            ("更新下载地址", self.change_link),
            ("检查文件一致性", self.check_item),
            ("更改保存位置", self.change_folder),
            ("应用下载设置中的代理…", self.replace_proxy),
        ):
            action = menu.addAction(label)
            stopped = self._one_stopped()
            action.setEnabled(bool(stopped and (not stopped.media or func==self.replace_proxy)))
            action.triggered.connect(func)

    def more_actions(self):
        menu = QMenu(self)
        self.add_recovery_actions(menu)
        menu.exec(self.btn_more.mapToGlobal(self.btn_more.rect().bottomLeft()))
        menu.deleteLater()

    def show_selected(self):
        rows = self._selected_rows(include_edge=True)
        if rows:
            self.do_detail(rows[0], 0)

    # ---------- queue persistence ----------
    def _queue_file(self) -> Path:
        return api_config_path().with_name("queue.json")

    def _load_queue(self) -> None:
        p = self._queue_file()
        try:
            data, fallback = recovery.read_record(p, "items")
            if not data:
                return
            if fallback:
                self._log("已使用上一次有效队列备份，等待手动确认后继续")
        except (OSError, recovery.PreserveError) as exc:
            self._queue_read_error = True
            self._log(f"原队列已保留，尝试读取 queue-recovery.json。{exc}")
            try:
                data, _ = recovery.read_record(p.with_name("queue-recovery.json"), "items")
            except (OSError, recovery.PreserveError):
                return
            if not data:
                return
            fallback = True
        for rec in data.get("items", []):
            try:
                status = rec.get("status", "已暂停")
                interrupted = status in recovery.ACTIVE + recovery.WAITING + ("排队",)
                if interrupted or rec.get("resume_on_open"):
                    allow = self.policy.auto_crash if interrupted else self.policy.auto_open
                    status = "排队" if allow and not fallback else "已暂停"
                item = Item(
                    url=rec["url"],
                    dest=Path(rec["dest"]),
                    conns=int(rec.get("conns", 32)),
                    proxy=routes.from_record(rec),
                    headers=dict(rec.get("headers") or {}),
                    checksum=rec.get("checksum", ""),
                    limit_kb=int(rec.get("limit_kb", 0)),
                    status=status,
                    error=rec.get("error", ""),
                    ticket=rec.get("ticket", ""),
                    media=rec.get("media", ""),
                    preferred_quality=rec.get("preferred_quality", ""),
                )
                if item.media:
                    if item.media not in ("bili","mp4","mpd","m3u8") or media.classify(item.url,item.media)[1]!=item.media:
                        raise ValueError("视频类型与网址不匹配")
                self._restore_progress(item)
                if interrupted and item.dest.exists() and not recovery.sidecars(item.dest)[0].exists():
                    item.status = "需要处理"
                    item.error = "同名文件已存在，请先确认它是否已下载完成。"
                if item.proxy and not self.policy.proxy and rec.get("status") == "等待代理":
                    item.status = "已暂停"
                if item.status == "排队" and rec.get("status") in recovery.WAITING:
                    resume_at = float(rec.get("retry_at", 0))
                    if resume_at > time.time():
                        item.status = rec["status"]
                        item.retry_at = resume_at
                        item.attempt = int(rec.get("attempt", 0))
                self.items.append(item)
                self.table.insertRow(len(self.items) - 1)
                self._refresh_row(len(self.items) - 1)
            except (AttributeError, KeyError, TypeError, ValueError, OSError):
                self._queue_read_error = True
                self._log("发现无法加载的记录，保留原文件，本次队列另存为 queue-recovery.json。")

    def _restore_progress(self, item: Item) -> None:
        try:
            state = item.dest.with_name(item.dest.name + ".idmstate")
            part = item.dest.with_name(item.dest.name + ".part")
            if item.status == "完成" and item.dest.is_file():
                item.done = item.total = item.dest.stat().st_size
            elif item.media:
                return
            elif state.exists() or recovery.backup(state).exists():
                data, _ = recovery.read_record(state)
                item.total = data["size"]
                item.done = sum(b - a + 1 for a, b in data["done"])
                if not part.is_file():
                    item.done = 0
                    item.status = "断点异常"
                    item.error = "临时文件已丢失，请检查保存位置"
            elif part.exists():
                item.status = "断点异常"
                item.error = "缺少分段记录，保留原临时文件"
        except (OSError, recovery.PreserveError) as exc:
            item.status = "断点异常"
            item.error = str(exc)

    def _save_queue(self) -> bool:
        try:
            p = self._queue_file()
            if self._queue_read_error:
                p = p.with_name("queue-recovery.json")
            p.parent.mkdir(parents=True, exist_ok=True)
            items = []
            for it in self.items:
                items.append(
                    {
                        "url": it.url,
                        "media": it.media,
                        "preferred_quality": it.preferred_quality,
                        "ticket": it.ticket,
                        "dest": str(it.dest),
                        "conns": it.conns,
                        "proxy": it.proxy,
                        "proxy_mode": routes.mode_of(it.proxy),
                        "headers": it.headers,
                        "checksum": it.checksum,
                        "limit_kb": it.limit_kb,
                        "status": it.status,
                        "resume_on_open": it.resume_on_open and it.status == "已暂停",
                        "attempt": it.attempt,
                        "retry_at": it.retry_at if it.status in recovery.WAITING else 0,
                        "error": it.error,
                    }
                )
            if items == self._saved:
                return True
            recovery.store(p, {"items": items}, "items", self.policy.backup)
            self._saved = items
            return True
        except (OSError, TypeError, ValueError) as exc:
            self._log(f"保存队列失败：{exc}")
            return False

    # ---------- helpers ----------
    def _log(self, text: str) -> None:
        self.log.appendPlainText(f"[{time.strftime('%H:%M:%S')}] {text}")

    def _unique_for_items(self, dest: Path) -> Path:
        def used(cand: Path) -> bool:
            if (
                cand.exists()
                or cand.with_name(cand.name + ".part").exists()
                or cand.with_name(cand.name + ".idmstate").exists()
                or cand.with_name(cand.name + ".idmstate.bak").exists()
            ):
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
        if row < 0 or row >= len(self.items) + len(self.edge_rows):
            return
        it = self._row_item(row)
        pending = row >= len(self.items)
        if not pending and it.task is not None and it.task.dest != it.dest:
            it.dest = it.task.dest
        name = it.dest.name
        eta = (it.total - it.done) / it.speed if it.speed and it.total > it.done else 0
        vals = (
            name,
            fmt_bytes(it.total) if it.total or it.status == "完成" else (fmt_bytes(it.done)+" 已收" if it.media and it.done else "—"),
            "—",
            fmt_speed(it.speed) if it.status == "下载中" else "—",
            (
                f"{max(0, int(it.retry_at - time.time() + 0.99))}s 后重试"
                if it.retry_at and it.status in recovery.WAITING
                else (fmt_eta(eta) if eta else "—")
            ),
            ("待选画质" if self.quality_picker.waiting(it) and it.status in recovery.ACTIVE else
             {"准备":"解析中","校验中":"合并校验" if it.media!="mp4" else "校验中"}.get(it.status,it.status)
             if it.media else it.status),
        )
        for c, v in enumerate(vals):
            cell = self.table.item(row, c)
            if cell is None:
                cell = QTableWidgetItem(v)
                self.table.setItem(row, c, cell)
            elif cell.text() != v:
                cell.setText(v)
            if c == 0:
                cell.setData(Qt.UserRole, _category(name))
                cell.setToolTip(str(it.dest))
            elif c == 2:
                cell.setData(
                    Qt.UserRole, 1.0 if it.status == "完成" else (it.fraction if it.media else (it.done / it.total if it.total else None))
                )
                cell.setToolTip((it.media_note+" · " if it.media_note else "") + fmt_bytes(it.done) + " / " + (fmt_bytes(it.total) if it.total else "未知"))
            elif c in (1, 3, 4):
                cell.setToolTip(v)
            elif c == 5:
                cell.setToolTip(routes.MODES[routes.mode_of(it.proxy)] + "\n" + (it.media_note if pending else it.error or it.status))
        self.filter_row(row)
        self._queue_visual_sort()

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
        rows = self._selected_rows(include_edge=True)
        if not rows:
            self.do_open_dir()
            return
        it = self._row_item(rows[0])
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
        if len(batch.LINK.findall(text)) > 1:
            self.open_batch(text)
        elif text.lower().startswith(("http","bv","av")):
            self.e_url.setText(text)
            self.do_add()
        else:
            QMessageBox.information(self, "提示", "剪贴板里没有 http 链接")

    def open_batch(self, text="", from_page=False):
        if self.batch_dialog is not None and self.batch_dialog.isVisible():
            self.batch_dialog.raise_()
            if from_page:
                raise ValueError("请先完成当前批次")
            return self.batch_dialog
        dlg = batch.BatchDialog(self, text, _category, from_page)
        self.batch_dialog = dlg
        dlg.finished.connect(lambda: setattr(self, "batch_dialog", None))
        if not from_page and text == self.e_url.text():
            dlg.accepted.connect(self.e_url.clear)
        dlg.finished.connect(dlg.deleteLater)
        dlg.open()
        return dlg

    def _incoming(self, url, proxy, hint=""):
        url, kind = media.classify(url,hint)
        name = media.filename(url) if kind else batch.filename(url)
        base = Path(self.e_dir.text().strip() or str(self.download_dir))
        if self.cb_cat.isChecked():
            base = base / _category(name)
        return Item(
            url=url,
            dest=self._unique_for_items(base / name),
            media=kind,
            conns=self.sp_conns.value(),
            proxy=proxy,
            limit_kb=self.sp_task_limit.value(),
        )

    def _existing(self):
        return {batch.key(it.url) for it in self.items + self.edge_rows if it.status not in ("完成", "已取消")}

    def enqueue_batch(self, urls):
        proxy = self.selected_proxy()
        existing = self._existing()
        before = len(self.items)
        try:
            for raw in urls:
                url = media.page_url(raw) or batch.canonical(raw)
                if url not in existing:
                    self.items.append(self._incoming(url, proxy))
                    existing.add(url)
            added = len(self.items) - before
            if added and not self._save_queue():
                raise OSError("无法保存队列，本批没有启动")
        except Exception:
            del self.items[before:]
            raise
        if added:
            for i in range(before, len(self.items)):
                self.table.insertRow(i)
                self._refresh_row(i)
            self.search.clear()
            self.select_view(0)
            self._schedule()
        return added, len(urls) - added

    def _external_add(self, payload: dict) -> dict:
        """由本地 API 的后台线程调用；转到 Qt 主线程并等待结果。"""
        fut: Future = Future()
        if payload.get("_operation") == "prepare":
            deadline = handoff.prepare_deadline(payload)
            self.bridge.external_added.emit({**payload, "_prepare_deadline": deadline}, fut)
            try:
                return fut.result(timeout=max(0, deadline - time.monotonic() + handoff.REPLY_GRACE))
            except TimeoutError:
                fut.cancel()
                return {"ok": False, "error": "handoff preflight timed out", "status_code": 408}
        self.bridge.external_added.emit(payload, fut)
        return fut.result(timeout=10)

    def _external_qualities(self, url, kind):
        fut = Future()
        self.bridge.probe_requested.emit(url, kind, fut)
        try:
            job = fut.result(timeout=2)
        except TimeoutError:
            fut.cancel()
            raise
        try:
            return job.result(timeout=11)
        except TimeoutError:
            job.cancel()
            raise

    def _on_probe_request(self, url, kind, fut):
        if not fut.set_running_or_notify_cancel():
            return
        try:
            if self._closing:
                raise RuntimeError("desktop closing")
            fut.set_result(self.runner.submit(media.probe_qualities(url, kind, self.selected_proxy())))
        except Exception as exc:
            fut.set_exception(exc)

    def _external_video(self, url: str, request_id: str, kind: str, quality="", selection=None) -> tuple[int, dict]:
        # The HTTP thread never touches Qt widgets or performs network downloads.
        if self._closing:
            return 503, {"error": "desktop-closing"}
        fut: Future = Future()
        self.bridge.video_requested.emit(url, kind, quality, selection, fut)
        try:
            return fut.result(timeout=2)
        except TimeoutError:
            if fut.cancel():
                return 504, {"error": "video-queue-timeout"}
            # Running on the GUI thread already; a result can still arrive after a slow wake.
            try:
                return fut.result(timeout=0.5)
            except TimeoutError:
                return 504, {"error": "video-queue-timeout"}

    def _on_video_request(self, url, kind, quality, selection, fut: Future) -> None:
        if not fut.set_running_or_notify_cancel():
            return
        if self._closing:
            fut.set_result((503, {"error": "desktop-closing"}))
            return
        try:
            item = self._incoming(url, self.selected_proxy(), kind)
            item.preferred_quality = quality
            item.bili_selection = selection
            _, duplicate = self._enqueue(item)
            fut.set_result((202, {"accepted": True, "duplicate": duplicate}))
        except Exception:
            fut.set_result((500, {"error": "video-queue-failed"}))

    def _enqueue(self, item):
        for row, old in enumerate(self.items + self.edge_rows):
            if (batch.key(old.url)==batch.key(item.url) and old.preferred_quality == item.preferred_quality
                    and old.status in recovery.ACTIVE + recovery.WAITING + ("排队","已暂停")):
                return row + 1, True
        self.items.append(item)
        if not self._save_queue():
            self.items.pop()
            raise OSError("队列写入失败")
        row = len(self.items)-1
        self.table.insertRow(row)
        self._refresh_row(row)
        self._log(f"添加：{item.dest.name}")
        self._schedule()
        return row + 1, False

    def _on_handoff_preflight(self, request, failure) -> None:
        self.handoff_gate.finish(request, failure)

    def _on_external_add(self, payload: dict, fut: Future) -> None:
        if fut.done() or self._closing:
            return
        try:
            if payload.get("_operation") == "prepare":
                deadline = payload.get("_prepare_deadline")
                if deadline is None:
                    deadline = handoff.prepare_deadline(payload)
                self.handoff_gate.begin(payload, fut, deadline)
                return
            if payload.get("_operation") in ("start", "discard", "stage", "status"):
                fut.set_result(handoff.receive(self, payload, Item))
                return
            if payload.get("_operation") == "batch":
                dlg = self.open_batch("\n".join(payload["urls"]), True)
                fut.set_result({"ok": True, "status": "review", "count": len(dlg.urls)})
                return
            url = str(payload.get("url") or "").strip()
            if not (url.startswith("http://") or url.startswith("https://")):
                fut.set_result({"ok": False, "error": "only http/https allowed", "status_code": 400})
                return
            item = self._incoming(url, self.selected_proxy())
            if not item.media:
                item.headers = self._parse_headers()
                page_url = payload.get("page_url")
                if isinstance(page_url,str) and page_url.startswith(("http://","https://")):
                    item.headers["Referer"] = page_url
                user_agent = payload.get("user_agent")
                if isinstance(user_agent,str) and user_agent.strip():
                    item.headers["User-Agent"] = user_agent.strip()
                item.checksum = self.e_checksum.text().strip()
            index, duplicate = self._enqueue(item)
            fut.set_result({"ok": True, "id":index, "duplicate":duplicate, "status":"queued"})
        except ValueError as exc:
            fut.set_result({"ok": False, "error": str(exc), "status_code": 400})
        except Exception as exc:  # noqa: BLE001
            fut.set_result({"ok": False, "error": f"{type(exc).__name__}: {exc}", "status_code": 500})

    def do_browser_settings(self) -> None:
        dlg = QDialog(self)
        dlg.setWindowTitle("浏览器扩展（Edge）")
        dlg.resize(600, 380)
        layout = QVBoxLayout(dlg)
        layout.addWidget(
            QLabel("AeroGet 本地接收服务只在 AeroGet 运行时监听 127.0.0.1，不是独立后台服务。")
        )
        if self.api_server is not None and self.api_server.port:
            layout.addWidget(QLabel(f"状态：运行中，端口 {self.api_server.port}"))
        else:
            layout.addWidget(QLabel("状态：未启动（端口被占用或启动失败）"))
        layout.addWidget(QLabel(f"配置文件：{api_config_path()}"))

        row = QHBoxLayout()
        row.addWidget(QLabel("Token"))
        e_token = QLineEdit(self.api_token)
        e_token.setReadOnly(True)
        e_token.setEchoMode(QLineEdit.Password)
        row.addWidget(e_token, 1)
        btn_copy = QPushButton("复制 Token")

        def copy_token() -> None:
            QGuiApplication.clipboard().setText(self.api_token)
            self._log("已复制扩展 Token")

        btn_copy.clicked.connect(copy_token)
        row.addWidget(btn_copy)
        layout.addLayout(row)

        layout.addWidget(
            QLabel(
                "安装步骤：\n"
                "1. 在 Edge 打开 edge://extensions，开启“开发人员模式”\n"
                f"2. 点“加载已解压的扩展”，选择 {Path(__file__).resolve().parent / 'extension'} 文件夹\n"
                "3. 打开扩展选项，填入上面的端口和 Token，点“验证并保存配对”\n"
                "4. 右键选择「用 AeroGet 下载」，或点击扩展提取当前页链接。\n5. 自动接管请使用随包 1.3.0 扩展。FlClash 请开启系统代理后选择「跟随系统代理」。"
            )
        )
        layout.addStretch(1)
        btn_close = QPushButton("关闭")
        btn_close.clicked.connect(dlg.accept)
        layout.addWidget(btn_close, 0, Qt.AlignRight)
        dlg.exec()

    def do_add(self) -> None:
        url = self.e_url.text().strip()
        if len(batch.LINK.findall(url)) > 1:
            self.open_batch(url)
            return
        try:
            url = media.page_url(url) or batch.canonical(url)
            item = self._incoming(url,self.selected_proxy())
            if not item.media:
                item.headers = self._parse_headers()
                item.checksum = self.e_checksum.text().strip()
            index, _ = self._enqueue(item)
        except (ValueError, OSError, routes.ConfigurationError) as exc:
            QMessageBox.warning(self, "无法添加下载", str(exc))
            return
        self.e_url.clear()
        self.search.clear()
        self.type_filter.setCurrentIndex(0)
        self.select_view(0)
        self.table.selectRow(index-1)
        self.table.scrollToItem(self.table.item(index-1,0))

    def _running_desktop(self):
        return sum(1 for it in self.items if it.atask is not None and not self._suspended(it))

    def _schedule(self) -> None:
        if self._closing:
            return
        max_tasks = self.sp_tasks.value()
        running = self.handoff_gate.running_count() + self._running_desktop()
        for row, it in enumerate(self.items):
            if running >= max_tasks:
                break
            if it.status=="排队" and self._suspended(it):
                it.status="下载中"
                it.task.resume()
                self._refresh_row(row)
                running += 1
            elif it.status == "排队" and it.atask is None:
                self._start(row)
                running += 1
        self.summary()

    def _start(self, row: int) -> None:
        item = self.items[row]
        if item.atask is not None:
            return
        item.started = time.monotonic()
        item.done_at_start = item.done
        item.resume_on_open = False
        item.retry_at = 0
        item.status = "重试中" if item.attempt else "准备"
        item.error = ""
        item.speed = 0.0
        self._refresh_row(row)
        limiter = RateLimiter(item.limit_kb * 1024.0) if item.limit_kb > 0 else self.global_limiter

        def progress(done: int, total: int, speed: float) -> None:
            self.bridge.progress.emit(item, done, total, speed)

        def log_msg(msg: str) -> None:
            self.bridge.log.emit(f"[{item.dest.name}] {msg}")

        if item.media:
            item.done = item.total = 0
            item.fraction, item.media_note = 0.0, "正在解析视频"
            task = media.MediaTask(
                item, limiter,
                lambda *values: self.bridge.media_progress.emit(item, values),
                lambda labels: self.quality_picker.choose(item, labels),
            )
        else:
            task = Task(
                pool=self.lane_pool,
                fast_start=True,
                detect_media=media.detect if not item.ticket and not item.checksum else None,
                url=item.url,
                dest=item.dest,
                conns=item.conns,
                proxy=item.proxy,
                headers=item.headers,
                progress=progress,
                log=log_msg,
                checksum=item.checksum,
                limiter=limiter,
                retries=2 if self.policy.network and (not item.proxy or self.policy.proxy) else 1,
                policy=self.policy,
                budget=self.budget,
                phase=lambda status: self.bridge.phase.emit(item, status),
                renamed=lambda p: self.bridge.renamed.emit(item, str(p)),
            )
        item.task = task

        async def run() -> None:
            try:
                await task.run()
                if item.media and task.dest != item.dest:
                    self.bridge.renamed.emit(item,str(task.dest))
                self.bridge.state.emit(item, "完成", "")
                self.bridge.log.emit(f"完成：{task.dest}")
            except asyncio.CancelledError:
                if item.delete_on_cancel and not item.media:
                    try:
                        task.part_path.unlink(missing_ok=True)
                        task.state_path.unlink(missing_ok=True)
                        recovery.backup(task.state_path).unlink(missing_ok=True)
                    except Exception:  # noqa: BLE001
                        pass
                    self.bridge.state.emit(item, "已取消", "")
                elif item.status == "已暂停":
                    self.bridge.state.emit(item, "已暂停", "")
                else:
                    self.bridge.state.emit(item, "已取消", "")
            except Exception as e:  # noqa: BLE001
                self.bridge.failed.emit(item, e)

        self._save_queue()
        item.atask = self.runner.submit(run())

    def _on_media_progress(self, item, values):
        if item not in self.items or item.atask is None or item.status not in recovery.ACTIVE:
            return
        item.done,item.total,item.speed,item.fraction,item.media_note,final = values
        item.status = "校验中" if final else "下载中"
        self._refresh_row(self.items.index(item))

    def _on_failure(self, item, exc):
        if (isinstance(exc, media.DetectedManifest) and not self._closing and
                item.status in recovery.ACTIVE and item in self.items):
            try:
                replacement = self._incoming(item.url,item.proxy,str(exc))
                if not self.cb_cat.isChecked() or item.dest.parent.name != _category(item.dest.name):
                    replacement.dest = self._unique_for_items(item.dest.with_name(replacement.dest.name))
                item.media, item.dest = replacement.media, replacement.dest
                item.url = replacement.url
                item.task = item.atask = None
                item.status, item.headers = "排队", {}
                self._refresh_row(self.items.index(item))
                self._save_queue()
                self._schedule()
                return
            except ValueError as invalid:
                exc = invalid
        super()._on_failure(item,exc)

    def _on_progress(self, item: Item, done, total, speed: float) -> None:
        if item not in self.items:
            return
        row = self.items.index(item)
        it = item
        it.done = int(done)
        it.total = int(total)
        it.speed = float(speed)
        if it.status in ("准备", "下载中", "重试中") and it.done > 0:
            it.status = "下载中"
        self._refresh_row(row)

    def _on_state(self, item: Item, status: str, err: str) -> None:
        if item not in self.items:
            return
        row = self.items.index(item)
        it = item
        it.status = status
        it.error = err
        if status in ("完成", "已取消"):
            it.bili_selection = None
        if it.task is not None and it.task.size:
            it.total = it.task.size
            it.done = it.task.done_bytes
        if it.media and status!="完成":
            it.task = None
            it.media_note = ""
            it.fraction = it.done = it.total = 0
        if status == "已取消":
            it.done = it.total = 0
        elif status == "完成":
            it.done = it.total
            it.attempt = 0
        elif status in recovery.ISSUES + recovery.WAITING + ("已暂停",):
            self._restore_progress(it)
        if status not in recovery.WAITING:
            it.retry_at = 0
        it.atask = None
        # Checkpoints live on disk. Release block hashes and callback references.
        it.task = None
        it.speed = 0
        self._refresh_row(row)
        self._save_queue()
        self.handoff_gate.dispatch()
        self._schedule()

    def _on_renamed(self, item: Item, dest: str) -> None:
        if item not in self.items:
            return
        row = self.items.index(item)
        self.items[row].dest = Path(dest)
        self._refresh_row(row)
        self._log(f"文件名已更新：{Path(dest).name}")
        self._save_queue()

    def do_start_all(self) -> None:
        for row, it in enumerate(self.items):
            if it.status in ("排队", "已暂停", "失败") + recovery.WAITING and (it.atask is None or self._suspended(it)):
                it.status = "排队"
                it.error = ""
                if it.atask is None:
                    it.task = None
                it.delete_on_cancel = False
                it.attempt = 0
                it.retry_at = 0
                self._refresh_row(row)
        self._schedule()

    def do_pause_all(self) -> None:
        self._pause_rows(range(len(self.items)))

    def _pause_rows(self, rows):
        for row in rows:
            it = self.items[row]
            it.resume_on_open = False
            if it.media and it.atask is not None and it.status != "已取消":
                if it.status != "校验中":
                    it.task.pause()
                    it.status = "已暂停"
                    it.speed = 0.0
                    self._refresh_row(row)
            elif it.atask is not None and it.status != "已取消":
                it.status = "已暂停"
                if it.task is not None:
                    it.task.pause()
                it.atask.cancel()
                self._refresh_row(row)
            elif it.status in recovery.WAITING + ("排队",):
                it.retry_at = 0
                it.status = "已暂停"
                self._refresh_row(row)
        self._save_queue()
        self._schedule()

    def do_resume_all(self) -> None:
        for row, it in enumerate(self.items):
            if it.status in ("已暂停", "失败") + recovery.WAITING and (it.atask is None or self._suspended(it)):
                it.status = "排队"
                it.error = ""
                if it.atask is None:
                    it.task = None
                it.delete_on_cancel = False
                it.attempt = 0
                it.retry_at = 0
                self._refresh_row(row)
        self._schedule()

    def _selected_rows(self, *, include_edge=False) -> list[int]:
        return sorted(
            {
                idx.row()
                for idx in self.table.selectionModel().selectedRows()
                if not self.table.isRowHidden(idx.row()) and (include_edge or idx.row() < len(self.items))
            },
            reverse=True,
        )

    def do_cancel_selected(self) -> None:
        for row in self._selected_rows():
            it = self.items[row]
            if it.status == "完成":
                continue
            it.delete_on_cancel = True
            it.status = "已取消"
            it.done = it.total = 0
            if it.task is not None:
                it.task.pause()
            if it.atask is not None:
                it.atask.cancel()
            elif not it.media:
                try:
                    it.dest.with_name(it.dest.name + ".part").unlink(missing_ok=True)
                    it.dest.with_name(it.dest.name + ".idmstate").unlink(missing_ok=True)
                    it.dest.with_name(it.dest.name + ".idmstate.bak").unlink(missing_ok=True)
                except Exception:  # noqa: BLE001
                    pass
            self._refresh_row(row)
        self._save_queue()
        self.summary()

    def do_retry_selected(self) -> None:
        for row in self._selected_rows():
            it = self.items[row]
            if it.status in recovery.ISSUES + recovery.WAITING + ("已暂停",) and it.atask is None:
                it.status = "排队"
                it.error = ""
                if it.atask is None:
                    it.task = None
                it.delete_on_cancel = False
                it.attempt = 0
                it.retry_at = 0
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
            elif it.status != "完成" and not it.media:
                try:
                    it.dest.with_name(it.dest.name + ".part").unlink(missing_ok=True)
                    it.dest.with_name(it.dest.name + ".idmstate").unlink(missing_ok=True)
                    it.dest.with_name(it.dest.name + ".idmstate.bak").unlink(missing_ok=True)
                except Exception:  # noqa: BLE001
                    pass
            self.items.pop(row)
            self.table.removeRow(row)
        self._save_queue()
        self._schedule()

    def do_detail(self, row: int, _col: int):
        if not 0 <= row < len(self.items) + len(self.edge_rows):
            return
        it = self._row_item(row)
        dlg = QDialog(self)
        dlg.resize(610, 460)
        dlg.setWindowTitle("任务详情")
        box = QVBoxLayout(dlg)
        box.setContentsMargins(20, 18, 20, 18)
        box.setSpacing(10)
        name = self._label("", "strong")
        info = self._label("", "dim")
        info.setWordWrap(True)
        path = QLineEdit(str(it.dest))
        path.setReadOnly(True)
        url = QLineEdit(it.url)
        url.setReadOnly(True)
        message = self._label("", "dim")
        message.setWordWrap(True)
        message.setTextInteractionFlags(Qt.TextSelectableByMouse)
        for label in (name, info, message):
            label.setTextFormat(Qt.PlainText)
        for w in (name, info, path, url, message):
            box.addWidget(w)
        segments = SegmentPanel(dlg)
        box.addWidget(segments, 1)

        def refresh():
            name.setText(
                name.fontMetrics().elidedText(it.dest.name, Qt.ElideMiddle, max(450, dlg.width() - 40))
            )
            if str(it.dest) != path.text():
                path.setText(str(it.dest))
            active = it.task.connections if it.task else 0
            info.setText(
                f"{it.status}    {fmt_bytes(it.done)} / {fmt_bytes(it.total) if it.total else '未知'}"
                f"    {fmt_speed(it.speed)}    活动连接 {active} / {it.conns}"
            )
            message.setText(
                f"网络  {routes.describe(it.proxy, it.url)}     校验  {it.checksum or '未设置'}"
                + ("\n" + it.media_note if it.media_note else "")
                + ("\n" + it.error if it.error else "")
            )
            segments.setVisible(not it.media)
            segments.set_task(it.task)

        timer = QTimer(dlg)
        timer.timeout.connect(refresh)
        timer.start(500)
        refresh()
        dlg.exec()
        timer.stop()
        dlg.deleteLater()

    def closeEvent(self, event):
        self._timer.stop()
        self._pulse.stop()
        self._visual_sort_timer.stop()
        self.network_timer.stop()
        self._closing = True
        self.quality_picker.shutdown()
        self.handoff_gate.close()
        # Pause downloads before the HTTP listener's blocking shutdown.
        for it in self.items:
            it.resume_on_open = it.status in recovery.ACTIVE + recovery.WAITING + ("排队",)
            if it.resume_on_open:
                it.status = "已暂停"
                it.retry_at = 0
            if it.atask is not None:
                if it.task:
                    it.task.pause()
                if not it.delete_on_cancel:
                    it.status = "已暂停"
                it.atask.cancel()
        self._save_queue()
        if self.api_server is not None:
            self.api_server.stop()
        self.runner.stop()
        # 等待网络协程写完 .idmstate，再销毁 Qt 接收对象。
        self.runner.wait()
        QCoreApplication.sendPostedEvents(self, QEvent.MetaCall)
        for it in self.items:
            if it.task:
                it.dest = it.task.dest
        self._save_queue()
        super().closeEvent(event)


def main() -> int:
    if os.name == "nt":
        try:
            import ctypes

            ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("AeroGet.Independent.V120")
        except Exception:  # noqa: BLE001
            pass
    app = QApplication.instance() or QApplication([])
    app.setStyle("Fusion")
    app.setWindowIcon(QIcon(str(_ICON_PATH)))
    from .instance import ProfileLock
    guard=ProfileLock(api_config_path().parent)
    if not guard.acquire():
        return 0
    try:
        win = MainWindow()
        guard.attach(win)
        win.show()
        return app.exec()
    finally:
        guard.release()


if __name__ == "__main__":
    raise SystemExit(main())
