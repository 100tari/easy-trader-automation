import os
import unittest
from unittest import mock

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PyQt6.QtWidgets import QApplication, QLineEdit

from broker import tse as tse_resolver
from gui.panels import orders_panel
from gui.panels.orders_panel import OrdersPanel

_app = QApplication.instance() or QApplication([])


class TestOrderReviewFields(unittest.TestCase):
    def test_compact_table_keeps_symbol_and_side_visible(self):
        panel = OrdersPanel([{"quantity": 100, "price": 100}])
        panel.resize(480, 450)
        panel.show()
        self.addCleanup(panel.hide)
        _app.processEvents()
        header = panel.table.horizontalHeader()
        self.assertTrue(panel.table.isColumnHidden(2))
        self.assertGreaterEqual(header.sectionSize(0), 85)
        self.assertLessEqual(header.length(), panel.table.viewport().width())

    def test_lookup_and_side_changes_do_not_choose_a_price(self):
        with mock.patch.object(orders_panel.POOL, "start"):
            panel = OrdersPanel([{"symbol": "SIM", "quantity": 10}])
        symbol = panel.table.cellWidget(0, 0)
        panel._on_symbol_resolved(symbol.property("row_id"), "SIM", {
            "symbolIsin": "SIM123", "symbolName": "Simulated",
            "sta_min": 90, "sta_max": 110,
        })
        price = panel.table.cellWidget(0, 3)
        self.assertEqual(price.get_price(), 0)
        price.max_chip.click()
        self.assertEqual(price.get_price(), 110)
        switch = panel.table.cellWidget(0, 5).findChild(orders_panel.BuySellSwitch)
        switch.set_side(1, animated=False)
        self.assertEqual(price.get_price(), 110)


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
        tse_resolver.clear_resolve_cache()
        self._t = [1000.0]
        self._clock = mock.patch.object(tse_resolver.time, "monotonic", lambda: self._t[0])
        self._clock.start()

    def tearDown(self):
        self._clock.stop()
        tse_resolver.clear_resolve_cache()

    def test_second_lookup_within_ttl_hits_cache(self):
        with mock.patch.object(tse_resolver, "_fetch_tse_ticker", return_value={"symbol": "a"}) as f:
            tse_resolver.resolve_tse_ticker_cancellable("وبملت")
            tse_resolver.resolve_tse_ticker_cancellable("وبملت")
        self.assertEqual(f.call_count, 1)

    def test_lookup_after_ttl_refetches(self):
        with mock.patch.object(tse_resolver, "_fetch_tse_ticker", return_value={"symbol": "a"}) as f:
            tse_resolver.resolve_tse_ticker_cancellable("وبملت")
            self._t[0] += tse_resolver.RESOLVE_CACHE_TTL_SECONDS + 1
            tse_resolver.resolve_tse_ticker_cancellable("وبملت")
        self.assertEqual(f.call_count, 2)

    def test_force_bypasses_cache(self):
        with mock.patch.object(tse_resolver, "_fetch_tse_ticker", return_value={"symbol": "a"}) as f:
            tse_resolver.resolve_tse_ticker_cancellable("وبملت")
            tse_resolver.resolve_tse_ticker_cancellable("وبملت", force=True)
        self.assertEqual(f.call_count, 2)

    def test_failures_are_not_cached(self):
        with mock.patch.object(tse_resolver, "_fetch_tse_ticker", return_value=None) as f:
            tse_resolver.resolve_tse_ticker_cancellable("zzz")
            tse_resolver.resolve_tse_ticker_cancellable("zzz")
        self.assertEqual(f.call_count, 2)

    def test_different_spellings_share_one_entry(self):
        with mock.patch.object(tse_resolver, "_fetch_tse_ticker", return_value={"symbol": "a"}) as f:
            tse_resolver.resolve_tse_ticker_cancellable("كيا")
            tse_resolver.resolve_tse_ticker_cancellable("کیا")
        self.assertEqual(f.call_count, 1)


class TestFetchInsCode(unittest.TestCase):
    def test_fetch_includes_ins_code(self):
        class FakeResp:
            def __init__(self, payload):
                self.status_code = 200
                self._payload = payload

            def json(self):
                return self._payload

        def fake_get(url, **kwargs):
            if "GetInstrumentSearch" in url:
                return FakeResp({
                    "instrumentSearch": [
                        {"insCode": "778253364357513", "lVal18AFC": "وبملت", "lVal30": "بانک ملت", "lastDate": 1}
                    ]
                })
            return FakeResp({
                "instrumentInfo": {
                    "insCode": "778253364357513",
                    "instrumentID": "IRO1BMLT0001",
                    "lVal30": "بانک ملت",
                    "staticThreshold": {"psGelStaMin": 100.0, "psGelStaMax": 120.0},
                }
            })

        with mock.patch("requests.get", side_effect=fake_get):
            res = tse_resolver._fetch_tse_ticker("وبملت")
            self.assertIsNotNone(res)
            self.assertEqual(res.get("insCode"), "778253364357513")

    def test_search_still_returns_ins_code_when_info_fails(self):
        class FakeResp:
            status_code = 200

            def json(self):
                return {
                    "instrumentSearch": [
                        {"insCode": "778253364357513", "lVal18AFC": "وبملت", "lVal30": "بانک ملت", "lastDate": 1}
                    ]
                }

        def fake_get(url, **kwargs):
            if "GetInstrumentSearch" in url:
                return FakeResp()
            raise RuntimeError("info timeout")

        with mock.patch("requests.get", side_effect=fake_get):
            res = tse_resolver._fetch_tse_ticker("وبملت")
            self.assertIsNotNone(res)
            self.assertEqual(res.get("insCode"), "778253364357513")


class TestTask25BoundedResolverAndIdentity(unittest.TestCase):
    def setUp(self):
        tse_resolver.clear_resolve_cache()

    def tearDown(self):
        tse_resolver.clear_resolve_cache()

    def test_symbol_edit_immediately_clears_identity_before_debounce(self):
        # Task 25 / GUI-1: changing symbol text must clear ISIN/name/limits AT ONCE,
        # not wait for the 300ms debounce timer.
        pool = _FakePool()
        with mock.patch.object(orders_panel, "POOL", pool):
            panel = OrdersPanel([{
                "symbol": "وبملت",
                "symbolName": "بانک ملت",
                "symbolIsin": "IRO1BMLT0001",
                "price": 1500,
                "quantity": 100,
                "side": 0,
            }])
            pw = panel.table.cellWidget(0, 3)
            pw.set_range(1400.0, 1600.0)
            sym = panel.table.cellWidget(0, 0)

            # Edit symbol WITHOUT firing debounce timer
            sym.setText("شستا")
            orders = panel.get_orders()
            self.assertEqual(len(orders), 1)
            self.assertEqual(orders[0].get("symbol"), "شستا")
            self.assertNotIn("symbolIsin", orders[0])
            self.assertNotIn("symbolName", orders[0])
            self.assertEqual(pw.get_range(), (None, None))

    def test_symbol_edit_and_restore_triggers_fresh_resolution(self):
        # Regression 3: editing text clears identity immediately, so restoring
        # the same normalized symbol before debounce fires must still re-resolve
        # instead of being skipped by stale _last_requested.
        pool = _FakePool()
        with mock.patch.object(orders_panel, "POOL", pool):
            panel = OrdersPanel([{
                "symbol": "وبملت",
                "symbolName": "بانک ملت",
                "symbolIsin": "IRO1BMLT0001",
                "price": 1500,
                "quantity": 100,
                "side": 0,
            }])
            self.assertEqual(len(pool.tasks), 1)
            sym = panel.table.cellWidget(0, 0)

            # Edit and restore the same symbol before debounce fires
            sym.setText("وبمل")
            sym.setText("وبملت")
            sym._debounce_timer.stop()
            sym._debounce_timer.timeout.emit()

            self.assertEqual(len(pool.tasks), 2, "restored symbol must re-trigger resolution after identity clear")

    def test_fetch_uses_bounded_cdn_search_and_info_without_pytse(self):
        # Task 25 / GUI-3: _fetch_tse_ticker must use bounded requests.get to
        # cdn.tsetmc.com GetInstrumentSearch + GetInstrumentInfo (timeout=4, no proxy)
        # and never call unbounded pytse_client.Ticker.
        calls = []

        class FakeResp:
            def __init__(self, payload):
                self.status_code = 200
                self._payload = payload

            def json(self):
                return self._payload

        def fake_get(url, **kwargs):
            calls.append((url, kwargs))
            if "GetInstrumentSearch" in url:
                return FakeResp({
                    "instrumentSearch": [
                        {"insCode": "999", "lVal18AFC": "وبملتح", "lVal30": "حق تقدم", "lastDate": 1},
                        {"insCode": "111", "lVal18AFC": "وبملت", "lVal30": "بانک ملت قدیم", "lastDate": 0},
                        {"insCode": "778253364357513", "lVal18AFC": "وبملت", "lVal30": "بانك ملت", "lastDate": 1},
                    ]
                })
            if "GetInstrumentInfo/778253364357513" in url:
                return FakeResp({
                    "instrumentInfo": {
                        "insCode": "778253364357513",
                        "instrumentID": "IRO1BMLT0001",
                        "lVal18AFC": "وبملت",
                        "lVal30": "بانك ملت",
                        "staticThreshold": {"psGelStaMin": 1476.0, "psGelStaMax": 1566.0},
                    }
                })
            raise AssertionError(f"unexpected URL: {url}")

        with mock.patch("pytse_client.Ticker", side_effect=AssertionError("must not call pytse_client.Ticker")):
            with mock.patch("requests.get", side_effect=fake_get):
                res = tse_resolver._fetch_tse_ticker("وبملت")

        self.assertIsNotNone(res)
        self.assertEqual(res["insCode"], "778253364357513")
        self.assertEqual(res["symbolIsin"], "IRO1BMLT0001")
        self.assertEqual(res["symbolName"], "بانک ملت")
        self.assertEqual(res["sta_min"], 1476.0)
        self.assertEqual(res["sta_max"], 1566.0)
        self.assertEqual(len(calls), 2)
        for _url, kw in calls:
            self.assertEqual(kw.get("timeout"), 4)
            self.assertEqual(kw.get("proxies"), {"http": None, "https": None})

    def test_fetch_rejects_non_exact_search_match(self):
        # Task 25 / GUI-2: non-exact matches must return None.
        class FakeResp:
            status_code = 200

            def json(self):
                return {
                    "instrumentSearch": [
                        {"insCode": "999", "lVal18AFC": "وبملتح", "lVal30": "حق تقدم", "lastDate": 1},
                        {"insCode": "888", "lVal18AFC": "خوبملت", "lVal30": "دیگر", "lastDate": 1},
                    ]
                }

        with mock.patch("requests.get", return_value=FakeResp()):
            res = tse_resolver._fetch_tse_ticker("وبملت")
        self.assertIsNone(res)

    def test_fetch_stops_when_cancelled_after_search(self):
        import threading
        cancel_ev = threading.Event()
        calls = []

        class FakeResp:
            status_code = 200

            def json(self):
                return {
                    "instrumentSearch": [
                        {"insCode": "778253364357513", "lVal18AFC": "وبملت", "lVal30": "بانک ملت", "lastDate": 1},
                    ]
                }

        def fake_get(url, **kwargs):
            calls.append(url)
            cancel_ev.set()
            return FakeResp()

        with mock.patch("requests.get", side_effect=fake_get):
            res = tse_resolver._fetch_tse_ticker("وبملت", cancel_event=cancel_ev)
        self.assertIsNone(res)
        self.assertEqual(len(calls), 1)


    def test_cached_result_is_a_copy(self):
        with mock.patch.object(tse_resolver, "_fetch_tse_ticker", return_value={"symbol": "a"}):
            first = tse_resolver.resolve_tse_ticker_cancellable("وبملت")
            first["symbol"] = "mutated"
            second = tse_resolver.resolve_tse_ticker_cancellable("وبملت")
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
