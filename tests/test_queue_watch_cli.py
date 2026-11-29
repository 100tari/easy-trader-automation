import asyncio
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from queue_watch.config import GlobalSettings, WatchSettings, globals_to_dict, watch_to_dict
from queue_watch.feed import ReplayFeed
from queue_watch.models import Book, Level, Limits, WatchKey
from queue_watch.signals import SignalConfig
from queue_watch.cli import _make_synthetic_jwt, main, run_replay
from queue_watch.trade import execute_watch_trade
from queue_watch.watcher import Event, Watcher


class TestCliImportAndHelp(unittest.TestCase):
    def test_help_exits_zero_without_qt(self):
        # 1. --help exits 0 (both `queue_watch` and `queue_watch.watcher`)
        for mod in ("queue_watch", "queue_watch.watcher"):
            cmd = [sys.executable, "-m", mod, "--help"]
            res = subprocess.run(cmd, capture_output=True, text=True)
            self.assertEqual(res.returncode, 0, res.stderr)
            self.assertIn("--state", res.stdout)
            self.assertIn("--synthetic", res.stdout)

        # 2. Importing queue_watch.watcher does not import PyQt6 or playwright
        check_code = (
            "import sys\n"
            "import queue_watch.watcher\n"
            "assert 'PyQt6' not in sys.modules, 'PyQt6 should not be imported'\n"
            "assert 'playwright' not in sys.modules, 'playwright should not be imported'\n"
        )
        res2 = subprocess.run([sys.executable, "-c", check_code], capture_output=True, text=True)
        self.assertEqual(res2.returncode, 0, f"Import check failed: {res2.stderr}")


class TestCliSyntheticMode(unittest.TestCase):
    def test_synthetic_mode_end_to_end(self):
        with tempfile.TemporaryDirectory() as td:
            state_file = Path(td) / "queue-watch-state.json"
            events_file = Path(td) / "events.jsonl"

            # One alarm watch, one sell watch; both unarmed, dry_run = False
            w_alarm = WatchSettings(
                id="w_alarm", symbol="فولاد", isin="IRO1FOLD0001", ins_code="123",
                name="فولاد مبارکه", queue_side="buy", action="alarm",
                signals=SignalConfig(drop_from_peak_pct=50.0, confirm_polls=1),
                armed=False,
            )
            w_sell = WatchSettings(
                id="w_sell", symbol="خزامیا", isin="IRO1ZMYD0001", ins_code="456",
                name="زامیاد", queue_side="sell", action="sell",
                signals=SignalConfig(drop_from_peak_pct=50.0, confirm_polls=1),
                qty_mode="shares", qty_value=200_000, holding=300_000, max_order=0,
                account=1, armed=False,
            )
            g = GlobalSettings(dry_run=False, session_start="09:00:00", session_end="12:30:00")
            initial_state = {
                "globals": globals_to_dict(g),
                "watches": [watch_to_dict(w_alarm), watch_to_dict(w_sell)],
            }
            initial_bytes = json.dumps(initial_state, ensure_ascii=False, indent=2).encode("utf-8")
            state_file.write_bytes(initial_bytes)

            argv = [
                "--state", str(state_file),
                "--events", str(events_file),
                "--synthetic",
            ]
            ret = main(argv)
            self.assertEqual(ret, 0)

            # State file must remain byte-identical on disk
            after_bytes = state_file.read_bytes()
            self.assertEqual(initial_bytes, after_bytes)

            # Events file must contain fired for both watches, order_plan with dry_run True, order_result
            lines = [json.loads(line) for line in events_file.read_text(encoding="utf-8").strip().splitlines() if line.strip()]
            event_types = [ev["event"] for ev in lines]

            fired_watches = [ev["watch_id"] for ev in lines if ev["event"] == "fired"]
            self.assertIn("w_alarm", fired_watches)
            self.assertIn("w_sell", fired_watches)

            plans = [ev for ev in lines if ev["event"] == "order_plan"]
            self.assertEqual(len(plans), 1)
            self.assertTrue(plans[0]["payload"]["dry_run"])
            self.assertEqual(plans[0]["payload"]["plan"]["chunks"], [100_000, 100_000])

            results = [ev for ev in lines if ev["event"] == "order_result"]
            self.assertEqual(len(results), 2)
        for r in results:
            self.assertEqual(r["payload"]["classification"], "dry_run")


class TestOtherBrokerLiveMode(unittest.TestCase):
    def test_selected_broker_uses_public_feed_without_mofid_credentials(self):
        with tempfile.TemporaryDirectory() as td:
            env_path = Path(td, ".env")
            env_path.write_text("BROKER=bmi\nEASYTRADER_BEARER_TOKEN_1=do-not-read\n")
            with mock.patch.dict("os.environ", clear=True), \
                    mock.patch("queue_watch.cli.aiohttp.ClientSession"), \
                    mock.patch("queue_watch.cli.BrokerRestFeed") as rest, \
                    mock.patch("queue_watch.cli.BrokerStreamFeed") as stream, \
                    mock.patch("queue_watch.cli.read_token") as token, \
                    mock.patch("queue_watch.cli.Watcher") as watcher:
                watcher.return_value.run = mock.AsyncMock()
                result = main([
                    "--env", str(env_path), "--state", str(Path(td, "state.json")),
                    "--events", str(Path(td, "events.jsonl")),
                ])
            self.assertEqual(result, 0)
            for mofid_only in (rest, stream, token):
                mofid_only.assert_not_called()
            self.assertFalse(watcher.call_args.kwargs["allow_trades"])
            self.assertIsNone(watcher.call_args.kwargs["session"])

    def test_trade_watch_cannot_arm_on_start_or_state_reload(self):
        trade = WatchSettings("trade", "TEST", "ISIN1", "123", action="buy", armed=True)
        alarm = WatchSettings("alarm", "TEST", "ISIN1", "123", action="alarm", armed=True)
        with tempfile.TemporaryDirectory() as td:
            state = Path(td, "state.json")
            watcher = Watcher(
                GlobalSettings(dry_run=False), [trade, alarm], mock.Mock(), mock.Mock(),
                state_path=str(state), allow_trades=False,
            )
            self.assertFalse(watcher.is_armed("trade"))
            self.assertTrue(watcher.is_armed("alarm"))
            state.write_text(json.dumps({
                "globals": globals_to_dict(GlobalSettings(dry_run=False)),
                "watches": [watch_to_dict(trade), watch_to_dict(alarm)],
            }))
            watcher.reload_state_if_changed()
            self.assertFalse(watcher.is_armed("trade"))
            self.assertTrue(watcher.is_armed("alarm"))


class TestRunReplay(unittest.IsolatedAsyncioTestCase):
    async def test_run_replay_stops_when_exhausted(self):
        b1 = Book(10.0, (Level(100.0, 10, 1),), ())
        b2 = Book(11.0, (Level(100.0, 5, 1),), ())
        lim = Limits(90.0, 110.0, "A")
        key = WatchKey("ISIN1", "123")

        feed = ReplayFeed({"ISIN1": [b1, b2]}, {"ISIN1": lim})
        w = WatchSettings(
            id="w1", symbol="S", isin="ISIN1", ins_code="123",
            signals=SignalConfig(drop_from_peak_pct=50.0), armed=True,
        )
        watcher = Watcher(GlobalSettings(session_start="00:00:00", session_end="23:59:59"),
                          [w], feed, on_event=lambda e: None, clock=lambda: feed.now)

        ret = await run_replay(watcher, feed, [key], speed=0.0)
        self.assertEqual(ret, 0)
        self.assertTrue(feed.exhausted(key))

    async def test_replay_speed_sleeps_scaled_gaps(self):
        # b1 at t=10, b2 at t=12 -> gap is 2.0s
        # With speed = 2.0 -> sleep = 2.0 / 2.0 = 1.0s
        b1 = Book(10.0, (Level(100.0, 10, 1),), ())
        b2 = Book(12.0, (Level(100.0, 5, 1),), ())
        lim = Limits(90.0, 110.0, "A")
        key = WatchKey("ISIN1", "123")

        feed = ReplayFeed({"ISIN1": [b1, b2]}, {"ISIN1": lim})
        w = WatchSettings(
            id="w1", symbol="S", isin="ISIN1", ins_code="123",
            signals=SignalConfig(drop_from_peak_pct=50.0), armed=True,
        )
        watcher = Watcher(GlobalSettings(session_start="00:00:00", session_end="23:59:59"),
                          [w], feed, on_event=lambda e: None, clock=lambda: feed.now)

        sleep_calls = []

        async def fake_sleep(d):
            sleep_calls.append(d)

        ret = await run_replay(watcher, feed, [key], speed=2.0, sleep=fake_sleep)
        self.assertEqual(ret, 0)
        self.assertEqual(len(sleep_calls), 1)
        self.assertAlmostEqual(sleep_calls[0], 1.0, places=5)

    async def test_run_replay_terminates_when_one_watch_fires_and_other_exhausts(self):
        # CORE-6: When watch 1 collapses and fires early, watch 2 continues to EOF.
        # Once watch 2's history is exhausted, run_replay must terminate cleanly,
        # not loop forever on watch 2's final book.
        lim1 = Limits(90.0, 110.0, "A")
        lim2 = Limits(90.0, 110.0, "A")

        # Watch 1: queue of 100, then drops to 20 -> fires (and disarms) at book 2
        w1_b1 = Book(10.0, (Level(110.0, 100, 1),), ())
        w1_b2 = Book(11.0, (Level(110.0, 20, 1),), ())
        w1_b3 = Book(12.0, (Level(110.0, 10, 1),), ())

        # Watch 2: stays at 100 throughout -> never fires, exhausts at book 3
        w2_b1 = Book(10.0, (Level(110.0, 100, 1),), ())
        w2_b2 = Book(11.0, (Level(110.0, 100, 1),), ())
        w2_b3 = Book(12.0, (Level(110.0, 100, 1),), ())

        key1 = WatchKey("ISIN1", "123")
        key2 = WatchKey("ISIN2", "456")

        feed = ReplayFeed(
            {"ISIN1": [w1_b1, w1_b2, w1_b3], "ISIN2": [w2_b1, w2_b2, w2_b3]},
            {"ISIN1": lim1, "ISIN2": lim2},
        )
        w1 = WatchSettings(
            id="w1", symbol="S1", isin="ISIN1", ins_code="123",
            queue_side="buy", action="alarm",
            signals=SignalConfig(drop_from_peak_pct=50.0, confirm_polls=1),
            armed=True,
        )
        w2 = WatchSettings(
            id="w2", symbol="S2", isin="ISIN2", ins_code="456",
            queue_side="buy", action="alarm",
            signals=SignalConfig(drop_from_peak_pct=50.0, confirm_polls=1),
            armed=True,
        )
        watcher = Watcher(
            GlobalSettings(session_start="00:00:00", session_end="23:59:59"),
            [w1, w2], feed, on_event=lambda e: None, clock=lambda: feed.now,
        )

        # Must finish within 0.5s, not hang forever in while loop
        ret = await asyncio.wait_for(
            run_replay(watcher, feed, [key1, key2], speed=0.0),
            timeout=0.5,
        )
        self.assertEqual(ret, 0)
        self.assertFalse(watcher.is_armed("w1"), "w1 should have fired and disarmed")
        self.assertTrue(watcher.is_armed("w2"), "w2 never fired, remains armed")
        self.assertTrue(feed.exhausted(key2), "w2 reached EOF")

    async def test_run_replay_drains_in_flight_trade_tasks_before_returning(self):
        # Regression 1: run_replay must await detached trade tasks before
        # returning so async trade chunks finish emitting order_result events.
        lim = Limits(90.0, 110.0, "A")
        b1 = Book(10.0, (), (Level(90.0, 100, 1),))
        b2 = Book(11.0, (), (Level(90.0, 20, 1),))
        key = WatchKey("ISIN1", "123")
        feed = ReplayFeed({"ISIN1": [b1, b2]}, {"ISIN1": lim})

        w = WatchSettings(
            id="w_sell", symbol="S1", isin="ISIN1", ins_code="123",
            queue_side="sell", action="sell",
            qty_mode="shares", qty_value=200, holding=200, max_order=100,
            signals=SignalConfig(drop_from_peak_pct=50.0, confirm_polls=1),
            armed=True,
        )
        events = []

        async def _slow_sleep(_d):
            await asyncio.sleep(0.03)

        watcher = Watcher(
            GlobalSettings(dry_run=True, chunk_gap_s=0.03, session_start="00:00:00", session_end="23:59:59"),
            [w], feed, on_event=events.append, clock=lambda: feed.now, sleep=_slow_sleep,
            token_reader=lambda _account: _make_synthetic_jwt(feed.now + 86400),
        )

        ret = await asyncio.wait_for(run_replay(watcher, feed, [key], speed=0.0), timeout=1.0)
        self.assertEqual(ret, 0)
        self.assertEqual(len([e for e in events if e.event == "order_result"]), 2)
        self.assertEqual(len(watcher._trade_tasks), 0)
