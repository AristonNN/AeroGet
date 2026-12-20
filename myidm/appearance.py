"""AeroGet appearance preferences, independent of downloader and queue state."""
from __future__ import annotations

import sys
from collections.abc import Callable

from PySide6.QtCore import QEvent, QObject, QPoint, QSettings, QTimer, Qt, Signal
from PySide6.QtGui import QActionGroup, QGuiApplication
from PySide6.QtWidgets import QMenu, QWidget

SYSTEM, LIGHT, DARK = "system", "light", "dark"
THEME_KEY = "appearance/theme_mode"
LABELS = {SYSTEM: "跟随系统", LIGHT: "浅色", DARK: "深色"}
LEGACY_KEY = "dark"

# The original palette remains unchanged (including download/status blue).
# These slightly deeper button variants keep white button text readable.
BUTTONS = {
    LIGHT: ("#235FC7", "#2C69D2", "#1A4EA8", "#162E52"),
    DARK: ("#205FCE", "#2868DD", "#1A50B3", "#A4CAFF"),
}


def read_mode(settings: QSettings) -> str:
    """Preserve an explicit v0.7 choice; choose system for fresh preferences."""
    raw = settings.value(THEME_KEY, "")
    if isinstance(raw, str) and raw in LABELS:
        return raw
    if settings.contains(LEGACY_KEY):
        return DARK if settings.value(LEGACY_KEY, True, type=bool) else LIGHT
    return SYSTEM


def _windows_preference() -> bool | None:
    """Best-effort read-only fallback if Qt can't report a system color scheme."""
    if sys.platform != "win32":
        return None
    try:
        import winreg
        key = r"Software\Microsoft\Windows\CurrentVersion\Themes\Personalize"
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, key, 0, winreg.KEY_QUERY_VALUE) as opened:
            value, kind = winreg.QueryValueEx(opened, "AppsUseLightTheme")
        if kind == winreg.REG_DWORD and value in (0, 1):
            return value == 0
    except (OSError, ImportError):
        pass
    return None


def is_system_dark() -> bool:
    app = QGuiApplication.instance()
    hints = app.styleHints() if app is not None else None
    scheme = hints.colorScheme() if hints is not None and hasattr(hints, "colorScheme") else None
    if scheme == Qt.ColorScheme.Dark:
        return True
    if scheme == Qt.ColorScheme.Light:
        return False
    result = _windows_preference()
    return result if result is not None else False


def is_dark_mode(mode: str, reader: Callable[[], bool] = is_system_dark) -> bool:
    if mode not in LABELS:
        raise ValueError(f"Unknown appearance mode: {mode!r}")
    return bool(reader()) if mode == SYSTEM else mode == DARK


def appearance_stylesheet(base: str, dark: bool) -> str:
    """Append localized, contrast-checked overrides to existing AeroGet rules."""
    color, hover, pressed, focus = BUTTONS[DARK if dark else LIGHT]
    disabled_bg, disabled_fg = ("#101621", "#9BAAC1") if dark else ("#F6F8FC", "#596A84")
    return base + f"""
    QPushButton#primary:enabled {{background:{color};color:#FFFFFF;}}
    QPushButton#primary:enabled:hover {{background:{hover};color:#FFFFFF;}}
    QPushButton#primary:enabled:pressed {{background:{pressed};color:#FFFFFF;}}
    QPushButton#primary:enabled:focus {{border:1px solid {focus};}}
    QPushButton#primary:disabled {{background:{disabled_bg};color:{disabled_fg};}}
    QTableWidget {{border:1px solid transparent;}}
    QTableWidget:focus {{border:1px solid {focus};}}
    """


def apply_native_chrome(window: QWidget, dark: bool) -> bool:
    """Ask Win11 to retain native rounded corners and honor dark window chrome."""
    if (sys.platform != "win32" or sys.getwindowsversion().build < 22000
            or QGuiApplication.platformName() != "windows" or not window.isVisible()):
        return False
    try:
        import ctypes
        setter = ctypes.WinDLL("dwmapi").DwmSetWindowAttribute
        setter.argtypes = [ctypes.c_void_p, ctypes.c_uint32, ctypes.c_void_p, ctypes.c_uint32]
        setter.restype = ctypes.c_long
        handle = ctypes.c_void_p(int(window.winId()))
        immersive, rounded = ctypes.c_int(int(dark)), ctypes.c_int(2)
        a = setter(handle, 20, ctypes.byref(immersive), ctypes.sizeof(immersive))
        b = setter(handle, 33, ctypes.byref(rounded), ctypes.sizeof(rounded))
        return a == 0 and b == 0
    except (OSError, AttributeError, RuntimeError, ValueError):
        return False


class ThemeController(QObject):
    """Owns appearance mode; never reads or writes network/queue settings."""

    changed = Signal(bool)

    def __init__(self, settings: QSettings, window: QWidget, *, system_reader: Callable[[], bool] = is_system_dark):
        super().__init__(window)
        self._settings, self._window = settings, window
        self._read_system = system_reader
        self.mode = read_mode(settings)
        self.is_dark = is_dark_mode(self.mode, system_reader)
        self._menu = None
        self._actions = {}
        self._watcher = QTimer(self)
        self._watcher.setInterval(1100)
        self._watcher.timeout.connect(self.refresh)
        app = QGuiApplication.instance()
        if app is not None:
            signal = getattr(app.styleHints(), "colorSchemeChanged", None)
            if signal is not None:
                signal.connect(self.refresh)
        window.installEventFilter(self)
        self._sync_watch()

    def _sync_watch(self):
        if self.mode == SYSTEM and sys.platform == "win32":
            if not self._watcher.isActive():
                self._watcher.start()
        else:
            self._watcher.stop()

    def refresh(self, *_):
        if self.mode != SYSTEM:
            return
        dark = is_dark_mode(self.mode, self._read_system)
        if dark != self.is_dark:
            self.is_dark = dark
            apply_native_chrome(self._window, dark)
            self.changed.emit(dark)

    def description(self) -> str:
        suffix = f"（{LABELS[DARK if self.is_dark else LIGHT]}）" if self.mode == SYSTEM else ""
        return LABELS[self.mode] + suffix

    def set_mode(self, mode: str):
        dark = is_dark_mode(mode, self._read_system)
        changed = mode != self.mode or dark != self.is_dark
        self.mode, self.is_dark = mode, dark
        self._settings.setValue(THEME_KEY, mode)
        self._sync_watch()
        if changed:
            apply_native_chrome(self._window, dark)
            self.changed.emit(dark)

    def create_menu(self, anchor: QWidget) -> QMenu:
        if self._menu is None:
            menu = QMenu(anchor)
            group = QActionGroup(menu)
            group.setExclusive(True)
            for mode, title in LABELS.items():
                action = menu.addAction(title)
                action.setCheckable(True)
                action.setData(mode)
                action.triggered.connect(lambda _checked=False, m=mode: self.set_mode(m))
                group.addAction(action)
                self._actions[mode] = action
            menu.aboutToShow.connect(self._sync_checks)
            self._menu = menu
        self._sync_checks()
        return self._menu

    def _sync_checks(self):
        for mode, action in self._actions.items():
            action.setChecked(mode == self.mode)

    def show_menu(self, anchor: QWidget):
        self.create_menu(anchor).popup(anchor.mapToGlobal(QPoint(0, anchor.height())))

    def eventFilter(self, watched, event):
        if watched is self._window and event.type() == QEvent.Type.Show:
            self.refresh()
            apply_native_chrome(self._window, self.is_dark)
        return super().eventFilter(watched, event)
