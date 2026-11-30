"""Unit tests for non-blocking dispatch in run_open_window (Phase 1)."""
import asyncio
import time
import unittest
from unittest.mock import patch

from race_to_open.config import RunConfig
from race_to_open.runner import OpeningStateError, run_open_window


class TestNonblockingDispatch(unittest.IsolatedAsyncioTestCase):
    async def test_slow_response_does_not_block_subsequent_dispatches(self):
        """T1.1: If first call takes 1.2s, at least 2 sends are dispatched within a 1.0s cutoff window."""
        send_times = []

        async def fake_send(session, order_spec, headers, label=""):
            send_times.append(time.perf_counter())
            if len(send_times) == 1:
                await asyncio.sleep(1.2)
            else:
                await asyncio.sleep(0.05)
            return 200, {"isSuccessful": True, "id": f"ord-{len(send_times)}"}

        cfg = RunConfig(
            order_cap=5,
            tail_min_seconds=1.0,
            base_rate_per_sec=10.0,
            peak_rate_per_sec=10.0,
        )
        now = time.time()
        orders = [{"price": 100, "quantity": 10}]
        headers = [{}]

        sent, accepted = await run_open_window(
            None,
            now,
            now,
            orders,
            headers,
            config=cfg,
            send_fn=fake_send,
            log_fn=lambda *a, **k: None,
        )

        self.assertGreaterEqual(sent, 2, f"Expected at least 2 sends dispatched, got {sent}")
        self.assertGreaterEqual(accepted[0], 2, f"Expected at least 2 accepted orders, got {accepted[0]}")
        self.assertEqual(len(send_times), sent)

    async def test_in_flight_accounting_strictly_respects_cap(self):
        """T1.2: In-flight sends count toward order_cap so total sent never exceeds cap."""
        send_count = 0
        max_in_flight = 0
        current_in_flight = 0

        async def fake_send(session, order_spec, headers, label=""):
            nonlocal send_count, max_in_flight, current_in_flight
            send_count += 1
            current_in_flight += 1
            max_in_flight = max(max_in_flight, current_in_flight)
            await asyncio.sleep(0.8)
            current_in_flight -= 1
            return 200, {"isSuccessful": True, "id": f"ord-{send_count}"}

        cfg = RunConfig(
            order_cap=2,
            tail_min_seconds=2.0,
            base_rate_per_sec=10.0,
            peak_rate_per_sec=10.0,
        )
        now = time.time()
        orders = [{"price": 100, "quantity": 10}]
        headers = [{}]

        sent, accepted = await run_open_window(
            None,
            now,
            now,
            orders,
            headers,
            config=cfg,
            send_fn=fake_send,
            log_fn=lambda *a, **k: None,
        )

        self.assertEqual(sent, 2)
        self.assertEqual(accepted, [2])
        self.assertEqual(send_count, 2)
        self.assertLessEqual(max_in_flight, 2)

    async def test_order_interval_stops_further_scheduling(self):
        """T1.3: order_interval rejection immediately stops new slot dispatch."""
        dispatched = []

        async def fake_send(session, order_spec, headers, label=""):
            idx = len(dispatched) + 1
            dispatched.append(idx)
            await asyncio.sleep(0.05)
            if idx == 1:
                return 200, {"isSuccessful": False, "omsError": [{"code": 13021}], "message": "interval"}
            return 200, {"isSuccessful": True, "id": f"ord-{idx}"}

        cfg = RunConfig(
            order_cap=5,
            tail_min_seconds=2.0,
            base_rate_per_sec=10.0,
            peak_rate_per_sec=10.0,
        )
        now = time.time()
        orders = [{"price": 100, "quantity": 10}]
        headers = [{}]

        sent, accepted = await run_open_window(
            None,
            now,
            now,
            orders,
            headers,
            config=cfg,
            send_fn=fake_send,
            log_fn=lambda *a, **k: None,
        )

        # First request finishes in 0.05s (< 0.35s gap), so slot 2 is never even dispatched.
        self.assertEqual(sent, 1)
        self.assertEqual(accepted, [0])

    async def test_uncertain_outcome_drains_and_raises(self):
        """T1.4: Network error / unknown stops scheduling, drains, and raises OpeningStateError."""
        async def fake_send(session, order_spec, headers, label=""):
            await asyncio.sleep(0.05)
            raise ConnectionResetError("connection reset by peer")

        cfg = RunConfig(
            order_cap=5,
            tail_min_seconds=1.0,
        )
        now = time.time()
        orders = [{"price": 100, "quantity": 10}]
        headers = [{}]

        with self.assertRaises(OpeningStateError):
            await run_open_window(
                None,
                now,
                now,
                orders,
                headers,
                config=cfg,
                send_fn=fake_send,
                log_fn=lambda *a, **k: None,
                raise_on_uncertain=True,
            )

    async def test_drain_timeout_cancels_pending_tasks_and_raises_uncertain(self):
        """Review: Drain deadline is hard-bounded; tasks pending at timeout are cancelled and flagged uncertain."""
        task_cancelled = False

        async def hung_send(session, order_spec, headers, label=""):
            nonlocal task_cancelled
            try:
                await asyncio.sleep(5.0)
            except asyncio.CancelledError:
                task_cancelled = True
                raise
            return 200, {"isSuccessful": True, "id": "hung"}

        cfg = RunConfig(
            order_cap=1,
            tail_min_seconds=0.1,
            in_flight_drain_seconds=0.1,
        )
        now = time.time()
        orders = [{"price": 100, "quantity": 10}]
        headers = [{}]

        t0 = time.monotonic()
        with self.assertRaises(OpeningStateError) as ctx:
            await run_open_window(
                None,
                now,
                now,
                orders,
                headers,
                config=cfg,
                send_fn=hung_send,
                log_fn=lambda *a, **k: None,
                raise_on_uncertain=True,
            )
        elapsed = time.monotonic() - t0
        self.assertLess(elapsed, 1.0, f"Drain did not respect timeout: elapsed {elapsed:.2f}s")
        self.assertTrue(task_cancelled, "Pending task was not cancelled on drain timeout")
        self.assertIn("timed out", str(ctx.exception).lower())

    async def test_invalid_price_discards_account(self):
        """Review: invalid_price classification discards the account from active accounts."""
        async def bad_price_send(session, order_spec, headers, label=""):
            return 200, {"isSuccessful": False, "omsError": [{"code": 7003}], "message": "invalid price"}

        cfg = RunConfig(
            order_cap=5,
            tail_min_seconds=1.0,
        )
        now = time.time()
        sent, accepted = await run_open_window(
            None,
            now,
            now,
            [{"price": 100}],
            [{}],
            config=cfg,
            send_fn=bad_price_send,
            log_fn=lambda *a, **k: None,
        )
        self.assertEqual(sent, 1)
        self.assertEqual(accepted, [0])

    async def test_real_failure_limit_discards_account(self):
        """Review: consecutive real failures reaching max_consecutive_real_failures stops submissions."""
        send_count = 0

        async def fail_send(session, order_spec, headers, label=""):
            nonlocal send_count
            send_count += 1
            return 200, {"isSuccessful": False, "message": "حداقل سفارش خرید"}

        cfg = RunConfig(
            order_cap=10,
            max_consecutive_real_failures=2,
            tail_min_seconds=2.0,
        )
        now = time.time()
        sent, accepted = await run_open_window(
            None,
            now,
            now,
            [{"price": 100}],
            [{}],
            config=cfg,
            send_fn=fail_send,
            log_fn=lambda *a, **k: None,
        )
        self.assertEqual(sent, 2)
        self.assertEqual(accepted, [0])


if __name__ == "__main__":
    unittest.main()
