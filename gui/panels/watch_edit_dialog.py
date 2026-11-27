"""Modal editor dialog for creating or modifying a Queue Watch item."""
import copy
import threading
import time

from PyQt6.QtWidgets import (
    QComboBox,
    QDialog,
    QDoubleSpinBox,
    QFormLayout,
    QHBoxLayout,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QSpinBox,
    QVBoxLayout,
    QWidget,
)

from broker.tse import normalize_symbol
from gui.i18n import tr
from gui.tse_pool import POOL, SymbolResolveTask
from queue_watch.config import WatchSettings, validate_watch


class WatchEditDialog(QDialog):
    """Modal editor for creating or modifying a WatchSettings item."""

    def __init__(self, watch: WatchSettings | None = None, parent: QWidget | None = None):
        super().__init__(parent)
        self.setWindowTitle(tr("Edit Queue Watch") if watch else tr("Add Queue Watch"))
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
        self.resolve_btn = QPushButton(tr("Lookup"), self)
        self.resolve_btn.clicked.connect(self._lookup_symbol)
        # Changing the symbol invalidates the resolved ISIN/insCode/name
        # until a new Lookup is performed (GUI-9).
        self.symbol_edit.textChanged.connect(self._clear_resolved_identity)
        sym_row.addWidget(self.symbol_edit)
        sym_row.addWidget(self.resolve_btn)
        form.addRow(tr("Symbol:"), sym_row)

        self.name_edit = QLineEdit(self.watch.name, self)
        form.addRow(tr("Name:"), self.name_edit)

        self.isin_edit = QLineEdit(self.watch.isin, self)
        form.addRow(tr("ISIN:"), self.isin_edit)

        self.ins_code_edit = QLineEdit(self.watch.ins_code, self)
        form.addRow(tr("TSETMC insCode:"), self.ins_code_edit)

        # Queue Side & Action
        self.side_combo = QComboBox(self)
        for side in ("sell", "buy"):
            self.side_combo.addItem(tr(side.capitalize()), side)
        self.side_combo.setCurrentIndex(self.side_combo.findData(self.watch.queue_side))
        form.addRow(tr("Queue Side:"), self.side_combo)

        self.action_combo = QComboBox(self)
        for action in ("alarm", "sell", "buy"):
            self.action_combo.addItem(tr(action), action)
        self.action_combo.setCurrentIndex(self.action_combo.findData(self.watch.action))
        form.addRow(tr("Action:"), self.action_combo)

        # Signals
        sig = self.watch.signals
        self.drop_peak_edit = QDoubleSpinBox(self)
        self.drop_peak_edit.setRange(0, 100)
        self.drop_peak_edit.setValue(sig.drop_from_peak_pct or 0.0)
        form.addRow(tr("Drop from Peak (%):"), self.drop_peak_edit)

        self.drop_rate_edit = QDoubleSpinBox(self)
        self.drop_rate_edit.setRange(0, 100)
        self.drop_rate_edit.setValue(sig.drop_rate_pct or 0.0)
        form.addRow(tr("Drop Rate (%):"), self.drop_rate_edit)

        self.confirm_polls_edit = QSpinBox(self)
        self.confirm_polls_edit.setRange(1, 100)
        self.confirm_polls_edit.setValue(sig.confirm_polls)
        form.addRow(tr("Confirm Polls:"), self.confirm_polls_edit)

        # Sizing
        self.qty_mode_combo = QComboBox(self)
        for mode in ("shares", "percent"):
            self.qty_mode_combo.addItem(tr(mode), mode)
        self.qty_mode_combo.setCurrentIndex(self.qty_mode_combo.findData(self.watch.qty_mode))
        form.addRow(tr("Size Mode:"), self.qty_mode_combo)

        self.qty_value_edit = QDoubleSpinBox(self)
        self.qty_value_edit.setRange(0, 1_000_000_000)
        self.qty_value_edit.setValue(self.watch.qty_value)
        form.addRow(tr("Size Value:"), self.qty_value_edit)

        self.holding_edit = QSpinBox(self)
        self.holding_edit.setRange(0, 1_000_000_000)
        self.holding_edit.setValue(self.watch.holding)
        form.addRow(tr("Holding (shares):"), self.holding_edit)

        self.max_order_edit = QSpinBox(self)
        self.max_order_edit.setRange(0, 10_000_000)
        self.max_order_edit.setValue(self.watch.max_order)
        form.addRow(tr("Max Order (0=broker):"), self.max_order_edit)

        self.account_edit = QSpinBox(self)
        self.account_edit.setRange(1, 10)
        self.account_edit.setValue(self.watch.account)
        form.addRow(tr("Account #:"), self.account_edit)

        layout.addLayout(form)

        # Buttons
        btn_box = QHBoxLayout()
        self.save_btn = QPushButton(tr("Save"), self)
        self.save_btn.clicked.connect(self._on_save)
        self.cancel_btn = QPushButton(tr("Cancel"), self)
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
        """Clear resolved ISIN/insCode/name when the symbol changes (GUI-9)."""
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
        self.watch.queue_side = self.side_combo.currentData() or ""
        self.watch.action = self.action_combo.currentData() or ""

        drop_peak = self.drop_peak_edit.value()
        drop_rate = self.drop_rate_edit.value()
        # Preserve signal fields not represented in the editor (GUI-10).
        sig = self.watch.signals
        sig.drop_from_peak_pct = drop_peak if drop_peak > 0 else None
        sig.drop_rate_pct = drop_rate if drop_rate > 0 else None
        sig.confirm_polls = self.confirm_polls_edit.value()
        self.watch.signals = sig

        self.watch.qty_mode = self.qty_mode_combo.currentData() or ""
        self.watch.qty_value = self.qty_value_edit.value()
        self.watch.holding = self.holding_edit.value()
        self.watch.max_order = self.max_order_edit.value()
        self.watch.account = self.account_edit.value()

        errs = validate_watch(self.watch)
        if errs:
            QMessageBox.warning(self, "Validation Error", "\n".join(errs))
            return
        self.accept()
