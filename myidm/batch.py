"""Desktop review shared by pasted links and the Edge action."""

from __future__ import annotations

import re
from urllib.parse import unquote, urlsplit, urlunsplit

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QAbstractItemView,
    QComboBox,
    QDialog,
    QHBoxLayout,
    QHeaderView,
    QMessageBox,
    QPlainTextEdit,
    QPushButton,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
)

from .core.dl import safe_filename

MAX_LINKS = 1000
LINK = re.compile(r"""https?://[^\s<>"，。；、]+""", re.I)


def canonical(url):
    """Preserve signed queries, path case and escapes. Fragments never reach HTTP."""
    if not isinstance(url, str) or len(url) > 16384 or any(c.isspace() or ord(c) < 32 for c in url):
        raise ValueError("链接格式不正确")
    from .core.bilibili import page_url
    page = page_url(url)
    if page:
        return page
    parts = urlsplit(url)
    if (
        parts.scheme not in ("http", "https")
        or not parts.hostname
        or parts.username is not None
        or "\\" in parts.netloc
    ):
        raise ValueError("仅支持无内嵌账号的 HTTP/HTTPS 链接")
    host = parts.hostname.encode("idna").decode("ascii").lower()
    if ":" in host:
        host = f"[{host}]"
    port = parts.port
    if port == 0:
        raise ValueError("无效端口")
    if port and port != (443 if parts.scheme == "https" else 80):
        host += f":{port}"
    return urlunsplit((parts.scheme, host, parts.path or "/", parts.query, ""))


def key(url):
    try:
        return canonical(url)
    except ValueError:
        return url


def filename(url):
    from .core.bilibili import page_url
    if page_url(url):
        from .media_ui import filename as media_filename
        return media_filename(url)
    return safe_filename(unquote(urlsplit(url).path.rsplit("/", 1)[-1]) or "download.bin")


def collect(text):
    urls = {}
    duplicates = invalid = 0
    for token in LINK.findall(text):
        try:
            url = canonical(token)
        except ValueError:
            invalid += 1
            continue
        if url in urls:
            duplicates += 1
        else:
            if len(urls) >= MAX_LINKS:
                raise ValueError(f"每批最多 {MAX_LINKS} 个不同链接，请分批添加")
            urls[url] = None
    return list(urls), duplicates, invalid


class BatchDialog(QDialog):
    def __init__(self, window, text, category, from_page=False):
        super().__init__(window)
        self.window = window
        self.category = category
        self.from_page = from_page
        self.setWindowTitle("AeroGet · 批量下载")
        self.resize(820, 585)
        self.setMinimumSize(650, 460)
        box = QVBoxLayout(self)
        box.setContentsMargins(22, 20, 22, 20)
        box.setSpacing(12)
        box.addWidget(window._label("从当前页面选择文件" if from_page else "批量下载", "title"))
        self.input = QPlainTextEdit()
        self.input.setPlaceholderText("在这里粘贴多个 HTTP / HTTPS 链接，每行一个或用空格分隔")
        self.input.setMaximumHeight(94)
        self.input.setPlainText(text)
        box.addWidget(self.input)
        row = QHBoxLayout()
        self.types = QComboBox()
        self.types.setMinimumWidth(136)
        row.addWidget(self.types)
        self.all_button = QPushButton("全选当前类型")
        self.none_button = QPushButton("清空选择")
        row.addWidget(self.all_button)
        row.addWidget(self.none_button)
        row.addStretch()
        self.stats = window._label("", "dim")
        row.addWidget(self.stats)
        box.addLayout(row)
        self.table = QTableWidget(0, 3)
        self.table.setHorizontalHeaderLabels(["文件名", "类型", "下载链接"])
        self.table.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.table.verticalHeader().hide()
        self.table.setShowGrid(False)
        self.table.verticalHeader().setDefaultSectionSize(36)
        self.table.setColumnWidth(0, 254)
        self.table.setColumnWidth(1, 86)
        self.table.horizontalHeader().setSectionResizeMode(2, QHeaderView.Stretch)
        box.addWidget(self.table, 1)
        self.note = window._label("", "muted")
        self.note.setWordWrap(True)
        box.addWidget(self.note)
        footer = QHBoxLayout()
        self.mode = window._label("", "dim")
        footer.addWidget(self.mode)
        footer.addStretch()
        close = QPushButton("取消")
        close.clicked.connect(self.reject)
        footer.addWidget(close)
        self.submit = QPushButton()
        self.submit.setObjectName("primary")
        footer.addWidget(self.submit)
        box.addLayout(footer)
        self.input.textChanged.connect(self.rebuild)
        self.table.itemChanged.connect(self.update_count)
        self.types.currentIndexChanged.connect(self.filter_rows)
        self.all_button.clicked.connect(lambda: self.mark(True))
        self.none_button.clicked.connect(lambda: self.mark(False))
        self.submit.clicked.connect(self.enqueue)
        self.rebuild()

    def rebuild(self):
        previous = {
            self.table.item(i, 2).text(): self.table.item(i, 0).checkState()
            for i in range(self.table.rowCount())
        }
        try:
            self.urls, self.duplicates, bad = collect(self.input.toPlainText())
            message = f"忽略 {bad} 条异常链接。 " if bad else ""
            message += "只加入当前筛选中已勾选的文件。重复任务会跳过。每批共用网络设置，不套用单文件校验值、Cookie 或自定义请求头。"
        except ValueError as e:
            self.urls, self.duplicates = [], 0
            message = str(e)
        self.note.setText(message)
        self.table.blockSignals(True)
        self.table.setRowCount(len(self.urls))
        categories = set()
        for i, url in enumerate(self.urls):
            name = filename(url)
            typ = self.category(name)
            categories.add(typ)
            for col, label in enumerate((name, typ, url)):
                item = QTableWidgetItem(label)
                item.setToolTip(label)
                if col == 0:
                    item.setCheckState(previous.get(url, Qt.Unchecked if self.from_page else Qt.Checked))
                self.table.setItem(i, col, item)
        self.table.blockSignals(False)
        current = self.types.currentText()
        self.types.blockSignals(True)
        self.types.clear()
        self.types.addItems(["全部类型"] + sorted(categories))
        self.types.setCurrentIndex(max(0, self.types.findText(current)))
        self.types.blockSignals(False)
        self.filter_rows()

    def filter_rows(self):
        for i in range(len(self.urls)):
            hide = (
                self.types.currentIndex() > 0 and self.table.item(i, 1).text() != self.types.currentText()
            )
            self.table.setRowHidden(i, hide)
        self.update_count()

    def mark(self, checked):
        self.table.blockSignals(True)
        for i in range(len(self.urls)):
            if not self.table.isRowHidden(i):
                self.table.item(i, 0).setCheckState(Qt.Checked if checked else Qt.Unchecked)
        self.table.blockSignals(False)
        self.update_count()

    def selected(self):
        return [
            url
            for i, url in enumerate(self.urls)
            if not self.table.isRowHidden(i) and self.table.item(i, 0).checkState() == Qt.Checked
        ]

    def update_count(self):
        count = len(self.selected())
        self.stats.setText(f"可选 {len(self.urls)}    重复 {self.duplicates}    已选 {count}")
        self.mode.setText(
            f"网络 · {self.window.proxy_mode.currentText()}     同时 {self.window.sp_tasks.value()} 个任务"
        )
        self.submit.setText(f"加入队列  ({count})")
        self.submit.setEnabled(count > 0)

    def enqueue(self):
        self.submit.setEnabled(False)
        try:
            added, skipped = self.window.enqueue_batch(self.selected())
        except (OSError, ValueError) as exc:
            QMessageBox.warning(self, "未加入队列", str(exc))
            self.update_count()
            return
        if not added:
            self.note.setText(f"所选 {skipped} 个链接均已在队列中。")
            self.update_count()
            return
        self.window._log(f"批量下载 · 新增 {added}，跳过已有任务 {skipped} 个")
        self.accept()
