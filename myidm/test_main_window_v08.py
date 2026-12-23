"""AeroGet v0.8 queue presentation regression using the actual Qt window and entry."""
import os
import runpy
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QSettings, Qt, QTimer
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QMessageBox
from . import ui
from .core import local_api
from .speed_panel import SpeedChart


class MainWindowV08(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory(prefix="aeroget-lane1-v08-"))).resolve()
        self.enterContext(patch.dict(os.environ,
            APPDATA=str(self.root), LOCALAPPDATA=str(self.root),
            HOME=str(self.root), USERPROFILE=str(self.root), NO_PROXY="localhost,127.0.0.1"))
        QSettings.setDefaultFormat(QSettings.IniFormat)
        QSettings.setPath(QSettings.IniFormat, QSettings.UserScope, str(self.root))
        QSettings.setPath(QSettings.IniFormat, QSettings.SystemScope, str(self.root))
        self.assertTrue(local_api.api_config_path().resolve().is_relative_to(self.root),
                        "Refusing to open QApplication with a non-disposable AeroGet profile.")
        self.app = QApplication.instance() or QApplication([])

    def test_real_entrypoint_starts_and_closes_in_disposable_profile(self):
        observed = []
        actual = ui.MainWindow

        class TimedNormalWindow(actual):
            def __init__(win):
                super().__init__()
                observed.append((win._queue_file(), type(win.graph), win.windowTitle()))
                QTimer.singleShot(120, win.close)

        with patch.object(ui, "MainWindow", TimedNormalWindow):
            with self.assertRaises(SystemExit) as out:
                runpy.run_module("myidm", run_name="__main__")
        self.assertEqual(out.exception.code, 0)
        self.assertEqual(len(observed), 1)
        self.assertTrue(observed[0][0].resolve().is_relative_to(self.root))
        self.assertIs(observed[0][1], SpeedChart)
        self.assertIn("v1.4.0", observed[0][2])

    def test_settings_search_navigation_and_switch(self):
        w = ui.MainWindow()
        self.addCleanup(w.close)
        panel = w.options
        panel.show()
        self.app.processEvents()
        self.assertTrue(w.cb_cat.isVisible())
        self.assertFalse(w.sp_tasks.isVisible())
        QTest.mouseClick(w.cb_cat, Qt.LeftButton)
        self.assertTrue(w.cb_cat.isChecked())
        panel.buttons[1].click()
        self.assertTrue(w.sp_tasks.isVisible())
        self.assertFalse(w.e_dir.isVisible())
        panel.search.setText("sha-256")
        self.assertTrue(w.e_checksum.isVisible())
        self.assertFalse(w.sp_tasks.isVisible())
        panel.search.setText("no such setting")
        self.assertTrue(panel.empty.isVisible())
        panel.buttons[0].click()
        self.assertEqual(panel.search.text(), "")
        self.assertTrue(w.cb_cat.isChecked())
        for mode in ("http", "socks5", "direct"):
            w.proxy_mode.setCurrentIndex(w.proxy_mode.findData(mode))
            self.assertEqual(w.e_proxy.isVisible(), mode != "direct")
            self.assertEqual(w.proxy_warning.isVisible(), mode != "direct")
        panel.close()

    def test_compact_toolbar_and_theme_sync(self):
        w = ui.MainWindow()
        self.addCleanup(w.close)
        w.show()
        for width, caption in ((920, ""), (1220, "详情")):
            w.resize(width, 650)
            self.app.processEvents()
            self.assertEqual(w.btn_detail.text(), caption)
            self.assertTrue(w.btn_detail.accessibleName())
        for mode in ("dark", "light", "system"):
            w.appearance.set_mode(mode)
            self.assertEqual(w.theme_choice.currentData(), mode)
        self.assertFalse(w.items)

    def test_action_bar_selection_and_responsive_filters(self):
        w = ui.MainWindow()
        self.addCleanup(w.close)
        w.resize(1280, 760)
        w.show()
        for i, (name, state) in enumerate((("a.zip", "已暂停"), ("b.mp4", "完成"), ("c.zip", "失败"))):
            w.items.append(ui.Item("http://127.0.0.1:9/"+name, self.root/name, 1, None, status=state))
            w.table.insertRow(i)
            w._refresh_row(i)
        self.app.processEvents()
        self.assertTrue(w.category_strip.isVisible())
        w.category_group.button(w.type_filter.findData("压缩包")).click()
        self.assertTrue(w.table.isRowHidden(1))
        w.table.selectRow(0)
        self.assertTrue(w.btn_resume.isVisible())
        self.assertFalse(w.btn_retry.isVisible())
        self.assertFalse(w.category_strip.isVisible())
        w.btn_clear.click()
        w.resize(920, 540)
        self.app.processEvents()
        self.assertEqual(w.type_filter.currentData(), "压缩包")
        self.assertTrue(w.type_filter.isVisible())
        w.type_filter.setCurrentIndex(0)
        w.table.selectRow(1)
        self.assertTrue(w.btn_open_task.isVisible())
        self.assertFalse(w.btn_cancel.isVisible())
        self.assertFalse(w.btn_resume.isVisible())
        w.table.selectRow(2)
        self.assertTrue(w.btn_retry.isVisible())
        w.table.selectAll()
        self.assertFalse(w.btn_detail.isVisible())
        self.assertFalse(w.btn_more.isVisible())
        self.assertTrue(w.btn_remove.isVisible())
        w.btn_clear.click()
        w.resize(1220, 760)
        self.app.processEvents()
        self.assertEqual(w.category_group.checkedId(), 0)
        self.assertTrue(w.category_strip.isVisible())

    def test_chart_cursor_does_not_bridge_missing_data(self):
        chart = SpeedChart(clock=lambda: 65.0)
        self.addCleanup(chart.close)
        chart.resize(612, 80)
        for t, v in [(6, 1024), (7, 2048), (7.2, None), (8, 4096), (8.5, 0)]:
            chart.sample(v, at=t)
        self.assertIsNone(chart.sample_at(6, 65))
        self.assertEqual(chart.sample_at(22, 65).bps, 2048)
        self.assertIsNone(chart.sample_at(31, 65))
        self.assertEqual(chart.sample_at(41, 65).bps, 0)
        self.assertIsNone(chart.sample_at(601, 65))
        self.assertIsNone(chart.sample_at(None, 65))

    def test_sort_and_filter_do_not_mutate_queue_or_target_wrong_file(self):
        w = ui.MainWindow()
        self.addCleanup(w.close)
        w.show()
        self.app.processEvents()
        items = []
        for name, size, status in (("zeta.mp4", 900, "完成"),
                                   ("alpha.zip", 1900, "已暂停"),
                                   ("beta.png", 0, "已暂停"),
                                   ("gamma.zip", 201, "已暂停")):
            item = ui.Item("http://127.0.0.1:9/"+name, self.root/name, 1, None,
                           status=status, total=size)
            items.append(item)
            w.items.append(item)
            w.table.insertRow(len(w.items)-1)
            w._refresh_row(len(w.items)-1)
        expected = list(items)
        for i in (1, 3):
            (self.root/(items[i].dest.name+".part")).write_bytes(bytes([i]))
        header = w.table.verticalHeader()
        def order():
            return [header.logicalIndex(i) for i in range(w.table.rowCount())]
        def change(box, value):
            index = box.findData(value)
            self.assertGreaterEqual(index, 0, value)
            box.setCurrentIndex(index)
            self.app.processEvents()
        self.assertListEqual(order(), [0,1,2,3])
        change(w.task_sort, "name-asc")
        self.assertListEqual(order(), [1,2,3,0])
        change(w.task_sort, "size-desc")
        self.assertListEqual(order(), [1,0,3,2])
        change(w.task_sort, "size-asc")
        self.assertListEqual(order(), [3,0,1,2])
        change(w.task_sort, "recent")
        self.assertListEqual(order(), [3,2,1,0])
        change(w.task_sort, "queue")
        self.assertListEqual(order(), [0,1,2,3])
        self.assertListEqual(w.items, expected)

        w.select_view(3)
        change(w.type_filter, "压缩包")
        w.search.setText("alp")
        self.assertFalse(w.table.isRowHidden(1))
        self.assertTrue(all(w.table.isRowHidden(i) for i in (0,2,3)))
        w.search.clear()
        change(w.task_sort, "name-asc")
        rect = w.table.visualItemRect(w.table.item(1, 0))
        self.assertEqual(w.table.indexAt(rect.center()).row(), 1)
        QTest.mouseClick(w.table.viewport(), Qt.MouseButton.LeftButton, pos=rect.center())
        self.assertEqual(w._selected_rows(), [1])
        change(w.task_sort, "name-desc")
        self.assertEqual(w._selected_rows(), [1])
        with patch.object(QMessageBox, "question", return_value=QMessageBox.Yes):
            w.btn_remove.click()
        self.assertListEqual(w.items, [items[0], items[2], items[3]])
        self.assertFalse((self.root/"alpha.zip.part").exists())
        self.assertEqual((self.root/"gamma.zip.part").read_bytes(), bytes([3]))
        QTest.qWait(650)
        self.assertListEqual(order(), [0,2,1])
        self.assertIn("1 / 3", w.visible_tasks.text())


if __name__ == "__main__":
    unittest.main()
