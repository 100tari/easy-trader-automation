import asyncio
import contextlib
import io
import json
import unittest

from queue_watch.config import GlobalSettings, WatchSettings
from queue_watch.feed import BrokerRestFeed
from queue_watch.models import Book, Level, Limits, WatchKey
from queue_watch.signals import SignalConfig
from queue_watch.trade import execute_watch_trade
from queue_watch.watcher import Event, Watcher


def make_test_jwt(exp: float) -> str:
    import base64
    h = base64.urlsafe_b64encode(json.dumps({"alg": "HS256"}).encode()).decode().rstrip("=")
    p = base64.urlsafe_b64encode(json.dumps({"exp": exp, "customer_isin": "CUST1"}).encode()).decode().rstrip("=")
    return f"{h}.{p}.sig"


class _FakeSession:
    def __init__(self, response_body=None, response_status=200):
        self.response_body = response_body or {"isSuccessful": True, "id": "test-order-id"}
        self.response_status = response_status
        self.sent = 0
        self.heads = []
        self.posts = []

    def post(self, url, json=None, headers=None):
        class _Post:
            def __init__(self, s):
                self.s = s

            async def __aenter__(self):
                self.s.sent += 1
                self.s.posts.append({"url": url, "json": json, "headers": headers})
                body = self.s.response_body
                if callable(body):
                    body = body(self.s.sent)

                class _Resp:
                    status = 200

                    async def json(self):
                        return body

                    async def text(self):
                        return str(body)

                return _Resp()

            async def __aexit__(self, *exc):
                return False

        return _Post(self)

    async def head(self, url):
        self.heads.append(url)


class _FakeFeed:
    def __init__(self, book, limits):
        self.b = book
        self.lim = limits
        self.last_source = "stream"
        self.stream_active = True
        self.rest_active = False

    def healthy(self):
        return True

    async def book(self, key):
        return self.b

    async def limits(self, key):
        return self.lim


class _FakeRestFeed:
    def __init__(self, orders=None):
        self._orders = orders or []
        self.healthy_val = True
        self.last_account = None

    def healthy(self):
        return self.healthy_val

    async def orders(self, account=None):
        self.last_account = account
        return self._orders


class TestWatcherTrade(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.now = 1770000000.0
        self.lim = Limits(1931.0, 2049.0, "A")
        # Sell watch: queue at 1931.0
        self.book_queue = Book(self.now, (), (Level(1931.0, 1_000_000, 100),))
        # Collapse: ask drops to 200,000 -> 80% drop fires
        self.book_collapsed = Book(self.now + 1, (), (Level(1931.0, 200_000, 20),))

    def _make_sell_watch(self, **kw):
        defaults = dict(
            id="w1", symbol="خزامیا", isin="IRO1ZMYD0001", ins_code="2589887561569709",
            name="زامیاد", queue_side="sell", action="sell",
            signals=SignalConfig(drop_from_peak_pct=50.0, confirm_polls=1),
            qty_mode="shares", qty_value=100_000, holding=100_000, max_order=50_000, account=1,
            armed=True,
        )
        defaults.update(kw)
        return WatchSettings(**defaults)

    async def test_fired_sell_watch_builds_plan_and_executes(self):
        w = self._make_sell_watch()
        session = _FakeSession(response_body=lambda cnt: {"isSuccessful": True, "id": f"ord-{cnt}"})
        feed = _FakeFeed(self.book_queue, self.lim)
        valid_jwt = make_test_jwt(self.now + 3600)

        events = []
        current_time = [self.now]
        settings = GlobalSettings(dry_run=False, session_start="00:00:00", session_end="23:59:59")
        watcher = Watcher(
            settings, [w], feed, on_event=events.append,
            session=session, token_reader=lambda acc: valid_jwt,
            clock=lambda: current_time[0],
        )

        # Cycle 1: armed on queue
        with contextlib.redirect_stdout(io.StringIO()):
            await watcher.cycle()
        self.assertEqual(len([e for e in events if e.event == "order_plan"]), 0)

        # Cycle 2: queue collapses -> fires sell!
        current_time[0] += 1.0
        feed.b = self.book_collapsed
        with contextlib.redirect_stdout(io.StringIO()):
            await watcher.cycle()
        await watcher.drain_trade_tasks()

        plans = [e for e in events if e.event == "order_plan"]
        self.assertEqual(len(plans), 1)
        self.assertEqual(plans[0].payload["plan"]["chunks"], [50_000, 50_000])
        self.assertFalse(plans[0].payload["dry_run"])

        results = [e for e in events if e.event == "order_result"]
        self.assertEqual(len(results), 2)
        self.assertEqual([r.payload["classification"] for r in results], ["accepted", "accepted"])
        self.assertEqual(session.sent, 2)

    async def test_fired_trade_skipped_when_engine_disallows_trade(self):
        # Instrument in unknown state (blocks trade)
        lim_unknown = Limits(1931.0, 2049.0, "X")  # "X" = unknown state
        w = self._make_sell_watch()
        session = _FakeSession()
        feed = _FakeFeed(self.book_queue, lim_unknown)
        valid_jwt = make_test_jwt(self.now + 3600)

        events = []
        current_time = [self.now]
        settings = GlobalSettings(dry_run=False, session_start="00:00:00", session_end="23:59:59")
        watcher = Watcher(
            settings, [w], feed, on_event=events.append,
            session=session, token_reader=lambda acc: valid_jwt,
            clock=lambda: current_time[0],
        )

        await watcher.cycle()
        current_time[0] += 1.0
        # Positive break evidence: ask above 1931
        feed.b = Book(current_time[0], (), (Level(1950.0, 100_000, 10),))
        await watcher.cycle()

        fired = [e for e in events if e.event == "fired"]
        self.assertEqual(len(fired), 1)
        self.assertFalse(fired[0].payload["trade_allowed"])

        alarms = [e for e in events if e.event == "alarm"]
        self.assertEqual(len(alarms), 1)

        # No order_plan or order_result emitted
        self.assertEqual(len([e for e in events if e.event == "order_plan"]), 0)
        self.assertEqual(session.sent, 0)

    async def test_fired_trade_aborts_when_token_short_lived(self):
        w = self._make_sell_watch()
        session = _FakeSession()
        feed = _FakeFeed(self.book_queue, self.lim)
        # Token expires in 30s < 60s
        short_lived_jwt = make_test_jwt(self.now + 30.0)

        events = []
        current_time = [self.now]
        settings = GlobalSettings(dry_run=False, session_start="00:00:00", session_end="23:59:59")
        watcher = Watcher(
            settings, [w], feed, on_event=events.append,
            session=session, token_reader=lambda acc: short_lived_jwt,
            clock=lambda: current_time[0],
        )

        await watcher.cycle()
        current_time[0] += 1.0
        feed.b = self.book_collapsed
        await watcher.cycle()
        await watcher.drain_trade_tasks()

        warns = [e for e in events if e.event == "token_warning"]
        self.assertEqual(len(warns), 1)
        self.assertEqual(len([e for e in events if e.event == "order_plan"]), 0)
        self.assertEqual(session.sent, 0)

    async def test_dry_run_executes_plan_with_dry_run_results(self):
        w = self._make_sell_watch()
        session = _FakeSession()
        feed = _FakeFeed(self.book_queue, self.lim)
        valid_jwt = make_test_jwt(self.now + 3600)

        events = []
        current_time = [self.now]
        # dry_run = True
        settings = GlobalSettings(dry_run=True, session_start="00:00:00", session_end="23:59:59")
        watcher = Watcher(
            settings, [w], feed, on_event=events.append,
            session=session, token_reader=lambda acc: valid_jwt,
            clock=lambda: current_time[0],
        )

        await watcher.cycle()
        current_time[0] += 1.0
        feed.b = self.book_collapsed
        await watcher.cycle()
        await watcher.drain_trade_tasks()

        plans = [e for e in events if e.event == "order_plan"]
        self.assertEqual(len(plans), 1)
        self.assertTrue(plans[0].payload["dry_run"])

        results = [e for e in events if e.event == "order_result"]
        self.assertEqual(len(results), 2)
        self.assertEqual([r.payload["classification"] for r in results], ["dry_run", "dry_run"])
        self.assertEqual(session.sent, 0)

    async def test_fill_report_reads_rest_orders_after_live_fire(self):
        w = self._make_sell_watch()
        session = _FakeSession(response_body={"isSuccessful": True, "id": "ord-123"})
        feed = _FakeFeed(self.book_queue, self.lim)
        valid_jwt = make_test_jwt(self.now + 3600)
        rest_feed = _FakeRestFeed(orders=[{
            "id": "ord-123",
            "executedQuantity": 50_000,
            "orderState": 20,
            "orderStateStr": "OrderExecuted",
        }])

        events = []
        current_time = [self.now]
        settings = GlobalSettings(dry_run=False, session_start="00:00:00", session_end="23:59:59")
        watcher = Watcher(
            settings, [w], feed, on_event=events.append,
            session=session, token_reader=lambda acc: valid_jwt,
            rest_feed=rest_feed, clock=lambda: current_time[0],
            sleep=lambda d: asyncio.sleep(0),
        )

        with contextlib.redirect_stdout(io.StringIO()):
            await watcher.cycle()
            current_time[0] += 1.0
            feed.b = self.book_collapsed
            await watcher.cycle()
        await watcher.drain_trade_tasks()

        statuses = [e for e in events if e.event == "order_status"]
        self.assertEqual(len(statuses), 1)
        self.assertEqual(statuses[0].payload["executed_qty"], 50_000)
        self.assertEqual(statuses[0].payload["order_state"], 20)

    async def test_fill_report_queries_watch_account_not_startup_account(self):
        # CORE-11: orders() must be called with the fired watch's account,
        # not the rest_feed's startup account.
        w = self._make_sell_watch(account=2)
        session = _FakeSession(response_body={"isSuccessful": True, "id": "ord-123"})
        feed = _FakeFeed(self.book_queue, self.lim)
        valid_jwt = make_test_jwt(self.now + 3600)
        rest_feed = _FakeRestFeed(orders=[{
            "id": "ord-123",
            "executedQuantity": 50_000,
            "orderState": 20,
            "orderStateStr": "OrderExecuted",
        }])

        events = []
        current_time = [self.now]
        settings = GlobalSettings(dry_run=False, session_start="00:00:00", session_end="23:59:59")
        watcher = Watcher(
            settings, [w], feed, on_event=events.append,
            session=session, token_reader=lambda acc: valid_jwt,
            rest_feed=rest_feed, clock=lambda: current_time[0],
            sleep=lambda d: asyncio.sleep(0),
        )

        with contextlib.redirect_stdout(io.StringIO()):
            await watcher.cycle()
            current_time[0] += 1.0
            feed.b = self.book_collapsed
            await watcher.cycle()
        await watcher.drain_trade_tasks()

        self.assertEqual(rest_feed.last_account, 2,
                         "orders() must be called with the watch's account (2), "
                         f"not the startup account (got {rest_feed.last_account})")

    async def test_fill_report_does_not_attribute_idless_chunks_to_other_orders(self):
        w = self._make_sell_watch(account=1, qty_value=100_000)
        session = _FakeSession(response_body={"isSuccessful": True})
        feed = _FakeFeed(self.book_queue, self.lim)
        valid_jwt = make_test_jwt(self.now + 3600)
        rest_feed = _FakeRestFeed(orders=[
            {"id": "ord-1", "executedQuantity": 50_000, "orderState": 20, "orderStateStr": "OrderExecuted",
             "symbolIsin": w.isin, "side": 1, "price": self.lim.price_min},
            {"id": "ord-2", "executedQuantity": 50_000, "orderState": 20, "orderStateStr": "OrderExecuted",
             "symbolIsin": w.isin, "side": 1, "price": self.lim.price_min},
        ])

        events = []
        current_time = [self.now]
        settings = GlobalSettings(dry_run=False, session_start="00:00:00", session_end="23:59:59")
        watcher = Watcher(
            settings, [w], feed, on_event=events.append,
            session=session, token_reader=lambda acc: valid_jwt,
            rest_feed=rest_feed, clock=lambda: current_time[0],
            sleep=lambda d: asyncio.sleep(0),
        )

        with contextlib.redirect_stdout(io.StringIO()):
            await watcher.cycle()
            current_time[0] += 1.0
            feed.b = self.book_collapsed
            await watcher.cycle()
        await watcher.drain_trade_tasks()

        statuses = [e.payload for e in events if e.event == "order_status"]
        self.assertEqual(statuses, [
            {"index": i, "error": "Fill status unresolved: broker did not return an order ID"}
            for i in range(2)
        ])
        self.assertIsNone(rest_feed.last_account)

    async def test_fill_report_matches_acknowledged_id_and_flags_only_unresolved_attempts(self):
        watch = self._make_sell_watch(qty_value=300_000, holding=300_000)
        responses = [
            {"isSuccessful": True, "id": "123"},
            {"message": "Unexpected response"},
            TimeoutError("timed out waiting for broker reply"),
            {"isSuccessful": False, "message": "PriceIsNotInRangeError"},
            {"isSuccessful": False, "message": "GroupStateNotAllowError"},
            {"isSuccessful": False, "id": "rejection-tracking-id", "message": "Order refused"},
        ]

        def respond(count):
            response = responses[count - 1]
            if isinstance(response, Exception):
                raise response
            return response

        for rest_feed in (_FakeRestFeed(orders=[
            {"id": "1234", "executedQuantity": 50_000},
            {"id": "rejection-tracking-id", "executedQuantity": 50_000},
            {"orderId": 123, "executedQuantity": 25_000, "orderState": 20},
        ]), None):
            with self.subTest(rest_available=rest_feed is not None):
                events = []
                with contextlib.redirect_stdout(io.StringIO()):
                    await execute_watch_trade(
                        watch, self.lim, self.now, settings=GlobalSettings(dry_run=False),
                        session=_FakeSession(response_body=respond),
                        token_reader=lambda _: make_test_jwt(self.now + 3600),
                        rest_feed=rest_feed, clock=lambda: self.now, sleep=lambda _: asyncio.sleep(0),
                        emit=lambda kind, wid, sym, payload, ts: events.append(Event(ts, kind, wid, sym, payload)),
                    )

                statuses = [e.payload for e in events if e.event == "order_status"]
                self.assertEqual([p for p in statuses if "error" in p], [
                    {"index": i, "error": "Fill status unresolved: order submission outcome unknown"}
                    for i in (1, 2)
                ])
                fills = [p for p in statuses if "executed_qty" in p]
                self.assertEqual([(p["order_id"], p["executed_qty"]) for p in fills],
                                 [("123", 25_000)] if rest_feed else [])

    async def test_event_emission_failure_blocks_live_trade(self):
        # CORE-13: if the event sink fails (disk full, permissions), live
        # trade must not proceed — orders must not be sent without an audit
        # trail.
        emission_errors = []

        def failing_on_event(ev):
            emission_errors.append(ev)
            raise OSError("disk full")

        w = self._make_sell_watch(account=1)
        session = _FakeSession(response_body={"isSuccessful": True, "id": "ord-1"})
        feed = _FakeFeed(self.book_queue, self.lim)
        valid_jwt = make_test_jwt(self.now + 3600)

        current_time = [self.now]
        settings = GlobalSettings(dry_run=False, session_start="00:00:00", session_end="23:59:59")
        watcher = Watcher(
            settings, [w], feed, on_event=failing_on_event,
            session=session, token_reader=lambda acc: valid_jwt,
            clock=lambda: current_time[0],
            sleep=lambda d: asyncio.sleep(0),
        )

        with contextlib.redirect_stdout(io.StringIO()):
            await watcher.cycle()
            current_time[0] += 1.0
            feed.b = self.book_collapsed
            await watcher.cycle()
        await watcher.drain_trade_tasks()

        # The fired/alarm events were attempted (emission failed), but no
        # order_plan or order_result should be emitted because live trade
        # was blocked by the event-sink failure.
        self.assertEqual(session.sent, 0, "no orders sent when event sink fails")
        self.assertGreater(len(emission_errors), 0, "event emission was attempted and failed")

    async def test_fill_report_skipped_on_dry_run(self):
        w = self._make_sell_watch()
        session = _FakeSession()
        feed = _FakeFeed(self.book_queue, self.lim)
        valid_jwt = make_test_jwt(self.now + 3600)
        rest_feed = _FakeRestFeed(orders=[{"id": "ord-123", "executedQuantity": 50_000}])

        events = []
        current_time = [self.now]
        settings = GlobalSettings(dry_run=True, session_start="00:00:00", session_end="23:59:59")
        watcher = Watcher(
            settings, [w], feed, on_event=events.append,
            session=session, token_reader=lambda acc: valid_jwt,
            rest_feed=rest_feed, clock=lambda: current_time[0],
        )

        await watcher.cycle()
        current_time[0] += 1.0
        feed.b = self.book_collapsed
        await watcher.cycle()

        statuses = [e for e in events if e.event == "order_status"]
        self.assertEqual(len(statuses), 0)

    async def test_keep_warm_head_issued_every_20_seconds(self):
        w = self._make_sell_watch()
        session = _FakeSession()
        feed = _FakeFeed(self.book_queue, self.lim)

        current_time = [self.now]
        settings = GlobalSettings(dry_run=False, session_start="00:00:00", session_end="23:59:59")
        watcher = Watcher(
            settings, [w], feed, on_event=lambda e: None,
            session=session, clock=lambda: current_time[0],
        )

        # Cycle 1: t=0 -> first HEAD issued
        await watcher.cycle()
        self.assertEqual(len(session.heads), 1)

        # Cycle 2: 10s later -> no new HEAD
        current_time[0] += 10.0
        await watcher.cycle()
        self.assertEqual(len(session.heads), 1)

        # Cycle 3: 21s later -> new HEAD issued
        current_time[0] += 11.0
        await watcher.cycle()
        self.assertEqual(len(session.heads), 2)

    async def test_trade_watch_fired_cannot_re_fire(self):
        w = self._make_sell_watch()
        session = _FakeSession(response_body={"isSuccessful": True, "id": "ord-1"})
        feed = _FakeFeed(self.book_queue, self.lim)
        valid_jwt = make_test_jwt(self.now + 3600)

        events = []
        current_time = [self.now]
        settings = GlobalSettings(dry_run=False, session_start="00:00:00", session_end="23:59:59")
        watcher = Watcher(
            settings, [w], feed, on_event=events.append,
            session=session, token_reader=lambda acc: valid_jwt,
            clock=lambda: current_time[0],
        )

        # Cycle 1 & 2: arms and fires
        with contextlib.redirect_stdout(io.StringIO()):
            await watcher.cycle()
            current_time[0] += 1.0
            feed.b = self.book_collapsed
            await watcher.cycle()
        await watcher.drain_trade_tasks()
        self.assertEqual(len([e for e in events if e.event == "fired"]), 1)
        self.assertFalse(watcher.is_armed("w1"))

        # Cycle 3: subsequent cycle cannot re-fire
        current_time[0] += 1.0
        with contextlib.redirect_stdout(io.StringIO()):
            await watcher.cycle()
        self.assertEqual(len([e for e in events if e.event == "fired"]), 1)
        self.assertEqual(len([e for e in events if e.event == "order_plan"]), 1)

    async def test_buy_watch_plans_side_0_at_ceiling(self):
        w_buy = WatchSettings(
            id="wb1", symbol="خزامیا", isin="IRO1ZMYD0001", ins_code="2589887561569709",
            name="زامیاد", queue_side="buy", action="buy",
            signals=SignalConfig(drop_from_peak_pct=50.0, confirm_polls=1),
            qty_mode="shares", qty_value=50_000, holding=0, max_order=50_000, account=1,
            armed=True,
        )
        session = _FakeSession(response_body={"isSuccessful": True, "id": "buy-ord-1"})
        book_buy_queue = Book(self.now, (Level(2049.0, 1_000_000, 100),), ())
        book_buy_collapsed = Book(self.now + 1, (Level(2049.0, 300_000, 30),), ())
        feed = _FakeFeed(book_buy_queue, self.lim)
        valid_jwt = make_test_jwt(self.now + 3600)

        events = []
        current_time = [self.now]
        settings = GlobalSettings(dry_run=False, session_start="00:00:00", session_end="23:59:59")
        watcher = Watcher(
            settings, [w_buy], feed, on_event=events.append,
            session=session, token_reader=lambda acc: valid_jwt,
            clock=lambda: current_time[0], sleep=lambda d: asyncio.sleep(0),
        )

        with contextlib.redirect_stdout(io.StringIO()):
            await watcher.cycle()
            current_time[0] += 1.0
            feed.b = book_buy_collapsed
            await watcher.cycle()
        await watcher.drain_trade_tasks()

        plans = [e for e in events if e.event == "order_plan"]
        self.assertEqual(len(plans), 1)
        self.assertEqual(plans[0].payload["plan"]["side"], 0)
        self.assertEqual(plans[0].payload["plan"]["price"], 2049.0)

    async def test_manual_max_order_clamped_to_broker_max(self):
        # Watch manual max_order = 100,000, but broker limits max_sell_volume = 40,000
        lim_clamped = Limits(1931.0, 2049.0, "A", max_sell_volume=40_000)
        w = self._make_sell_watch(qty_value=100_000, max_order=100_000)
        session = _FakeSession(response_body=lambda cnt: {"isSuccessful": True, "id": f"ord-{cnt}"})
        feed = _FakeFeed(self.book_queue, lim_clamped)
        valid_jwt = make_test_jwt(self.now + 3600)

        events = []
        current_time = [self.now]
        settings = GlobalSettings(dry_run=False, session_start="00:00:00", session_end="23:59:59")
        watcher = Watcher(
            settings, [w], feed, on_event=events.append,
            session=session, token_reader=lambda acc: valid_jwt,
            clock=lambda: current_time[0], sleep=lambda d: asyncio.sleep(0),
        )

        with contextlib.redirect_stdout(io.StringIO()):
            await watcher.cycle()
            current_time[0] += 1.0
            feed.b = self.book_collapsed
            await watcher.cycle()
        await watcher.drain_trade_tasks()

        plans = [e for e in events if e.event == "order_plan"]
        self.assertEqual(len(plans), 1)
        # Chunks split by 40,000 max -> [40_000, 40_000, 20_000]
        self.assertEqual(plans[0].payload["plan"]["chunks"], [40_000, 40_000, 20_000])

    async def test_unknown_broker_max_blocks_trade_when_manual_zero(self):
        # max_order=0 and broker limit None -> blocks trade
        lim_no_max = Limits(1931.0, 2049.0, "A", max_sell_volume=None)
        w = self._make_sell_watch(qty_value=100_000, max_order=0)
        session = _FakeSession()
        feed = _FakeFeed(self.book_queue, lim_no_max)
        valid_jwt = make_test_jwt(self.now + 3600)

        events = []
        current_time = [self.now]
        settings = GlobalSettings(dry_run=False, session_start="00:00:00", session_end="23:59:59")
        watcher = Watcher(
            settings, [w], feed, on_event=events.append,
            session=session, token_reader=lambda acc: valid_jwt,
            clock=lambda: current_time[0],
        )

        with contextlib.redirect_stdout(io.StringIO()):
            await watcher.cycle()
            current_time[0] += 1.0
            feed.b = self.book_collapsed
            await watcher.cycle()
        await watcher.drain_trade_tasks()

        blocked = [e for e in events if e.event == "trade_blocked"]
        self.assertEqual(len(blocked), 1)
        self.assertEqual(len([e for e in events if e.event == "order_plan"]), 0)

    async def test_events_never_contain_the_token(self):
        w = self._make_sell_watch()
        secret_jwt = make_test_jwt(self.now + 3600)
        session = _FakeSession(response_body={"isSuccessful": True, "id": "ord-1"})
        feed = _FakeFeed(self.book_queue, self.lim)

        events = []
        current_time = [self.now]
        settings = GlobalSettings(dry_run=False, session_start="00:00:00", session_end="23:59:59")
        watcher = Watcher(
            settings, [w], feed, on_event=events.append,
            session=session, token_reader=lambda acc: secret_jwt,
            clock=lambda: current_time[0], sleep=lambda d: asyncio.sleep(0),
        )

        with contextlib.redirect_stdout(io.StringIO()):
            await watcher.cycle()
            current_time[0] += 1.0
            feed.b = self.book_collapsed
            await watcher.cycle()

        for ev in events:
            ev_json = ev.to_json()
            self.assertNotIn(secret_jwt, ev_json)

    async def test_keep_warm_skipped_on_dry_run(self):
        w = self._make_sell_watch()
        session = _FakeSession()
        feed = _FakeFeed(self.book_queue, self.lim)

        current_time = [self.now]
        settings = GlobalSettings(dry_run=True, session_start="00:00:00", session_end="23:59:59")
        watcher = Watcher(
            settings, [w], feed, on_event=lambda e: None,
            session=session, clock=lambda: current_time[0],
        )

        await watcher.cycle()
        self.assertEqual(len(session.heads), 0)

    async def test_watcher_run_drains_in_flight_trade_tasks_before_returning(self):
        # Regression 1: Watcher.run() must await in-flight background trade tasks
        # before returning so main() does not close aiohttp.ClientSession mid-trade.
        w = self._make_sell_watch()
        valid_jwt = make_test_jwt(self.now + 3600)
        trade_finished = asyncio.Event()

        class _SlowSession(_FakeSession):
            def post(self, url, json=None, headers=None, timeout=None):
                self.posts.append((url, json, headers))

                class _SlowCtx:
                    async def __aenter__(_self):
                        await asyncio.sleep(0.05)
                        trade_finished.set()
                        return _FakeResp(200, {"isSuccessful": True, "id": "ord-slow"})

                    async def __aexit__(_self, exc_type, exc, tb):
                        pass

                return _SlowCtx()

        session = _SlowSession()
        feed = _FakeFeed(self.book_queue, self.lim)
        events = []
        current_time = [self.now]
        stop_event = asyncio.Event()

        def on_event(ev):
            events.append(ev)
            if ev.event == "fired":
                # Simulate shutdown right after fire while trade POST is in flight
                stop_event.set()
            elif ev.event == "state_changed" and ev.payload.get("to") == "armed_on_queue":
                current_time[0] += 1.0
                feed.b = self.book_collapsed

        settings = GlobalSettings(
            dry_run=False,
            session_start="00:00:00",
            session_end="23:59:59",
            poll_interval_s=0.005,
            step_interval_s=0.005,
        )
        watcher = Watcher(
            settings, [w], feed, on_event=on_event,
            session=session, token_reader=lambda acc: valid_jwt,
            clock=lambda: current_time[0], sleep=lambda d: asyncio.sleep(0),
        )

        with contextlib.redirect_stdout(io.StringIO()):
            await asyncio.wait_for(watcher.run(stop_event), timeout=1.0)

        self.assertTrue(trade_finished.is_set(), "Watcher.run returned before trade POST finished")
        self.assertEqual(len([e for e in events if e.event == "order_result"]), 2)
        self.assertEqual(len(watcher._trade_tasks), 0)
