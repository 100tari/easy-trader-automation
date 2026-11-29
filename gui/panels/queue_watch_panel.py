"""Queue Watch GUI panel: configuration controls, table, and runner integration."""
import copy
import json
import os
from pathlib import Path
import time

from PyQt6.QtCore import Qt, QTime, pyqtSignal
from PyQt6.QtWidgets import (
    QCheckBox,
    QDialog,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QMessageBox,
    QPushButton,
    QTableWidget,
    QTableWidgetItem,
    QTimeEdit,
    QVBoxLayout,
    QWidget,
)

from broker.browser import profile_path
from broker.registry import DEFAULT_BROKER, FARABI_BROKER
from gui.panels.watch_edit_dialog import WatchEditDialog
from gui.paths import default_queue_events_path, default_queue_state_path
from gui.watcher_runner import WatcherRunner
from queue_watch.config import (
    GlobalSettings,
    WatchSettings,
    combined_quantity_warnings,
    globals_from_dict,
    globals_to_dict,
    resolved_quantity,
    strip_runtime,
    validate_all,
    validate_watch,
    watch_from_dict,
    watch_to_dict,
)
from queue_watch.tokens import read_token, token_valid_for

TABLE_COLUMNS = [
    "ID",
    "Symbol",
    "Side",
    "Action",
    "Thresholds",
    "Size",
    "Account",
    "Status",
    "Queue Vol",
    "Source",
    "Armed",
    "Actions",
]


class QueueWatchPanel(QWidget):
    """Panel managing Queue Watch state, controls, table and background runner."""

    warning_emitted = pyqtSignal(str)
    event_received = pyqtSignal(dict)

    def __init__(
        self,
        parent: QWidget | None = None,
        state_path: str | None = None,
        events_path: str | None = None,
        env_path: str = ".env",
    ):
        super().__init__(parent)
        self.state_path = state_path or default_queue_state_path()
        self.events_path = events_path or default_queue_events_path()
        self.env_path = env_path
        self._broker_id: str | None = DEFAULT_BROKER
        self.watches: list[WatchSettings] = []
        self._arm_checkboxes: dict[str, QCheckBox] = {}
        self._globals: GlobalSettings = GlobalSettings()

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

        self.broker_notice = QLabel("Queue Watch: public TSETMC alerts only. Trading requires Mofid.", self)
        self.broker_notice.hide()
        layout.addWidget(self.broker_notice)

        # 1. Alert & Warning Banners
        self.banner_label = QLabel(self)
        self.banner_label.setProperty("role", "qw-banner-crash")
        self.banner_label.setVisible(False)
        layout.addWidget(self.banner_label)

        self.warning_banner = QLabel(self)
        self.warning_banner.setProperty("role", "qw-banner-crash")
        self.warning_banner.setVisible(False)
        layout.addWidget(self.warning_banner)

        # 2. Controls Row
        ctrl_layout = QHBoxLayout()

        self.dry_run_cb = QCheckBox("Dry-run", self)
        self.dry_run_cb.setChecked(True)
        self.dry_run_cb.toggled.connect(self._on_dry_run_changed)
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

        self.add_watch_btn = QPushButton("+ Add watch", self)
        self.add_watch_btn.clicked.connect(self._add_watch_dialog)
        ctrl_layout.addWidget(self.add_watch_btn)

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

        # 3. Watch Table
        self.table = QTableWidget(self)
        self.table.setColumnCount(len(TABLE_COLUMNS))
        self.table.setHorizontalHeaderLabels(TABLE_COLUMNS)
        self.table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.ResizeToContents)
        self.table.horizontalHeader().setStretchLastSection(True)
        layout.addWidget(self.table)

    def _on_control_changed(self) -> None:
        self._update_start_button_state()

    def _on_dry_run_changed(self, dry_run: bool) -> None:
        if self._broker_id == FARABI_BROKER and not dry_run:
            # A dry-run arming must never silently become a live Farabi trade.
            changed = False
            for watch in self.watches:
                if watch.armed and watch.action != "alarm":
                    watch.armed, watch.arm_id = False, 0
                    changed = True
            if changed:
                self.render_table()
                self.save_state()
        self._update_start_button_state()

    def get_globals(self) -> GlobalSettings:
        g = copy.deepcopy(self._globals)
        g.dry_run = self.dry_run_cb.isChecked()
        g.session_start = self.session_start_edit.time().toString("HH:mm:ss")
        g.session_end = self.session_end_edit.time().toString("HH:mm:ss")
        return g

    def _update_start_button_state(self) -> None:
        g = self.get_globals()
        errs = validate_all(self.watches, g)
        valid = self._broker_id is not None and not errs and bool(self.watches)
        if not self.runner.is_running():
            self.toggle_btn.setEnabled(valid)
        else:
            self.toggle_btn.setEnabled(True)

    def set_broker(self, broker_id: str | None) -> None:
        if self._broker_id == broker_id:
            return
        self._broker_id = broker_id
        if broker_id == FARABI_BROKER:
            self.broker_notice.setText("Farabi: authenticated order book with TSETMC fallback; trade watches require a saved login.")
        else:
            self.broker_notice.setText("This broker uses public TSETMC alerts only. Trading is disabled.")
        self.broker_notice.setVisible(broker_id != DEFAULT_BROKER)
        disarming = False
        for watch in self.watches:
            if watch.armed and watch.action != "alarm":
                watch.armed = False
                watch.arm_id = 0
                disarming = True
        self.render_table()
        if disarming:
            self.save_state()

    def render_table(self) -> None:
        """Render watch items into table rows and update warning banner."""
        self.table.setRowCount(len(self.watches))
        self._arm_checkboxes.clear()

        for row, w in enumerate(self.watches):
            can_arm = self._broker_id in (DEFAULT_BROKER, FARABI_BROKER) or w.action == "alarm"
            if not can_arm:
                w.armed = False
                w.arm_id = 0
            self.table.setItem(row, 0, QTableWidgetItem(w.id))
            self.table.setItem(row, 1, QTableWidgetItem(w.symbol))
            self.table.setItem(row, 2, QTableWidgetItem(w.queue_side))
            self.table.setItem(row, 3, QTableWidgetItem(w.action))

            sig_desc = []
            if w.signals.drop_from_peak_pct:
                sig_desc.append(f"Peak -{w.signals.drop_from_peak_pct}%")
            if w.signals.drop_rate_pct:
                sig_desc.append(f"Rate -{w.signals.drop_rate_pct}%")
            self.table.setItem(row, 4, QTableWidgetItem(", ".join(sig_desc) or "-"))

            size_str = f"{w.qty_value:,.0f} ({w.qty_mode})" if w.action != "alarm" else "-"
            self.table.setItem(row, 5, QTableWidgetItem(size_str))
            self.table.setItem(row, 6, QTableWidgetItem(str(w.account)))
            self.table.setItem(row, 7, QTableWidgetItem("waiting"))
            self.table.setItem(row, 8, QTableWidgetItem("-"))
            self.table.setItem(row, 9, QTableWidgetItem("-"))

            # Armed checkbox
            cb_container = QWidget(self)
            cb_layout = QHBoxLayout(cb_container)
            cb_layout.setContentsMargins(4, 2, 4, 2)
            cb_layout.setAlignment(Qt.AlignmentFlag.AlignCenter)
            cb = QCheckBox(cb_container)
            cb.setChecked(w.armed)
            cb.setEnabled(can_arm)
            cb.toggled.connect(lambda chk, r=row: self._on_arm_toggled(r, chk))
            cb_layout.addWidget(cb)
            self.table.setCellWidget(row, 10, cb_container)
            self._arm_checkboxes[w.id] = cb

            # Action buttons
            actions_widget = QWidget(self)
            act_layout = QHBoxLayout(actions_widget)
            act_layout.setContentsMargins(2, 2, 2, 2)

            edit_btn = QPushButton("Edit", actions_widget)
            edit_btn.clicked.connect(lambda _, r=row: self._edit_watch(r))
            act_layout.addWidget(edit_btn)

            del_btn = QPushButton("Delete", actions_widget)
            del_btn.setProperty("role", "delete-btn")
            del_btn.clicked.connect(lambda _, r=row: self._delete_watch(r))
            act_layout.addWidget(del_btn)

            self.table.setCellWidget(row, 11, actions_widget)

        # Combined quantity warnings
        warns = combined_quantity_warnings(self.watches)
        if warns:
            self.warning_banner.setText("\n".join(warns))
            self.warning_banner.setVisible(True)
        else:
            self.warning_banner.setVisible(False)

        self._update_start_button_state()

    def get_arm_checkbox(self, row: int) -> QCheckBox | None:
        if 0 <= row < len(self.watches):
            w = self.watches[row]
            return self._arm_checkboxes.get(w.id)
        return None

    def _on_arm_toggled(self, row: int, checked: bool) -> None:
        if not (0 <= row < len(self.watches)):
            return
        w = self.watches[row]
        if checked and w.action != "alarm" and self._broker_id not in (DEFAULT_BROKER, FARABI_BROKER):
            self.render_table()
            return
        if checked:
            errs = validate_watch(w)
            if errs:
                QMessageBox.warning(self, "Invalid Watch", "\n".join(errs))
                cb = self.get_arm_checkbox(row)
                if cb:
                    cb.blockSignals(True)
                    cb.setChecked(False)
                    cb.blockSignals(False)
                return

            if w.action in ("sell", "buy"):
                if self._broker_id == FARABI_BROKER:
                    verified = self.dry_run_cb.isChecked() or profile_path(
                        FARABI_BROKER, w.account, Path(self.env_path).absolute().parent,
                    ).is_dir()
                else:
                    tok = read_token(w.account, self.env_path)
                    verified = token_valid_for(tok, seconds=60.0, now=time.time())
                if not verified:
                    QMessageBox.warning(
                        self,
                        "Authentication Required",
                        f"Account #{w.account} has no usable saved session.\n\n"
                        f"Please log in to Account #{w.account} on the Accounts tab before arming a trade watch.",
                    )
                    cb = self.get_arm_checkbox(row)
                    if cb:
                        cb.blockSignals(True)
                        cb.setChecked(False)
                        cb.blockSignals(False)
                    return

                if not self._confirm_arm_trade(w):
                    cb = self.get_arm_checkbox(row)
                    if cb:
                        cb.blockSignals(True)
                        cb.setChecked(False)
                        cb.blockSignals(False)
                    return

            w.armed = True
            w.arm_id = int(time.time() * 1000)
        else:
            w.armed = False
            w.arm_id = 0

        self.save_state()
        self._update_start_button_state()

    def _confirm_arm_trade(self, w: WatchSettings) -> bool:
        """Prompt user to confirm live trade arming with resolved quantity snapshot."""
        try:
            qty = resolved_quantity(w)
        except Exception as e:
            qty = w.qty_value

        msg = (
            f"Are you sure you want to arm live {w.action.upper()} for {w.symbol}?\n\n"
            f"Broker: {self._broker_id}\n"
            f"Symbol: {w.symbol} ({w.isin})\n"
            f"Action: {w.action.upper()}\n"
            f"Order Size: {qty:,} shares\n"
            f"Account: #{w.account}\n"
        )
        res = QMessageBox.question(
            self,
            f"Confirm {w.action.upper()} Arming",
            msg,
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
        )
        return res == QMessageBox.StandardButton.Yes

    def _add_watch_dialog(self) -> None:
        dlg = WatchEditDialog(parent=self)
        if dlg.exec() == QDialog.DialogCode.Accepted:
            self.watches.append(dlg.watch)
            self.render_table()
            self.save_state()

    def _edit_watch(self, row: int) -> None:
        if 0 <= row < len(self.watches):
            dlg = WatchEditDialog(watch=self.watches[row], parent=self)
            if dlg.exec() == QDialog.DialogCode.Accepted:
                edited = dlg.watch
                # Editing an armed trade watch must not silently convert an
                # alarm into a live trade, nor change a live trade without
                # re-confirmation (binding plan requires a fresh arm per edit).
                if edited.armed and edited.action in ("sell", "buy"):
                    if not self._confirm_arm_trade(edited):
                        edited.armed = False
                        edited.arm_id = 0
                self.watches[row] = edited
                self.render_table()
                self.save_state()

    def _delete_watch(self, row: int) -> None:
        if 0 <= row < len(self.watches):
            del self.watches[row]
            self.render_table()
            self.save_state()

    def save_state(self, path: str | None = None) -> None:
        """Atomic write of global settings and watches to state file."""
        target_path = Path(path or self.state_path)
        target_path.parent.mkdir(parents=True, exist_ok=True)

        data = {
            "broker": self._broker_id,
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
            self._globals = GlobalSettings()
            self.dry_run_cb.setChecked(True)
            self.session_start_edit.setTime(QTime(9, 0, 0))
            self.session_end_edit.setTime(QTime(12, 30, 0))
            self.watches = []
            self.render_table()
            return

        try:
            raw = json.loads(target_path.read_text(encoding="utf-8"))
            # Arm state does not survive app restarts; require manual re-arm.
            raw = strip_runtime(raw)
            g = globals_from_dict(raw.get("globals", {}))
            self._globals = g
            self.dry_run_cb.setChecked(g.dry_run)
            self.session_start_edit.setTime(QTime.fromString(g.session_start, "HH:mm:ss"))
            self.session_end_edit.setTime(QTime.fromString(g.session_end, "HH:mm:ss"))
            self.watches = [watch_from_dict(w) for w in raw.get("watches", [])]
        except Exception:
            pass

        self.render_table()

    def _toggle_watcher(self) -> None:
        if self.runner.is_running():
            self.runner.stop()
        elif self._broker_id is not None:
            self.banner_label.setVisible(False)
            self.save_state()
            self.runner.start(
                self.state_path, self.events_path,
                extra_args=["--broker", self._broker_id, "--env", self.env_path],
            )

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
        ev_type = event_data.get("event")
        watch_id = event_data.get("watch_id")
        payload = event_data.get("payload", {})

        if watch_id:
            row = next((r for r, w in enumerate(self.watches) if w.id == watch_id), None)
            if row is not None:
                if ev_type == "status":
                    self.table.setItem(row, 7, QTableWidgetItem(payload.get("state", "")))
                    vol = payload.get("queue_volume", 0)
                    self.table.setItem(row, 8, QTableWidgetItem(f"{vol:,}"))
                    self.table.setItem(row, 9, QTableWidgetItem(payload.get("source", "")))
                elif ev_type == "state_changed":
                    self.table.setItem(row, 7, QTableWidgetItem(payload.get("to", "")))
                elif ev_type == "fired":
                    w = self.watches[row]
                    w.armed = False
                    w.arm_id = 0
                    cb = self.get_arm_checkbox(row)
                    if cb:
                        cb.blockSignals(True)
                        cb.setChecked(False)
                        cb.blockSignals(False)
                    self.save_state()

        self.event_received.emit(event_data)

    def _on_runner_error(self, err: str) -> None:
        pass
