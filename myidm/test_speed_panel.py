"""Deterministic v0.8 telemetry tests; no downloads or settings touched."""
import os
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import math
from pathlib import Path
import time
from types import SimpleNamespace
import unittest

from PySide6.QtWidgets import QApplication
from .core.dl import Lane, Segment as LanesRange, Task
from .speed_panel import IntervalRateSampler, SegmentPanel, SpeedChart, SpeedTimeline, normalize_segments


class HistoryTests(unittest.TestCase):
    def test_has_no_invented_initial_history_and_preserves_measured_zero(self):
        now = [20.0]
        history = SpeedTimeline(clock=lambda: now[0])
        self.assertEqual(history.snapshot(), ())
        self.assertTrue(history.sample(0))
        self.assertEqual(history.snapshot()[0].bps, 0)

    def test_delay_breaks_the_curve_and_eviction_uses_time(self):
        history = SpeedTimeline(clock=lambda: 69.0)
        for at, bps in [(8.9, 5000), (9., 100), (10., 200), (12.2, 30), (68.9, 400)]:
            self.assertTrue(history.sample(bps, at=at))
        self.assertEqual([[s.bps for s in span] for span in history.runs()],
                         [[100, 200], [30], [400]])
        self.assertFalse(history.sample(90, at=66.0))
        self.assertFalse(history.sample(math.nan, at=69.0))
        self.assertFalse(history.sample(90, at=math.inf))

    def test_write_counter_stall_and_restart_do_not_replay_old_speed(self):
        rate = IntervalRateSampler()
        old = SimpleNamespace(connections=1, done_bytes=50000)
        self.assertIsNone(rate.observe([old], at=1.0))
        old.done_bytes += 2000
        self.assertEqual(rate.observe([old], at=1.5), 4000)
        self.assertEqual(rate.observe([old], at=2.0), 0)
        restarted = SimpleNamespace(connections=1, done_bytes=2 ** 31)
        self.assertIsNone(rate.observe([restarted], at=2.5))
        restarted.done_bytes += 410
        self.assertEqual(rate.observe([restarted], at=3.0), 820)
        self.assertEqual(rate.observe([], at=3.5), 0)

    def test_explicit_no_observation_opens_a_gap(self):
        timeline = SpeedTimeline(clock=lambda: 4)
        timeline.sample(30, at=2.5)
        timeline.sample(None, at=3)
        timeline.sample(20, at=3.5)
        self.assertEqual(len(timeline.runs()), 2)

    def test_normalization_is_read_only_and_has_no_fake_rows(self):
        source = ((7, 1, 10, math.nan), (2, 8, 10, 64), (2, 10, 10, 10),
                  (3, 90, 40, 20), (4, 2, 3, -1), (0, 1, 2, 3))
        rows = normalize_segments(source)
        self.assertEqual([r.lane_id for r in rows], [2, 4, 7])
        self.assertEqual(rows[0].received, 8)
        self.assertIsNone(rows[-1].speed)
        self.assertIsNone(rows[1].speed)


class CoreQtContractTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def test_actual_core_report_reaches_widgets_without_starting_network_or_queue(self):
        chart = SpeedChart()
        start = time.monotonic()
        chart.resize(380, 80)
        samples = []
        task = Task(url="http://127.0.0.1:1/unused", dest=Path("no-test-download"),
                    conns=2, progress=lambda done, total, speed: samples.append((done,total,speed)))
        task.range_ok, task.size, task.done_bytes, task._active = True, 250, 132, 1
        task._history = [(start - 1.0, 100)]
        task._lanes[1] = Lane(LanesRange(112, 199), start - 1.0, 100)
        task._report()
        self.assertEqual(samples[0][:2], (132, 250))
        self.assertGreater(samples[0][2], 0)
        self.assertTrue(chart.sample(samples[0][2]))
        self.assertGreater(max(chart.values), 0)
        chart.show()
        self.app.processEvents()
        self.assertFalse(chart.grab().isNull())
        panel = SegmentPanel()
        panel.set_task(task)
        self.assertEqual(panel.table.rowCount(), 1)
        self.assertEqual(panel.table.item(0, 0).text(), "#02")
        self.assertEqual(panel.table.item(0, 1).text(), "12 B / 100 B")
        self.assertEqual(panel.table.cellWidget(0, 3).value(), 1200)
        task._active = 0  # cached snap no longer active; must not leak stale rows
        panel.set_task(task)
        self.assertEqual(panel.table.rowCount(), 0)
        task.range_ok, task._active = False, 1
        panel.set_task(task)
        self.assertIn("单连接", panel.hint.text())
        self.assertEqual(panel.table.rowCount(), 0)
        panel.close()
        chart.close()


if __name__ == "__main__":
    unittest.main()
