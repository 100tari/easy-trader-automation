import contextlib
import io
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

from race_to_open.cli import main
from race_to_open.config import RunConfig


class TestOpenCLI(unittest.IsolatedAsyncioTestCase):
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
            patch("race_to_open.cli.get_clock_offset", return_value=(0.4, 0.025, sync_source)),
            patch("race_to_open.cli.warm_up_connections", new=AsyncMock(side_effect=warm_up)),
            patch("race_to_open.cli.log_run_meta") as log,
            patch("race_to_open.cli.run_open_window", return_value=(1, [1])) as run,
            contextlib.redirect_stdout(io.StringIO()),
        ):
            await main(args)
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
