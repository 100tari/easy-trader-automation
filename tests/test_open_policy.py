import asyncio
import contextlib
import io
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from race_to_open.config import RunConfig
from race_to_open.runner import run_open_window


class TestOpenPolicy(unittest.IsolatedAsyncioTestCase):
    async def simulate(self, responses, cfg=None, accounts=1, *, advance_on_send=0,
                       wall_jump_on_send=0):
        mono = 0.0
        wall_jump = 0.0
        starts, attempts = [], []
        responses = iter(responses)

        async def sleep(seconds):
            nonlocal mono
            mono += seconds
            await asyncio.sleep(0)

        async def send(*_):
            nonlocal mono, wall_jump
            starts.append(mono)
            mono += advance_on_send
            wall_jump += wall_jump_on_send
            return next(responses, (200, {"isSuccessful": True}))

        clock = SimpleNamespace(time=lambda: 1000 + mono + wall_jump, perf_counter=lambda: mono)
        event_loop = SimpleNamespace(sleep=sleep, wait=asyncio.wait, create_task=asyncio.create_task)
        with (
            patch("race_to_open.runner.time", clock),
            patch("race_to_open.runner.asyncio", event_loop),
            contextlib.redirect_stdout(io.StringIO()) as stdout,
        ):
            count = await run_open_window(
                None, 1000, 1001, [{"quantity": 100}], [{} for _ in range(accounts)],
                config=cfg, send_fn=send, log_fn=lambda *args, **kwargs: attempts.append(args),
            )
        return starts, attempts, count, stdout.getvalue()

    async def test_waits_for_target_and_spaces_all_accounts_after_slow_send(self):
        starts, _, result, _ = await self.simulate([], RunConfig(
            order_cap=1, max_sends=1, tail_min_seconds=2, base_rate_per_sec=100,
            peak_rate_per_sec=100, skip_missed_slots=False,
        ), accounts=3, advance_on_send=0.520, wall_jump_on_send=10)
        self.assertEqual(result, (1, [1, 1, 1]))
        self.assertGreaterEqual(starts[0], 1.0)
        for a, b in zip(starts, starts[1:]):
            self.assertGreaterEqual(b - a, 0.520 - 1e-9)

    async def test_fast_ticks_cannot_burst_even_across_accounts(self):
        starts, _, result, _ = await self.simulate([], RunConfig(
            order_cap=1, max_sends=1, base_rate_per_sec=100, peak_rate_per_sec=100,
        ), accounts=3)
        self.assertEqual(result, (1, [1, 1, 1]))
        self.assertGreaterEqual(starts[0], 1)
        self.assertGreaterEqual(min(b - a for a, b in zip(starts, starts[1:])), 0.350 - 1e-9)

    async def test_staggered_work_cannot_send_past_hard_end(self):
        starts, attempts, result, _ = await self.simulate([], RunConfig(
            max_sends=1, send_end_epoch=1001.2, account_stagger_seconds=0.5,
        ), accounts=2)
        self.assertEqual(len(starts), 1)
        self.assertEqual(len(attempts), 1)
        self.assertEqual(result, (1, [1, 0]))

    async def test_ambiguous_transport_outcome_is_logged_and_stops_submissions(self):
        starts, attempts, result, output = await self.simulate([(None, "timed out")], accounts=2)
        self.assertEqual(len(starts), 1)
        self.assertEqual(attempts[0][-1], "network_error")
        self.assertEqual(result, (1, [0, 0]))
        self.assertIn("Reconcile", output)

    async def test_interval_and_hours_rejections_stop_submissions(self):
        for code, verdict in ((13021, "order_interval"), (8701, "submission_hours")):
            with self.subTest(code=code):
                starts, attempts, result, _ = await self.simulate([
                    (200, {"isSuccessful": False, "omsError": [{"code": code}]}),
                ], accounts=2)
                self.assertEqual(len(starts), 1)
                self.assertEqual(attempts[0][-1], verdict)
                self.assertEqual(result, (1, [0, 0]))
