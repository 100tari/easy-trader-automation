from contextlib import asynccontextmanager
import json
from pathlib import Path
import unittest
from unittest import mock
import tempfile

from broker.farabi_submit import Outcome, Submission
from queue_watch.config import GlobalSettings, WatchSettings, globals_to_dict, watch_to_dict
from queue_watch.models import Book, Level, Limits, WatchKey
from queue_watch.watcher import Watcher

ISIN = "IRTKMOFD0001"


class TestFarabiQueueWatch(unittest.IsolatedAsyncioTestCase):
    def test_a_reload_cannot_arm_watches_bound_to_a_different_broker(self):
        trade = WatchSettings("one", "TEST", ISIN, "12", action="buy", armed=True, arm_id=42)
        settings = GlobalSettings(dry_run=False)
        with tempfile.TemporaryDirectory() as path:
            state = Path(path, "watcher.json")
            watcher = Watcher(settings, [], mock.Mock(), mock.Mock(), state_path=str(state), broker_id="farabi")
            state.write_text(json.dumps({"broker": "mofid", "globals": globals_to_dict(settings),
                                         "watches": [watch_to_dict(trade)]}))
            watcher.reload_state_if_changed()
            self.assertFalse(watcher.is_armed("one"))

    def test_cli_wires_farabi_feed_and_trade_without_mofid(self):
        from queue_watch.cli import main

        with tempfile.TemporaryDirectory() as path, \
                mock.patch("queue_watch.cli.aiohttp.ClientSession"), \
                mock.patch("queue_watch.cli.Watcher") as watcher, \
                mock.patch("queue_watch.cli.BrokerRestFeed") as mofid_rest, \
                mock.patch("queue_watch.cli.read_token") as mofid_token:
            watcher.return_value.run = mock.AsyncMock()
            root = Path(path)
            self.assertEqual(main(["--broker", "farabi", "--env", str(root / ".env"),
                                   "--state", str(root / "state"), "--events", str(root / "events")]), 0)
        self.assertTrue(watcher.call_args.kwargs["allow_trades"])
        self.assertIsNotNone(watcher.call_args.kwargs["trade_handler"])
        self.assertIsNotNone(watcher.call_args.args[2].rest)
        mofid_rest.assert_not_called()
        mofid_token.assert_not_called()

    async def test_dry_run_has_no_gateway_calls(self):
        from queue_watch.farabi import FarabiWatchBroker

        broker = FarabiWatchBroker(Path("/data"), 1)
        watch = WatchSettings("one", "TEST", ISIN, "12", action="buy", qty_value=10, max_order=10)
        events = mock.Mock(return_value=True)
        with mock.patch("queue_watch.farabi.open_order_page") as browser:
            await broker.trade(watch, Limits(5, 10, "A"), 123, GlobalSettings(dry_run=True), events)
        browser.assert_not_called()
        self.assertEqual(events.call_args.args[3]["classification"], "dry_run")

    async def test_uses_bound_account_and_reconciles_only_an_exact_order_id(self):
        from queue_watch.farabi import FarabiWatchBroker

        broker = FarabiWatchBroker(Path("/data"), 2)
        watch = WatchSettings("one", "TEST", ISIN, "12", action="buy", account=2, qty_value=10, max_order=10)
        events = mock.Mock(return_value=True)
        page = object()

        @asynccontextmanager
        async def browser(account, root):
            self.assertEqual((account, root), (2, Path("/data")))
            yield page

        with mock.patch("queue_watch.farabi.open_order_page", browser), \
                mock.patch.object(broker, "_snapshot_on_page", return_value=(
                    Book(123, (), ()), Limits(5, 10, "A", order_min=5, order_max=10, max_buy_volume=10),
                )), \
                mock.patch("queue_watch.farabi.submit_on_page", return_value=Submission(Outcome.ACKNOWLEDGED, 200, "test-id")) as send, \
                mock.patch("queue_watch.farabi.status_on_page", return_value=Submission(Outcome.ACKNOWLEDGED, 200, "test-id", "InBook", 2)) as status:
            await broker.trade(watch, Limits(5, 10, "A", max_buy_volume=10), 123, GlobalSettings(dry_run=False), events)
        await broker.close()
        send.assert_awaited_once()
        self.assertEqual(send.call_args.args[1]["price"], 10)
        status.assert_awaited_once_with(page, "test-id")
        self.assertEqual(events.call_args.args[0], "order_status")
        self.assertEqual(events.call_args.args[3]["executed_qty"], 2)

    async def test_authenticated_feed_requires_matching_isin_and_parses_depth(self):
        from queue_watch.farabi import parse_snapshot

        response = {
            "isin": ISIN, "lowerPriceThreshold": 5, "upperPriceThreshold": 10,
            "maximumOrderQuantity": 17, "instrumentStateCode": "A",
            "bidAsk": [
                {"bidPrice": 8, "bidQuantity": 2, "bidNumber": 1,
                 "askPrice": 10, "askQuantity": 3, "askNumber": 2},
                {"bidPrice": 9, "bidQuantity": 4, "bidNumber": 2,
                 "askPrice": 0, "askQuantity": 0, "askNumber": 0},
            ],
        }
        book, limits = parse_snapshot(response, WatchKey(ISIN, "12"), 123)
        self.assertEqual(book, Book(123, (Level(9, 4, 2), Level(8, 2, 1)), (Level(10, 3, 2),)))
        self.assertEqual((limits.order_min, limits.order_max, limits.max_sell_volume), (5, 10, 17))
        with self.assertRaises(ValueError):
            parse_snapshot(dict(response, isin="OTHER"), WatchKey(ISIN, "12"), 123)
