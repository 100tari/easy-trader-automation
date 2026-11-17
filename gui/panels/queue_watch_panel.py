"""Queue Watch GUI panel: configuration controls, table, editor dialog and runner integration."""
import copy
import json
import os
from pathlib import Path
import threading
import time
from typing import Any

from PyQt6.QtCore import QObject, Qt, QTime, pyqtSignal
from PyQt6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDialog,
    QDoubleSpinBox,
    QFormLayout,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QSpinBox,
    QTableWidget,
    QTableWidgetItem,
    QTimeEdit,
    QVBoxLayout,
    QWidget,
)

from gui.panels.orders_panel import normalize_symbol
from gui.paths import default_queue_events_path, default_queue_state_path
from gui.tse_pool import POOL, SymbolResolveTask
from gui.watcher_runner import WatcherRunner
from queue_watch.tokens import read_token, token_valid_for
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
from queue_watch.signals import SignalConfig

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


class WatchEditDialog(QDialog):
    """Modal editor for creating or modifying a WatchSettings item."""

    def __init__(self, watch: WatchSettings | None = None, parent: QWidget | None = None):
        super().__init__(parent)
        self.setWindowTitle("Edit Queue Watch" if watch else "Add Queue Watch")
        self.setModal(True)
        self.watch = copy.deepcopy(watch) if watch else WatchSettings(id=f"w_{int(time.time()*1000)%100000}")
        self._lookup_cancel: threading.Event | None = None
        self._init_ui()

    def _init_ui(self) -> None:
        layout = QVBoxLayout(self)
        form = QFormLayout()

        # Symbol & Resolver
        sym_row = QHBoxLayout()
        self.symbol_edit = QLineEdit(self.watch.symbol, self)
        self.resolve_btn = QPushButton("Lookup", self)
        self.resolve_btn.clicked.connect(self._lookup_symbol)
        # Changing the symbol invalidates the resolved ISIN/insCode/name
        # until a new Lookup is performed (GUI-9).
        self.symbol_edit.textChanged.connect(self._clear_resolved_identity)
        sym_row.addWidget(self.symbol_edit)
        sym_row.addWidget(self.resolve_btn)
        form.addRow("Symbol:", sym_row)

        self.name_edit = QLineEdit(self.watch.name, self)
        form.addRow("Name:", self.name_edit)

        self.isin_edit = QLineEdit(self.watch.isin, self)
        form.addRow("ISIN:", self.isin_edit)

        self.ins_code_edit = QLineEdit(self.watch.ins_code, self)
        form.addRow("TSETMC insCode:", self.ins_code_edit)

        # Queue Side & Action
        self.side_combo = QComboBox(self)
        self.side_combo.addItems(["sell", "buy"])
        self.side_combo.setCurrentText(self.watch.queue_side)
        form.addRow("Queue Side:", self.side_combo)

        self.action_combo = QComboBox(self)
        self.action_combo.addItems(["alarm", "sell", "buy"])
        self.action_combo.setCurrentText(self.watch.action)
        form.addRow("Action:", self.action_combo)

        # Signals
        sig = self.watch.signals
        self.drop_peak_edit = QDoubleSpinBox(self)
        self.drop_peak_edit.setRange(0, 100)
        self.drop_peak_edit.setValue(sig.drop_from_peak_pct or 0.0)
        form.addRow("Drop from Peak (%):", self.drop_peak_edit)

        self.drop_rate_edit = QDoubleSpinBox(self)
        self.drop_rate_edit.setRange(0, 100)
        self.drop_rate_edit.setValue(sig.drop_rate_pct or 0.0)
        form.addRow("Drop Rate (%):", self.drop_rate_edit)

        self.confirm_polls_edit = QSpinBox(self)
        self.confirm_polls_edit.setRange(1, 100)
        self.confirm_polls_edit.setValue(sig.confirm_polls)
        form.addRow("Confirm Polls:", self.confirm_polls_edit)

        # Sizing
        self.qty_mode_combo = QComboBox(self)
        self.qty_mode_combo.addItems(["shares", "percent"])
        self.qty_mode_combo.setCurrentText(self.watch.qty_mode)
        form.addRow("Size Mode:", self.qty_mode_combo)

        self.qty_value_edit = QDoubleSpinBox(self)
        self.qty_value_edit.setRange(0, 1_000_000_000)
        self.qty_value_edit.setValue(self.watch.qty_value)
        form.addRow("Size Value:", self.qty_value_edit)

        self.holding_edit = QSpinBox(self)
        self.holding_edit.setRange(0, 1_000_000_000)
        self.holding_edit.setValue(self.watch.holding)
        form.addRow("Holding (shares):", self.holding_edit)

        self.max_order_edit = QSpinBox(self)
        self.max_order_edit.setRange(0, 10_000_000)
        self.max_order_edit.setValue(self.watch.max_order)
        form.addRow("Max Order (0=broker):", self.max_order_edit)

        self.account_edit = QSpinBox(self)
        self.account_edit.setRange(1, 10)
        self.account_edit.setValue(self.watch.account)
        form.addRow("Account #:", self.account_edit)

        layout.addLayout(form)

        # Buttons
        btn_box = QHBoxLayout()
        self.save_btn = QPushButton("Save", self)
        self.save_btn.clicked.connect(self._on_save)
        self.cancel_btn = QPushButton("Cancel", self)
        self.cancel_btn.clicked.connect(self.reject)
        btn_box.addStretch()
        btn_box.addWidget(self.cancel_btn)
        btn_box.addWidget(self.save_btn)
        layout.addLayout(btn_box)

    def _cancel_lookup(self) -> None:
        if self._lookup_cancel is not None:
            self._lookup_cancel.set()
            self._lookup_cancel = None

    def _lookup_symbol(self) -> None:
        sym = self.symbol_edit.text().strip()
        if not sym:
            return
        self._cancel_lookup()
        cancel_ev = threading.Event()
        self._lookup_cancel = cancel_ev
        self.resolve_btn.setEnabled(False)
        task = SymbolResolveTask(
            0, sym, cancel_ev,
            on_resolved=self._on_symbol_resolved,
            on_failed=self._on_symbol_failed,
        )
        POOL.start(task)

    def _on_symbol_resolved(self, _row_id: int, symbol: str, res: dict) -> None:
        self._lookup_cancel = None
        self.resolve_btn.setEnabled(True)
        if normalize_symbol(self.symbol_edit.text()) != normalize_symbol(symbol):
            return
        self.isin_edit.setText(res.get("symbolIsin", ""))
        self.name_edit.setText(res.get("symbolName", ""))
        self.ins_code_edit.setText(res.get("insCode", ""))

    def _on_symbol_failed(self, _row_id: int, _symbol: str, error_msg: str) -> None:
        self._lookup_cancel = None
        self.resolve_btn.setEnabled(True)
        self.name_edit.setToolTip(f"TSE lookup: {error_msg}")

    def _clear_resolved_identity(self) -> None:
        """Clear resolved ISIN/insCode/name when the symbol changes.

        The user must press Lookup again to re-resolve; otherwise the
        edited symbol would be paired with a stale (different instrument's)
        identity (GUI-9).
        """
        self._cancel_lookup()
        self.resolve_btn.setEnabled(True)
        self.isin_edit.setText("")
        self.ins_code_edit.setText("")
        self.name_edit.setText("")

    def done(self, result: int) -> None:
        self._cancel_lookup()
        super().done(result)

    def _on_save(self) -> None:
        self.watch.symbol = self.symbol_edit.text().strip()
        self.watch.name = self.name_edit.text().strip()
        self.watch.isin = self.isin_edit.text().strip()
        self.watch.ins_code = self.ins_code_edit.text().strip()
        self.watch.queue_side = self.side_combo.currentText()
        self.watch.action = self.action_combo.currentText()

        drop_peak = self.drop_peak_edit.value()
        drop_rate = self.drop_rate_edit.value()
        # Preserve signal fields not represented in the editor
        # (floor_shares, floor_rials, order_count_drop_pct, mode,
        # drop_rate_window_s, min_queue_shares, reference_size) so saving
        # does not silently reset them (GUI-10).
        sig = self.watch.signals
        sig.drop_from_peak_pct = drop_peak if drop_peak > 0 else None
        sig.drop_rate_pct = drop_rate if drop_rate > 0 else None
        sig.confirm_polls = self.confirm_polls_edit.value()
        self.watch.signals = sig

        self.watch.qty_mode = self.qty_mode_combo.currentText()
        self.watch.qty_value = self.qty_value_edit.value()
        self.watch.holding = self.holding_edit.value()
        self.watch.max_order = self.max_order_edit.value()
        self.watch.account = self.account_edit.value()

        errs = validate_watch(self.watch)
        if errs:
            QMessageBox.warning(self, "Validation Error", "\n".join(errs))
            return
        self.accept()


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

    def get_globals(self) -> GlobalSettings:
        g = copy.deepcopy(self._globals)
        g.dry_run = self.dry_run_cb.isChecked()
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
            w.arm_id = int(time.time())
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
