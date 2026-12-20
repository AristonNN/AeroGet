"""Appearance tests use disposable settings and no real network or download queue."""
import os
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import tempfile
import unittest
from pathlib import Path

from PySide6.QtCore import QSettings
from PySide6.QtWidgets import QApplication, QPushButton, QWidget

from .appearance import (
    BUTTONS, DARK, LIGHT, SYSTEM, THEME_KEY, ThemeController,
    appearance_stylesheet, is_dark_mode, read_mode,
)


def luminance(h):
    rgb = [int(h[i:i+2], 16) / 255 for i in (1, 3, 5)]
    v = [x / 12.92 if x <= .04045 else ((x + .055) / 1.055) ** 2.4 for x in rgb]
    return sum(a * b for a, b in zip(v, (.2126, .7152, .0722)))


class AppearanceTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.path = str(Path(self.tmp.name) / "appearance.ini")
        self.prefs = QSettings(self.path, QSettings.Format.IniFormat)
        self.w = QWidget()
        self.btn = QPushButton("Appearance", self.w)
        self.addCleanup(self.tmp.cleanup)
        self.addCleanup(self.w.close)

    def test_migration_preserves_v07_dark_and_light(self):
        self.assertEqual(read_mode(self.prefs), SYSTEM)
        self.prefs.setValue("dark", True)
        self.assertEqual(read_mode(self.prefs), DARK)
        self.prefs.setValue("dark", False)
        self.assertEqual(read_mode(self.prefs), LIGHT)
        self.prefs.setValue(THEME_KEY, SYSTEM)
        self.assertEqual(read_mode(self.prefs), SYSTEM)

    def test_unknown_mode_does_not_write(self):
        self.prefs.setValue(THEME_KEY, "unknown")
        self.assertEqual(read_mode(self.prefs), SYSTEM)
        self.assertEqual(self.prefs.value(THEME_KEY), "unknown")
        with self.assertRaises(ValueError):
            is_dark_mode("unsupported")

    def test_actual_menu_actions_switch_and_save(self):
        state = [False]
        theme = ThemeController(self.prefs, self.w, system_reader=lambda: state[0])
        changes = []
        theme.changed.connect(changes.append)
        menu = theme.create_menu(self.btn)
        actions = {a.data(): a for a in menu.actions()}
        self.assertEqual(set(actions), {SYSTEM, LIGHT, DARK})
        self.assertTrue(actions[SYSTEM].isChecked())
        actions[DARK].trigger()
        self.assertTrue(theme.is_dark)
        actions[LIGHT].trigger()
        self.assertFalse(theme.is_dark)
        actions[SYSTEM].trigger()
        self.assertEqual(self.prefs.value(THEME_KEY), SYSTEM)
        self.prefs.sync()
        reopened = QSettings(self.path, QSettings.Format.IniFormat)
        self.assertEqual(read_mode(reopened), SYSTEM)
        state[0] = True
        theme.refresh()
        theme.refresh()
        self.assertEqual(changes, [True, False, False, True])

    def test_manual_mode_ignores_os_changes(self):
        state = [True]
        theme = ThemeController(self.prefs, self.w, system_reader=lambda: state[0])
        theme.set_mode(LIGHT)
        state[0] = False
        theme.refresh()
        self.assertFalse(theme.is_dark)
        self.assertFalse(theme._watcher.isActive())

    def test_assorted_v08_primary_states_meet_aa(self):
        for variant in BUTTONS.values():
            for color in variant[:3]:
                self.assertGreaterEqual(1.05 / (luminance(color) + .05), 4.5)
        for dark in (False, True):
            original = "/* previous QSS remains */"
            decorated = appearance_stylesheet(original, dark)
            self.assertTrue(decorated.startswith(original))
            self.assertIn("QPushButton#primary:enabled:focus", decorated)


if __name__ == "__main__":
    unittest.main()
