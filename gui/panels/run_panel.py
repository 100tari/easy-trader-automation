from PyQt6.QtCore import pyqtSignal
from PyQt6.QtWidgets import (
    QWidget, QVBoxLayout, QFormLayout, QLineEdit, QPushButton,
    QLabel, QPlainTextEdit, QGridLayout,
)

from gui.log_parsing import LABEL_RE
from gui.run_history import RunHistoryDialog

DEFAULTS = {
    "RAMP_START_TIME": "08:44:57.500",
    "TARGET_OPEN_TIME": "08:45:00.000",
    "SAFE_RATE_PER_SEC": "30",
    "ORDER_CAP": "8",
    "MAX_CONSECUTIVE_REAL_FAILURES": "5",
}


class RunPanel(QWidget):
    run_requested = pyqtSignal()
    run_now_requested = pyqtSignal()
    preview_requested = pyqtSignal()
    stop_requested = pyqtSignal()

    def __init__(self, env: dict, parent=None):
        super().__init__(parent)
        self._counters: dict[int, dict] = {}  # account_idx -> {"sent": int, "accepted": int}
        self._counter_labels: dict[int, QLabel] = {}
        self._running = False
        self._live_available = True
        self._run_now_available = True
        self._preview_available = True
        try:
            self._order_cap = int(env.get("ORDER_CAP", DEFAULTS["ORDER_CAP"]))
        except (ValueError, TypeError):
            self._order_cap = int(DEFAULTS["ORDER_CAP"])

        outer = QVBoxLayout(self)
        header = QLabel("Run")
        header.setProperty("role", "section-header")
        outer.addWidget(header)

        form = QFormLayout()
        self.ramp_field = QLineEdit(env.get("RAMP_START_TIME", DEFAULTS["RAMP_START_TIME"]))
        self.target_field = QLineEdit(env.get("TARGET_OPEN_TIME", DEFAULTS["TARGET_OPEN_TIME"]))
        self.rate_field = QLineEdit(env.get("SAFE_RATE_PER_SEC", DEFAULTS["SAFE_RATE_PER_SEC"]))
        self.cap_field = QLineEdit(env.get("ORDER_CAP", DEFAULTS["ORDER_CAP"]))
        self.breaker_field = QLineEdit(env.get("MAX_CONSECUTIVE_REAL_FAILURES", DEFAULTS["MAX_CONSECUTIVE_REAL_FAILURES"]))
        form.addRow("Ramp start", self.ramp_field)
        form.addRow("Target open", self.target_field)
        form.addRow("Rate/sec", self.rate_field)
        form.addRow("Order cap", self.cap_field)
        form.addRow("Failure breaker", self.breaker_field)
        outer.addLayout(form)

        self.run_button = QPushButton("Run")
        self.run_button.setProperty("role", "primary")
        self.run_button.clicked.connect(self.run_requested.emit)
        outer.addWidget(self.run_button)

        self.run_now_button = QPushButton("Run Now")
        self.run_now_button.setToolTip("Skip the ramp/target wait and submit orders immediately")
        self.run_now_button.clicked.connect(self.run_now_requested.emit)
        outer.addWidget(self.run_now_button)

        self.preview_button = QPushButton("Preview orders")
        self.preview_button.setToolTip("Show the broker's order payload without login or submission")
        self.preview_button.clicked.connect(self.preview_requested.emit)
        outer.addWidget(self.preview_button)

        self.stop_button = QPushButton("Stop")
        self.stop_button.setToolTip("Terminate the running script")
        self.stop_button.setEnabled(False)
        self.stop_button.clicked.connect(self.stop_requested.emit)
        outer.addWidget(self.stop_button)

        self.history_button = QPushButton("History")
        self.history_button.clicked.connect(self._on_history_clicked)
        outer.addWidget(self.history_button)

        self.counters_grid = QGridLayout()
        outer.addLayout(self.counters_grid)

        outer.addWidget(QLabel("Log"))
        self.log_view = QPlainTextEdit()
        self.log_view.setReadOnly(True)
        outer.addWidget(self.log_view, stretch=1)

    def get_timing_config(self) -> dict:
        return {
            "RAMP_START_TIME": self.ramp_field.text(),
            "TARGET_OPEN_TIME": self.target_field.text(),
            "SAFE_RATE_PER_SEC": self.rate_field.text(),
            "ORDER_CAP": self.cap_field.text(),
            "MAX_CONSECUTIVE_REAL_FAILURES": self.breaker_field.text(),
        }

    def set_timing_config(self, timing: dict) -> None:
        self.ramp_field.setText(timing.get("RAMP_START_TIME", DEFAULTS["RAMP_START_TIME"]))
        self.target_field.setText(timing.get("TARGET_OPEN_TIME", DEFAULTS["TARGET_OPEN_TIME"]))
        self.rate_field.setText(timing.get("SAFE_RATE_PER_SEC", DEFAULTS["SAFE_RATE_PER_SEC"]))
        self.cap_field.setText(timing.get("ORDER_CAP", DEFAULTS["ORDER_CAP"]))
        self.breaker_field.setText(timing.get("MAX_CONSECUTIVE_REAL_FAILURES", DEFAULTS["MAX_CONSECUTIVE_REAL_FAILURES"]))
        try:
            self._order_cap = int(self.cap_field.text())
        except (ValueError, TypeError):
            pass

    def set_running(self, running: bool) -> None:
        self._running = running
        self.run_button.setEnabled(not running and self._live_available)
        self.run_now_button.setEnabled(not running and self._run_now_available)
        self.preview_button.setEnabled(not running and self._preview_available)
        self.stop_button.setEnabled(running)

    def set_broker_availability(self, *, live: bool, run_now: bool, preview: bool) -> None:
        self._live_available = live
        self._run_now_available = run_now
        self._preview_available = preview
        self.set_running(self._running)

    def clear_log(self) -> None:
        """Start of a new run: drop the previous run's log and counters."""
        self.log_view.clear()
        for label in self._counter_labels.values():
            self.counters_grid.removeWidget(label)
            label.deleteLater()
        self._counter_labels.clear()
        self._counters.clear()

    def attach_runner(self, runner) -> None:
        runner.log_line.connect(self._on_log_line)
        runner.attempt_logged.connect(self._on_attempt)
        runner.run_meta_logged.connect(self._on_run_meta)
        runner.finished.connect(self._on_finished)

    def _on_log_line(self, line: str) -> None:
        self.log_view.appendPlainText(line)

    def _on_run_meta(self, meta: dict) -> None:
        try:
            self._order_cap = int(meta.get("order_cap", self._order_cap))
        except (ValueError, TypeError):
            pass
        try:
            num_accounts = int(meta.get("num_accounts", 0))
        except (ValueError, TypeError):
            num_accounts = 0
        for idx in range(1, num_accounts + 1):
            self._ensure_counter_row(idx)

    def _on_attempt(self, entry: dict) -> None:
        label = entry.get("label", "")
        match = LABEL_RE.match(label)
        if not match:
            return
        idx = int(match.group(1))
        row = self._ensure_counter_row(idx)
        counters = self._counters[idx]
        counters["sent"] += 1
        if entry.get("classification") == "accepted":
            counters["accepted"] += 1
        row.setText(f"#{idx}: {counters['sent']} sent / {counters['accepted']} accepted / {self._order_cap} cap")

    def _ensure_counter_row(self, idx: int) -> QLabel:
        if idx not in self._counters:
            self._counters[idx] = {"sent": 0, "accepted": 0}
            label = QLabel(f"#{idx}: 0 sent / 0 accepted / {self._order_cap} cap")
            label.setProperty("role", "numeric")
            self.counters_grid.addWidget(label, idx, 0)
            self._counter_labels[idx] = label
        return self._counter_labels[idx]

    def _on_finished(self, exit_code: int) -> None:
        self.set_running(False)
        self.log_view.appendPlainText(f"--- process exited with code {exit_code} ---")

    def _on_history_clicked(self) -> None:
        dialog = RunHistoryDialog(parent=self)
        dialog.exec()
