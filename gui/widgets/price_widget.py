from PyQt6.QtCore import Qt, pyqtSignal
from PyQt6.QtWidgets import (
    QWidget, QVBoxLayout, QHBoxLayout, QLineEdit, QPushButton, QSizePolicy,
)


class PriceWidget(QWidget):
    """
    An interactive price editor widget showing:
    - Primary numeric price input field
    - 1-click quick-fill chips for daily TSE floor (Min) and ceiling (Max) limits
    - Live out-of-range visual validation
    """
    price_changed = pyqtSignal(float)

    def __init__(self, initial_price: float | int | str = "", parent=None):
        super().__init__(parent)
        self._sta_min: float | None = None
        self._sta_max: float | None = None
        self._closing_price: float | None = None

        layout = QVBoxLayout(self)
        layout.setContentsMargins(2, 2, 2, 2)
        layout.setSpacing(2)

        self.price_input = QLineEdit()
        self.price_input.setAlignment(Qt.AlignmentFlag.AlignRight)
        self.price_input.setPlaceholderText("Price")
        self.price_input.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
        self.price_input.setProperty("role", "price-input")
        self.price_input.textChanged.connect(self._on_text_changed)
        layout.addWidget(self.price_input)

        chips_layout = QHBoxLayout()
        chips_layout.setContentsMargins(0, 0, 0, 0)
        chips_layout.setSpacing(4)

        self.min_chip = QPushButton("Min: —")
        self.min_chip.setProperty("role", "range-chip-min")
        self.min_chip.setEnabled(False)
        self.min_chip.setToolTip("Daily price floor (Min limit) — Click to apply")
        self.min_chip.setCursor(Qt.CursorShape.PointingHandCursor)
        self.min_chip.clicked.connect(self._on_min_clicked)

        self.max_chip = QPushButton("Max: —")
        self.max_chip.setProperty("role", "range-chip-max")
        self.max_chip.setEnabled(False)
        self.max_chip.setToolTip("Daily price ceiling (Max limit) — Click to apply")
        self.max_chip.setCursor(Qt.CursorShape.PointingHandCursor)
        self.max_chip.clicked.connect(self._on_max_clicked)

        self.tal_chip = QPushButton("TAL: —")
        self.tal_chip.setProperty("role", "range-chip-tal")
        self.tal_chip.setEnabled(False)
        self.tal_chip.setToolTip("TAL (no price change) closing price — Click to apply")
        self.tal_chip.setCursor(Qt.CursorShape.PointingHandCursor)
        self.tal_chip.clicked.connect(self._on_tal_clicked)

        chips_layout.addWidget(self.min_chip)
        chips_layout.addWidget(self.max_chip)
        chips_layout.addWidget(self.tal_chip)
        layout.addLayout(chips_layout)

        if initial_price:
            self.set_price(initial_price)

    def get_price(self) -> float:
        text = self.price_input.text().replace(",", "").strip()
        if not text:
            return 0.0
        try:
            return float(text)
        except ValueError:
            return 0.0

    def set_price(self, price: float | int | str) -> None:
        if price is None or price == "":
            self.price_input.setText("")
            return
        try:
            num = float(str(price).replace(",", "").strip())
            if num == 0:
                self.price_input.setText("")
            elif num.is_integer():
                self.price_input.setText(str(int(num)))
            else:
                self.price_input.setText(str(num))
        except ValueError:
            self.price_input.setText(str(price))
        self._validate_range()

    def set_range(
        self,
        sta_min: float | int | None,
        sta_max: float | int | None,
        closing_price: float | int | None = None,
        is_tal: bool = False,
    ) -> None:
        self._sta_min = float(sta_min) if sta_min is not None and sta_min > 0 else None
        self._sta_max = float(sta_max) if sta_max is not None and sta_max > 0 else None
        self._closing_price = float(closing_price) if closing_price is not None and closing_price > 0 else None

        if self._sta_min is not None:
            self.min_chip.setText(f"▼ {int(self._sta_min):,}")
            self.min_chip.setEnabled(True)
            self.min_chip.setToolTip(f"Daily floor: {int(self._sta_min):,} Rials (Click to fill)")
        else:
            self.min_chip.setText("Min: —")
            self.min_chip.setEnabled(False)

        if self._sta_max is not None:
            self.max_chip.setText(f"▲ {int(self._sta_max):,}")
            self.max_chip.setEnabled(True)
            self.max_chip.setToolTip(f"Daily ceiling: {int(self._sta_max):,} Rials (Click to fill)")
        else:
            self.max_chip.setText("Max: —")
            self.max_chip.setEnabled(False)

        if self._closing_price is not None:
            self.tal_chip.setText(f"TAL {int(self._closing_price):,}")
            self.tal_chip.setEnabled(True)
            self.tal_chip.setToolTip(f"Closing price: {int(self._closing_price):,} Rials (Click to fill)")
        else:
            self.tal_chip.setText("TAL: —")
            self.tal_chip.setEnabled(False)

        self._validate_range()

        if is_tal and self._closing_price is not None:
            self.set_price(self._closing_price)

    def get_range(self) -> tuple[float | None, float | None]:
        return self._sta_min, self._sta_max

    def get_closing_price(self) -> float | None:
        return self._closing_price

    def _on_min_clicked(self) -> None:
        if self._sta_min is not None:
            self.set_price(self._sta_min)

    def _on_max_clicked(self) -> None:
        if self._sta_max is not None:
            self.set_price(self._sta_max)

    def _on_tal_clicked(self) -> None:
        if self._closing_price is not None:
            self.set_price(self._closing_price)

    def _on_text_changed(self, text: str) -> None:
        self._validate_range()
        self.price_changed.emit(self.get_price())

    def _validate_range(self) -> None:
        price = self.get_price()
        if price > 0 and self._sta_min is not None and self._sta_max is not None:
            if price < self._sta_min or price > self._sta_max:
                self.price_input.setProperty("state", "out-of-range")
                self.price_input.setToolTip(
                    f"⚠️ Out of daily limits [{int(self._sta_min):,} – {int(self._sta_max):,}]"
                )
            else:
                self.price_input.setProperty("state", "in-range")
                self.price_input.setToolTip(
                    f"✓ Within daily limits [{int(self._sta_min):,} – {int(self._sta_max):,}]"
                )
        else:
            self.price_input.setProperty("state", "normal")
            self.price_input.setToolTip("Order price in Rials")

        self.price_input.style().unpolish(self.price_input)
        self.price_input.style().polish(self.price_input)
