"""Queue Watch GUI panel: configuration controls, state file management, and runner lifecycle."""
import copy
import json
import os
from pathlib import Path
from typing import Any

from PyQt6.QtCore import QObject, QTime, pyqtSignal
from PyQt6.QtWidgets import (
    QCheckBox,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QTimeEdit,
    QVBoxLayout,
    QWidget,
)

from gui.paths import default_queue_events_path, default_queue_state_path
from gui.watcher_runner import WatcherRunner
from queue_watch.config import (
    GlobalSettings,
    WatchSettings,
    globals_from_dict,
    globals_to_dict,
    validate_all,
    watch_from_dict,
    watch_to_dict,
)


class QueueWatchPanel(QWidget):
    """Panel managing Queue Watch state, controls and background watcher process."""

    warning_emitted = pyqtSignal(str)
    event_received = pyqtSignal(dict)

    def __init__(
        self,
        parent: QWidget | None = None,
        state_path: str | None = None,
        events_path: str | None = None,
    ):
        super().__init__(parent)
        self.state_path = state_path or default_queue_state_path()
        self.events_path = events_path or default_queue_events_path()
        self.watches: list[WatchSettings] = []

        self.runner = WatcherRunner(self)
        self.runner.process_started.connect(self._on_process_started)
        self.runner.process_finished.connect(self._on_process_finished)
        self.runner.event_received.connect(self._on_event)
        self.runner.error.connect(self._on_runner_error)

        self._init_ui()
        self.reload_state()
        self._update_start_button_state()

    def _init_ui(self) -> None:
        layout = QVBoxLayout(self)

        # 1. Alert / Crash Banner
        self.banner_label = QLabel(self)
        self.banner_label.setProperty("role", "qw-banner-crash")
        self.banner_label.setVisible(False)
        layout.addWidget(self.banner_label)

        # 2. Controls Row
        ctrl_layout = QHBoxLayout()

        self.dry_run_cb = QCheckBox("Dry-run", self)
        self.dry_run_cb.setChecked(True)
        self.dry_run_cb.toggled.connect(self._on_control_changed)
        ctrl_layout.addWidget(self.dry_run_cb)

        ctrl_layout.addWidget(QLabel("Session:", self))
        self.session_start_edit = QTimeEdit(QTime(9, 0, 0), self)
        self.session_start_edit.setDisplayFormat("HH:mm:ss")
        self.session_start_edit.timeChanged.connect(self._on_control_changed)
        ctrl_layout.addWidget(self.session_start_edit)

        ctrl_layout.addWidget(QLabel("to", self))
        self.session_end_edit = QTimeEdit(QTime(12, 30, 0), self)
        self.session_end_edit.setDisplayFormat("HH:mm:ss")
        self.session_end_edit.timeChanged.connect(self._on_control_changed)
        ctrl_layout.addWidget(self.session_end_edit)

        self.save_btn = QPushButton("Save state", self)
        self.save_btn.clicked.connect(lambda: self.save_state())
        ctrl_layout.addWidget(self.save_btn)

        self.reload_btn = QPushButton("Reload", self)
        self.reload_btn.clicked.connect(lambda: self.reload_state())
        ctrl_layout.addWidget(self.reload_btn)

        self.toggle_btn = QPushButton("Start watcher", self)
        self.toggle_btn.clicked.connect(self._toggle_watcher)
        ctrl_layout.addWidget(self.toggle_btn)

        self.status_label = QLabel("Idle", self)
        self.status_label.setProperty("role", "qw-status-idle")
        ctrl_layout.addWidget(self.status_label)

        ctrl_layout.addStretch()
        layout.addLayout(ctrl_layout)

    def _on_control_changed(self) -> None:
        self._update_start_button_state()

    def get_globals(self) -> GlobalSettings:
        return GlobalSettings(
            dry_run=self.dry_run_cb.isChecked(),
            session_start=self.session_start_edit.time().toString("HH:mm:ss"),
            session_end=self.session_end_edit.time().toString("HH:mm:ss"),
        )

    def _update_start_button_state(self) -> None:
        g = self.get_globals()
        errs = validate_all(self.watches, g)
        valid = (len(errs) == 0 and len(self.watches) > 0)
        if not self.runner.is_running():
            self.toggle_btn.setEnabled(valid)
        else:
            self.toggle_btn.setEnabled(True)

    def save_state(self, path: str | None = None) -> None:
        """Atomic write of global settings and watches to state file."""
        target_path = Path(path or self.state_path)
        target_path.parent.mkdir(parents=True, exist_ok=True)

        data = {
            "globals": globals_to_dict(self.get_globals()),
            "watches": [watch_to_dict(w) for w in self.watches],
        }

        tmp_path = target_path.with_suffix(".tmp")
        tmp_path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
        os.replace(str(tmp_path), str(target_path))

    def reload_state(self, path: str | None = None) -> None:
        """Load state from file, filling defaults if missing."""
        target_path = Path(path or self.state_path)
        if not target_path.is_file():
            self.dry_run_cb.setChecked(True)
            self.session_start_edit.setTime(QTime(9, 0, 0))
            self.session_end_edit.setTime(QTime(12, 30, 0))
            self.watches = []
            self._update_start_button_state()
            return

        try:
            raw = json.loads(target_path.read_text(encoding="utf-8"))
            g = globals_from_dict(raw.get("globals", {}))
            self.dry_run_cb.setChecked(g.dry_run)
            self.session_start_edit.setTime(QTime.fromString(g.session_start, "HH:mm:ss"))
            self.session_end_edit.setTime(QTime.fromString(g.session_end, "HH:mm:ss"))
            self.watches = [watch_from_dict(w) for w in raw.get("watches", [])]
        except Exception:
            pass

        self._update_start_button_state()

    def _toggle_watcher(self) -> None:
        if self.runner.is_running():
            self.runner.stop()
        else:
            self.banner_label.setVisible(False)
            self.save_state()
            self.runner.start(self.state_path, self.events_path)

    def _on_process_started(self) -> None:
        self.toggle_btn.setText("Stop watcher")
        self.status_label.setText("Running")
        self.status_label.setProperty("role", "qw-status-running")

    def _on_process_finished(self, exit_code: int) -> None:
        self.toggle_btn.setText("Start watcher")
        if exit_code != 0:
            if any(w.action in ("sell", "buy") and w.armed for w in self.watches):
                self.banner_label.setText("Watcher stopped unexpectedly while trade watches were armed!")
                self.banner_label.setVisible(True)
                self.warning_emitted.emit("Watcher process exited unexpectedly")
            self.status_label.setText("Stopped (error)")
            self.status_label.setProperty("role", "qw-status-error")
        else:
            self.status_label.setText("Idle")
            self.status_label.setProperty("role", "qw-status-idle")
        self._update_start_button_state()

    def _on_event(self, event_data: dict) -> None:
        self.event_received.emit(event_data)

    def _on_runner_error(self, err: str) -> None:
        pass
