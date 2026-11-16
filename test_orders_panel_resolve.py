import os
import unittest
from unittest import mock

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PyQt6.QtWidgets import QApplication, QLineEdit

from gui.panels import orders_panel
from gui.panels.orders_panel import OrdersPanel

_app = QApplication.instance() or QApplication([])


class _FakePool:
    def __init__(self):
        self.tasks = []

    def start(self, task):
        self.tasks.append(task)


class TestResolveDedup(unittest.TestCase):
    def setUp(self):
        self.pool = _FakePool()
        self._patch = mock.patch.object(orders_panel, "POOL", self.pool)
        self._patch.start()
        self.panel = OrdersPanel([])
        self.panel._add_blank_row()
        self.sym = self.panel.table.cellWidget(0, 0)

    def tearDown(self):
        self._patch.stop()

    def test_debounce_then_editing_finished_resolves_once(self):
        self.sym.setText("وبملت")
        self.sym._debounce_timer.stop()
        self.sym._debounce_timer.timeout.emit()  # debounce fires
        self.sym.editingFinished.emit()          # user tabs away
        self.assertEqual(len(self.pool.tasks), 1)

    def test_editing_finished_without_change_does_not_refetch(self):
        self.sym.setText("وبملت")
        self.sym._debounce_timer.timeout.emit()
        self.sym.editingFinished.emit()
        self.sym.editingFinished.emit()
        self.assertEqual(len(self.pool.tasks), 1)

    def test_changed_symbol_resolves_again(self):
        self.sym.setText("وبملت")
        self.sym._debounce_timer.timeout.emit()
        self.sym.setText("شستا")
        self.sym._debounce_timer.timeout.emit()
        self.assertEqual(len(self.pool.tasks), 2)

    def test_arabic_vs_persian_letters_are_same_symbol(self):
        self.sym.setText("وبملت")
        self.sym._debounce_timer.timeout.emit()
        self.sym.setText("كيا")   # arabic kaf/yeh
        self.sym._debounce_timer.timeout.emit()
        self.sym.setText("کیا")   # persian kaf/yeh
        self.sym._debounce_timer.timeout.emit()
        self.assertEqual(len(self.pool.tasks), 2)

    def test_refresh_button_forces_refetch(self):
        self.sym.setText("وبملت")
        self.sym._debounce_timer.timeout.emit()
        self.panel._refresh_all_symbols()
        self.assertEqual(len(self.pool.tasks), 2)

    def test_failed_lookup_can_be_retried_on_blur(self):
        self.sym.setText("zzz")
        self.sym._debounce_timer.timeout.emit()
        row_id = self.sym.property("row_id")
        self.panel._on_symbol_failed(row_id, "zzz", "Not in TSE index")
        self.sym.editingFinished.emit()
        self.assertEqual(len(self.pool.tasks), 2)


class TestFetchCache(unittest.TestCase):
    def setUp(self):
        orders_panel.clear_resolve_cache()
        self._t = [1000.0]
        self._clock = mock.patch.object(orders_panel.time, "monotonic", lambda: self._t[0])
        self._clock.start()

    def tearDown(self):
        self._clock.stop()
        orders_panel.clear_resolve_cache()

    def test_second_lookup_within_ttl_hits_cache(self):
        with mock.patch.object(orders_panel, "_fetch_tse_ticker", return_value={"symbol": "a"}) as f:
            orders_panel.resolve_tse_ticker_cancellable("وبملت")
            orders_panel.resolve_tse_ticker_cancellable("وبملت")
        self.assertEqual(f.call_count, 1)

    def test_lookup_after_ttl_refetches(self):
        with mock.patch.object(orders_panel, "_fetch_tse_ticker", return_value={"symbol": "a"}) as f:
            orders_panel.resolve_tse_ticker_cancellable("وبملت")
            self._t[0] += orders_panel.RESOLVE_CACHE_TTL_SECONDS + 1
            orders_panel.resolve_tse_ticker_cancellable("وبملت")
        self.assertEqual(f.call_count, 2)

    def test_force_bypasses_cache(self):
        with mock.patch.object(orders_panel, "_fetch_tse_ticker", return_value={"symbol": "a"}) as f:
            orders_panel.resolve_tse_ticker_cancellable("وبملت")
            orders_panel.resolve_tse_ticker_cancellable("وبملت", force=True)
        self.assertEqual(f.call_count, 2)

    def test_failures_are_not_cached(self):
        with mock.patch.object(orders_panel, "_fetch_tse_ticker", return_value=None) as f:
            orders_panel.resolve_tse_ticker_cancellable("zzz")
            orders_panel.resolve_tse_ticker_cancellable("zzz")
        self.assertEqual(f.call_count, 2)

    def test_different_spellings_share_one_entry(self):
        with mock.patch.object(orders_panel, "_fetch_tse_ticker", return_value={"symbol": "a"}) as f:
            orders_panel.resolve_tse_ticker_cancellable("كيا")
            orders_panel.resolve_tse_ticker_cancellable("کیا")
        self.assertEqual(f.call_count, 1)


class TestFetchInsCode(unittest.TestCase):
    def test_fetch_includes_ins_code(self):
        class FakeTicker:
            index = "778253364357513"
            instrument_id = "IRO1BMLT0001"
            title = "بانک ملت"
            sta_min = 100.0
            sta_max = 120.0
            yesterday_price = 110.0
            last_price = 115.0

        with mock.patch("pytse_client.Ticker", return_value=FakeTicker()):
            res = orders_panel._fetch_tse_ticker("وبملت")
            self.assertIsNotNone(res)
            self.assertEqual(res.get("insCode"), "778253364357513")

    def test_fallback_includes_ins_code(self):
        class FakeResponse:
            status_code = 200
            text = "وبملت,بانک ملت,778253364357513,IRO1BMLT0001;"

        with mock.patch("pytse_client.Ticker", side_effect=RuntimeError("no pytse")):
            with mock.patch("requests.get", return_value=FakeResponse()):
                res = orders_panel._fetch_tse_ticker("وبملت")
                self.assertIsNotNone(res)
                self.assertEqual(res.get("insCode"), "778253364357513")


    def test_cached_result_is_a_copy(self):
        with mock.patch.object(orders_panel, "_fetch_tse_ticker", return_value={"symbol": "a"}):
            first = orders_panel.resolve_tse_ticker_cancellable("وبملت")
            first["symbol"] = "mutated"
            second = orders_panel.resolve_tse_ticker_cancellable("وبملت")
        self.assertEqual(second["symbol"], "a")


class TestNoInlineStyles(unittest.TestCase):
    def test_inputs_styled_via_roles_not_inline(self):
        panel = OrdersPanel([{"symbol": "", "price": 1, "quantity": 1, "side": 0}])
        sym = panel.table.cellWidget(0, 0)
        price = panel.table.cellWidget(0, 3).price_input
        self.assertEqual(sym.styleSheet(), "")
        self.assertEqual(price.styleSheet(), "")
        self.assertEqual(sym.property("role"), "symbol-input")
        self.assertEqual(price.property("role"), "price-input")

    def test_theme_defines_those_roles(self):
        with open(os.path.join(os.path.dirname(orders_panel.__file__), "..", "theme.qss"), encoding="utf-8") as fh:
            qss = fh.read()
        self.assertIn('QLineEdit[role="symbol-input"]', qss)
        self.assertIn('QLineEdit[role="price-input"]', qss)

    def test_no_setstylesheet_calls_left_in_widgets(self):
        gui = os.path.join(os.path.dirname(orders_panel.__file__), "..")
        offenders = []
        for root, _, files in os.walk(gui):
            for f in files:
                path = os.path.join(root, f)
                if not f.endswith(".py") or f == "main.py":
                    continue
                with open(path, encoding="utf-8") as fh:
                    if "setStyleSheet" in fh.read():
                        offenders.append(path)
        self.assertEqual(offenders, [])


if __name__ == "__main__":
    unittest.main()
