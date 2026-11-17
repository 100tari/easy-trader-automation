import asyncio
import datetime as dt
import json
import unittest

from queue_watch.feed import (
    Backoff,
    BrokerRestFeed,
    FeedError,
    LiveFeed,
    ReplayFeed,
    fetch_history,
)
from queue_watch.models import Book, Level, Limits, WatchKey
from queue_watch.parsers import parse_rest_book, parse_rest_limits


class _FakeResponse:
    def __init__(self, status, text_body):
        self.status = status
        self._text_body = text_body

    async def text(self):
        return self._text_body

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False


class _FakeSession:
    def __init__(self, handler=None):
        self.handler = handler or (lambda method, url, **kw: (200, "{}"))
        self.calls = []

    def request(self, method, url, **kw):
        self.calls.append({"method": method, "url": url, "kw": kw})
        status, body = self.handler(method, url, **kw)
        if isinstance(body, (dict, list)):
            body = json.dumps(body)
        return _FakeResponse(status, body)

    def get(self, url, **kw):
        return self.request("GET", url, **kw)

    def post(self, url, **kw):
        return self.request("POST", url, **kw)


class TestBackoff(unittest.TestCase):
    def test_backoff_doubles_and_caps(self):
        b = Backoff(base=1.0, cap=4.0)
        self.assertEqual(b.next_delay(), 1.0)
        self.assertEqual(b.next_delay(), 2.0)
        self.assertEqual(b.next_delay(), 4.0)
        self.assertEqual(b.next_delay(), 4.0)

    def test_backoff_reset(self):
        b = Backoff(base=1.0, cap=4.0)
        b.next_delay()
        b.next_delay()
        b.reset()
        self.assertEqual(b.next_delay(), 1.0)


class TestRestParsers(unittest.TestCase):
    def test_parse_rest_book_maps_levels_and_order_counts(self):
        payload = {
            "isin": "IRO1ZMYD0001",
            "buySheets": [
                {"price": 2049, "amount": 168, "volume": 89194977},
                {"price": 2048, "amount": 10, "volume": 50000},
            ],
            "sellSheets": [
                {"price": 3300, "amount": 3, "volume": 12000},
            ],
        }
        book = parse_rest_book(payload, 100.0)
        self.assertEqual(book.ts, 100.0)
        self.assertEqual(len(book.bids), 2)
        self.assertEqual(book.bids[0], Level(2049.0, 89194977, 168))
        self.assertEqual(len(book.asks), 1)
        self.assertEqual(book.asks[0], Level(3300.0, 12000, 3))

    def test_parse_rest_book_keeps_five_levels(self):
        payload = {
            "buySheets": [{"price": 1000 - i, "amount": 1, "volume": 100} for i in range(10)],
            "sellSheets": [{"price": 1001 + i, "amount": 1, "volume": 100} for i in range(10)],
        }
        book = parse_rest_book(payload, 1.0)
        self.assertEqual(len(book.bids), 5)
        self.assertEqual(len(book.asks), 5)
        self.assertEqual(book.bids[0].price, 1000.0)
        self.assertEqual(book.bids[4].price, 996.0)

    def test_parse_rest_book_empty_side_and_missing_keys(self):
        b1 = parse_rest_book({}, 1.0)
        self.assertEqual((b1.bids, b1.asks), ((), ()))

        b2 = parse_rest_book({"buySheets": "not-a-list"}, 1.0)
        self.assertEqual((b2.bids, b2.asks), ((), ()))

        with self.assertRaises(ValueError):
            parse_rest_book("not-a-dict", 1.0)

    def test_parse_rest_limits(self):
        lim = parse_rest_limits({"lowAllowedPrice": 1931, "highAllowedPrice": 2049})
        self.assertEqual((lim.price_min, lim.price_max, lim.state), (1931.0, 2049.0, ""))
        self.assertEqual((lim.order_min, lim.order_max), (1931.0, 2049.0))

        with self.assertRaises(ValueError):
            parse_rest_limits({})
        with self.assertRaises(ValueError):
            parse_rest_limits({"lowAllowedPrice": 0, "highAllowedPrice": 100})


class TestLiveFeed(unittest.IsolatedAsyncioTestCase):
    async def test_livefeed_book_and_limits(self):
        def handler(method, url, **kw):
            if "BestLimits" in url:
                return 200, {
                    "bestLimits": [
                        {"number": 1, "pMeDem": 1400, "qTitMeDem": 100, "zOrdMeDem": 2,
                         "pMeOf": 1405, "qTitMeOf": 50, "zOrdMeOf": 1}
                    ]
                }
            if "GetInstrumentInfo" in url:
                return 200, {
                    "instrumentInfo": {
                        "staticThreshold": {"psGelStaMin": 1350, "psGelStaMax": 1450}
                    }
                }
            if "GetClosingPriceInfo" in url:
                return 200, {
                    "closingPriceInfo": {
                        "instrumentState": {"cEtaval": " A "}
                    }
                }
            return 404, "not found"

        session = _FakeSession(handler)
        feed = LiveFeed(session, clock=lambda: 500.0)
        self.assertFalse(feed.healthy())

        key = WatchKey("IRO1TEST0001", "12345")
        book = await feed.book(key)
        self.assertEqual(book.ts, 500.0)
        self.assertEqual(book.bids[0], Level(1400.0, 100, 2))
        self.assertTrue(feed.healthy())

        lim = await feed.limits(key)
        self.assertEqual((lim.price_min, lim.price_max, lim.state), (1350.0, 1450.0, "A"))
        self.assertTrue(feed.healthy())

    async def test_livefeed_raises_on_empty_body(self):
        session = _FakeSession(lambda m, u, **kw: (200, ""))
        feed = LiveFeed(session)
        with self.assertRaises(FeedError):
            await feed.book(WatchKey("ISIN", "123"))
        self.assertFalse(feed.healthy())

    async def test_livefeed_raises_on_invalid_json(self):
        session = _FakeSession(lambda m, u, **kw: (200, "not json <html/>"))
        feed = LiveFeed(session)
        with self.assertRaises(FeedError):
            await feed.book(WatchKey("ISIN", "123"))
        self.assertFalse(feed.healthy())

    async def test_livefeed_raises_on_non_200(self):
        session = _FakeSession(lambda m, u, **kw: (503, "Service Unavailable"))
        feed = LiveFeed(session)
        with self.assertRaises(FeedError) as ctx:
            await feed.book(WatchKey("ISIN", "123"))
        self.assertEqual(ctx.exception.status, 503)
        self.assertFalse(feed.healthy())


class TestBrokerRestFeed(unittest.IsolatedAsyncioTestCase):
    async def test_rest_feed_book_totals_limits_orders(self):
        def handler(method, url, **kw):
            if "/ms/api/MarketSheet/all/" in url:
                return 200, {
                    "buySheets": [{"price": 2049, "amount": 10, "volume": 1000}],
                    "sellSheets": [],
                }
            if "/ms/api/MarketSheet/sum/" in url:
                return 200, {
                    "buyVolume": 50000, "buyCount": 25,
                    "sellVolume": 10000, "sellCount": 5,
                }
            if "/symbols/api/MarketData/symbol-info-data" in url:
                return 200, {
                    "lowAllowedPrice": 1931, "highAllowedPrice": 2049,
                }
            if "/core/api/order" in url:
                return 200, {
                    "orders": [{"id": "ord-1", "orderState": 6}]
                }
            return 404, "not found"

        session = _FakeSession(handler)
        feed = BrokerRestFeed(session, token_reader=lambda acc: "secret-token", account=1, clock=lambda: 123.0)
        self.assertFalse(feed.healthy())

        key = WatchKey("IRO1ZMYD0001", "2589887561569709")
        book = await feed.book(key)
        self.assertEqual(book.bids[0], Level(2049.0, 1000, 10))
        self.assertTrue(feed.healthy())

        totals = await feed.totals(key)
        self.assertEqual(totals["buy_volume"], 50000)
        self.assertEqual(totals["sell_orders"], 5)

        lim = await feed.limits(key)
        self.assertEqual((lim.price_min, lim.price_max), (1931.0, 2049.0))

        orders = await feed.orders()
        self.assertEqual(len(orders), 1)
        self.assertEqual(orders[0]["id"], "ord-1")

        # Verify auth header was sent on requests
        for call in session.calls:
            headers = call["kw"].get("headers") or {}
            self.assertIn("authorization", headers)
            self.assertEqual(headers["authorization"], "Bearer secret-token")

    async def test_rest_feed_raises_on_401_and_on_missing_token(self):
        # Missing token
        session = _FakeSession()
        feed_no_tok = BrokerRestFeed(session, token_reader=lambda acc: "", account=1)
        with self.assertRaises(FeedError) as ctx:
            await feed_no_tok.book(WatchKey("ISIN", "123"))
        self.assertEqual(ctx.exception.status, 401)
        self.assertFalse(feed_no_tok.healthy())

        # 401 response from server
        session_401 = _FakeSession(lambda m, u, **kw: (401, "Unauthorized"))
        feed_401 = BrokerRestFeed(session_401, token_reader=lambda acc: "tok", account=1)
        with self.assertRaises(FeedError) as ctx:
            await feed_401.book(WatchKey("ISIN", "123"))
        self.assertEqual(ctx.exception.status, 401)
        self.assertFalse(feed_401.healthy())

    async def test_rest_feed_reads_token_on_every_call(self):
        tokens = ["token_a", "token_b"]
        session = _FakeSession(lambda m, u, **kw: (200, {"buySheets": [], "sellSheets": []}))
        feed = BrokerRestFeed(session, token_reader=lambda acc: tokens.pop(0), account=1)

        key = WatchKey("ISIN", "123")
        await feed.book(key)
        self.assertEqual(session.calls[0]["kw"]["headers"]["authorization"], "Bearer token_a")

        await feed.book(key)
        self.assertEqual(session.calls[1]["kw"]["headers"]["authorization"], "Bearer token_b")


class TestReplayFeed(unittest.IsolatedAsyncioTestCase):
    async def test_replay_feed_walks_series_then_repeats_last(self):
        b1 = Book(10.0, (Level(100.0, 10, 1),), ())
        b2 = Book(11.0, (Level(101.0, 20, 2),), ())
        lim = Limits(90.0, 110.0, "A")

        key = WatchKey("ISIN1", "123")
        feed = ReplayFeed(series={"ISIN1": [b1, b2]}, limits={"ISIN1": lim})
        self.assertTrue(feed.healthy())
        self.assertFalse(feed.exhausted(key))

        r1 = await feed.book(key)
        self.assertEqual(r1.ts, 10.0)
        self.assertEqual(feed.now, 10.0)
        self.assertFalse(feed.exhausted(key))

        r2 = await feed.book(key)
        self.assertEqual(r2.ts, 11.0)
        self.assertEqual(feed.now, 11.0)
        self.assertTrue(feed.exhausted(key))

        # Repeated last book keeps same ts
        r3 = await feed.book(key)
        self.assertEqual(r3.ts, 11.0)
        self.assertTrue(feed.exhausted(key))

        r_lim = await feed.limits(key)
        self.assertEqual(r_lim, lim)

    async def test_replay_now_tracks_last_book_ts(self):
        b1 = Book(100.5, (), ())
        feed = ReplayFeed(series={"ISIN": [b1]}, limits={})
        self.assertEqual(feed.now, 0.0)
        await feed.book(WatchKey("ISIN", "123"))
        self.assertEqual(feed.now, 100.5)


class TestFetchHistory(unittest.IsolatedAsyncioTestCase):
    async def test_fetch_history_groups_rows(self):
        def handler(method, url, **kw):
            self.assertIn("BestLimits/12345/20261028", url)
            return 200, {
                "bestLimitsHistory": [
                    {"number": 1, "pMeDem": 1000, "qTitMeDem": 50, "zOrdMeDem": 1,
                     "pMeOf": 1010, "qTitMeOf": 20, "zOrdMeOf": 1, "refID": 1, "hEven": 90000}
                ]
            }

        session = _FakeSession(handler)
        books = await fetch_history(session, "12345", dt.date(2026, 10, 28))
        self.assertEqual(len(books), 1)
        self.assertEqual(books[0].bids[0].price, 1000.0)
