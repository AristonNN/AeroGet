"""v0.8: read-only download telemetry views.

The chart accepts the existing aggregate B/s sample. The segment panel consumes
the core's immutable Task.lanes snapshot and never reads a worker's internals.
"""

from __future__ import annotations

from collections import deque
from dataclasses import dataclass
import math
import time

from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import QColor, QLinearGradient, QPainter, QPainterPath, QPen
from PySide6.QtWidgets import (
    QAbstractItemView, QHeaderView, QLabel, QProgressBar, QTableWidget,
    QTableWidgetItem, QVBoxLayout, QWidget,
)

from .visuals import number_font


def measured_bps(value) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    try:
        rate = float(value)
    except (ValueError, OverflowError):
        return None
    return rate if math.isfinite(rate) and rate >= 0 else None


@dataclass(frozen=True, slots=True)
class SpeedSample:
    at: float
    bps: float
    starts_run: bool = False


class IntervalRateSampler:
    """Observe cumulative written bytes across identical active Task instances."""
    def __init__(self, *, clock=time.monotonic):
        self.clock = clock
        self._last_at = None
        self._known = {}

    def observe(self, tasks, *, at=None) -> float | None:
        at = self.clock() if at is None else float(at)
        if not math.isfinite(at) or (self._last_at is not None and at <= self._last_at):
            return None
        current = {}
        for task in tasks:
            connections = getattr(task, "connections", 0)
            done = getattr(task, "done_bytes", None)
            if type(connections) is int and connections > 0 and type(done) is int and done >= 0:
                current[id(task)] = (task, done)
        before, old_at = self._known, self._last_at
        self._known, self._last_at = current, at
        if not current:
            return 0.0  # Observed no data connections, not a future placeholder.
        if old_at is None:
            return None
        increments = [done - before[key][1] for key, (task, done) in current.items()
                      if key in before and before[key][0] is task and done >= before[key][1]]
        # A new Attempt/Task or reset establishes a new baseline, never a burst.
        return sum(increments) / (at - old_at) if increments else None


class SpeedTimeline:
    """A monotonic-time window, with no invented leading samples."""
    def __init__(self, window_seconds=60.0, gap_seconds=1.8, *, clock=time.monotonic):
        self.window = float(window_seconds)
        self.max_gap = float(gap_seconds)
        if not (math.isfinite(self.window) and math.isfinite(self.max_gap)
                and 0 < self.max_gap <= self.window):
            raise ValueError("invalid speed observation window")
        self.clock = clock
        self._samples: deque[SpeedSample] = deque(maxlen=8192)
        self._split = False

    def sample(self, speed, *, at=None) -> bool:
        at = self.clock() if at is None else float(at)
        bps = measured_bps(speed)
        if not math.isfinite(at) or (self._samples and at <= self._samples[-1].at):
            return False
        if bps is None:
            self._split = True
            return False
        self._samples.append(SpeedSample(at, bps, self._split))
        self._split = False
        cutoff = at - self.window
        while self._samples and self._samples[0].at < cutoff:
            self._samples.popleft()
        return True

    def snapshot(self, at=None) -> tuple[SpeedSample, ...]:
        now = self.clock() if at is None else float(at)
        return tuple(s for s in self._samples if now - self.window <= s.at <= now)

    def runs(self, at=None) -> tuple[tuple[SpeedSample, ...], ...]:
        out = []
        for s in self.snapshot(at):
            if not out or s.starts_run or s.at - out[-1][-1].at > self.max_gap:
                out.append([])
            out[-1].append(s)
        return tuple(tuple(row) for row in out)


class SpeedChart(QWidget):
    """Sixty-second download history with a cursor snapped to real observations."""
    def __init__(self, parent=None, *, window_seconds=60.0, clock=time.monotonic):
        super().__init__(parent)
        self.timeline = SpeedTimeline(window_seconds, clock=clock)
        self.byte_sampler = IntervalRateSampler(clock=clock)
        self.setMinimumSize(124, 60)
        self.setAccessibleName("真实下载速度曲线")
        self.setMouseTracking(True)
        self.setCursor(Qt.CrossCursor)
        self._cursor_x = None
        self.format_speed = lambda bps: _bytes(bps) + "/s"

    def mouseMoveEvent(self, event):
        self._cursor_x = event.position().x()
        self.update()

    def leaveEvent(self, event):
        self._cursor_x = None
        self.update()
        super().leaveEvent(event)

    def sample_at(self, x, now):
        """Never bridge gaps or return a sample from an unrelated run."""
        bounds = self.plot_bounds()
        if x is None or bounds.width() <= 0 or not bounds.left() <= x <= bounds.right():
            return None
        target = now - (bounds.right() - x) * self.timeline.window / bounds.width()
        for group in self.timeline.runs(now):
            if group[0].at <= target <= group[-1].at:
                return min(group, key=lambda s: abs(s.at - target))
            if math.isclose(group[-1].at, target, rel_tol=0, abs_tol=1e-7):
                return group[-1]
        return None

    def plot_bounds(self):
        return QRectF(self.rect()).adjusted(6, 5, -6, -5)


    @property
    def values(self) -> tuple[float, ...]:
        # Existing summary calls max(self.graph.values); keep that API safe.
        # The fallback is display only and is never plotted as a datapoint.
        return tuple(s.bps for s in self.timeline.snapshot()) or (0.0,)

    def sample(self, speed, *, at=None):
        accepted = self.timeline.sample(speed, at=at)
        self.update()  # The rolling axis advances even when the sample is invalid.
        return accepted

    def sample_tasks(self, tasks, *, at=None) -> float | None:
        """Preferred pulse API: get speed from freshly observed written bytes."""
        at = self.timeline.clock() if at is None else float(at)
        value = self.byte_sampler.observe(tasks, at=at)
        self.sample(value, at=at)
        return value

    def paintEvent(self, event):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        colors = getattr(self.window(), "colors", {})
        edge = QColor(colors.get("border", self.palette().mid().color()))
        ink = QColor(colors.get("accent", self.palette().highlight().color()))
        area_color = QColor(colors.get("blue", ink))
        bounds = self.plot_bounds()
        if bounds.width() <= 0 or bounds.height() <= 0:
            return
        p.setPen(QPen(edge, 1.0, Qt.PenStyle.DotLine))
        for fraction in (0, .5, 1):
            y = bounds.top() + bounds.height() * fraction
            p.drawLine(QPointF(bounds.left(), y), QPointF(bounds.right(), y))

        now = self.timeline.clock()
        groups = self.timeline.runs(now)
        peak = max((s.bps for group in groups for s in group), default=0.0)
        hovered = self.sample_at(self._cursor_x, now)
        maximum = None
        cursor = None
        scale = max(1.0, peak)
        start = now - self.timeline.window
        for group in groups:
            points = [
                QPointF(bounds.left() + bounds.width() * (s.at - start) / self.timeline.window,
                        bounds.bottom() - bounds.height() * (.90 * (s.bps / scale)))
                for s in group
            ]
            for sample, point in zip(group, points):
                if sample is hovered:
                    cursor = point
                if peak and sample.bps == peak:
                    maximum = point
            if len(points) > 1:
                line = QPainterPath(points[0])
                for point in points[1:]:
                    line.lineTo(point)
                fill = QPainterPath(line)
                fill.lineTo(points[-1].x(), bounds.bottom())
                fill.lineTo(points[0].x(), bounds.bottom())
                fill.closeSubpath()
                grad = QLinearGradient(0, bounds.top(), 0, bounds.bottom())
                dark = QColor(area_color)
                dark.setAlpha(65)
                clear = QColor(area_color)
                clear.setAlpha(6)
                grad.setColorAt(0, dark)
                grad.setColorAt(1, clear)
                p.fillPath(fill, grad)
                p.setPen(QPen(ink, 2))
                p.drawPath(line)
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(ink)
            p.drawEllipse(points[-1], 2.7, 2.7)

        panel = QColor(colors.get("panel", self.palette().window().color()))
        if maximum is not None:
            p.setPen(QPen(ink, 1.6))
            p.setBrush(panel)
            p.drawEllipse(maximum, 3.2, 3.2)
        if cursor is None:
            return
        p.setPen(QPen(ink, 1, Qt.DashLine))
        p.drawLine(QPointF(cursor.x(), bounds.top()), QPointF(cursor.x(), bounds.bottom()))
        p.setPen(QPen(panel, 1.5))
        p.setBrush(ink)
        p.drawEllipse(cursor, 4, 4)
        font = number_font(self.font())
        font.setPixelSize(12)
        p.setFont(font)
        ago = round(now - hovered.at)
        time_text = f"{ago} 秒前" if ago else "现在"
        speed = self.format_speed(hovered.bps)
        text = f"{time_text}   {speed}"
        metrics = p.fontMetrics()
        if metrics.horizontalAdvance(text) + 16 > self.width():
            text = speed
        width = min(self.width() - 2, metrics.horizontalAdvance(text) + 16)
        x = cursor.x() + 10
        if x + width > self.width():
            x = max(1, cursor.x() - width - 10)
        y = self.height() - 28 if cursor.y() < bounds.center().y() else 2
        box = QRectF(x, y, width, 26)
        p.setPen(QPen(edge, 1))
        p.setBrush(panel)
        p.drawRoundedRect(box, 6, 6)
        p.setPen(QColor(colors.get("text", self.palette().text().color())))
        p.drawText(box, Qt.AlignCenter, text)


@dataclass(frozen=True, slots=True)
class Segment:
    lane_id: int
    received: int
    total: int
    speed: float | None


def normalize_segments(lanes) -> tuple[Segment, ...]:
    """Validate the actual 4-tuple; never invent a range or another connection."""
    if not isinstance(lanes, (list, tuple)):
        return ()
    found = {}
    for row in lanes:
        if not isinstance(row, (list, tuple)) or len(row) != 4:
            continue
        lane_id, received, total, speed = row
        if any(type(x) is not int for x in (lane_id, received, total)):
            continue
        if not (lane_id > 0 and 0 <= received <= total and total > 0):
            continue
        if lane_id not in found:
            found[lane_id] = Segment(lane_id, received, total, measured_bps(speed))
    return tuple(found[k] for k in sorted(found))


def _bytes(num: int | float) -> str:
    size = num
    for unit in ("B", "KiB", "MiB", "GiB", "TiB", "PiB"):
        if size < 1024 or unit == "PiB":
            return (f"{size:.1f}" if unit != "B" else f"{size:.0f}") + " " + unit
        size /= 1024


class SegmentPanel(QWidget):
    """Call set_task(task) from the existing dialog's 500 ms refresh."""
    def __init__(self, parent=None):
        super().__init__(parent)
        self._numbers = ()
        self._shown: tuple[Segment, ...] = ()
        self._frame = None
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(6)
        self.heading = QLabel("当前分段")
        self.heading.setObjectName("strong")
        self.hint = QLabel()
        self.hint.setObjectName("dim")
        self.hint.setWordWrap(True)
        self.table = QTableWidget(0, 4)
        self.table.setAccessibleName("当前真实分段传输")
        self.table.verticalHeader().hide()
        self.table.verticalHeader().setDefaultSectionSize(30)
        self.table.setShowGrid(False)
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.setSelectionMode(QAbstractItemView.SelectionMode.NoSelection)
        self.table.setHorizontalHeaderLabels(["连接", "本段已下载 / 大小", "本段平均速度", "进度"])
        h = self.table.horizontalHeader()
        h.setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
        h.setSectionResizeMode(0, QHeaderView.ResizeMode.ResizeToContents)
        layout.addWidget(self.heading)
        layout.addWidget(self.hint)
        layout.addWidget(self.table, 1)
        self.set_task(None)

    def set_task(self, task) -> None:
        self.set_snapshot(getattr(task, "lanes", ()),
                          connections=getattr(task, "connections", 0),
                          range_ok=getattr(task, "range_ok", None))

    def set_snapshot(self, lanes, *, connections=None, range_ok=None) -> None:
        active = connections if type(connections) is int and connections >= 0 else None
        rows = normalize_segments(lanes) if active != 0 and range_ok is not False else ()
        frame = (rows, active, range_ok)
        if frame == self._frame:
            return
        self._frame = frame
        self._shown = rows
        if rows:
            caption = "只显示最近一次内核快照中的活动分段；编号是连接，不是文件区间编号。"
        elif active and range_ok is False:
            caption = "当前为单连接传输，没有分段数据。"
        elif active:
            caption = "活动连接已建立，正在等待首份真实分段快照。"
        else:
            caption = "暂无活动分段；未显示未分配或已结束的分段。"
        self.hint.setText(caption)
        self.table.setVisible(bool(rows))
        numbers = tuple(r.lane_id for r in rows)
        if numbers != self._numbers:
            self._numbers = numbers
            self.table.setRowCount(len(rows))
            for i, lane_id in enumerate(numbers):
                self.table.setItem(i, 0, QTableWidgetItem(f"#{lane_id:02}"))
                for j in (1, 2):
                    self.table.setItem(i, j, QTableWidgetItem())
                bar = QProgressBar()
                bar.setMinimum(0)
                bar.setMaximum(10000)
                bar.setAccessibleName(f"连接 {lane_id} 的分段进度")
                self.table.setCellWidget(i, 3, bar)
        for i, row in enumerate(rows):
            self.table.item(i, 1).setText(f"{_bytes(row.received)} / {_bytes(row.total)}")
            rate = "—" if row.speed is None else _bytes(row.speed) + "/s"
            self.table.item(i, 2).setText(rate)
            bar = self.table.cellWidget(i, 3)
            scaled = row.received * 10000 // row.total
            bar.setValue(scaled)
            bar.setFormat(f"{scaled / 100:.1f}%")
