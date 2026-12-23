"""AeroGet 0.4 · Qt 原生矢量图标、配色、队列单元格与最近一分钟的实时曲线。"""

from functools import lru_cache
from pathlib import Path

from PySide6.QtCore import QByteArray, QPointF, QRectF, Qt
from PySide6.QtGui import (
    QColor,
    QFont,
    QFontDatabase,
    QPainter,
    QPixmap,
)
from PySide6.QtSvg import QSvgRenderer
from PySide6.QtWidgets import QStyle, QStyledItemDelegate

DARK = dict(
    bg="#0A0A0B",
    secondary="#212124",
    divider="#252528",
    complete="#676E7B",
    side="#101011",
    panel="#171719",
    field="#212124",
    border="#303034",
    muted="#A3A5AE",
    text="#F5F5F5",
    hover="#222225",
    accent="#80AFFF",
    select="#1C2940",
    blue="#619BFF",
    green="#53CF94",
    orange="#E7B65B",
    red="#FB838C",
    track="#303036",
    muted2="#777984",
)
LIGHT = dict(
    bg="#F4F5F7",
    secondary="#FFFFFF",
    divider="#E7E9EE",
    complete="#A8B1C2",
    side="#FFFFFF",
    panel="#FFFFFF",
    field="#F6F8FC",
    border="#DFE5EF",
    muted="#596A84",
    text="#19263E",
    hover="#EDF2F9",
    accent="#2364DA",
    select="#E5EFFF",
    blue="#2467E8",
    green="#098669",
    orange="#AA6014",
    red="#C93B51",
    track="#DFE7F3",
    muted2="#71819A",
)

# 24 x 24，以路径绘制，保证浅色和深色主题下图标一致。
GLYPHS = {
    "all": "M3 4h7v7H3z M14 4h7v7h-7z M3 15h7v6H3z M14 15h7v6h-7z",
    "download": "M12 3v12 M6 10l6 6 6-6 M3 15v4q0 2 2 2h14q2 0 2-2v-4",
    "pause": "M8 5v14 M16 5v14",
    "paused": "M21 12a9 9 0 1 1-18 0 9 9 0 0 1 18 0 M10 9v6 M14 9v6",
    "done": "M21 12a9 9 0 1 1-18 0 9 9 0 0 1 18 0 M8 12l3 3 5-6",
    "alert": "M21 12a9 9 0 1 1-18 0 9 9 0 0 1 18 0 M12 7v6 M12 16.5v.3",
    "play": "M6 4l13 8-13 8z",
    "search": "M17 10a7 7 0 1 1-14 0 7 7 0 0 1 14 0 M15.5 15.5L21 21",
    "add": "M12 4v16 M4 12h16",
    "folder": "M3 18V6q0-2 2-2h5l3 3h6q2 0 2 2v1 M3 19l2-8h17l-2 9H3z",
    "sun": "M17 12a5 5 0 1 1-10 0 5 5 0 0 1 10 0 M12 2v2 M12 20v2 M2 12h2 M20 12h2 M5 5l1.5 1.5 M17.5 17.5L19 19 M5 19l1.5-1.5 M17.5 6.5L19 5",
    "moon": "M20.5 14.5A9 9 0 0 1 9 3a9.2 9.2 0 1 0 11.5 11.5z",
    "settings": "M3 6h9m4 0h5 M3 12h3m4 0h11 M3 18h11m4 0h3 M16 6a2 2 0 1 1-4 0 2 2 0 1 1 4 0 M10 12a2 2 0 1 1-4 0 2 2 0 1 1 4 0 M18 18a2 2 0 1 1-4 0 2 2 0 1 1 4 0",
    "browser": "M3 5h18v14H3z M3 9h18 M6 7h.2 M9 7h.2 M8 14h8",
    "log": "M4 4h16v16H4z M8 9l3 3-3 3 M13 15h3",
    "clipboard": "M9 5H6q-2 0-2 2v12q0 2 2 2h12q2 0 2-2V7q0-2-2-2h-3 M9 3h6v4H9z M8 12h8 M8 16h6",
    "link": "M9 15l6-6 M10 7l2-2a5 5 0 0 1 7 7l-2 2 M14 17l-2 2a5 5 0 0 1-7-7l2-2",
    "trash": "M3 6h18 M9 6V3h6v3 M6 6l1 15h10l1-15 M10 10v7 M14 10v7",
    "cancel": "M5 5l14 14 M19 5L5 19",
    "retry": "M4 10A8.5 8.5 0 1 1 5 17 M4 4v6h6",
    "file": "M5 3h9l5 5v13H5z M14 3v6h5 M9 13h6 M9 17h5",
    "video": "M3 5h18v14H3z M10 9l5 3-5 3z",
    "image": "M3 4h18v16H3z M3 17l6-6 4 4 3-3 5 5 M16 8a1 1 0 1 1-2 0 1 1 0 1 1 2 0",
    "archive": "M3 4h18v5H3z M5 9v11h14V9 M10 13h4",
    "audio": "M10 17V5l10-2v12 M10 17a3.5 3.5 0 1 1-7 0 3.5 3.5 0 1 1 7 0 M20 15a3 3 0 1 1-6 0 3 3 0 1 1 6 0",
    "app": "M3 4h18v16H3z M3 9h18 M8 9v11",
    "info": "M21 12a9 9 0 1 1-18 0 9 9 0 0 1 18 0 M12 11v5 M12 7.5v.3",
    "activity": "M2 12h5l3-8 4 16 3-8h5",
    "arrow": "M6 12h12 M13 7l5 5-5 5",
}


def glyph(name, color, size=18):
    d = GLYPHS[name]
    xml = (
        f'<svg viewBox="0 0 24 24" xmlns="http://www.w3.org/2000/svg">'
        f'<path d="{d}" fill="none" stroke="{color}" stroke-width="1.8" '
        'stroke-linecap="round" stroke-linejoin="round"/></svg>'
    )
    pix = QPixmap(size * 2, size * 2)
    pix.fill(Qt.transparent)
    painter = QPainter(pix)
    QSvgRenderer(QByteArray(xml.encode())).render(painter)
    painter.end()
    pix.setDevicePixelRatio(2)
    return pix


def style(c):
    rules = """
    QWidget { color: @text; font-family: 'Microsoft YaHei UI'; font-size: 13px; }
    QWidget#base, QDialog, QMessageBox { background: @bg; }
    QWidget#rail { background: @side; }
    QFrame#card { background: @panel; border: none; border-radius: 12px; }
    QFrame#line { background: @border; max-width:1px; }
    QLabel {background: transparent; border: 0; }
    QLabel#brand {font-family:'@latin'; font-weight: 700; font-size: 22px;}
    QLabel#title {font-size: 24px; font-weight: 600;}
    QLabel#speed {font-family: '@latin'; font-weight: 600; font-size: 32px;}
    QLabel#number {font-family: '@latin'; font-weight: 600; font-size: 22px;}
    QLabel#muted {color: @muted; font-size:12px;}
    QLabel#dim {color: @muted; font-size:13px;}
    QLabel#caption {color:@muted; font-size:12px; font-weight:600;}
    QLabel#smallblue {color: @accent; font-size:12px; font-weight:600;}
    QLabel#strong {font-size:15px; font-weight:600;}
    QLabel#version {font-family:'@latin'; font-size:12px; color:@muted;}
    QComboBox,QLineEdit,QSpinBox {background:@field; border:1px solid @border; border-radius:8px;padding:6px 10px;min-height:20px;selection-background-color:#235FC7; selection-color:white;}
    QFrame#navMark {background:@accent; border-radius:1px;}
    QFrame#divider {background:@divider;}
    QFrame#identity {background:transparent; border-top:1px solid @divider;}
    QPushButton#category {color:@muted; border-radius:6px; padding:5px 12px;}
    QPushButton#category:checked {color:@text; background:@track;}
    QPushButton#category:hover {color:@text;}
    QPushButton#category:focus {border-color:@accent;}
    QComboBox#task-sort, QComboBox#task-type-filter {background:@field; border:1px solid transparent;}
    QComboBox#task-sort:focus, QComboBox#task-type-filter:focus {border-color:@accent;}
    QComboBox#task-sort:hover, QComboBox#task-type-filter:hover {border-color:@border;}
    QLabel#selection {color:@accent; font-size:13px; font-weight:600;}
    QLineEdit#search:focus {border-color:@accent;}
    QWidget#settingsPage, QScrollArea#settingsScroll {background:@bg; border:0;}
    QLabel#rowTitle {font-size:15px; color:@text;}
    QLineEdit#search {background:@field; border-color:transparent; padding-left:6px; min-height:23px;}
    QComboBox {padding-right:26px;}
    QComboBox::drop-down {subcontrol-origin:border; subcontrol-position:center right; border:none; width:28px;}
    QComboBox::down-arrow {image:url("@chevron");width:12px;height:12px;}
    QComboBox:hover, QComboBox:focus {border-color:@accent;}
    QComboBox QAbstractItemView {background:@panel;color:@text;selection-background-color:@select;selection-color:@accent;}
    QLineEdit#url {background:@panel; border-color:transparent; border-radius:8px; font-size:14px; padding-left:12px;}
    QLineEdit#url, QPushButton[entry="true"] {min-height:26px;}
    QPushButton#primary[entry="true"] {padding:6px 18px;}
    QLineEdit:focus, QSpinBox:focus, QLineEdit#url:focus {border-color:@accent;}
    QPushButton {background:transparent;border:1px solid transparent;border-radius:8px;padding:6px 9px;color:@text;min-height:18px;}
    QPushButton:hover {background:@hover;}
    QPushButton:pressed {background:@select;}
    QPushButton:focus {border-color:@accent;}
    QPushButton:disabled {color:@muted2;}
    QPushButton#nav { text-align:left; padding:5px 14px; font-size:14px; border-radius:8px; color:@muted; }
    QDialog QPushButton#nav {min-height:30px;}
    QPushButton#nav:checked {background:@select; color:@text; font-weight:500;}
    QPushButton#primary {background:@blue;color:#FFFFFF;font-weight:600;padding:7px 18px;border-radius:8px;}
    QPushButton#primary:hover {background:#4888FF;}
    QPushButton#primary:pressed {background:#225FCC;}
    QPushButton#secondary {background:@secondary; border:1px solid transparent;}
    QPushButton#secondary:focus {border-color:@accent;}
    QPushButton#secondary:hover {background:@hover;}
    QPushButton#danger:enabled:hover {background:@hover; color:@red;}
    QPushButton#path {color:@muted; text-align:left; font-size:12px; padding: 3px 4px;}
    QTableWidget {background:@panel; color:@text; border:none; outline:0; gridline-color:@border; selection-background-color:@select;selection-color:@text;}
    QTableWidget::item {border:0; border-bottom:1px solid @border; padding:0 7px;}
    QHeaderView, QHeaderView::section {background:@field; border:0; color:@muted; font-size:12px;}
    QHeaderView::section {padding-left:10px; border:0;}
    QPlainTextEdit {background:@field; color:@muted; border:1px solid @border; border-radius:8px; font-size:12px; padding:6px;}
    QScrollBar:vertical {width:9px; background:transparent; margin:0;}
    QScrollBar:horizontal {height:9px; background:transparent; margin:0;}
    QScrollBar::handle {background:@track; border-radius:4px; min-height:26px; min-width:26px;}
    QScrollBar::add-line, QScrollBar::sub-line {height:0; width:0;}
    QScrollBar::add-page,QScrollBar::sub-page {background:transparent;}
    QToolTip {color:@text;background:@panel; border:1px solid @border; padding:5px;}
    QMenu {background:@panel; color:@text; border:1px solid @border;padding:5px;}
    QMenu::item {padding:7px 18px;border-radius:5px;}
    QMenu::item:selected {background:@select;}
    QMenu::item:disabled {color:@muted;}
    QCheckBox {spacing:8px;}
    QCheckBox::indicator {width:14px;height:14px;border:1px solid @muted2;border-radius:4px;background:@field;}
    QCheckBox::indicator:checked {background:@blue;border:2px solid @accent;width:12px;height:12px;}
    QPushButton#step {padding:0px; background:@field; color:@accent; font-family:'@latin';font-size:17px; border:1px solid @border; border-radius:6px;}
    QPushButton#step:hover {background:@select;}
    """
    rules = rules.replace("@chevron", (Path(__file__).parent / "assets" / "chevron.svg").as_posix())
    rules = rules.replace("@latin", interface_family())
    for name in sorted(c, key=len, reverse=True):
        rules = rules.replace("@" + name, c[name])
    return rules


@lru_cache(maxsize=1)
def interface_family():
    """Register the bundled face for this process only."""
    idx = QFontDatabase.addApplicationFont(str(Path(__file__).parent / "assets" / "PlusJakartaSans.ttf"))
    return "Plus Jakarta Sans" if idx >= 0 else "Segoe UI"


def number_font(base):
    font = QFont(base)
    font.setFamily(interface_family())
    font.setFeature(QFont.Tag("tnum"), 1)
    return font


class CellDelegate(QStyledItemDelegate):
    def __init__(self, owner):
        super().__init__(owner.table)
        self.owner = owner

    def paint(self, p, option, index):
        c = self.owner.colors
        p.save()
        p.setRenderHint(QPainter.Antialiasing)
        rect = option.rect
        if option.state & QStyle.State_Selected:
            p.fillRect(rect, QColor(c["select"]))
        elif option.state & QStyle.State_MouseOver:
            p.fillRect(rect, QColor(c["hover"]))
        p.fillRect(rect.x(), rect.bottom(), rect.width(), 1, QColor(c["divider"]))
        col = index.column()
        label = index.data() or ""
        value = index.data(Qt.UserRole)
        y = rect.center().y() + 0.5
        p.setClipRect(rect)
        font = number_font(option.font) if col in (1, 2, 3, 4) else QFont(option.font)
        font.setPixelSize(14 if col == 0 else 13)
        p.setFont(font)
        p.setPen(QColor(c["text"] if col in (0, 3) else c["muted"]))
        if col == 0:
            icon = {"压缩包": "archive", "图片": "image", "视频": "video",
                    "音频": "audio", "程序": "app"}.get(value, "file")
            p.drawPixmap(rect.x() + 16, int(y - 10), self.owner.icon_pix(icon, "muted", 20))
            p.setPen(QColor(c["text"]))
            rect = rect.adjusted(48, 0, -12, 0)
            label = p.fontMetrics().elidedText(label, Qt.ElideMiddle, rect.width())
        elif col == 2 and value is not None:
            f = min(1.0, max(0.0, float(value)))
            x = rect.x() + 10
            width = max(1, rect.width() - 72)
            p.setPen(Qt.NoPen)
            p.setBrush(QColor(c["track"]))
            p.drawRoundedRect(QRectF(x, y - 2.5, width, 5), 3, 3)
            if f:
                status = index.siblingAtColumn(5).data()
                tint = "complete" if status in ("完成", "已暂停", "已取消") else "blue"
                p.setBrush(QColor(c[tint]))
                p.drawRoundedRect(QRectF(x, y - 2.5, max(f * width, 3), 5), 3, 3)
            p.setPen(QColor(c["text"]))
            p.drawText(
                rect.adjusted(0, 0, -10, 0),
                Qt.AlignRight | Qt.AlignVCenter,
                "100%" if f >= 1 else f"{int(100 * f)}%",
            )
            p.restore()
            return
        elif col == 5:
            tint = {
                "完成": "green",
                "等待代理": "orange",
                "等待网络": "orange",
                "等待服务": "orange",
                "磁盘不足": "red",
                "文件占用": "orange",
                "链接失效": "red",
                "文件变化": "red",
                "恢复中": "accent",
                "重试中": "accent",
                "校验中": "green",
                "合并校验": "green",
                "解析中": "accent",
                "校验失败": "red",
                "需要处理": "orange",
                "断点异常": "red",
                "已暂停": "muted",
                "失败": "red",
                "准备": "accent",
                "下载中": "accent",
            }.get(label, "muted")
            fg = QColor(c[tint])
            p.setPen(Qt.NoPen)
            p.setBrush(fg)
            p.drawEllipse(QPointF(rect.x() + 13, y), 3, 3)
            p.setPen(fg)
            font.setPixelSize(12)
            p.setFont(font)
            rect = rect.adjusted(25, 0, -2, 0)
            if label == "完成":
                label = "已完成"
        else:
            rect = rect.adjusted(10, 0, -3, 0)
            label = p.fontMetrics().elidedText(label, Qt.ElideRight, rect.width())
        p.drawText(rect, Qt.AlignLeft | Qt.AlignVCenter, label)
        p.restore()
