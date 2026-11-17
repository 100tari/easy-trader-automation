import unittest

from queue_watch.composite import CompositeFeed
from queue_watch.feed import FeedError
from queue_watch.models import Book, Level, Limits, WatchKey


class _FakeFeed:
    def __init__(self, book_res=None, limits_res=None, is_healthy=True, is_async=False):
        self.book_res = book_res
        self.limits_res = limits_res
        self._healthy = is_healthy
        self.is_async = is_async
        self.calls = []

    def healthy(self):
        return self._healthy

    def book(self, key):
        self.calls.append(("book", key))
        if isinstance(self.book_res, Exception):
            raise self.book_res
        return self.book_res

    def limits(self, key):
        self.calls.append(("limits", key))
        if isinstance(self.limits_res, Exception):
            raise self.limits_res
        return self.limits_res


class _FakeAsyncFeed(_FakeFeed):
    async def book(self, key):
        self.calls.append(("book", key))
        if isinstance(self.book_res, Exception):
            raise self.book_res
        return self.book_res

    async def limits(self, key):
        self.calls.append(("limits", key))
        if isinstance(self.limits_res, Exception):
            raise self.limits_res
        return self.limits_res


class TestCompositeFeed(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.b_stream = Book(10.0, (Level(2049.0, 100, 1),), ())
        self.b_rest = Book(11.0, (Level(2048.0, 200, 2),), ())
        self.b_tsetmc = Book(12.0, (Level(2047.0, 300, 3),), ())
        self.lim_tsetmc = Limits(1931.0, 2049.0, "A")
        self.lim_stream = Limits(1900.0, 2100.0, "A", order_min=1900.0, order_max=2100.0, max_buy_volume=50000, max_sell_volume=50000)
        self.lim_rest = Limits(1920.0, 2080.0, "", order_min=1920.0, order_max=2080.0)
        self.key = WatchKey("IRO1ZMYD0001", "2589887561569709")

    async def test_book_uses_stream_when_healthy(self):
        stream = _FakeFeed(book_res=self.b_stream, is_healthy=True)
        rest = _FakeAsyncFeed(book_res=self.b_rest, is_healthy=True)
        tsetmc = _FakeAsyncFeed(book_res=self.b_tsetmc, is_healthy=True)

        comp = CompositeFeed(stream, rest, tsetmc)
        book = await comp.book(self.key)
        self.assertEqual(book, self.b_stream)
        self.assertEqual(comp.last_source, "stream")
        self.assertEqual(len(rest.calls), 0)
        self.assertEqual(len(tsetmc.calls), 0)

    async def test_book_falls_back_to_rest_when_stream_unhealthy(self):
        stream = _FakeFeed(book_res=FeedError("stream stale"), is_healthy=False)
        rest = _FakeAsyncFeed(book_res=self.b_rest, is_healthy=True)
        tsetmc = _FakeAsyncFeed(book_res=self.b_tsetmc, is_healthy=True)

        comp = CompositeFeed(stream, rest, tsetmc)
        book = await comp.book(self.key)
        self.assertEqual(book, self.b_rest)
        self.assertEqual(comp.last_source, "rest")
        self.assertEqual(len(tsetmc.calls), 0)

    async def test_rest_failure_enters_cooldown_and_skips_to_tsetmc(self):
        current_time = [100.0]
        stream = _FakeFeed(is_healthy=False)
        rest = _FakeAsyncFeed(book_res=FeedError("503 Server Error"), is_healthy=True)
        tsetmc = _FakeAsyncFeed(book_res=self.b_tsetmc, is_healthy=True)

        comp = CompositeFeed(stream, rest, tsetmc, clock=lambda: current_time[0], rest_cooldown_s=10.0)

        # Call 1: REST fails, falls back to TSETMC, enters cooldown
        b1 = await comp.book(self.key)
        self.assertEqual(b1, self.b_tsetmc)
        self.assertEqual(comp.last_source, "tsetmc")
        self.assertEqual(len(rest.calls), 1)
        self.assertFalse(comp.rest_active)

        # Call 2: Still in cooldown at t=100.5, REST is skipped directly
        current_time[0] = 100.5
        b2 = await comp.book(self.key)
        self.assertEqual(b2, self.b_tsetmc)
        self.assertEqual(len(rest.calls), 1)  # not called again

    async def test_book_falls_back_to_tsetmc_when_both_unhealthy(self):
        stream = _FakeFeed(is_healthy=False)
        rest = _FakeAsyncFeed(book_res=FeedError("rest down"), is_healthy=False)
        tsetmc = _FakeAsyncFeed(book_res=self.b_tsetmc, is_healthy=True)

        comp = CompositeFeed(stream, rest, tsetmc)
        book = await comp.book(self.key)
        self.assertEqual(book, self.b_tsetmc)
        self.assertEqual(comp.last_source, "tsetmc")

    async def test_all_fail_raises_last_error(self):
        stream = _FakeFeed(is_healthy=False)
        rest = _FakeAsyncFeed(book_res=FeedError("rest down"), is_healthy=False)
        tsetmc = _FakeAsyncFeed(book_res=FeedError("tsetmc down"), is_healthy=False)

        comp = CompositeFeed(stream, rest, tsetmc)
        with self.assertRaises(FeedError) as ctx:
            await comp.book(self.key)
        self.assertIn("tsetmc down", str(ctx.exception))

    async def test_limits_merges_broker_order_band_and_volumes(self):
        stream = _FakeFeed(limits_res=self.lim_stream, is_healthy=True)
        rest = _FakeAsyncFeed(is_healthy=False)
        tsetmc = _FakeAsyncFeed(limits_res=self.lim_tsetmc, is_healthy=True)

        comp = CompositeFeed(stream, rest, tsetmc)
        lim = await comp.limits(self.key)
        # Exchange price limits preserved
        self.assertEqual(lim.price_min, 1931.0)
        self.assertEqual(lim.price_max, 2049.0)
        self.assertEqual(lim.state, "A")
        # Broker order limits and volume maximums merged
        self.assertEqual(lim.order_min, 1900.0)
        self.assertEqual(lim.order_max, 2100.0)
        self.assertEqual(lim.max_buy_volume, 50000)
        self.assertEqual(lim.max_sell_volume, 50000)

    async def test_limits_falls_back_to_rest_when_tsetmc_fails(self):
        stream = _FakeFeed(is_healthy=False, limits_res=FeedError("no stream"))
        rest = _FakeAsyncFeed(limits_res=self.lim_rest, is_healthy=True)
        tsetmc = _FakeAsyncFeed(limits_res=FeedError("tsetmc limits down"), is_healthy=False)

        comp = CompositeFeed(stream, rest, tsetmc)
        lim = await comp.limits(self.key)
        self.assertEqual(lim.price_min, 1920.0)
        self.assertEqual(lim.price_max, 2080.0)
        self.assertEqual(lim.state, "")  # blocks trade

    def test_healthy_true_if_any_healthy(self):
        comp1 = CompositeFeed(_FakeFeed(is_healthy=True), _FakeAsyncFeed(is_healthy=False), _FakeAsyncFeed(is_healthy=False))
        self.assertTrue(comp1.healthy())

        comp2 = CompositeFeed(_FakeFeed(is_healthy=False), _FakeAsyncFeed(is_healthy=True), _FakeAsyncFeed(is_healthy=False))
        self.assertTrue(comp2.healthy())

        comp3 = CompositeFeed(_FakeFeed(is_healthy=False), _FakeAsyncFeed(is_healthy=False), _FakeAsyncFeed(is_healthy=True))
        self.assertTrue(comp3.healthy())

        comp4 = CompositeFeed(_FakeFeed(is_healthy=False), _FakeAsyncFeed(is_healthy=False), _FakeAsyncFeed(is_healthy=False))
        self.assertFalse(comp4.healthy())
