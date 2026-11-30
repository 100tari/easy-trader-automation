import unittest
from unittest.mock import patch

from broker.tse import resolve_tse_ticker_cancellable
from race_to_open.config import resolve_orders, is_tal_window


class TestTalResolution(unittest.TestCase):
    def test_is_tal_window(self):
        self.assertTrue(is_tal_window("12:45:00.000"))
        self.assertTrue(is_tal_window("12:44:58"))
        self.assertTrue(is_tal_window("12:50:00"))
        self.assertTrue(is_tal_window("12:59:59"))
        self.assertFalse(is_tal_window("08:45:00.000"))
        self.assertFalse(is_tal_window("09:00:00"))
        self.assertFalse(is_tal_window("12:30:00"))
        self.assertFalse(is_tal_window(""))
        self.assertFalse(is_tal_window(None))

    @patch("broker.tse.requests.get")
    def test_resolve_tal_symbol_with_3_suffix(self, mock_get):
        # 1. Search for وتجارت3 -> empty
        # 2. Search for وتجارت -> returns base row
        # 3. GetInstrumentInfo for inscode -> returns base ISIN IRO1BTEJ0001
        # 4. GetClosingPriceInfo for inscode -> returns pClosing 995.0
        def fake_get(url, *args, **kwargs):
            class FakeResp:
                status_code = 200
                def json(self):
                    if "GetInstrumentSearch/%D9%88%D8%AA%D8%AC%D8%A7%D8%B1%D8%AA3" in url:
                        return {"instrumentSearch": []}
                    if "GetInstrumentSearch" in url:
                        return {"instrumentSearch": [{"lVal18AFC": "وتجارت", "insCode": "63917421733088077", "lastDate": 1}]}
                    if "GetInstrumentInfo" in url:
                        return {"instrumentInfo": {"instrumentID": "IRO1BTEJ0001", "lVal30": "بانک تجارت"}}
                    if "GetClosingPriceInfo" in url:
                        return {"closingPriceInfo": {"pClosing": 995.0}}
                    return {}
            return FakeResp()

        mock_get.side_effect = fake_get
        result = resolve_tse_ticker_cancellable("وتجارت3", force=True)
        self.assertIsNotNone(result)
        self.assertEqual(result["symbol"], "وتجارت3")
        self.assertEqual(result["symbolIsin"], "IRO1BTEJ0003")
        self.assertEqual(result["sta_min"], 995.0)
        self.assertEqual(result["sta_max"], 995.0)
        self.assertTrue(result.get("is_tal"))

    @patch("broker.tse.requests.get")
    def test_resolve_regular_symbol_with_closing_price_preserves_static_thresholds(self, mock_get):
        def fake_get(url, *args, **kwargs):
            class FakeResp:
                status_code = 200
                def json(self):
                    if "GetInstrumentSearch" in url:
                        return {"instrumentSearch": [{"lVal18AFC": "وتجارت", "insCode": "63917421733088077", "lastDate": 1}]}
                    if "GetInstrumentInfo" in url:
                        return {
                            "instrumentInfo": {
                                "instrumentID": "IRO1BTEJ0001",
                                "lVal30": "بانک تجارت",
                                "staticThreshold": {"psGelStaMin": 938.0, "psGelStaMax": 996.0},
                            }
                        }
                    if "GetClosingPriceInfo" in url:
                        return {"closingPriceInfo": {"pClosing": 995.0}}
                    return {}
            return FakeResp()

        mock_get.side_effect = fake_get
        result = resolve_tse_ticker_cancellable("وتجارت", force=True, include_closing=True)
        self.assertIsNotNone(result)
        self.assertEqual(result["sta_min"], 938.0)
        self.assertEqual(result["sta_max"], 996.0)
        self.assertEqual(result["closing_price"], 995.0)
        self.assertFalse(result.get("is_tal"))

    @patch("race_to_open.config.resolve_tse_ticker_cancellable")
    def test_resolve_orders_auto_converts_stock_to_tal_during_tal_window(self, mock_resolve):
        mock_resolve.return_value = {
            "symbol": "وتجارت",
            "symbolIsin": "IRO1BTEJ0001",
            "symbolName": "بانک تجارت",
            "sta_min": 967.0,
            "sta_max": 1024.0,
            "closing_price": 995.0,
        }
        order = {"symbol": "وتجارت", "price_mode": "daily_limit", "quantity": 5100, "side": 0}
        resolved = resolve_orders([order], target_open_time="12:45:00.000")[0]
        self.assertEqual(resolved["symbolIsin"], "IRO1BTEJ0003")
        self.assertEqual(resolved["price"], 995)


if __name__ == "__main__":
    unittest.main()
