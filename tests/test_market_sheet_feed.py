"""Q4 wiring: MarketSheetFeed on second Lightstreamer server."""
import unittest
from unittest.mock import MagicMock

from queue_watch.market_sheet import (
    MARKETSHEET_ADAPTER,
    MarketSheetFeed,
)


class FakeSubscription:
    instances = []

    def __init__(self, mode, items, fields):
        self.mode = mode
        self.items = items
        self.fields = fields
        self.data_adapter = None
        self.snapshot = None
        self.listeners = []
        FakeSubscription.instances.append(self)

    def setDataAdapter(self, name): self.data_adapter = name
    def setRequestedSnapshot(self, v): self.snapshot = v
    def addListener(self, l): self.listeners.append(l)

    def emit_meta(self, meta, inst=None):
        update = MagicMock()
        update.getValue = lambda f: meta if f == "meta" else None
        update.isValueChanged = lambda f: True
        update.inst = inst if inst is not None else self.items[0]
        for l in self.listeners:
            l.onItemUpdate(update)

    def emit_fields(self, values, inst=None):
        update = MagicMock()
        update.getValue = lambda f: values.get(f)
        update.isValueChanged = lambda f: True
        update.inst = inst if inst is not None else self.items[0]
        for l in self.listeners:
            l.onItemUpdate(update)


def make_feed(**kw):
    client = MagicMock()
    feed = MarketSheetFeed(
        server_url="https://ls-marketsheet.easytrader.ir/",
        client_factory=lambda url, adapter: client,
        subscription_factory=FakeSubscription,
        **kw,
    )
    return feed, client


class TestMarketSheetFeed(unittest.TestCase):
    def setUp(self):
        FakeSubscription.instances = []

    def test_second_server_adapter(self):
        feed, client = make_feed()
        self.assertEqual(feed.server_url, "https://ls-marketsheet.easytrader.ir/")
        feed.start()
        client.connect.assert_called()

    def test_subscribe_isin_creates_details_subs(self):
        feed, client = make_feed()
        feed.start()
        feed.subscribe_isin("IRO1X")
        subs = [s for s in FakeSubscription.instances if s.data_adapter == MARKETSHEET_ADAPTER]
        topics = sorted(s.fields[0] if s.fields else "" for s in subs)
        self.assertTrue(all(s.data_adapter == MARKETSHEET_ADAPTER for s in subs))
        items = [s.items[0] for s in subs]
        self.assertTrue(any("IRO1X" in i for i in items))

    def test_details_meta_updates_book(self):
        feed, _ = make_feed()
        feed.start()
        book = feed.subscribe_isin("IRO1X")
        buy_sub = [s for s in FakeSubscription.instances if s.fields == ["meta"]][0]
        buy_sub.emit_meta("add:1 100 10", inst="IRO1X")
        self.assertEqual(len(book.buy), 1)
        self.assertEqual(book.buy[0].price, 100)

    def test_unsubscribe_isin(self):
        feed, client = make_feed()
        feed.start()
        feed.subscribe_isin("IRO1X")
        feed.unsubscribe_isin("IRO1X")
        self.assertIsNone(feed.book("IRO1X"))


if __name__ == "__main__":
    unittest.main()
