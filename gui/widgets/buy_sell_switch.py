from PyQt6.QtCore import (
    Qt, QRectF, pyqtProperty, pyqtSignal, QPropertyAnimation, QEasingCurve,
)
from PyQt6.QtGui import QPainter, QColor, QFont, QPen, QBrush
from PyQt6.QtWidgets import QWidget, QSizePolicy


class BuySellSwitch(QWidget):
    """
    An animated toggle slider switch for selecting BUY (0) vs SELL (1).
    """
    side_changed = pyqtSignal(int)

    def __init__(self, initial_side: int = 0, parent=None):
        super().__init__(parent)
        self._side = 1 if initial_side == 1 else 0
        self._thumb_pos = 1.0 if self._side == 1 else 0.0
        self._anim = QPropertyAnimation(self, b"thumb_pos", self)
        self._anim.setDuration(130)
        self._anim.setEasingCurve(QEasingCurve.Type.InOutCubic)

        self.setFixedSize(100, 26)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
        self.setCursor(Qt.CursorShape.PointingHandCursor)

    def get_side(self) -> int:
        return self._side

    def set_side(self, side: int, animated: bool = True) -> None:
        target_side = 1 if side == 1 else 0
        if target_side == self._side and self._thumb_pos == float(target_side):
            return
        self._side = target_side
        target_pos = 1.0 if self._side == 1 else 0.0
        if animated and self.isVisible():
            self._anim.stop()
            self._anim.setStartValue(self._thumb_pos)
            self._anim.setEndValue(target_pos)
            self._anim.start()
        else:
            self._thumb_pos = target_pos
            self.update()
        self.side_changed.emit(self._side)

    def get_thumb_pos(self) -> float:
        return self._thumb_pos

    def set_thumb_pos(self, pos: float) -> None:
        self._thumb_pos = float(pos)
        self.update()

    thumb_pos = pyqtProperty(float, get_thumb_pos, set_thumb_pos)

    def mousePressEvent(self, event) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            # Click left half -> Buy (0), Click right half -> Sell (1)
            # Or if clicked within current half, toggle
            x = event.position().x()
            if x < self.width() / 2:
                new_side = 0 if self._side != 0 else 1
            else:
                new_side = 1 if self._side != 1 else 0
            self.set_side(new_side, animated=True)
            event.accept()
        else:
            super().mousePressEvent(event)

    def keyPressEvent(self, event) -> None:
        if event.key() in (Qt.Key.Key_Space, Qt.Key.Key_Return):
            self.set_side(1 if self._side == 0 else 0, animated=True)
            event.accept()
        elif event.key() == Qt.Key.Key_Left:
            self.set_side(0, animated=True)
            event.accept()
        elif event.key() == Qt.Key.Key_Right:
            self.set_side(1, animated=True)
            event.accept()
        else:
            super().keyPressEvent(event)

    def paintEvent(self, event) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)

        w = float(self.width())
        h = float(self.height())
        r = (h - 2.0) / 2.0

        # Draw outer track background
        track_rect = QRectF(1.0, 1.0, w - 2.0, h - 2.0)
        track_color = QColor("#ebeeed")
        border_color = QColor("#5a7a68") if self.hasFocus() else QColor("#c2c7c2")
        
        painter.setPen(QPen(border_color, 1.2 if self.hasFocus() else 1.0))
        painter.setBrush(QBrush(track_color))
        painter.drawRoundedRect(track_rect, r, r)

        # Calculate thumb (sliding pill) rect
        margin = 2.0
        thumb_w = (w - (margin * 2.0)) / 2.0
        thumb_h = h - (margin * 2.0)
        thumb_x = margin + self._thumb_pos * thumb_w
        thumb_rect = QRectF(thumb_x, margin, thumb_w, thumb_h)
        thumb_r = thumb_h / 2.0

        # Blend colors between Buy Green (#2f7a4f) and Sell Red (#b3382c)
        buy_color = QColor("#2f7a4f")
        sell_color = QColor("#b3382c")
        
        # Smooth color transition
        t = self._thumb_pos
        r_col = int(buy_color.red() * (1.0 - t) + sell_color.red() * t)
        g_col = int(buy_color.green() * (1.0 - t) + sell_color.green() * t)
        b_col = int(buy_color.blue() * (1.0 - t) + sell_color.blue() * t)
        active_thumb_color = QColor(r_col, g_col, b_col)

        # Draw sliding thumb
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QBrush(active_thumb_color))
        painter.drawRoundedRect(thumb_rect, thumb_r, thumb_r)

        # Draw Labels: BUY (left) and SELL (right)
        font = QFont(self.font())
        font.setBold(True)
        font.setPointSize(9)
        painter.setFont(font)

        left_rect = QRectF(margin, margin, thumb_w, thumb_h)
        right_rect = QRectF(margin + thumb_w, margin, thumb_w, thumb_h)

        # Left label ("BUY") color: white when active, muted green when inactive
        from gui.i18n import tr
        buy_text = tr("BUY")
        sell_text = tr("SELL")
        buy_text_color = QColor("#ffffff") if self._thumb_pos < 0.3 else QColor("#496655")
        painter.setPen(QPen(buy_text_color))
        painter.drawText(left_rect, Qt.AlignmentFlag.AlignCenter, buy_text)

        # Right label ("SELL") color: white when active, muted red when inactive
        sell_text_color = QColor("#ffffff") if self._thumb_pos > 0.7 else QColor("#854f4a")
        painter.setPen(QPen(sell_text_color))
        painter.drawText(right_rect, Qt.AlignmentFlag.AlignCenter, sell_text)

        painter.end()
