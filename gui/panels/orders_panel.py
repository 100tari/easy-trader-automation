import threading
import time
import requests

from PyQt6.QtCore import Qt, QTimer
from PyQt6.QtWidgets import (
    QWidget, QVBoxLayout, QHBoxLayout, QLabel, QPushButton,
    QTableWidget, QHeaderView, QLineEdit,
)

from gui.tse_pool import POOL, SymbolResolveTask
from gui.widgets.buy_sell_switch import BuySellSwitch
from gui.widgets.price_widget import PriceWidget

COLUMNS = ["Symbol", "Name", "ISIN (Optional)", "Price", "Qty", "Side", ""]


def normalize_symbol(s: str) -> str:
    """Normalizes Persian/Arabic characters and whitespace."""
    if not s:
        return ""
    return s.replace("ي", "ی").replace("ك", "ک").replace("\u200c", "").strip()


# Successful lookups are cached briefly: every symbol edit, blur and row
# reload used to hit pytse_client (and TSETMC) again for the same data.
# Daily limits don't change intraday, so a minute is plenty fresh; the
# Refresh button passes force=True to bypass it.
RESOLVE_CACHE_TTL_SECONDS = 60.0
_resolve_cache: dict[str, tuple[float, dict]] = {}
_resolve_cache_lock = threading.Lock()


def clear_resolve_cache() -> None:
    with _resolve_cache_lock:
        _resolve_cache.clear()


def resolve_tse_ticker_cancellable(symbol: str, cancel_event: threading.Event | None = None,
                                   force: bool = False) -> dict | None:
    """
    Cached wrapper around _fetch_tse_ticker. Only successes are cached, and
    callers get a copy so mutating a result can't poison the cache.
    """
    sym = normalize_symbol(symbol)
    if not sym:
        return None

    if not force:
        with _resolve_cache_lock:
            hit = _resolve_cache.get(sym)
        if hit is not None and time.monotonic() - hit[0] < RESOLVE_CACHE_TTL_SECONDS:
            return dict(hit[1])

    result = _fetch_tse_ticker(sym, cancel_event)
    if result is not None:
        with _resolve_cache_lock:
            _resolve_cache[sym] = (time.monotonic(), dict(result))
    return result


def _fetch_tse_ticker(sym: str, cancel_event: threading.Event | None = None) -> dict | None:
    """
    Robustly resolves ticker metadata (ISIN, title, daily min/max limits)
    using pytse_client with an online TSETMC search fallback for all stocks/funds (including بتیس).

    If cancel_event is set (checked once, between the pytse_client attempt
    and the HTTP fallback loop below), returns None early without starting
    the second blocking network call.
    """
    # 1. Try pytse_client Ticker directly
    try:
        import pytse_client as tse
        t = tse.Ticker(sym)
        isin = getattr(t, "instrument_id", "") or ""
        title = getattr(t, "title", "") or sym
        inscode = getattr(t, "index", "") or ""
        sta_min = getattr(t, "sta_min", None)
        sta_max = getattr(t, "sta_max", None)
        yesterday = getattr(t, "yesterday_price", None)
        last_p = getattr(t, "last_price", None)
        if isin or title:
            return {
                "symbol": sym,
                "symbolIsin": isin,
                "symbolName": title,
                "insCode": str(inscode) if inscode else "",
                "sta_min": float(sta_min) if sta_min is not None and sta_min > 0 else None,
                "sta_max": float(sta_max) if sta_max is not None and sta_max > 0 else None,
                "yesterday_price": float(yesterday) if yesterday is not None else None,
                "last_price": float(last_p) if last_p is not None else None,
            }
    except Exception:
        pass

    if cancel_event is not None and cancel_event.is_set():
        return None

    # 2. Try online TSETMC search fallback for funds, new listings, or alternate spellings
    for q in [sym, sym.replace("ی", "ي").replace("ک", "ك")]:
        try:
            url = f"https://old.tsetmc.com/tsev2/data/search.aspx?skey={q}"
            resp = requests.get(url, headers={"User-Agent": "Mozilla/5.0"}, timeout=4)
            if resp.status_code == 200 and resp.text:
                for item in resp.text.strip().split(";"):
                    if not item:
                        continue
                    tokens = item.split(",")
                    if len(tokens) >= 3:
                        inscode = tokens[2]
                        matched_sym = tokens[0].replace("ي", "ی").replace("ك", "ک").strip()
                        matched_title = tokens[1].replace("ي", "ی").replace("ك", "ک").strip()
                        matched_isin = tokens[3] if len(tokens) > 3 else ""

                        try:
                            import pytse_client as tse
                            t = tse.Ticker("", index=inscode)
                            sta_min = getattr(t, "sta_min", None)
                            sta_max = getattr(t, "sta_max", None)
                            yesterday = getattr(t, "yesterday_price", None)
                            last_p = getattr(t, "last_price", None)
                            isin = getattr(t, "instrument_id", "") or matched_isin
                            title = getattr(t, "title", "") or matched_title
                        except Exception:
                            sta_min = None
                            sta_max = None
                            yesterday = None
                            last_p = None
                            isin = matched_isin
                            title = matched_title

                        if normalize_symbol(matched_sym) != sym:
                            # Search returned a substring / similarly-named /
                            # historical instrument: do not adopt its identity.
                            continue

                        return {
                            "symbol": matched_sym or sym,
                            "symbolIsin": isin,
                            "symbolName": title,
                            "insCode": str(inscode),
                            "sta_min": float(sta_min) if sta_min is not None and sta_min > 0 else None,
                            "sta_max": float(sta_max) if sta_max is not None and sta_max > 0 else None,
                            "yesterday_price": float(yesterday) if yesterday is not None else None,
                            "last_price": float(last_p) if last_p is not None else None,
                        }
        except Exception:
            pass

    return None


def resolve_tse_ticker(symbol: str) -> dict | None:
    """Backward-compatible non-cancellable wrapper, used by CLI-side callers if any."""
    return resolve_tse_ticker_cancellable(symbol, cancel_event=None)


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
        header_title = QLabel("Target Orders")
        header_title.setProperty("role", "section-header")
        header_layout.addWidget(header_title)
        header_layout.addStretch(1)

        self.refresh_button = QPushButton("🔄 Refresh TSE")
        self.refresh_button.setToolTip("Re-fetch latest TSE prices, limits, and details for all orders")
        self.refresh_button.clicked.connect(self._refresh_all_symbols)
        header_layout.addWidget(self.refresh_button)

        self.add_button = QPushButton("+ Add Order")
        self.remove_button = QPushButton("- Remove Selected")
        self.add_button.clicked.connect(self._add_blank_row)
        self.remove_button.clicked.connect(self._remove_selected_row)
        header_layout.addWidget(self.add_button)
        header_layout.addWidget(self.remove_button)
        outer.addLayout(header_layout)

        self.table = QTableWidget(0, len(COLUMNS))
        self.table.setHorizontalHeaderLabels(COLUMNS)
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

        self.table.setColumnWidth(0, 115)
        self.table.setColumnWidth(2, 135)
        self.table.setColumnWidth(3, 160)
        self.table.setColumnWidth(4, 100)
        self.table.setColumnWidth(5, 115)
        self.table.setColumnWidth(6, 42)

        outer.addWidget(self.table)

        for order in orders:
            self._add_row(order)

    def _create_side_switch_widget(self, side: int) -> tuple[QWidget, BuySellSwitch]:
        container = QWidget()
        layout = QHBoxLayout(container)
        layout.setContentsMargins(4, 2, 4, 2)
        layout.setAlignment(Qt.AlignmentFlag.AlignCenter)
        switch = BuySellSwitch(initial_side=side, parent=container)
        switch.side_changed.connect(lambda s, sw=switch: self._on_switch_side_changed(sw, s))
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
        sym_input.textChanged.connect(lambda _: debounce_timer.start())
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

        # New symbol being resolved: clear the previously resolved ISIN/name
        # and price limits so a mismatched instrument is never exported while
        # the lookup is in progress or fails.
        self._clear_instrument_identity(row_id)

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

        # Update PriceWidget with limits & auto-fill ceiling for Buy or floor for Sell
        pw = self.table.cellWidget(target_row, 3)
        if isinstance(pw, PriceWidget):
            current_side = self._get_row_side(target_row)
            pw.set_range(
                sta_min=data.get("sta_min"),
                sta_max=data.get("sta_max"),
                auto_fill_side=current_side,
            )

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
            pw.set_range(None, None, auto_fill_side=self._get_row_side(row))

    def _on_switch_side_changed(self, switch: BuySellSwitch, side: int) -> None:
        row = self._find_row_for_widget(switch)
        if row >= 0:
            pw = self.table.cellWidget(row, 3)
            if isinstance(pw, PriceWidget):
                sta_min, sta_max = pw.get_range()
                if side == 0 and sta_max:
                    pw.set_price(sta_max)
                elif side == 1 and sta_min:
                    pw.set_price(sta_min)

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

    def closeEvent(self, event) -> None:
        for cancel_event in list(self._active_resolvers.values()):
            cancel_event.set()
        from gui.tse_pool import POOL
        POOL.waitForDone(msecs=5000)
        super().closeEvent(event)
