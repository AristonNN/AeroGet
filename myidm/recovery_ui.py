"""Qt controls for interrupted downloads and queue recovery."""

from __future__ import annotations

import time
from dataclasses import asdict
from pathlib import Path

from PySide6.QtCore import Qt, QTimer
from PySide6.QtNetwork import QNetworkInformation
from PySide6.QtWidgets import (
    QCheckBox,
    QDialog,
    QFileDialog,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QSpinBox,
    QVBoxLayout,
)

from .core import proxy as routes
from .core import recovery as rec
from .core.dl import Task


class BusyDialog(QDialog):
    def reject(self):
        if not self.busy:
            super().reject()


class RecoveryControls:
    def init_recovery(self):
        self.budget = rec.SpaceBudget()
        self.policy = rec.Policy()
        for k, v in asdict(self.policy).items():
            value = self.prefs.value("recovery/" + k, v, type=type(v))
            setattr(self.policy, k, value)
        self.policy.interval = max(1, min(30, self.policy.interval))
        self.policy.ceiling = max(5, min(600, self.policy.ceiling))
        self.policy.limit = max(0, min(100, self.policy.limit))
        self._last_beat = time.time()
        self._reachability = None
        if QNetworkInformation.loadDefaultBackend():
            self._reachability = QNetworkInformation.instance()
            self._reachability.reachabilityChanged.connect(self.on_reachability)

    def show_recovery(self):
        dlg = QDialog(self)
        dlg.setWindowTitle("稳定性与恢复")
        dlg.setMinimumWidth(530)
        box = QVBoxLayout(dlg)
        box.setContentsMargins(24, 22, 24, 22)
        box.setSpacing(12)
        fields = {}
        box.addWidget(self._label("稳定性与恢复", "title"))
        box.addWidget(self._label("恢复时只会重新启动中断的任务。手动暂停的任务保持暂停。", "dim"))
        for key, label in [
            ("network", "网络中断后自动重连"),
            ("proxy", "代理中断时等待恢复并自动重试（始终禁止回退直连）"),
            ("disk", "空间不足或文件占用时定期重新检查"),
            ("backup", "保留上一份有效断点和任务队列"),
            ("verify", "下载后重新读取文件，校验每个数据块"),
            ("auto_crash", "异常退出后，下次启动时自动恢复中断的任务"),
            ("auto_open", "正常退出后，下次启动时继续当时运行的任务"),
        ]:
            field = QCheckBox(label)
            field.setChecked(getattr(self.policy, key))
            fields[key] = field
            box.addWidget(field)
        grid = QGridLayout()
        grid.setVerticalSpacing(9)
        for row, (k, label, a, b) in enumerate(
            [
                ("limit", "自动重试次数", 0, 100),
                ("ceiling", "最长重试间隔", 5, 600),
                ("interval", "保存断点间隔", 1, 30),
            ]
        ):
            sp = QSpinBox()
            sp.setRange(a, b)
            if a:
                sp.setSuffix(" 秒")
            else:
                sp.setSpecialValueText("不限次数")
            sp.setValue(getattr(self.policy, k))
            fields[k] = sp
            grid.addWidget(QLabel(label), row, 0)
            sp.setButtonSymbols(QSpinBox.NoButtons)
            sp.setAlignment(Qt.AlignCenter)
            controls = QHBoxLayout()
            for text, slot in (("−", sp.stepDown), ("+", sp.stepUp)):
                b = QPushButton(text)
                b.setObjectName("step")
                b.setAutoRepeat(True)
                b.setAutoDefault(False)
                b.setFixedSize(32, 34)
                b.clicked.connect(slot)
                controls.addWidget(b)
                if text == "−":
                    controls.addWidget(sp, 1)
            grid.addLayout(controls, row, 1)
        box.addLayout(grid)
        hint = self._label("下载中任务将在下次开始或重连时使用新设置。服务器指定的等待时间优先。", "muted")
        hint.setWordWrap(True)
        box.addWidget(hint)
        buttons = QHBoxLayout()
        buttons.addStretch()
        cancel = QPushButton("取消")
        cancel.clicked.connect(dlg.reject)
        buttons.addWidget(cancel)
        save = QPushButton("保存设置")
        save.setObjectName("primary")
        save.clicked.connect(dlg.accept)
        buttons.addWidget(save)
        box.addLayout(buttons)
        if dlg.exec():
            for k, f in fields.items():
                v = f.isChecked() if isinstance(f, QCheckBox) else f.value()
                self.prefs.setValue("recovery/" + k, v)
                setattr(self.policy, k, v)
            self.prefs.sync()
            for row, it in enumerate(self.items):
                if it.status not in rec.WAITING:
                    continue
                allow = (
                    self.policy.disk
                    if it.status in ("磁盘不足", "文件占用")
                    else (self.policy.network and (not it.proxy or self.policy.proxy))
                )
                if not allow:
                    it.retry_at = 0
                    it.status = "已暂停"
                    self._refresh_row(row)
            self._save_queue()
        dlg.deleteLater()

    def on_reachability(self, reach):
        if reach == QNetworkInformation.Reachability.Online:
            self.recover_due(True)

    def recover_due(self, wake=False):
        if self._closing or not hasattr(self, "table"):
            return
        now = time.time()
        wake = wake or now - self._last_beat > 5
        self._last_beat = now
        refresh = False
        for row, it in enumerate(self.items):
            if it.status not in rec.WAITING or it.atask is not None or not it.retry_at:
                continue
            if now >= it.retry_at or (wake and it.status in ("等待网络", "等待代理")):
                it.status = "排队"
                it.retry_at = 0
                it.task = None
                refresh = True
            self._refresh_row(row)
        if refresh:
            self._schedule()

    def recovery_boot(self):
        if any(it.status == "排队" for it in self.items):
            self._schedule()

    def _on_phase(self, it, status):
        if it in self.items and it.atask is not None and it.status in rec.ACTIVE:
            it.status = status
            self._refresh_row(self.items.index(it))

    def _on_failure(self, it, exc):
        if it not in self.items:
            return
        if it.status in ("已暂停", "已取消") or self._closing:
            self._on_state(it, it.status if it.status == "已取消" else "已暂停", "")
            return
        if it.task and it.task.done_bytes > it.done_at_start:
            it.attempt = 0
        status, delay = self.policy.decide(exc, it.proxy, it.attempt)
        if "校验失败" in str(exc):
            status, delay = "校验失败", None
        it.retry_at = 0
        if delay is not None:
            it.retry_at = time.time() + delay
            it.attempt += 1
        message = str(exc) or type(exc).__name__
        if getattr(it,"media",""):
            from .media_ui import safe_error
            message = safe_error(exc)
        if it.proxy:
            message = message.replace(it.proxy, "已配置的代理")
            if status == "等待代理" and not isinstance(exc, routes.Unavailable):
                reason = "传输超时" if isinstance(exc, TimeoutError) else "连接中断"
                message = (
                    f"{routes.MODES[routes.mode_of(it.proxy)]} · {reason}，请检查代理或节点（{message}）"
                )
        text = f"{status} · {message}"
        if it.retry_at:
            text += f" · 第 {it.attempt} 次重试，等待 {delay} 秒"
        self._log(f"{it.dest.name}  {text}")
        self._on_state(it, status, text)

    def _one_stopped(self):
        selected = self._selected_rows()
        if len(selected) != 1:
            return None
        it = self.items[selected[0]]
        if it.atask is not None or it.status in ("排队", "完成", "已取消"):
            return None
        return it

    def _hold_item(self):
        it = self._one_stopped()
        if it and it.status in rec.WAITING:
            # A timer must not resume the task while the user is migrating its partial file.
            it.retry_at = 0
            it.status = "已暂停"
            self._refresh_row(self.items.index(it))
            self._save_queue()
            self.summary()
        return it

    def _busy(self, work, label):
        dlg = BusyDialog(self)
        dlg.busy = True
        dlg.setWindowFlag(Qt.WindowCloseButtonHint, False)
        dlg.setWindowTitle("任务恢复")
        dlg.setMinimumWidth(420)
        box = QVBoxLayout(dlg)
        box.setContentsMargins(26, 26, 26, 26)
        box.addWidget(self._label(label, "strong"))
        box.addWidget(self._label("保留原始文件，检查完成后再应用更改。", "muted"))
        future = self.runner.submit(work)
        if "比对" in label:
            stop = QPushButton("取消检查")
            stop.clicked.connect(future.cancel)
            box.addWidget(stop)
        timer = QTimer(dlg)

        def poll():
            if future.done():
                timer.stop()
                dlg.busy = False
                dlg.accept()

        timer.timeout.connect(poll)
        timer.start(60)
        dlg.exec()
        dlg.deleteLater()
        if future.cancelled():
            raise ValueError("已取消检查，原下载信息保持不变")
        return future.result()

    def validate_item(self, it, url):
        same = rec.origin(it.url) == rec.origin(url)
        headers = it.headers.copy() if same else {}
        task = Task(url, it.dest, proxy=it.proxy, headers=headers)
        result = self._busy(task.validate_remote(), "正在比对文件版本与已下载数据…")
        return result, headers

    def check_item(self):
        it = self._hold_item()
        if not it:
            return
        try:
            (total, done, bad), _ = self.validate_item(it, it.url)
            text = f"已核实 {done / 1048576:.2f} MiB，文件总量 {total / 1048576:.2f} MiB。"
            if bad:
                text += f"\n有 {bad / 1048576:.2f} MiB 数据损坏或缺失，重试时会补下。"
            QMessageBox.information(self, "检查结果", text)
        except Exception as exc:
            QMessageBox.warning(self, "检查未通过", str(exc))

    def change_link(self):
        it = self._hold_item()
        if not it:
            return
        dlg = QDialog(self)
        dlg.setWindowTitle("更新下载地址")
        dlg.setMinimumWidth(540)
        box = QVBoxLayout(dlg)
        box.setContentsMargins(22, 22, 22, 22)
        box.setSpacing(14)
        box.addWidget(self._label("更新下载地址", "title"))
        name = QLabel()
        name.setTextFormat(Qt.PlainText)
        name.setText(it.dest.name)
        name.setWordWrap(True)
        box.addWidget(name)
        entry = QLineEdit()
        entry.setPlaceholderText("粘贴同一文件的新 HTTP / HTTPS 直链")
        box.addWidget(entry)
        note = self._label(
            "新地址会先通过原网络设置核验。跨站更新会清除原请求头。无法确认版本时可能需要重新读取全部已下载区间。",
            "dim",
        )
        note.setWordWrap(True)
        box.addWidget(note)
        go = QPushButton("验证并更新")
        go.setObjectName("primary")
        go.clicked.connect(dlg.accept)
        box.addWidget(go)
        if not dlg.exec():
            dlg.deleteLater()
            return
        url = entry.text().strip()
        dlg.deleteLater()
        try:
            (_, verified, bad), headers = self.validate_item(it, url)
            if it not in self.items or it.atask is not None:
                return
            old = (it.url, it.headers, it.error, it.status, it.retry_at, it.task)
            it.url, it.headers, it.error, it.status, it.retry_at, it.task = (
                url,
                headers,
                "",
                "已暂停",
                0,
                None,
            )
            if not self._save_queue():
                it.url, it.headers, it.error, it.status, it.retry_at, it.task = old
                raise OSError("任务队列写入失败，未更改链接")
            it.attempt = 0
            it.done = verified
            self._refresh_row(self.items.index(it))
            self.summary()
            if (
                QMessageBox.question(
                    self, "地址已更新", f"可保留 {verified / 1048576:.2f} MiB。现在继续下载吗？"
                )
                == QMessageBox.Yes
            ):
                self.queue_one(it)
        except Exception as exc:
            QMessageBox.warning(self, "地址未更新", str(exc))

    def queue_one(self, it):
        it.status, it.attempt, it.retry_at, it.error, it.task = "排队", 0, 0, "", None
        it.delete_on_cancel = False
        self._refresh_row(self.items.index(it))
        self._schedule()

    def change_folder(self):
        it = self._hold_item()
        if not it:
            return
        folder = QFileDialog.getExistingDirectory(self, "更改未完成任务的保存位置", str(it.dest.parent))
        if not folder:
            return
        new = Path(folder) / it.dest.name
        if new == it.dest:
            return
        if any(x.dest == new for x in self.items):
            QMessageBox.warning(self, "无法迁移", "此位置已被其他任务使用")
            return
        old = it.dest
        try:
            copied = self._busy(rec.complete_io(rec.copy_partial, old, new), "正在复制并核对临时文件…")
            previous = it.status, it.error, it.task, it.retry_at
            it.dest, it.status, it.error, it.task, it.retry_at = new, "已暂停", "", None, 0
            if not self._save_queue():
                it.dest = old
                it.status, it.error, it.task, it.retry_at = previous
                raise OSError("新队列保存失败，原文件仍保留在原位置")
            self._refresh_row(self.items.index(it))
            self.summary()
            for path in copied:
                try:
                    path.unlink(missing_ok=True)
                except OSError:
                    self._log("已迁移，旧临时文件未能清理")
            QMessageBox.information(self, "保存位置已更新", f"新位置为 {new}\n点击「继续」恢复下载。")
        except Exception as exc:
            QMessageBox.warning(self, "迁移未完成", str(exc))
