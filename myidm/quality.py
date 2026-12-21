"""Serialize quality prompts on the Qt thread without blocking the download loop."""
import asyncio

from PySide6.QtCore import QObject, Qt, Signal, Slot
from PySide6.QtWidgets import (
    QApplication, QComboBox, QDialog, QHBoxLayout, QLabel, QPushButton, QVBoxLayout,
)


class QualityDialog(QDialog):
    def __init__(self, parent, item, labels):
        super().__init__(parent)
        self.setWindowTitle("AeroGet · 选择下载画质")
        self.setMinimumWidth(390)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(22, 18, 22, 18)
        layout.setSpacing(12)
        source = {"m3u8": "HLS", "mpd": "DASH", "bili": "哔哩哔哩"}[item.media]
        title = QLabel(f"{source}  ·  {len(labels)} 种画质")
        layout.addWidget(title)
        name = QLabel()
        name.setTextFormat(Qt.PlainText)
        name.setText(name.fontMetrics().elidedText(item.dest.name, Qt.ElideMiddle, 344))
        name.setToolTip(item.dest.name)
        layout.addWidget(name)
        self.options = QComboBox()
        self.options.setAccessibleName("下载画质")
        self.options.addItems(labels)
        self.options.setMinimumHeight(38)
        layout.addWidget(self.options)
        actions = QHBoxLayout()
        actions.addStretch()
        cancel = QPushButton("取消下载")
        cancel.setAutoDefault(False)
        cancel.clicked.connect(self.reject)
        actions.addWidget(cancel)
        self.download = QPushButton("开始下载")
        self.download.setObjectName("primary")
        self.download.setDefault(True)
        self.download.clicked.connect(self.accept)
        actions.addWidget(self.download)
        layout.addLayout(actions)
        self.options.setFocus()


class QualityPicker(QObject):
    requested = Signal(object, object, object)
    withdrawn = Signal(object)

    def __init__(self, window):
        super().__init__(window)
        self.window = window
        self.pending = {}
        self.dialog = None
        self.requested.connect(self._request)
        self.withdrawn.connect(self._remove)

    async def choose(self, item, labels):
        # The Future belongs exclusively to the runner thread. Never block Qt
        # on its result, including when shutting down or removing a queue row.
        reply = asyncio.get_running_loop().create_future()
        self.requested.emit(reply, item, labels)
        try:
            return await reply
        finally:
            self.withdrawn.emit(reply)

    def waiting(self, item):
        return any(owner is item for owner, _ in self.pending.values())

    @Slot(object, object, object)
    def _request(self, reply, item, labels):
        if self.window._closing or item not in self.window.items or item.delete_on_cancel:
            self._answer(reply, None)
            return
        self.pending[reply] = (item, labels)
        self.window._refresh_row(self.window.items.index(item))
        self._show_next()

    def _show_next(self):
        if self.dialog or not self.pending or self.window._closing:
            return
        reply = next(iter(self.pending))
        item, labels = self.pending[reply]
        dialog = self.dialog = QualityDialog(self.window, item, labels)
        dialog.finished.connect(
            lambda result: self._answer(reply, dialog.options.currentIndex() if result else None)
        )
        if self.window.isMinimized():
            self.window.showNormal()
        dialog.show()
        dialog.raise_()
        dialog.activateWindow()
        QApplication.alert(dialog)

    def _answer(self, reply, index):
        def resolve():
            if not reply.done():
                reply.set_result(index)

        if not self.window._closing:
            self.window.runner.loop.call_soon_threadsafe(resolve)

    @Slot(object)
    def _remove(self, reply):
        if reply not in self.pending:
            return
        if reply is next(iter(self.pending)):
            self._dismiss()
        item, _ = self.pending.pop(reply)
        if not self.window._closing and item in self.window.items:
            self.window._refresh_row(self.window.items.index(item))
        self._show_next()

    def _dismiss(self):
        if self.dialog:
            self.dialog.blockSignals(True)
            self.dialog.hide()
            self.dialog.deleteLater()
            self.dialog = None

    def shutdown(self):
        self._dismiss()
        self.pending.clear()
