import unittest
from types import SimpleNamespace
from unittest.mock import patch

from race_to_open.config import resolve_orders


ORDER = {"symbol": "ABC", "quantity": 100, "side": 0}
INSTRUMENT = {"symbolIsin": "IRO3GIRZ0001", "symbolName": "ABC Corp", "sta_min": 12900, "sta_max": 13680}


class TestResolveOrders(unittest.TestCase):
    @patch("race_to_open.config.resolve_tse_ticker_cancellable", return_value=INSTRUMENT)
    def test_fixed_price_cannot_be_replaced_by_daily_limit(self, _lookup):
        for price in (5030, 14000):
            with self.subTest(price=price), self.assertRaisesRegex(SystemExit, "outside.*12900.*13680"):
                resolve_orders([dict(ORDER, price=price)])
        self.assertEqual(resolve_orders([dict(ORDER, price=13200)])[0]["price"], 13200)

    @patch("race_to_open.config.resolve_tse_ticker_cancellable")
    def test_missing_zero_or_fractional_price_is_not_permission_to_autofill(self, lookup):
        for price in (None, "", 0, "0", 13300.5, "NaN", True):
            with self.subTest(price=price), self.assertRaisesRegex(SystemExit, "positive whole"):
                resolve_orders([dict(ORDER, price=price)])
        lookup.assert_not_called()

    @patch("race_to_open.config.resolve_tse_ticker_cancellable", return_value=INSTRUMENT)
    def test_only_explicit_daily_limit_uses_the_side_specific_band(self, _lookup):
        for side, legacy, expected in ((0, "max_limit", 13680), (1, "min_limit", 12900)):
            with self.subTest(side=side):
                order = resolve_orders([dict(ORDER, side=side, price_mode="daily_limit")])[0]
                self.assertEqual((order["price"], order["symbolIsin"]), (expected, INSTRUMENT["symbolIsin"]))
                self.assertEqual(resolve_orders([dict(ORDER, price=legacy, side=side)])[0]["price"], expected)
                with self.assertRaisesRegex(SystemExit, "does not match"):
                    resolve_orders([dict(ORDER, price=legacy, side=1 - side)])

    @patch("race_to_open.config.resolve_tse_ticker_cancellable", return_value=dict(INSTRUMENT, sta_max=None))
    def test_unavailable_band_cannot_authorize_named_symbol_price(self, _lookup):
        for spec in (dict(ORDER, price=13200), dict(ORDER, price_mode="daily_limit")):
            with self.subTest(spec=spec), self.assertRaisesRegex(SystemExit, "daily price limits"):
                resolve_orders([spec])

    @patch("race_to_open.config.resolve_tse_ticker_cancellable", return_value=INSTRUMENT)
    def test_cached_mismatched_identity_prevents_order(self, _lookup):
        with self.assertRaisesRegex(SystemExit, "ISIN"):
            resolve_orders([dict(ORDER, price=13200, symbolIsin="WRONG")])

    @patch("pytse_client.ticker.api_extractors.get_instrument_info")
    @patch("pytse_client.symbols_data.get_ticker_index", return_value="123")
    @patch("race_to_open.config.resolve_tse_ticker_cancellable", return_value=None)
    def test_fallback_requires_exact_live_symbol_and_valid_band(self, _primary, _index, fetch):
        info = SimpleNamespace(
            l_val18_afc="WRONG", instrument_id=INSTRUMENT["symbolIsin"], l_val30=INSTRUMENT["symbolName"],
            static_threshold={"psGelStaMin": 12900, "psGelStaMax": 13680},
        )
        fetch.return_value = info
        with self.assertRaisesRegex(SystemExit, "Cannot verify symbol"):
            resolve_orders([dict(ORDER, price=13200)])
        info.l_val18_afc = "ABC"
        self.assertEqual(resolve_orders([dict(ORDER, price=13200)])[0]["price"], 13200)
        info.static_threshold["psGelStaMin"] = None
        with self.assertRaisesRegex(SystemExit, "Cannot determine daily price limits"):
            resolve_orders([dict(ORDER, price=13200)])

    def test_legacy_explicit_isin_order_still_requires_positive_fixed_price(self):
        raw = {"symbolIsin": "IRO3GIRZ0001", "symbolName": "ABC Corp", "quantity": 1, "side": 1}
        self.assertEqual(resolve_orders([dict(raw, price=13200)])[0]["price"], 13200)
        with self.assertRaises(SystemExit):
            resolve_orders([dict(raw, price=0)])
