import asyncio
import contextlib
from datetime import datetime
import io
from pathlib import Path
import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

from race_to_open.cli import main
from race_to_open.config import RunConfig


class TestOpenCLI(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.state_path = Path(directory.name) / "opening-unresolved.json"

    async def simulate(self, args, sync_source):
        cfg = RunConfig()
        now = 1000.0
        session = MagicMock()

        async def warm_up(*_):
            nonlocal now
            now += 1.1
            raise TimeoutError

        with (
            patch("race_to_open.cli.RunConfig.from_env", return_value=cfg),
            patch("race_to_open.cli.resolve_orders", return_value=[{"price": 100}]),
            patch("race_to_open.cli.resolve_run_epochs", return_value=(1010.0, 1012.0)),
            patch("race_to_open.cli.acquire_tokens", return_value=["fake-token"]),
            patch("race_to_open.cli.token_covers_run", return_value=True),
            patch("race_to_open.cli.aiohttp.TCPConnector"),
            patch("race_to_open.cli.aiohttp.ClientSession", return_value=session),
            patch("race_to_open.cli.time", SimpleNamespace(time=lambda: now)),
            patch("race_to_open.cli.sleep_until"),
            patch(
                "race_to_open.cli.get_clock_offset",
                return_value=sync_source if hasattr(sync_source, "samples") else (0.4, 0.025, sync_source),
            ),
            patch("race_to_open.cli.warm_up_connections", new=AsyncMock(side_effect=warm_up)),
            patch("race_to_open.cli.log_run_meta") as log,
            patch("race_to_open.cli.run_open_window", return_value=(1, [1])) as run,
            contextlib.redirect_stdout(io.StringIO()),
        ):
            await main(args, state_path=self.state_path)
        return run.call_args.args[2], log.call_args.kwargs, now

    async def test_immediate_window_starts_after_warmup(self):
        target, _, now = await self.simulate(["--now"], "ntp:example")
        self.assertEqual(target, now)

    async def test_coarse_http_date_cannot_move_dispatch_earlier(self):
        target, meta, _ = await self.simulate([], "http:https://example.invalid")
        self.assertEqual(target, 1012.0)
        self.assertEqual(meta["clock_source"], "http-date")
        self.assertEqual(meta["clock_offset"], 0)

    async def test_ntp_correction_is_recorded(self):
        target, meta, _ = await self.simulate([], "ntp:example")
        self.assertAlmostEqual(target, 1011.6)
        self.assertEqual(meta["clock_source"], "ntp:example")
        self.assertEqual(meta["clock_rtt"], 0.025)

    async def test_cli_logs_clock_samples_and_stats(self):
        """T2.3: cli logs clock_samples, clock_best_rtt_ms, clock_spread_ms from ClockSyncResult."""
        from broker.clock import ClockSyncResult

        res = ClockSyncResult(
            0.150, 0.040, "server-time:https://example",
            samples=8, best_rtt_ms=40.0, spread_ms=15.0
        )
        _, meta, _ = await self.simulate([], res)
        self.assertEqual(meta["clock_samples"], 8)
        self.assertEqual(meta["clock_best_rtt_ms"], 40.0)
        self.assertEqual(meta["clock_spread_ms"], 15.0)


    async def test_server_time_sync_receives_auth_token(self):
        captured = {}

        async def fake_clock(session, url, **kwargs):
            captured.update(kwargs)
            return (0.0, 0.0, "server-time:x")

        cfg = RunConfig()
        session = MagicMock()
        now = 1000.0
        async def warm_up(*_):
            nonlocal now
            now += 1.1
            raise TimeoutError
        with (
            patch("race_to_open.cli.RunConfig.from_env", return_value=cfg),
            patch("race_to_open.cli.resolve_orders", return_value=[{"price": 100}]),
            patch("race_to_open.cli.resolve_run_epochs", return_value=(1010.0, 1012.0)),
            patch("race_to_open.cli.acquire_tokens", return_value=["fake-token"]),
            patch("race_to_open.cli.token_covers_run", return_value=True),
            patch("race_to_open.cli.aiohttp.TCPConnector"),
            patch("race_to_open.cli.aiohttp.ClientSession", return_value=session),
            patch("race_to_open.cli.time", SimpleNamespace(time=lambda: now)),
            patch("race_to_open.cli.sleep_until"),
            patch("race_to_open.cli.get_clock_offset", new=fake_clock),
            patch("race_to_open.cli.warm_up_connections", new=AsyncMock(side_effect=warm_up)),
            patch("race_to_open.cli.log_run_meta"),
            patch("race_to_open.cli.run_open_window", return_value=(1, [1])),
            contextlib.redirect_stdout(io.StringIO()),
        ):
            await main([], state_path=self.state_path)
        self.assertEqual(captured.get("base_url"), cfg.url.rsplit("/core/api", 1)[0])
        token = captured.get("token")
        self.assertTrue(token and "fake-token" in token)

    async def test_ambiguous_attempt_blocks_next_run_until_broker_review(self):
        with self.fake_live([(None, "timed out"), (200, {"isSuccessful": True})]) as send:
            with self.assertRaisesRegex(SystemExit, "Reconcile"):
                await main(["--now"], state_path=self.state_path)
            self.assertIn("TEST", self.state_path.read_text())

            with self.assertRaisesRegex(SystemExit, "Reconcile"):
                await main(["--now"], state_path=self.state_path)
            self.assertEqual(send.await_count, 1)

            await main(["--reconcile"], state_path=self.state_path)
            self.assertEqual(send.await_count, 1)
            await main(["--now"], state_path=self.state_path)
            self.assertEqual(send.await_count, 2)
            self.assertFalse(self.state_path.exists())

    async def test_interrupted_attempt_leaves_pending_state(self):
        async def interrupted(*_args, **_kwargs):
            self.assertTrue(self.state_path.is_file(), "persist the marker before sending")
            with self.assertRaisesRegex(SystemExit, "active"):
                await main(["--reconcile"], state_path=self.state_path)
            raise asyncio.CancelledError

        with self.fake_live(interrupted) as send:
            with self.assertRaises(asyncio.CancelledError):
                await main(["--now"], state_path=self.state_path)
            with self.assertRaisesRegex(SystemExit, "Reconcile"):
                await main(["--now"], state_path=self.state_path)
            self.assertEqual(send.await_count, 1)

    async def test_invalid_price_never_arms_or_sends(self):
        with self.fake_live([]) as send, patch(
            "race_to_open.cli.resolve_orders", side_effect=SystemExit("Fixed price outside band")
        ):
            with self.assertRaisesRegex(SystemExit, "outside band"):
                await main(["--now"], state_path=self.state_path)
            send.assert_not_awaited()
            self.assertFalse(self.state_path.exists())

    async def test_changed_schedule_cannot_roll_to_an_unconfirmed_date(self):
        with self.fake_live([]) as send, patch(
            "race_to_open.cli.resolve_run_epochs", return_value=(1000.0, 2000.0)
        ) as clock:
            with self.assertRaisesRegex(SystemExit, "confirm.*again"):
                await main(["--confirmed-target-epoch", "1000"], state_path=self.state_path)
            clock.assert_called_once()
            send.assert_not_awaited()
            self.assertFalse(self.state_path.exists())

    async def test_failed_login_leaves_no_unresolved_marker(self):
        with self.fake_live([]) as send, patch(
            "race_to_open.cli.acquire_tokens", side_effect=SystemExit("login failed")
        ):
            with self.assertRaisesRegex(SystemExit, "login failed"):
                await main(["--now"], state_path=self.state_path)
            send.assert_not_awaited()
            self.assertFalse(self.state_path.exists())

    async def test_now_skips_unused_schedule_knobs(self):
        cfg = RunConfig.from_env({
            "RAMP_START_TIME": "irrelevant", "RAMP_LEAD_SENDS": "invalid",
            "WARMUP_LEAD_SECONDS": "invalid", "TOKEN_REFRESH_LEAD_SECONDS": "invalid",
        }, now_mode=True)
        self.assertEqual(cfg.ramp_lead_sends, 0)

    async def test_overnight_schedule_looks_up_band_on_target_local_date(self):
        now = datetime(2026, 11, 26, 20).timestamp()
        target = datetime(2026, 11, 27, 8, 45).timestamp()
        lookup_dates = []
        order = {"symbol": "TEST", "price_mode": "daily_limit", "quantity": 10}

        def sleep_until(epoch):
            nonlocal now
            now = max(now, epoch)

        def resolve(_):
            lookup_dates.append(datetime.fromtimestamp(now).date())
            return [dict(order, price=200)]

        with (
            self.fake_live([]),
            patch("race_to_open.cli.RunConfig.from_env",
                  return_value=RunConfig(orders_to_place=[order], auto_clock_sync=False)),
            patch("race_to_open.cli.resolve_run_epochs", return_value=(target - 3, target)),
            patch("race_to_open.cli.time", SimpleNamespace(time=lambda: now)),
            patch("race_to_open.cli.sleep_until", side_effect=sleep_until),
            patch("race_to_open.cli.resolve_orders", side_effect=resolve),
            patch("race_to_open.cli.run_open_window", return_value=(1, [1])) as run,
        ):
            await main([], state_path=self.state_path)
        self.assertEqual(lookup_dates, [datetime.fromtimestamp(target).date()])
        self.assertEqual(run.call_args.args[3][0]["price"], 200)

    @contextlib.contextmanager
    def fake_live(self, outcomes):
        order = {"symbol": "TEST", "symbolIsin": "IRTEST", "symbolName": "Test",
                 "side": 0, "quantity": 1, "price": 100}
        cfg = RunConfig(orders_to_place=[order], max_sends=1)
        with (
            patch("race_to_open.cli.RunConfig.from_env", return_value=cfg),
            patch("race_to_open.cli.resolve_orders", return_value=[order]),
            patch("race_to_open.cli.acquire_tokens", return_value=["fake-token"]),
            patch("race_to_open.cli.token_covers_run", return_value=True),
            patch("race_to_open.cli.aiohttp.TCPConnector"),
            patch("race_to_open.cli.aiohttp.ClientSession"),
            patch("race_to_open.cli.warm_up_connections", new_callable=AsyncMock),
            patch("race_to_open.cli.log_run_meta"),
            patch("race_to_open.runner.log_attempt"),
            patch("race_to_open.runner.send_order", new=AsyncMock(side_effect=outcomes)) as send,
            contextlib.redirect_stdout(io.StringIO()),
        ):
            yield send
