import threading

from PyQt6.QtCore import Qt, QTimer
from PyQt6.QtWidgets import (
    QWidget, QVBoxLayout, QHBoxLayout, QLabel, QPushButton,
    QCheckBox, QTableWidget, QHeaderView, QLineEdit,
)

from broker.tse import normalize_symbol
from gui.i18n import tr
from gui.tse_pool import POOL, SymbolResolveTask
from gui.widgets.buy_sell_switch import BuySellSwitch
from gui.widgets.price_widget import PriceWidget

COLUMNS = ["Symbol", "Name", "ISIN (Optional)", "Price", "Qty", "Side", ""]


class OrdersPanel(QWidget):
    def __init__(self, orders: list, parent=None):
        super().__init__(parent)
        self._active_resolvers: dict[int, threading.Event] = {}
        # row_id -> normalized symbol last sent for lookup. Lets the debounce
        # timer and editingFinished (which both fire for one edit) share a
        # single request instead of cancelling and re-issuing it.
        self._last_requested: dict[int, str] = {}
        self._next_row_id = 0

        outer = QVBoxLayout(self)
        outer.setContentsMargins(8, 8, 8, 8)

        header_layout = QHBoxLayout()
        self.header_title = QLabel(tr("Target Orders"))
        self.header_title.setProperty("role", "section-header")
        header_layout.addWidget(self.header_title)
        header_layout.addStretch(1)
        self.show_isin = QCheckBox(tr("Show ISIN"))
        header_layout.addWidget(self.show_isin)
        outer.addLayout(header_layout)

        toolbar = QHBoxLayout()
        self.refresh_button = QPushButton(tr("🔄 Refresh TSE"))
        self.refresh_button.setToolTip(tr("Re-fetch latest TSE prices, limits, and details for all orders"))
        self.refresh_button.clicked.connect(self._refresh_all_symbols)
        toolbar.addWidget(self.refresh_button)

        self.add_button = QPushButton(tr("+ Add Order"))
        self.remove_button = QPushButton(tr("- Remove Selected"))
        self.add_button.clicked.connect(self._add_blank_row)
        self.remove_button.clicked.connect(self._remove_selected_row)
        toolbar.addWidget(self.add_button)
        toolbar.addWidget(self.remove_button)
        toolbar.addStretch()
        outer.addLayout(toolbar)

        self.table = QTableWidget(0, len(COLUMNS))
        self.table.setHorizontalHeaderLabels([tr(c) for c in COLUMNS])
        self.table.verticalHeader().setDefaultSectionSize(48)
        self.table.verticalHeader().setVisible(False)

        header = self.table.horizontalHeader()
        header.setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)      # Symbol
        header.setSectionResizeMode(2, QHeaderView.ResizeMode.Interactive)  # ISIN (Optional)
        header.setSectionResizeMode(3, QHeaderView.ResizeMode.Interactive)  # Price
        header.setSectionResizeMode(4, QHeaderView.ResizeMode.Interactive)  # Qty
        header.setSectionResizeMode(5, QHeaderView.ResizeMode.Fixed)        # Side
        header.setSectionResizeMode(6, QHeaderView.ResizeMode.Fixed)        # Actions

        # Name (column 1) stays populated internally -- make_order_payload()
        # sends symbolName to the broker, so it can't be dropped from the
        # data -- it's just hidden from the visible table; Symbol alone is
        # enough for the user to work from.
        self.table.setColumnHidden(1, True)
        self.table.setColumnHidden(2, True)
        self.show_isin.toggled.connect(lambda visible: self.table.setColumnHidden(2, not visible))

        self.table.setColumnWidth(0, 115)
        self.table.setColumnWidth(2, 135)
        self.table.setColumnWidth(3, 148)
        self.table.setColumnWidth(4, 80)
        self.table.setColumnWidth(5, 110)
        self.table.setColumnWidth(6, 38)

        outer.addWidget(self.table)

        for order in orders:
            self._add_row(order)

    def _create_side_switch_widget(self, side: int) -> tuple[QWidget, BuySellSwitch]:
        container = QWidget()
        layout = QHBoxLayout(container)
        layout.setContentsMargins(4, 2, 4, 2)
        layout.setAlignment(Qt.AlignmentFlag.AlignCenter)
        switch = BuySellSwitch(initial_side=side, parent=container)
        layout.addWidget(switch)
        return container, switch

    def _create_delete_button_widget(self) -> tuple[QWidget, QPushButton]:
        container = QWidget()
        layout = QHBoxLayout(container)
        layout.setContentsMargins(2, 2, 2, 2)
        layout.setAlignment(Qt.AlignmentFlag.AlignCenter)
        btn = QPushButton("✕")
        btn.setProperty("role", "delete-btn")
        btn.setToolTip("Delete this order")
        btn.setFixedSize(26, 26)
        layout.addWidget(btn)
        return container, btn

    def _add_row(self, order: dict) -> None:
        self._next_row_id += 1
        row_id = self._next_row_id

        row = self.table.rowCount()
        self.table.insertRow(row)

        symbol_val = order.get("symbol", "")
        isin_val = order.get("symbolIsin", "")
        if isin_val and not symbol_val:
            self.show_isin.setChecked(True)
        name_val = order.get("symbolName", "")
        price_val = order.get("price", "")
        qty_val = str(order.get("quantity", "")) if order.get("quantity") is not None else ""
        side_val = 1 if order.get("side") in (1, "sell", "SELL") else 0

        # 0: Symbol Input (QLineEdit with instant resolution on editing)
        sym_input = QLineEdit(symbol_val)
        sym_input.setProperty("row_id", row_id)
        sym_input.setPlaceholderText("Symbol")
        sym_input.setProperty("role", "symbol-input")
        sym_input.setToolTip("Enter stock ticker symbol (e.g. وبملت, بتیس, شستا)")
        self.table.setCellWidget(row, 0, sym_input)

        # 1: Name Input (QLineEdit)
        name_input = QLineEdit(name_val)
        name_input.setProperty("row_id", row_id)
        name_input.setPlaceholderText("Company Name")
        name_input.setToolTip("Company / Fund title (auto-resolved from TSE)")
        self.table.setCellWidget(row, 1, name_input)

        # 2: ISIN Input (QLineEdit)
        isin_input = QLineEdit(isin_val)
        isin_input.setProperty("row_id", row_id)
        isin_input.setPlaceholderText("ISIN (Optional)")
        isin_input.setToolTip("TSE Instrument ISIN (optional)")
        self.table.setCellWidget(row, 2, isin_input)

        # 3: Price Widget (with live min/max chips)
        price_widget = PriceWidget(initial_price=price_val)
        price_widget.setProperty("row_id", row_id)
        self.table.setCellWidget(row, 3, price_widget)

        # 4: Quantity Input (QLineEdit)
        qty_input = QLineEdit(qty_val)
        qty_input.setProperty("row_id", row_id)
        qty_input.setPlaceholderText("Qty")
        qty_input.setAlignment(Qt.AlignmentFlag.AlignRight)
        qty_input.setToolTip("Quantity of shares")
        self.table.setCellWidget(row, 4, qty_input)

        # 5: Side Slider Switch
        switch_container, switch = self._create_side_switch_widget(side_val)
        switch_container.setProperty("row_id", row_id)
        self.table.setCellWidget(row, 5, switch_container)

        # 6: Action Delete Button
        del_container, del_btn = self._create_delete_button_widget()
        del_container.setProperty("row_id", row_id)
        del_btn.clicked.connect(lambda _, b=del_btn: self._remove_row_by_widget(b))
        self.table.setCellWidget(row, 6, del_container)

        # Wire debounce timer for symbol input
        debounce_timer = QTimer(sym_input)
        debounce_timer.setSingleShot(True)
        debounce_timer.setInterval(300)
        debounce_timer.timeout.connect(lambda inp=sym_input: self._trigger_symbol_resolution_for_input(inp))
        sym_input._debounce_timer = debounce_timer
        sym_input.textChanged.connect(
            lambda text, rid=row_id, tmr=debounce_timer: self._on_symbol_text_changed(rid, text, tmr)
        )
        sym_input.editingFinished.connect(lambda inp=sym_input: self._trigger_symbol_resolution_for_input(inp))

        # If symbol is present initially, trigger background lookup
        if symbol_val:
            self._trigger_symbol_resolution_for_input(sym_input)

    def _find_row_by_row_id(self, row_id: int) -> int:
        for r in range(self.table.rowCount()):
            sym_w = self.table.cellWidget(r, 0)
            if sym_w and sym_w.property("row_id") == row_id:
                return r
        return -1

    def _find_row_for_widget(self, widget: QWidget) -> int:
        for r in range(self.table.rowCount()):
            for c in range(self.table.columnCount()):
                cell_w = self.table.cellWidget(r, c)
                if cell_w == widget or (cell_w and cell_w.isAncestorOf(widget)):
                    return r
        return -1

    def _on_symbol_text_changed(self, row_id: int, text: str, debounce_timer: QTimer) -> None:
        """Immediately clear resolved identity when normalized symbol changes (Task 25 / GUI-1)."""
        if normalize_symbol(text) == self._last_requested.get(row_id):
            return
        self._cancel_resolver_for_row(row_id)
        self._last_requested.pop(row_id, None)
        self._clear_instrument_identity(row_id)
        debounce_timer.start()

    def _trigger_symbol_resolution_for_input(self, sym_input: QLineEdit, force: bool = False) -> None:
        row_id = sym_input.property("row_id")
        if not row_id:
            return

        row = self._find_row_by_row_id(row_id)
        if row < 0:
            return

        symbol = sym_input.text().strip()
        if not symbol:
            self._cancel_resolver_for_row(row_id)
            self._last_requested.pop(row_id, None)
            self._clear_instrument_identity(row_id)
            return

        normalized = normalize_symbol(symbol)
        if not force and self._last_requested.get(row_id) == normalized:
            return  # already requested (or resolved) for this exact symbol

        if row_id in self._active_resolvers:
            self._cancel_resolver_for_row(row_id)
        self._last_requested[row_id] = normalized  # after the cancel, which forgets it

        name_w = self.table.cellWidget(row, 1)
        if isinstance(name_w, QLineEdit) and not name_w.text().strip():
            name_w.setPlaceholderText("Resolving TSE...")

        cancel_event = threading.Event()
        self._active_resolvers[row_id] = cancel_event
        task = SymbolResolveTask(
            row_id, symbol, cancel_event,
            on_resolved=self._on_symbol_resolved,
            on_failed=self._on_symbol_failed,
            force=force,
        )
        POOL.start(task)

    def _on_symbol_resolved(self, row_id: int, symbol: str, data: dict) -> None:
        self._active_resolvers.pop(row_id, None)

        target_row = self._find_row_by_row_id(row_id)
        if target_row < 0:
            return

        sym_input = self.table.cellWidget(target_row, 0)
        if isinstance(sym_input, QLineEdit):
            current_text = sym_input.text().strip()
            if normalize_symbol(current_text) != normalize_symbol(symbol):
                return

        # Update Name
        name_w = self.table.cellWidget(target_row, 1)
        resolved_name = str(data.get("symbolName", "")).strip()
        if isinstance(name_w, QLineEdit) and resolved_name:
            name_w.setText(resolved_name)
            name_w.setToolTip(resolved_name)
            name_w.setPlaceholderText("Company Name")

        # Update ISIN
        isin_w = self.table.cellWidget(target_row, 2)
        resolved_isin = str(data.get("symbolIsin", "")).strip()
        if isinstance(isin_w, QLineEdit) and resolved_isin:
            isin_w.setText(resolved_isin)
            isin_w.setToolTip(resolved_isin)

        # Show current bands without changing the operator's limit.
        pw = self.table.cellWidget(target_row, 3)
        if isinstance(pw, PriceWidget):
            pw.set_range(data.get("sta_min"), data.get("sta_max"))

    def _on_symbol_failed(self, row_id: int, symbol: str, error_msg: str) -> None:
        self._active_resolvers.pop(row_id, None)
        self._last_requested.pop(row_id, None)  # allow a retry on next blur/edit
        # A failed lookup must not leave a stale ISIN/price band attached to
        # the (now changed) symbol.
        self._clear_instrument_identity(row_id)
        target_row = self._find_row_by_row_id(row_id)
        if target_row < 0:
            return

        name_w = self.table.cellWidget(target_row, 1)
        if isinstance(name_w, QLineEdit):
            name_w.setPlaceholderText("Company Name")
            name_w.setToolTip(f"TSE lookup: {error_msg}")

    def _clear_instrument_identity(self, row_id: int) -> None:
        """Clear the resolved name, ISIN and price limits for a row.

        Called when the symbol is changed or a lookup fails, so get_orders()
        never exports a symbol paired with a stale (different instrument's)
        ISIN or price band.
        """
        row = self._find_row_by_row_id(row_id)
        if row < 0:
            return
        name_w = self.table.cellWidget(row, 1)
        if isinstance(name_w, QLineEdit):
            name_w.setText("")
            name_w.setPlaceholderText("Company Name")
            name_w.setToolTip("")
        isin_w = self.table.cellWidget(row, 2)
        if isinstance(isin_w, QLineEdit):
            isin_w.setText("")
            isin_w.setToolTip("")
        pw = self.table.cellWidget(row, 3)
        if isinstance(pw, PriceWidget):
            pw.set_range(None, None)

    def _add_blank_row(self) -> None:
        self._add_row({})
        new_row = self.table.rowCount() - 1
        if new_row >= 0:
            sym_input = self.table.cellWidget(new_row, 0)
            if isinstance(sym_input, QLineEdit):
                sym_input.setFocus()

    def _remove_selected_row(self) -> None:
        row = self.table.currentRow()
        if row >= 0:
            sym_w = self.table.cellWidget(row, 0)
            if sym_w:
                self._cancel_resolver_for_row(sym_w.property("row_id"))
            self.table.removeRow(row)

    def _remove_row_by_widget(self, btn: QPushButton) -> None:
        row = self._find_row_for_widget(btn)
        if row >= 0:
            sym_w = self.table.cellWidget(row, 0)
            if sym_w:
                self._cancel_resolver_for_row(sym_w.property("row_id"))
            self.table.removeRow(row)

    def _cancel_resolver_for_row(self, row_id: int) -> None:
        if row_id in self._active_resolvers:
            self._active_resolvers.pop(row_id).set()
            # The cancelled lookup never reports back, so forget it or a
            # later identical request would be skipped as "already requested".
            self._last_requested.pop(row_id, None)

    def _get_row_side(self, row: int) -> int:
        switch_container = self.table.cellWidget(row, 5)
        if switch_container:
            switch = switch_container.findChild(BuySellSwitch)
            if switch:
                return switch.get_side()
        return 0

    def _refresh_all_symbols(self) -> None:
        for row in range(self.table.rowCount()):
            sym_w = self.table.cellWidget(row, 0)
            if isinstance(sym_w, QLineEdit):
                symbol = sym_w.text().strip()
                if symbol:
                    self._trigger_symbol_resolution_for_input(sym_w, force=True)

    def set_orders(self, orders: list) -> None:
        for row_id in list(self._active_resolvers.keys()):
            self._cancel_resolver_for_row(row_id)
        self.table.setRowCount(0)
        for order in orders:
            self._add_row(order)

    def get_orders(self) -> list:
        orders = []
        for row in range(self.table.rowCount()):
            def get_text(col):
                w = self.table.cellWidget(row, col)
                if isinstance(w, QLineEdit):
                    return w.text().strip()
                return ""

            symbol = get_text(0)
            name = get_text(1)
            isin = get_text(2)
            qty_text = get_text(4)

            # Retrieve price from PriceWidget in col 3
            price = 0.0
            pw = self.table.cellWidget(row, 3)
            if isinstance(pw, PriceWidget):
                price = pw.get_price()

            # Retrieve side from BuySellSwitch widget in col 5
            side = self._get_row_side(row)

            qty: int = 0
            if qty_text:
                try:
                    qty = int(qty_text)
                except ValueError:
                    qty = 0

            # Ignore completely blank rows
            if not symbol and not isin and price == 0 and qty == 0:
                continue

            order_dict: dict = {
                "price": price,
                "quantity": qty,
                "side": side,
            }

            if symbol:
                order_dict["symbol"] = symbol
            if isin:
                order_dict["symbolIsin"] = isin
            if name:
                order_dict["symbolName"] = name

            orders.append(order_dict)
        return orders

    def retranslate_ui(self) -> None:
        self.header_title.setText(tr("Target Orders"))
        self.show_isin.setText(tr("Show ISIN"))
        self.refresh_button.setText(tr("🔄 Refresh TSE"))
        self.refresh_button.setToolTip(tr("Re-fetch latest TSE prices, limits, and details for all orders"))
        self.add_button.setText(tr("+ Add Order"))
        self.remove_button.setText(tr("- Remove Selected"))
        self.table.setHorizontalHeaderLabels([tr(c) for c in COLUMNS])
        for row in range(self.table.rowCount()):
            sym_w = self.table.cellWidget(row, 0)
            if isinstance(sym_w, QLineEdit):
                sym_w.setPlaceholderText(tr("Symbol"))
            pw = self.table.cellWidget(row, 3)
            if isinstance(pw, PriceWidget):
                pw.price_input.setPlaceholderText(tr("Price"))
            del_w = self.table.cellWidget(row, 6)
            if del_w:
                btn = del_w.findChild(QPushButton)
                if btn:
                    btn.setToolTip(tr("Delete this order"))
            switch_w = self.table.cellWidget(row, 5)
            if switch_w:
                sw = switch_w.findChild(BuySellSwitch)
                if sw:
                    sw.update()

    def closeEvent(self, event) -> None:
        for cancel_event in list(self._active_resolvers.values()):
            cancel_event.set()
        from gui.tse_pool import POOL
        POOL.waitForDone(msecs=5000)
        super().closeEvent(event)
