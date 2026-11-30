"""Unit tests for latency-compensated first shot (Phase 3)."""
import unittest

from race_to_open.scheduling import first_slot


class TestFirstSlot(unittest.TestCase):
    def test_disabled_by_default(self):
        target = 1000.0
        offset = 0.150
        rtt = 0.050
        comp_target, lead = first_slot(target, clock_offset=offset, best_rtt=rtt, enabled=False)
        self.assertAlmostEqual(comp_target, 1000.0 - 0.150)
        self.assertAlmostEqual(lead, 0.0)

    def test_lead_calculation_with_margin(self):
        # rtt = 50ms -> one_way = 25ms. margin = 10ms -> lead = 15ms
        target = 1000.0
        offset = 0.100
        rtt = 0.050
        comp_target, lead = first_slot(
            target,
            clock_offset=offset,
            best_rtt=rtt,
            margin=0.010,
            lead_max=0.060,
            enabled=True,
        )
        self.assertAlmostEqual(lead, 0.015)
        self.assertAlmostEqual(comp_target, (1000.0 - 0.100) - 0.015)

    def test_rtt_below_margin_clamped_to_zero_lead(self):
        # rtt = 10ms -> one_way = 5ms. margin = 10ms -> lead = max(0, 5 - 10) = 0
        comp_target, lead = first_slot(
            1000.0,
            clock_offset=0.0,
            best_rtt=0.010,
            margin=0.010,
            lead_max=0.060,
            enabled=True,
        )
        self.assertAlmostEqual(lead, 0.0)
        self.assertAlmostEqual(comp_target, 1000.0)

    def test_huge_rtt_clamped_to_lead_max(self):
        # rtt = 1.2s -> one_way = 600ms. lead_max = 60ms -> clamped to 60ms
        comp_target, lead = first_slot(
            1000.0,
            clock_offset=0.0,
            best_rtt=1.200,
            margin=0.010,
            lead_max=0.060,
            enabled=True,
        )
        self.assertAlmostEqual(lead, 0.060)
        self.assertAlmostEqual(comp_target, 1000.0 - 0.060)

    def test_none_rtt_returns_uncompensated(self):
        comp_target, lead = first_slot(1000.0, clock_offset=0.100, best_rtt=None, enabled=True)
        self.assertAlmostEqual(lead, 0.0)
        self.assertAlmostEqual(comp_target, 999.9)


class TestLeadCompensationCLI(unittest.IsolatedAsyncioTestCase):
    async def test_cli_applies_lead_compensation_when_enabled(self):
        import contextlib
        import io
        import tempfile
        from types import SimpleNamespace
        from unittest.mock import AsyncMock, MagicMock, patch
        from race_to_open.cli import main
        from race_to_open.config import RunConfig

        from pathlib import Path
        tmp = tempfile.NamedTemporaryFile(delete=False)
        tmp.close()
        state_path = Path(tmp.name)
        state_path.unlink(missing_ok=True)

        cfg = RunConfig(
            lead_compensation=True,
            lead_margin_ms=10.0,
            lead_max_ms=60.0,
        )
        now = 1000.0
        # target_open_time = 1012.0. offset = 0.400. rtt = 0.060.
        # one_way = 30ms. margin = 10ms -> lead = 20ms.
        # target = (1012.0 - 0.400) - 0.020 = 1011.580.
        with (
            patch("race_to_open.cli.RunConfig.from_env", return_value=cfg),
            patch("race_to_open.cli.resolve_orders", return_value=[{"price": 100}]),
            patch("race_to_open.cli.resolve_run_epochs", return_value=(1010.0, 1012.0)),
            patch("race_to_open.cli.acquire_tokens", return_value=["fake-token"]),
            patch("race_to_open.cli.token_covers_run", return_value=True),
            patch("race_to_open.cli.aiohttp.TCPConnector"),
            patch("race_to_open.cli.aiohttp.ClientSession"),
            patch("race_to_open.cli.time", SimpleNamespace(time=lambda: now)),
            patch("race_to_open.cli.sleep_until"),
            patch("race_to_open.cli.get_clock_offset", return_value=(0.400, 0.060, "server-time:x")),
            patch("race_to_open.cli.warm_up_connections", new_callable=AsyncMock),
            patch("race_to_open.cli.log_run_meta") as mock_log_meta,
            patch("race_to_open.cli.run_open_window", return_value=(1, [1])) as mock_run,
            contextlib.redirect_stdout(io.StringIO()),
        ):
            await main([], state_path=state_path)

        dispatched_target = mock_run.call_args.args[2]
        self.assertAlmostEqual(dispatched_target, 1011.580)
        self.assertEqual(mock_log_meta.call_args.kwargs["lead_ms"], 20.0)
        state_path.unlink(missing_ok=True)

    async def test_cli_ntp_source_does_not_apply_lead_compensation(self):
        """Review: NTP RTT must NOT be used for broker lead compensation."""
        import contextlib
        import io
        import tempfile
        from pathlib import Path
        from types import SimpleNamespace
        from unittest.mock import AsyncMock, patch
        from race_to_open.cli import main
        from race_to_open.config import RunConfig

        tmp = tempfile.NamedTemporaryFile(delete=False)
        tmp.close()
        state_path = Path(tmp.name)
        state_path.unlink(missing_ok=True)

        cfg = RunConfig(
            lead_compensation=True,
            lead_margin_ms=10.0,
            lead_max_ms=60.0,
        )
        now = 1000.0
        # target_open_time = 1012.0. offset = 0.400. rtt = 0.060.
        # But source is NTP! lead should be 0.0. target = 1012.0 - 0.400 = 1011.600.
        with (
            patch("race_to_open.cli.RunConfig.from_env", return_value=cfg),
            patch("race_to_open.cli.resolve_orders", return_value=[{"price": 100}]),
            patch("race_to_open.cli.resolve_run_epochs", return_value=(1010.0, 1012.0)),
            patch("race_to_open.cli.acquire_tokens", return_value=["fake-token"]),
            patch("race_to_open.cli.token_covers_run", return_value=True),
            patch("race_to_open.cli.aiohttp.TCPConnector"),
            patch("race_to_open.cli.aiohttp.ClientSession"),
            patch("race_to_open.cli.time", SimpleNamespace(time=lambda: now)),
            patch("race_to_open.cli.sleep_until"),
            patch("race_to_open.cli.get_clock_offset", return_value=(0.400, 0.060, "ntp:pool.ntp.org")),
            patch("race_to_open.cli.warm_up_connections", new_callable=AsyncMock),
            patch("race_to_open.cli.log_run_meta") as mock_log_meta,
            patch("race_to_open.cli.run_open_window", return_value=(1, [1])) as mock_run,
            contextlib.redirect_stdout(io.StringIO()),
        ):
            await main([], state_path=state_path)

        dispatched_target = mock_run.call_args.args[2]
        self.assertAlmostEqual(dispatched_target, 1011.600)
        self.assertEqual(mock_log_meta.call_args.kwargs["lead_ms"], 0.0)
        state_path.unlink(missing_ok=True)


if __name__ == "__main__":
    unittest.main()
