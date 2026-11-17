import asyncio
import contextlib
import io
import unittest
from unittest import mock

from broker.orders import NOT_YET_OPEN_MARKERS
from queue_watch.executor import (
    ChunkResult,
    OrderBudget,
    OrderPlan,
    build_plan,
    execute_plan,
    trade_price,
)
from queue_watch.models import Limits


class _FakeResponse:
    def __init__(self, status, body):
        self.status = status
        self._body = body

    async def json(self):
        if isinstance(self._body, dict):
            return self._body
        raise ValueError("not json")

    async def text(self):
        return str(self._body)


class _FakePost:
    def __init__(self, session, url, json_data, headers):
        self._session = session
        self._url = url
        self._json_data = json_data
        self._headers = headers

    async def __aenter__(self):
        s = self._session
        s.sent += 1
        s.calls.append({"url": self._url, "json": self._json_data, "headers": self._headers})
        body = s.response_body
        if callable(body):
            body = body(s.sent)
        return _FakeResponse(s.response_status, body)

    async def __aexit__(self, *exc):
        return False


class _FakeSession:
    def __init__(self, response_body=None, response_status=200):
        self.response_body = response_body or {"isSuccessful": True, "id": "test-order-id"}
        self.response_status = response_status
        self.sent = 0
        self.calls = []

    def post(self, url, json=None, headers=None):
        return _FakePost(self, url, json, headers)


class TestTradePrice(unittest.TestCase):
    def test_trade_price_takes_tighter_band(self):
        # Exchange: 672,222 to 677,950; Broker: 601,699 to 735,409
        lim1 = Limits(
            price_min=672222.0, price_max=677950.0, state="A",
            order_min=601699.0, order_max=735409.0,
        )
        self.assertEqual(trade_price("sell", lim1), 672222.0)
        self.assertEqual(trade_price("buy", lim1), 677950.0)

        # Broker band tighter than exchange band (e.g. 680,000 to 690,000 vs 672,222 to 677,950)
        lim2 = Limits(
            price_min=672222.0, price_max=677950.0, state="A",
            order_min=680000.0, order_max=690000.0,
        )
        self.assertEqual(trade_price("sell", lim2), 680000.0)
        self.assertEqual(trade_price("buy", lim2), 677950.0)

    def test_trade_price_without_broker_band_uses_exchange_limits(self):
        lim = Limits(price_min=1000.0, price_max=1100.0, state="A")
        self.assertEqual(trade_price("sell", lim), 1000.0)
        self.assertEqual(trade_price("buy", lim), 1100.0)

    def test_trade_price_rejects_unknown_action(self):
        lim = Limits(1000.0, 1100.0, "A")
        with self.assertRaises(ValueError):
            trade_price("alarm", lim)
        with self.assertRaises(ValueError):
            trade_price("invalid", lim)


class TestOrderBudget(unittest.TestCase):
    def test_order_budget_reserve_release_and_clamp(self):
        budget = OrderBudget(100)
        self.assertEqual(budget.committed, 0)
        self.assertTrue(budget.reserve(60))
        self.assertEqual(budget.committed, 60)
        self.assertFalse(budget.reserve(50))
        self.assertEqual(budget.committed, 60)
        self.assertTrue(budget.reserve(40))
        self.assertEqual(budget.committed, 100)
        budget.release(30)
        self.assertEqual(budget.committed, 70)
        budget.release(1000)
        self.assertEqual(budget.committed, 0)


class TestBuildPlan(unittest.TestCase):
    def test_build_plan_sell_side_1_and_buy_side_0(self):
        lim = Limits(1000.0, 1100.0, "A")
        plan_sell = build_plan("sell", lim, "IRO1TEST0001", "تست", 200_000, 100_000, 1)
        self.assertEqual(plan_sell.side, 1)
        self.assertEqual(plan_sell.price, 1000.0)
        self.assertEqual(plan_sell.chunks, [100_000, 100_000])
        self.assertEqual(plan_sell.symbol_isin, "IRO1TEST0001")
        self.assertEqual(plan_sell.symbol_name, "تست")
        self.assertEqual(plan_sell.account, 1)

        plan_buy = build_plan("buy", lim, "IRO1TEST0001", "تست", 50_000, 100_000, 2)
        self.assertEqual(plan_buy.side, 0)
        self.assertEqual(plan_buy.price, 1100.0)
        self.assertEqual(plan_buy.chunks, [50_000])
        self.assertEqual(plan_buy.account, 2)

    def test_build_plan_rejects_unknown_action(self):
        lim = Limits(1000.0, 1100.0, "A")
        with self.assertRaises(ValueError):
            build_plan("alarm", lim, "IRO1TEST0001", "تست", 50_000, 50_000, 1)
        with self.assertRaises(ValueError):
            build_plan("invalid", lim, "IRO1TEST0001", "تست", 50_000, 50_000, 1)


class TestExecutePlan(unittest.IsolatedAsyncioTestCase):
    async def test_all_chunks_sent_and_sum_to_total(self):
        session = _FakeSession(
            response_body=lambda count: {"isSuccessful": True, "id": f"ord-{count}"}
        )
        plan = OrderPlan("IRO1TEST0001", "تست", 1, 1000.0, [50_000, 50_000, 50_000, 50_000], 1)
        budget = OrderBudget(200_000)

        with contextlib.redirect_stdout(io.StringIO()):
            results = await execute_plan(session, plan, {"auth": "Bearer x"}, budget, dry_run=False)

        self.assertEqual(session.sent, 4)
        self.assertEqual(len(results), 4)
        for i, r in enumerate(results, 1):
            self.assertEqual(r.classification, "accepted")
            self.assertEqual(r.qty, 50_000)
            self.assertEqual(r.order_id, f"ord-{i}")
            self.assertEqual(r.status, 200)
        self.assertEqual(budget.committed, 200_000)
        # Verify order payload shape and label passed to sender
        first_call = session.calls[0]
        self.assertEqual(first_call["json"]["order"]["symbolIsin"], "IRO1TEST0001")
        self.assertEqual(first_call["json"]["order"]["symbolName"], "تست")
        self.assertEqual(first_call["json"]["order"]["price"], 1000.0)
        self.assertEqual(first_call["json"]["order"]["quantity"], 50_000)
        self.assertEqual(first_call["json"]["order"]["side"], 1)

    async def test_budget_blocks_overrun(self):
        session = _FakeSession()
        plan = OrderPlan("IRO1TEST0001", "تست", 1, 1000.0, [50_000, 50_000, 50_000, 50_000], 1)
        budget = OrderBudget(150_000)

        with contextlib.redirect_stdout(io.StringIO()):
            results = await execute_plan(session, plan, {}, budget, dry_run=False)

        self.assertEqual(session.sent, 3)
        self.assertEqual(len(results), 4)
        self.assertEqual([r.classification for r in results[:3]], ["accepted"] * 3)
        self.assertEqual(results[3].classification, "budget_blocked")
        self.assertEqual(budget.committed, 150_000)

    async def test_unknown_outcome_stays_committed_and_is_not_resent(self):
        session = _FakeSession(response_body={"isSuccessful": False, "message": "???"})
        plan = OrderPlan("IRO1TEST0001", "تست", 1, 1000.0, [50_000, 50_000, 50_000, 50_000], 1)
        budget = OrderBudget(200_000)

        with contextlib.redirect_stdout(io.StringIO()):
            results = await execute_plan(session, plan, {}, budget, dry_run=False)

        self.assertEqual(session.sent, 4)
        self.assertTrue(all(r.classification == "unknown" for r in results))
        self.assertEqual(budget.committed, 200_000)

    async def test_network_error_not_resent(self):
        async def fake_sender(session, order_spec, headers, label="", url=None):
            return None, "boom"

        plan = OrderPlan("IRO1TEST0001", "تست", 1, 1000.0, [50_000, 50_000], 1)
        budget = OrderBudget(100_000)

        results = await execute_plan(None, plan, {}, budget, dry_run=False, sender=fake_sender)
        self.assertEqual(len(results), 2)
        self.assertTrue(all(r.classification == "network_error" for r in results))
        self.assertEqual(budget.committed, 100_000)

    async def test_sender_exception_is_network_error(self):
        async def raising_sender(*args, **kwargs):
            raise RuntimeError("network down")

        plan = OrderPlan("IRO1TEST0001", "تست", 1, 1000.0, [50_000], 1)
        budget = OrderBudget(50_000)

        results = await execute_plan(None, plan, {}, budget, dry_run=False, sender=raising_sender)
        self.assertEqual(len(results), 1)
        self.assertEqual(results[0].classification, "network_error")
        self.assertEqual(results[0].status, None)
        self.assertIn("network down", str(results[0].data))
        self.assertEqual(budget.committed, 50_000)

    async def test_not_yet_open_releases_reservation(self):
        session = _FakeSession(response_body={
            "isSuccessful": False, "id": "", "omsError": None,
            "message": NOT_YET_OPEN_MARKERS[0],
        })
        plan = OrderPlan("IRO1TEST0001", "تست", 1, 1000.0, [50_000, 50_000], 1)
        budget = OrderBudget(100_000)

        with contextlib.redirect_stdout(io.StringIO()):
            results = await execute_plan(session, plan, {}, budget, dry_run=False)

        self.assertEqual(len(results), 2)
        self.assertTrue(all(r.classification == "not_yet_open" for r in results))
        self.assertEqual(budget.committed, 0)

    async def test_real_failure_releases_reservation(self):
        async def real_failure_sender(session, order_spec, headers, label="", url=None):
            return 200, {"isSuccessful": False, "message": "real error"}

        plan = OrderPlan("IRO1TEST0001", "تست", 1, 1000.0, [50_000], 1)
        budget = OrderBudget(50_000)

        with mock.patch("queue_watch.executor.classify_response", return_value="real_failure"):
            results = await execute_plan(None, plan, {}, budget, dry_run=False, sender=real_failure_sender)

        self.assertEqual(len(results), 1)
        self.assertEqual(results[0].classification, "real_failure")
        self.assertEqual(budget.committed, 0)

    async def test_dry_run_sends_nothing(self):
        session = _FakeSession()
        plan = OrderPlan("IRO1TEST0001", "تست", 1, 1000.0, [50_000, 50_000], 1)
        budget = OrderBudget(100_000)

        results = await execute_plan(session, plan, {}, budget, dry_run=True)
        self.assertEqual(session.sent, 0)
        self.assertEqual(len(results), 2)
        self.assertTrue(all(r.classification == "dry_run" for r in results))
        self.assertEqual(budget.committed, 100_000)

    async def test_gap_between_chunk_starts(self):
        sleep_calls = []

        async def fake_sleep(d):
            sleep_calls.append(d)

        session = _FakeSession()
        plan = OrderPlan("IRO1TEST0001", "تست", 1, 1000.0, [25_000, 25_000, 25_000, 25_000], 1)
        budget = OrderBudget(100_000)

        with contextlib.redirect_stdout(io.StringIO()):
            await execute_plan(session, plan, {}, budget, dry_run=False, gap_s=0.05, sleep=fake_sleep)

        self.assertEqual(sleep_calls, [0.05, 0.05, 0.05])
