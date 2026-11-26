"""Tests for the scheduling helpers adopted from the CheetahPlus gap analysis:
skip-missed slots, end-time / max-sends stop, volume step-down, account stagger.
"""
import asyncio
import time
import unittest

from race_to_open.config import RunConfig
from race_to_open.runner import run_open_window
from race_to_open.scheduling import (
    next_slot,
    send_stop_reason,
    stagger_delays,
    step_quantity,
)


class TestNextSlot(unittest.TestCase):
    def test_on_time_advances_one_interval(self):
        self.assertAlmostEqual(next_slot(10.0, 0.1, now=10.02), 10.1)

    def test_slightly_late_still_next_slot(self):
        self.assertAlmostEqual(next_slot(10.0, 0.1, now=10.09), 10.1)

    def test_missed_slots_are_skipped_not_burst(self):
        # Loop stalled 0.35s: slots 10.1, 10.2, 10.3 were missed. Next send
        # must land on the first slot after now, not fire a catch-up burst.
        nxt = next_slot(10.0, 0.1, now=10.35)
        self.assertAlmostEqual(nxt, 10.4)

    def test_never_returns_a_time_in_the_past(self):
        for now in (10.0, 10.1, 10.1000001, 11.77, 50.0):
            self.assertGreater(next_slot(10.0, 0.1, now=now), now)

    def test_disabled_keeps_old_catch_up_behavior(self):
        self.assertAlmostEqual(next_slot(10.0, 0.1, now=10.35, skip_missed=False), 10.1)


class TestStopReason(unittest.TestCase):
    def test_no_limits_never_stops(self):
        self.assertIsNone(send_stop_reason(100.0, 999, end_epoch=None, max_sends=0))

    def test_end_time_reached(self):
        self.assertEqual(send_stop_reason(100.0, 1, end_epoch=100.0, max_sends=0), "end time")
        self.assertIsNone(send_stop_reason(99.9, 1, end_epoch=100.0, max_sends=0))

    def test_max_sends_reached(self):
        self.assertEqual(send_stop_reason(1.0, 5, end_epoch=None, max_sends=5), "max sends")
        self.assertIsNone(send_stop_reason(1.0, 4, end_epoch=None, max_sends=5))


class TestStepQuantity(unittest.TestCase):
    def test_step_zero_is_identity(self):
        self.assertEqual(step_quantity(100, 7, step=0, reset_after=0), 100)

    def test_steps_down_per_send(self):
        self.assertEqual([step_quantity(100, n, 10, 0) for n in range(4)], [100, 90, 80, 70])

    def test_resets_after_n_sends(self):
        self.assertEqual([step_quantity(100, n, 10, 3) for n in range(7)],
                         [100, 90, 80, 100, 90, 80, 100])

    def test_floor_is_one_and_never_above_base(self):
        self.assertEqual(step_quantity(25, 10, 10, 0), 1)
        self.assertLessEqual(step_quantity(25, 3, 10, 0), 25)

    def test_negative_step_cannot_raise_quantity(self):
        self.assertEqual(step_quantity(100, 3, -10, 0), 100)


class TestStaggerDelays(unittest.TestCase):
    def test_no_stagger(self):
        self.assertEqual(stagger_delays([0, 1, 2], 0.0), {0: 0.0, 1: 0.0, 2: 0.0})

    def test_stagger_anchored_to_account_index(self):
        # SCHED-7: Delay must be anchored to the account's fixed index, not its
        # position in the eligible subset. Otherwise, when an earlier account
        # reaches its cap and leaves the subset, the remaining account's delay
        # shifts earlier, compressing its inter-send interval.
        d = stagger_delays([0, 2, 3], 0.02)
        self.assertEqual(d[0], 0.0)
        self.assertAlmostEqual(d[2], 0.04)
        self.assertAlmostEqual(d[3], 0.06)


class _CountingSend:
    """Replaces send_order: records the quantity and delay of each call."""

    def __init__(self):
        self.calls = []

    async def __call__(self, session, order_spec, headers, label):
        self.calls.append((label, order_spec["quantity"], asyncio.get_event_loop().time()))
        return 200, {"isSuccessful": False, "omsError": [{"code": 11000}]}


class TestRunOpenWindowLimits(unittest.TestCase):
    def _run(self, cfg, fake, accounts=1):
        now = time.time()
        order = {"price": 1, "quantity": 100, "symbolIsin": "X", "symbolName": "X"}
        return asyncio.run(run_open_window(
            None, now - 1, now + 0.05, [order], [{} for _ in range(accounts)],
            config=cfg, send_fn=fake, log_fn=lambda *a, **k: None,
        ))

    def test_max_sends_stops_scheduling(self):
        fake = _CountingSend()
        cfg = RunConfig(max_sends=3)
        sent, _ = self._run(cfg, fake)
        self.assertEqual(sent, 3)
        self.assertEqual(len(fake.calls), 3)

    def test_volume_step_applied_per_tick(self):
        fake = _CountingSend()
        cfg = RunConfig(max_sends=3, volume_step=10, volume_step_reset=0)
        self._run(cfg, fake)
        self.assertEqual([c[1] for c in fake.calls], [100, 90, 80])

    def test_stagger_spreads_accounts_within_tick(self):
        fake = _CountingSend()
        cfg = RunConfig(max_sends=1, account_stagger_seconds=0.40, tail_min_seconds=1.5)
        self._run(cfg, fake, accounts=3)
        times = sorted(c[2] for c in fake.calls)
        self.assertEqual(len(times), 3)
        self.assertGreaterEqual(times[1] - times[0], 0.39)
        self.assertGreaterEqual(times[2] - times[1], 0.39)

    def test_end_epoch_in_past_sends_nothing(self):
        fake = _CountingSend()
        cfg = RunConfig(send_end_epoch=time.time() - 1)
        sent, _ = self._run(cfg, fake)
        self.assertEqual(sent, 0)
        self.assertEqual(fake.calls, [])


if __name__ == "__main__":
    unittest.main()
