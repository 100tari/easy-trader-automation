import unittest
from datetime import date, datetime

from queue_watch.models import (
    Book, Level, Limits, Queue, Side, WatchKey, classify_state, detect_queue,
)
from queue_watch.parsers import (
    group_history, parse_stream_book, parse_stream_limits,
    parse_tsetmc_book, parse_tsetmc_limits,
)


def _level(number, bid_p=0, bid_q=0, bid_n=0, ask_p=0, ask_q=0, ask_n=0):
    return {"number": number,
            "pMeDem": bid_p, "qTitMeDem": bid_q, "zOrdMeDem": bid_n,
            "pMeOf": ask_p, "qTitMeOf": ask_q, "zOrdMeOf": ask_n}


class TsetmcBookTests(unittest.TestCase):
    def test_parse_tsetmc_book_orders_levels_and_drops_empty(self):
        payload = {"bestLimits": [
            _level(2, bid_p=1423, bid_q=50, bid_n=2, ask_p=1426, ask_q=40, ask_n=1),
            _level(1, bid_p=1424, bid_q=100, bid_n=3, ask_p=1425, ask_q=10, ask_n=1),
            _level(3, bid_p=1422, bid_q=0, bid_n=0, ask_p=1427, ask_q=5, ask_n=1),
        ]}
        book = parse_tsetmc_book(payload, 123.0)
        self.assertEqual(book.ts, 123.0)
        self.assertIsNone(book.source_ts)
        self.assertEqual(book.bids[0], Level(1424.0, 100, 3))
        self.assertEqual([l.price for l in book.bids], [1424.0, 1423.0])
        self.assertTrue(all(l.qty > 0 for l in book.bids))
        self.assertEqual([l.price for l in book.asks], [1425.0, 1426.0, 1427.0])

    def test_parse_book_handles_empty_side_and_missing_levels(self):
        book = parse_tsetmc_book({"bestLimits": []}, 1.0)
        self.assertEqual((book.bids, book.asks), ((), ()))
        book = parse_tsetmc_book({}, 1.0)
        self.assertEqual((book.bids, book.asks), ((), ()))
        book = parse_tsetmc_book(
            {"bestLimits": [_level(1, ask_p=1500, ask_q=7, ask_n=1)]}, 1.0)
        self.assertEqual(book.bids, ())
        self.assertEqual(book.asks, (Level(1500.0, 7, 1),))


class TsetmcLimitsTests(unittest.TestCase):
    def _payload(self, pmin=1389, pmax=1444, state=" A "):
        return {"closingPriceInfo": {
            "priceMin": pmin, "priceMax": pmax,
            "instrumentState": {"cEtaval": state}}}

    def test_parse_limits(self):
        lim = parse_tsetmc_limits(self._payload())
        self.assertEqual((lim.price_min, lim.price_max, lim.state), (1389.0, 1444.0, "A"))
        self.assertIsNone(lim.order_min)

    def test_parse_limits_invalid(self):
        for p in (self._payload(pmin=0), self._payload(pmax=-1),
                  self._payload(pmin=None), {"closingPriceInfo": {}}, {}):
            with self.assertRaises(ValueError):
                parse_tsetmc_limits(p)


class DetectQueueTests(unittest.TestCase):
    LIM = Limits(1389, 1444, "A")

    def test_detect_buy_queue(self):
        book = Book(1.0, (Level(1444.0, 1_000_000, 50),), ())
        self.assertEqual(detect_queue(book, self.LIM),
                         Queue(Side.BUY, 1_000_000, 50, 1444.0))

    def test_detect_sell_queue(self):
        book = Book(1.0, (), (Level(1389.0, 2_000, 7),))
        self.assertEqual(detect_queue(book, self.LIM),
                         Queue(Side.SELL, 2_000, 7, 1389.0))

    def test_no_queue_when_ask_present_at_limit_price(self):
        book = Book(1.0, (Level(1444.0, 1000, 5),), (Level(1444.0, 10, 1),))
        self.assertIsNone(detect_queue(book, self.LIM))

    def test_no_queue_when_book_empty_or_bid_price_zero(self):
        self.assertIsNone(detect_queue(Book(1.0, (), ()), self.LIM))
        self.assertIsNone(detect_queue(Book(1.0, (Level(0.0, 100, 1),), ()), self.LIM))

    def test_no_queue_when_bid_below_limit(self):
        book = Book(1.0, (Level(1440.0, 1000, 5),), ())
        self.assertIsNone(detect_queue(book, self.LIM))

    def test_no_queue_when_limits_collapsed(self):
        lim = Limits(1400, 1400, "A")
        book = Book(1.0, (Level(1400.0, 1000, 5),), ())
        self.assertIsNone(detect_queue(book, lim))


class HistoryTests(unittest.TestCase):
    def test_group_history_sorts_and_converts_time(self):
        day = date(2026, 10, 28)
        rows = [dict(_level(n, bid_p=1400 + n, bid_q=10 * n, bid_n=n), hEven=60125)
                for n in (2, 4, 3, 1)]
        rows.append(dict(_level(1, bid_p=1500, bid_q=5, bid_n=1), hEven=60130))
        books = group_history({"bestLimitsHistory": rows}, day)
        self.assertEqual(len(books), 2)
        self.assertEqual(books[0].ts, datetime(2026, 10, 28, 6, 1, 25).timestamp())
        self.assertEqual([l.price for l in books[0].bids], [1401.0, 1402.0, 1403.0, 1404.0])
        self.assertLess(books[0].ts, books[1].ts)


    def test_group_history_skips_malformed_rows(self):
        day = date(2026, 10, 28)
        good = dict(_level(1, bid_p=1400, bid_q=10, bid_n=1), hEven=60125)
        bad_missing = _level(1, bid_p=1, bid_q=1, bid_n=1)
        bad_range = dict(_level(1, bid_p=2, bid_q=1, bid_n=1), hEven=235960)
        bad_none = dict(_level(1, bid_p=3, bid_q=1, bid_n=1), hEven=None)
        bad_text = dict(_level(1, bid_p=4, bid_q=1, bid_n=1), hEven="abc")
        good2 = dict(_level(1, bid_p=1401, bid_q=10, bid_n=1), hEven=60130)
        books = group_history(
            {"bestLimitsHistory": [bad_missing, good, bad_range, bad_none, bad_text, good2]}, day)
        self.assertEqual([b.bids[0].price for b in books], [1400.0, 1401.0])


class StateTests(unittest.TestCase):
    def test_classify_state(self):
        self.assertEqual(classify_state("A"), "trading")
        self.assertEqual(classify_state("IS"), "non_trading")
        self.assertEqual(classify_state("ZZ"), "unknown")
        self.assertEqual(classify_state(""), "unknown")

    def test_watch_key_hashable(self):
        self.assertEqual(len({WatchKey("IR1", "1"), WatchKey("IR1", "1")}), 1)


def _stream(**kw):
    f = {}
    for i in range(1, 6):
        f[f"buy-price-{i}"] = str(1500 - i)
        f[f"buy-volume-{i}"] = str(100 * i)
        f[f"buy-order-count-{i}"] = str(i)
        f[f"sell-price-{i}"] = str(1500 + i)
        f[f"sell-volume-{i}"] = str(10 * i)
        f[f"sell-order-count-{i}"] = str(i)
    f.update(kw)
    return f


class StreamBookTests(unittest.TestCase):
    def test_parse_stream_book_five_levels(self):
        book = parse_stream_book(_stream(), 9.0)
        self.assertEqual(len(book.bids), 5)
        self.assertEqual(len(book.asks), 5)
        self.assertEqual(book.bids[0], Level(1499.0, 100, 1))
        self.assertGreaterEqual(book.bids[0].price, book.bids[1].price)
        self.assertEqual(book.asks[0], Level(1501.0, 10, 1))
        self.assertLessEqual(book.asks[0].price, book.asks[1].price)
        self.assertIsNone(book.source_ts)

    def test_parse_stream_book_drops_empty_levels(self):
        f = _stream(**{"buy-volume-3": "0", "sell-price-2": "0"})
        book = parse_stream_book(f, 9.0)
        self.assertEqual(len(book.bids), 4)
        self.assertEqual(len(book.asks), 4)

    def test_parse_stream_book_accepts_numbers(self):
        f = {"buy-price-1": 1499, "buy-volume-1": 5, "buy-order-count-1": 1,
             "sell-price-1": 1500.0, "sell-volume-1": 6, "sell-order-count-1": 2}
        book = parse_stream_book(f, 1.0)
        self.assertEqual(book.bids, (Level(1499.0, 5, 1),))
        self.assertEqual(book.asks, (Level(1500.0, 6, 2),))

    def test_parse_stream_book_only_buy_price_1_raises(self):
        # only buy-price-1 present: documented as ValueError (level-1 incomplete)
        with self.assertRaises(ValueError):
            parse_stream_book({"buy-price-1": "1400"}, 1.0)

    def test_parse_stream_book_level_one_missing_raises(self):
        f = _stream()
        del f["sell-order-count-1"]
        with self.assertRaises(ValueError):
            parse_stream_book(f, 1.0)

    def test_empty_level1_values_mean_empty_sides(self):
        f = {k: "" for k in (
            "buy-price-1", "buy-volume-1", "buy-order-count-1",
            "sell-price-1", "sell-volume-1", "sell-order-count-1")}
        book = parse_stream_book(f, 1.0)
        self.assertEqual((book.bids, book.asks), ((), ()))
        f = {k: (0 if i % 2 else None) for i, k in enumerate(f)}
        book = parse_stream_book(f, 1.0)
        self.assertEqual((book.bids, book.asks), ((), ()))

    def test_empty_bid_side_with_populated_asks(self):
        f = _stream(**{"buy-price-1": "", "buy-volume-1": "", "buy-order-count-1": ""})
        for i in range(2, 6):
            for w in ("price", "volume", "order-count"):
                f[f"buy-{w}-{i}"] = ""
        book = parse_stream_book(f, 1.0)
        self.assertEqual(book.bids, ())
        self.assertEqual(len(book.asks), 5)

    def test_inf_nan_levels_are_dropped_not_raised(self):
        f = _stream(**{"buy-volume-1": "inf", "sell-price-1": "nan"})
        book = parse_stream_book(f, 1.0)
        self.assertEqual(len(book.bids), 4)
        self.assertEqual(len(book.asks), 4)

    def test_source_ts_inf_is_none(self):
        for v in ("inf", float("inf"), "nan", float("nan")):
            self.assertIsNone(parse_stream_book(_stream(timestamp=v), 5.0).source_ts, v)

    def test_source_ts_epoch_seconds_and_millis(self):
        self.assertEqual(parse_stream_book(_stream(timestamp="1790000000"), 5.0).source_ts, 1790000000.0)
        self.assertEqual(parse_stream_book(_stream(timestamp="1790000000123"), 5.0).source_ts, 1790000000.123)

    def test_source_ts_clock_string_uses_receipt_date(self):
        ts = datetime(2026, 11, 14, 9, 0, 5).timestamp()
        want = datetime(2026, 11, 14, 8, 59, 59).timestamp()
        self.assertEqual(parse_stream_book(_stream(timestamp="08:59:59"), ts).source_ts, want)
        self.assertEqual(parse_stream_book(_stream(timestamp="085959"), ts).source_ts, want)

    def test_source_ts_unparsable_is_none(self):
        for v in ("garbage", "", None, "25:99:99", "12:00"):
            self.assertIsNone(parse_stream_book(_stream(timestamp=v), 5.0).source_ts, v)
        self.assertIsNone(parse_stream_book(_stream(), 5.0).source_ts)


class StreamLimitsTests(unittest.TestCase):
    def _sym(self, **kw):
        f = {"min-daily-price": "1389", "max-daily-price": "1444", "state-code": "A",
             "min-dealable-price": "1389",
             "min-valid-buy-volume": "1", "max-valid-buy-volume": "500000",
             "min-valid-sell-volume": "1", "max-valid-sell-volume": "400000"}
        f.update(kw)
        return f

    def test_parse_stream_limits_reads_broker_band_and_volumes(self):
        lim = parse_stream_limits(self._sym())
        self.assertEqual(lim.order_min, 1389.0)
        self.assertEqual(lim.order_max, 1444.0)
        self.assertLess(lim.order_min, lim.order_max)
        self.assertEqual(lim.price_min, 1389.0)
        self.assertEqual(lim.price_max, 1444.0)
        self.assertEqual(lim.max_buy_volume, 500000)
        self.assertEqual(lim.max_sell_volume, 400000)
        self.assertEqual(lim.state, "A")

    def test_parse_stream_limits_none_when_prices_missing_or_nonpositive(self):
        self.assertIsNone(parse_stream_limits({}))
        self.assertIsNone(parse_stream_limits(self._sym(**{"min-daily-price": "0"})))
        self.assertIsNone(parse_stream_limits(self._sym(**{"max-daily-price": "-5"})))
        f = self._sym()
        del f["max-daily-price"]
        self.assertIsNone(parse_stream_limits(f))

    def test_parse_stream_limits_inf_volume_is_none(self):
        lim = parse_stream_limits(self._sym(**{"max-valid-buy-volume": "inf"}))
        self.assertIsNone(lim.max_buy_volume)
        self.assertIsNone(parse_stream_limits(self._sym(**{"max-daily-price": "inf"})))

    def test_parse_stream_limits_missing_volumes_are_none(self):
        f = self._sym()
        del f["max-valid-buy-volume"]
        self.assertIsNone(parse_stream_limits(f).max_buy_volume)


if __name__ == "__main__":
    unittest.main()
