import os
import unittest
from PyQt6.QtCore import Qt
from PyQt6.QtWidgets import QApplication

# Ensure QApplication exists for widget testing
app = QApplication.instance() or QApplication([])

from gui.main_window import MainWindow
from gui.i18n import set_language, get_language, tr


class TestMainWindowI18n(unittest.TestCase):
    def setUp(self):
        set_language("en")
        self.window = MainWindow()

    def tearDown(self):
        set_language("en")
        self.window.close()

    def test_initial_english_state(self):
        self.assertEqual(get_language(), "en")
        self.assertEqual(self.window.tab_widget.tabText(0), "Race-to-Open")
        self.assertEqual(self.window.tab_widget.tabText(1), "Queue Watch")
        self.assertEqual(self.window.save_button.text(), "Save")

    def test_switch_to_persian_retranslates_tabs_and_buttons(self):
        self.window.set_app_language("fa")
        self.assertEqual(get_language(), "fa")
        self.assertEqual(self.window.tab_widget.tabText(0), "سرخطی (گشایش بازار)")
        self.assertEqual(self.window.tab_widget.tabText(1), "دیده‌بان صف")
        self.assertEqual(self.window.save_button.text(), "ذخیره")
        self.assertEqual(self.window.profile_save_button.text(), "ذخیره پروفایل")

    def test_switch_to_persian_sets_rtl_layout_direction(self):
        self.window.set_app_language("fa")
        self.assertEqual(QApplication.layoutDirection(), Qt.LayoutDirection.RightToLeft)

        self.window.set_app_language("en")
        self.assertEqual(QApplication.layoutDirection(), Qt.LayoutDirection.LeftToRight)

    def test_panels_retranslated(self):
        self.window.set_app_language("fa")
        # Run panel buttons
        self.assertEqual(self.window.run_panel.run_button.text(), "اجرا")
        self.assertEqual(self.window.run_panel.run_now_button.text(), "اجرای فوری")
        self.assertEqual(self.window.run_panel.stop_button.text(), "توقف ارسال")

        # Accounts panel button
        self.assertEqual(self.window.accounts_panel.add_account_button.text(), "+ افزودن حساب")

        # Orders panel button
        self.assertEqual(self.window.orders_panel.add_button.text(), "+ افزودن سفارش")

        # Queue watch panel button
        self.assertEqual(self.window.queue_watch_panel.add_btn.text(), "+ افزودن دیده‌بان")


if __name__ == "__main__":
    unittest.main()
