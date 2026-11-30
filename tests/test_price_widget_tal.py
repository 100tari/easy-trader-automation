import os
import unittest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PyQt6.QtWidgets import QApplication
_app = QApplication.instance() or QApplication([])

from gui.widgets.price_widget import PriceWidget


class TestPriceWidgetTal(unittest.TestCase):
    def test_price_widget_has_tal_chip(self):
        pw = PriceWidget()
        self.assertTrue(hasattr(pw, "tal_chip"))
        self.assertFalse(pw.tal_chip.isEnabled())

    def test_set_range_with_closing_price_enables_tal_chip(self):
        pw = PriceWidget()
        pw.set_range(sta_min=967, sta_max=1024, closing_price=995)
        self.assertTrue(pw.tal_chip.isEnabled())
        self.assertIn("995", pw.tal_chip.text())
        self.assertEqual(pw.get_closing_price(), 995.0)

    def test_clicking_tal_chip_sets_price_to_closing(self):
        pw = PriceWidget()
        pw.set_range(sta_min=967, sta_max=1024, closing_price=995)
        pw.tal_chip.click()
        self.assertEqual(pw.get_price(), 995.0)

    def test_tal_symbol_auto_sets_price(self):
        pw = PriceWidget()
        pw.set_range(sta_min=995, sta_max=995, closing_price=995, is_tal=True)
        self.assertEqual(pw.get_price(), 995.0)


if __name__ == "__main__":
    unittest.main()
