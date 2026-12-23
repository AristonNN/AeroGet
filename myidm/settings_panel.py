"""Grouped settings for the desktop window. Controls stay owned by MainWindow."""

from PySide6.QtCore import Qt, QRectF

from . import DESKTOP_VERSION
from .appearance import apply_native_chrome
from PySide6.QtGui import QColor, QIcon, QPainter, QPen
from PySide6.QtWidgets import (
    QCheckBox, QDialog, QFrame, QHBoxLayout, QLineEdit, QPushButton,
    QScrollArea, QVBoxLayout, QWidget,
)


def mark_navigation(button, layout):
    mark = QFrame(button)
    mark.setObjectName("navMark")
    mark.setFixedSize(3, 18)
    mark.setAttribute(Qt.WA_TransparentForMouseEvents)
    layout.addWidget(mark, 0, Qt.AlignVCenter)
    button.toggled.connect(mark.setVisible)
    mark.setVisible(button.isChecked())


class Switch(QCheckBox):
    def __init__(self, title):
        super().__init__()
        self.setAccessibleName(title)
        self.setToolTip(title)
        self.setFixedSize(46, 28)
        self.setCursor(Qt.PointingHandCursor)

    def hitButton(self, pos):
        return self.rect().contains(pos)

    def paintEvent(self, event):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        p.setPen(Qt.NoPen)
        if self.hasFocus():
            p.setPen(QPen(self.palette().highlight().color(), 1.5))
            p.drawRoundedRect(QRectF(1, 1, 44, 26), 13, 13)
            p.setPen(Qt.NoPen)
        p.setBrush(QColor("#19B660" if self.isChecked() else "#686870"))
        p.drawRoundedRect(QRectF(3, 3, 40, 22), 11, 11)
        p.setBrush(Qt.white)
        p.drawEllipse(QRectF(24 if self.isChecked() else 6, 6, 16, 16))
        p.end()


class SettingsPanel(QDialog):
    sections = (("常规", "settings"), ("连接与限速", "activity"), ("请求与校验", "file"))

    def __init__(self, owner):
        super().__init__(owner)
        self.owner = owner
        self.setWindowTitle("下载设置")
        area = owner.screen().availableGeometry()
        self.resize(min(920, area.width() - 24), min(610, area.height() - 64))
        layout = QHBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)
        rail = QWidget()
        rail.setObjectName("rail")
        rail.setFixedWidth(200)
        layout.addWidget(rail)
        left = QVBoxLayout(rail)
        left.setContentsMargins(16, 24, 16, 16)
        left.setSpacing(4)
        title = owner._label("下载设置", "title")
        title.setIndent(10)
        left.addWidget(title)
        left.addSpacing(12)
        self.search = QLineEdit()
        self.search.setObjectName("search")
        self.search.setClearButtonEnabled(True)
        self.search.setPlaceholderText("搜索设置")
        self.search.setAccessibleName("搜索设置")
        self.find = self.search.addAction(QIcon(), QLineEdit.LeadingPosition)
        left.addWidget(self.search)
        left.addSpacing(12)
        self.buttons = []
        for i, (name, icon) in enumerate(self.sections):
            btn = owner._btn("  " + name, icon, lambda _, n=i: self.select(n), "nav")
            btn.setAutoDefault(False)
            btn.setCheckable(True)
            btn.setFixedHeight(40)
            box = QHBoxLayout(btn)
            box.setContentsMargins(0, 0, 0, 0)
            mark_navigation(btn, box)
            box.addStretch()
            left.addWidget(btn)
            self.buttons.append(btn)
        left.addStretch()
        restore = owner._btn("  稳定性与恢复", "retry", owner.show_recovery, "nav")
        restore.setAutoDefault(False)
        left.addWidget(restore)
        left.addSpacing(6)
        identity = QFrame()
        identity.setObjectName("identity")
        foot = QHBoxLayout(identity)
        foot.setContentsMargins(14, 12, 14, 12)
        foot.addWidget(owner._label("AeroGet", "strong"))
        foot.addStretch()
        foot.addWidget(owner._label(f"v{DESKTOP_VERSION}", "version"))
        left.addWidget(identity)
        body = QVBoxLayout()
        body.setContentsMargins(24, 24, 24, 16)
        layout.addLayout(body, 1)
        self.heading = owner._label("", "title")
        body.addWidget(self.heading)
        body.addSpacing(8)
        self.scroll = QScrollArea()
        self.scroll.setObjectName("settingsScroll")
        self.scroll.setWidgetResizable(True)
        self.scroll.setFrameShape(QFrame.NoFrame)
        page = QWidget()
        page.setObjectName("settingsPage")
        self.scroll.setWidget(page)
        body.addWidget(self.scroll, 1)
        self.content = QVBoxLayout(page)
        self.content.setContentsMargins(0, 0, 6, 0)
        self.content.setSpacing(24)
        self.content.setAlignment(Qt.AlignTop)
        self.groups = {}
        self.empty = owner._label("没有匹配的设置，试试其他关键词。", "dim")
        self.content.addWidget(self.empty)
        self.empty.hide()
        footer = QHBoxLayout()
        footer.addWidget(owner._label("主题与网络模式自动保存，其余设置仅本次有效。", "muted"))
        footer.addStretch()
        done = QPushButton("完成")
        done.setObjectName("primary")
        done.clicked.connect(self.accept)
        done.setDefault(True)
        footer.addWidget(done)
        body.addLayout(footer)
        self.index = 0
        self.search.textChanged.connect(self.filter)

    def group(self, index, title, keywords=""):
        section = QWidget()
        layout = QVBoxLayout(section)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(8)
        label = self.owner._label(title, "dim")
        label.setIndent(4)
        layout.addWidget(label)
        card = QFrame()
        card.setObjectName("card")
        layout.addWidget(card)
        rows = QVBoxLayout(card)
        rows.setContentsMargins(16, 0, 16, 0)
        rows.setSpacing(0)
        self.content.addWidget(section)
        self.groups[rows] = (index, section, [title, keywords, self.sections[index][0]])
        return rows

    def row(self, rows, title, detail, *controls):
        self.groups[rows][2].extend((title, detail))
        if rows.count():
            line = QFrame()
            line.setObjectName("divider")
            line.setFixedHeight(1)
            rows.addWidget(line)
        row = QHBoxLayout()
        row.setSpacing(8)
        row.setContentsMargins(0, 16, 0, 16)
        labels = QVBoxLayout()
        labels.setSpacing(4)
        labels.addWidget(self.owner._label(title, "rowTitle"))
        if detail:
            note = self.owner._label(detail, "muted")
            note.setWordWrap(True)
            labels.addWidget(note)
        row.addLayout(labels, 1)
        for control in controls:
            if isinstance(control, QLineEdit):
                row.addWidget(control, 3)
            else:
                row.addWidget(control)
            if not control.accessibleName():
                control.setAccessibleName(title)
        rows.addLayout(row)

    def showEvent(self, event):
        super().showEvent(event)
        apply_native_chrome(self, self.owner.dark)

    def refresh_theme(self):
        apply_native_chrome(self, self.owner.dark)
        self.find.setIcon(QIcon(self.owner.icon_pix("search")))
        for btn, (_, icon) in zip(self.buttons, self.sections):
            btn.setIcon(QIcon(self.owner.icon_pix(icon, "accent" if btn.isChecked() else "muted")))

    def select(self, index):
        self.index = index
        if self.search.text():
            self.search.clear()
        else:
            self.filter("")

    def filter(self, text):
        query = text.strip().casefold()
        self.heading.setText("搜索结果" if query else self.sections[self.index][0])
        for i, btn in enumerate(self.buttons):
            btn.setChecked(not query and self.index == i)
        visible = False
        for index, widget, tags in self.groups.values():
            match = query in " ".join(tags).casefold() if query else self.index == index
            widget.setVisible(match)
            visible |= match
        self.empty.setVisible(not visible)
        self.scroll.verticalScrollBar().setValue(0)
        self.refresh_theme()
