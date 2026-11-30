import unittest
from PyQt6.QtCore import QCoreApplication

# Test Red phase: gui.i18n does not exist yet.
from gui.i18n import I18nManager, tr, get_language, set_language


class TestI18n(unittest.TestCase):
    def setUp(self):
        # Ensure a clean state before each test
        set_language("en")

    def tearDown(self):
        set_language("en")

    def test_default_language_is_en(self):
        self.assertEqual(get_language(), "en")

    def test_tr_returns_original_in_en(self):
        self.assertEqual(tr("Save"), "Save")
        self.assertEqual(tr("Queue Watch"), "Queue Watch")

    def test_set_language_fa_translates_known_keys(self):
        set_language("fa")
        self.assertEqual(get_language(), "fa")
        self.assertEqual(tr("Save"), "ذخیره")
        self.assertEqual(tr("Queue Watch"), "دیده‌بان صف")
        self.assertEqual(tr("Race-to-Open"), "سرخطی (گشایش بازار)")

    def test_tr_fallback_for_unknown_key(self):
        set_language("fa")
        self.assertEqual(tr("NonExistentString123"), "NonExistentString123")

    def test_signal_emitted_on_language_change(self):
        manager = I18nManager.instance()
        emitted_langs = []
        manager.language_changed.connect(lambda lang: emitted_langs.append(lang))

        set_language("fa")
        self.assertEqual(emitted_langs, ["fa"])

        set_language("en")
        self.assertEqual(emitted_langs, ["fa", "en"])


if __name__ == "__main__":
    unittest.main()
