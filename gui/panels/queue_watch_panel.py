"""Queue Watch GUI panel: configuration controls, table, and runner integration."""
import copy
import json
import os
from pathlib import Path
import time

from PyQt6.QtCore import QSignalBlocker, Qt, QTime, pyqtSignal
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

from gui.i18n import tr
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
ACTION_ROW_PADDING = 10  # QSS item padding above and below the cell widget, plus grid.


class QueueWatchPanel(QWidget):
    """Panel managing Queue Watch state, controls, table and background runner."""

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
        self._arm_checkboxes: dict[str, QCheckBox] = {}
        self._globals: GlobalSettings = GlobalSettings()
        self._applied_dry_run: bool | None = None
        self._watcher_status = "Idle"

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

        self.dry_run_cb = QCheckBox(tr("Dry-run"), self)
        self.dry_run_cb.setChecked(True)
        self.dry_run_cb.toggled.connect(self._on_mode_toggled)
        ctrl_layout.addWidget(self.dry_run_cb)

        self.lbl_session = QLabel(tr("Session:"), self)
        ctrl_layout.addWidget(self.lbl_session)
        self.session_start_edit = QTimeEdit(QTime(9, 0, 0), self)
        self.session_start_edit.setDisplayFormat("HH:mm:ss")
        self.session_start_edit.timeChanged.connect(self._on_control_changed)
        ctrl_layout.addWidget(self.session_start_edit)

        self.lbl_to = QLabel(tr("to"), self)
        ctrl_layout.addWidget(self.lbl_to)
        self.session_end_edit = QTimeEdit(QTime(12, 30, 0), self)
        self.session_end_edit.setDisplayFormat("HH:mm:ss")
        self.session_end_edit.timeChanged.connect(self._on_control_changed)
        ctrl_layout.addWidget(self.session_end_edit)

        self.add_watch_btn = QPushButton(tr("+ Add Watch"), self)
        self.add_btn = self.add_watch_btn
        self.add_watch_btn.clicked.connect(self._add_watch_dialog)
        ctrl_layout.addWidget(self.add_watch_btn)

        self.save_btn = QPushButton(tr("Save state"), self)
        self.save_btn.clicked.connect(lambda: self.save_state())
        ctrl_layout.addWidget(self.save_btn)

        self.reload_btn = QPushButton(tr("Reload"), self)
        self.reload_btn.clicked.connect(lambda: self.reload_state())
        ctrl_layout.addWidget(self.reload_btn)

        self.toggle_btn = QPushButton(tr("Start Watcher"), self)
        self.toggle_btn.clicked.connect(self._toggle_watcher)
        ctrl_layout.addWidget(self.toggle_btn)

        self.status_label = QLabel(tr("Idle"), self)
        self.status_label.setProperty("role", "qw-status-idle")
        ctrl_layout.addWidget(self.status_label)

        ctrl_layout.addStretch()
        layout.addLayout(ctrl_layout)

        # 3. Watch Table
        self.table = QTableWidget(self)
        self.table.setColumnCount(len(TABLE_COLUMNS))
        self.table.setHorizontalHeaderLabels([tr(c) for c in TABLE_COLUMNS])
        self.table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.ResizeToContents)
        self.table.horizontalHeader().setStretchLastSection(True)
        layout.addWidget(self.table)

    def _on_control_changed(self) -> None:
        self._update_start_button_state()

    def _on_mode_toggled(self) -> None:
        if self._applied_dry_run is not None:
            with QSignalBlocker(self.dry_run_cb):
                self.dry_run_cb.setChecked(self._applied_dry_run)
            return
        for watch in self.watches:
            if watch.action in ("buy", "sell") and watch.armed:
                watch.armed = False
                watch.arm_id = 0
                checkbox = self._arm_checkboxes.get(watch.id)
                if checkbox is not None:
                    with QSignalBlocker(checkbox):
                        checkbox.setChecked(False)
        self._update_start_button_state()

    def get_globals(self) -> GlobalSettings:
        g = copy.deepcopy(self._globals)
        g.dry_run = self.dry_run_cb.isChecked() if self._applied_dry_run is None else self._applied_dry_run
        g.session_start = self.session_start_edit.time().toString("HH:mm:ss")
        g.session_end = self.session_end_edit.time().toString("HH:mm:ss")
        return g

    def _update_start_button_state(self) -> None:
        g = self.get_globals()
        errs = validate_all(self.watches, g)
        valid = (len(errs) == 0 and len(self.watches) > 0)
        if not self.runner.is_running():
            self.toggle_btn.setEnabled(valid)
        else:
            self.toggle_btn.setEnabled(True)

    def render_table(self) -> None:
        """Render watch items into table rows and update warning banner."""
        self.table.setRowCount(len(self.watches))
        self._arm_checkboxes.clear()

        for row, w in enumerate(self.watches):
            self.table.setItem(row, 0, QTableWidgetItem(w.id))
            self.table.setItem(row, 1, QTableWidgetItem(w.symbol))
            self.table.setItem(row, 2, QTableWidgetItem(tr(w.queue_side.capitalize())))
            self.table.setItem(row, 3, QTableWidgetItem(tr(w.action)))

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
            cb.toggled.connect(lambda chk, r=row: self._on_arm_toggled(r, chk))
            cb_layout.addWidget(cb)
            self.table.setCellWidget(row, 10, cb_container)
            self._arm_checkboxes[w.id] = cb

            # Action buttons
            actions_widget = QWidget(self)
            act_layout = QHBoxLayout(actions_widget)
            act_layout.setContentsMargins(2, 2, 2, 2)

            edit_btn = QPushButton(tr("Edit"), actions_widget)
            edit_btn.clicked.connect(lambda _, r=row: self._edit_watch(r))
            act_layout.addWidget(edit_btn)

            del_btn = QPushButton(tr("Delete"), actions_widget)
            del_btn.setProperty("role", "delete-btn")
            del_btn.clicked.connect(lambda _, r=row: self._delete_watch(r))
            act_layout.addWidget(del_btn)

            self.table.setCellWidget(row, 11, actions_widget)
            self.table.setRowHeight(row, actions_widget.sizeHint().height() + ACTION_ROW_PADDING)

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
                tok = read_token(w.account)
                if not token_valid_for(tok, seconds=60.0, now=time.time()):
                    QMessageBox.warning(
                        self,
                        "Authentication Required",
                        f"Account #{w.account} has no valid session token (missing or expires in <60s).\n\n"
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
        """Confirm the applied mode, account, and size before arming."""
        try:
            qty = resolved_quantity(w)
        except Exception:
            qty = w.qty_value

        dialog = QMessageBox(self)
        dialog.setIcon(QMessageBox.Icon.Warning)
        dialog.setWindowTitle(tr("Arm Watch Confirmation"))
        dialog.setTextFormat(Qt.TextFormat.PlainText)
        dialog.setText(
            tr("Mode: {mode}\nSymbol: {symbol} ({isin})\nAction: {action}\n"
               "Order size: {qty:,} shares\nAccount: #{account}").format(
                mode=tr("Dry-run" if self.get_globals().dry_run else "Live"),
                symbol=w.symbol, isin=w.isin, action=tr(w.action),
                qty=qty, account=w.account,
            )
        )
        accept = dialog.addButton(tr("Arm watch"), QMessageBox.ButtonRole.AcceptRole)
        cancel = dialog.addButton(tr("Cancel"), QMessageBox.ButtonRole.RejectRole)
        dialog.setDefaultButton(cancel)
        dialog.exec()
        return dialog.clickedButton() is accept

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
            "globals": globals_to_dict(self.get_globals()),
            "watches": [watch_to_dict(w) for w in self.watches],
        }

        tmp_path = target_path.with_suffix(".tmp")
        tmp_path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
        os.replace(str(tmp_path), str(target_path))

    def reload_state(self, path: str | None = None) -> None:
        """Load state from file, filling defaults if missing."""
        if self._applied_dry_run is not None or self.runner.is_running():
            return
        target_path = Path(path or self.state_path)
        if not target_path.is_file():
            self._globals = GlobalSettings()
            with QSignalBlocker(self.dry_run_cb):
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
            with QSignalBlocker(self.dry_run_cb):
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
        else:
            self.banner_label.setVisible(False)
            self.save_state()
            self.runner.start(self.state_path, self.events_path)

    def _on_process_started(self) -> None:
        self._applied_dry_run = self.dry_run_cb.isChecked()
        self._watcher_status = "Running"
        self.dry_run_cb.setEnabled(False)
        self.reload_btn.setEnabled(False)
        self.status_label.setProperty("role", "qw-status-running")
        self._render_watcher_status()

    def _on_process_finished(self, exit_code: int) -> None:
        self._applied_dry_run = None
        self.dry_run_cb.setEnabled(True)
        self.reload_btn.setEnabled(True)
        if exit_code != 0:
            if any(w.action in ("sell", "buy") and w.armed for w in self.watches):
                self.banner_label.setText("Watcher stopped unexpectedly while trade watches were armed!")
                self.banner_label.setVisible(True)
                self.warning_emitted.emit("Watcher process exited unexpectedly")
            self._watcher_status = "Stopped (error)"
            self.status_label.setProperty("role", "qw-status-error")
        else:
            self._watcher_status = "Idle"
            self.status_label.setProperty("role", "qw-status-idle")
        self._render_watcher_status()
        self._update_start_button_state()

    def _render_watcher_status(self) -> None:
        running = self._applied_dry_run is not None
        self.toggle_btn.setText(tr("Stop Watcher" if running else "Start Watcher"))
        status = tr(self._watcher_status)
        if running:
            status = tr("Running: {mode}").format(mode=tr("Dry-run" if self._applied_dry_run else "Live"))
        self.status_label.setText(status)
        self.status_label.style().unpolish(self.status_label)
        self.status_label.style().polish(self.status_label)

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

    def retranslate_ui(self) -> None:
        self.dry_run_cb.setText(tr("Dry-run"))
        self.lbl_session.setText(tr("Session:"))
        self.lbl_to.setText(tr("to"))
        self.add_watch_btn.setText(tr("+ Add Watch"))
        self.save_btn.setText(tr("Save state"))
        self.reload_btn.setText(tr("Reload"))
        self._render_watcher_status()
        self.table.setHorizontalHeaderLabels([tr(c) for c in TABLE_COLUMNS])
        for row, watch in enumerate(self.watches):
            self.table.item(row, 2).setText(tr(watch.queue_side.capitalize()))
            self.table.item(row, 3).setText(tr(watch.action))
            actions = self.table.cellWidget(row, 11)
            if actions is not None:
                for button, text in zip(actions.findChildren(QPushButton), ("Edit", "Delete")):
                    button.setText(tr(text))
                self.table.setRowHeight(row, actions.sizeHint().height() + ACTION_ROW_PADDING)
