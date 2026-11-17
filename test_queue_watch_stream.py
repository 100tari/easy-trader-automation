import asyncio
import unittest

from queue_watch.broker_stream import (
    BOOK_FIELDS,
    SYMBOL_FIELDS,
    BrokerStreamFeed,
    StreamAuth,
)
from queue_watch.feed import FeedError
from queue_watch.models import Level, WatchKey


class _FakeSubscription:
    def __init__(self, mode, items, fields):
        self.mode = mode
        self.items = items
        self.fields = fields
        self.data_adapter = None
        self.requested_snapshot = None
        self.listeners = []

    def setDataAdapter(self, adapter):
        self.data_adapter = adapter

    def setRequestedSnapshot(self, req):
        self.requested_snapshot = req

    def addListener(self, listener):
        self.listeners.append(listener)

    def simulate_update(self, item_name, changed_fields: dict):
        class _ItemUpdate:
            def getItemName(self):
                return item_name

            def getValue(self, field_name):
                return changed_fields.get(field_name)

            def isSnapshot(self):
                return False

            def isValueChanged(self, field_name):
                return field_name in changed_fields

        update = _ItemUpdate()
        for l in self.listeners:
            if hasattr(l, "onItemUpdate"):
                l.onItemUpdate(update)


class _FakeConnectionDetails:
    def __init__(self):
        self.user = ""
        self.password = ""

    def setUser(self, u):
        self.user = u

    def setPassword(self, p):
        self.password = p


class _FakeLightstreamerClient:
    def __init__(self, server_url, adapter_set):
        self.server_url = server_url
        self.adapter_set = adapter_set
        self.connectionDetails = _FakeConnectionDetails()
        self.cookies = None
        self.subscriptions = []
        self.listeners = []
        self.status = "DISCONNECTED"

    def addCookies(self, cookie_uri, cookies):
        self.cookies = cookies

    def addListener(self, listener):
        self.listeners.append(listener)

    def subscribe(self, sub):
        self.subscriptions.append(sub)

    def connect(self):
        self._set_status("CONNECTED:WS-STREAMING")

    def disconnect(self):
        self._set_status("DISCONNECTED")

    def getStatus(self):
        return self.status

    def _set_status(self, new_status):
        self.status = new_status
        for l in self.listeners:
            if hasattr(l, "onStatusChange"):
                l.onStatusChange(new_status)


class TestStreamAuth(unittest.TestCase):
    def test_stream_auth_defaults(self):
        auth = StreamAuth()
        self.assertEqual(auth.server_url, "https://ls.easytrader.ir/")
        self.assertEqual(auth.adapter_set, "lsadapter-conf")
        self.assertEqual(auth.user, "")
        self.assertEqual(auth.password, "")
        self.assertIsNone(auth.cookie)


class TestBrokerStreamFeed(unittest.IsolatedAsyncioTestCase):
    def _make_feed(self, isins, clock=None, stale_after_s=5.0):
        fake_client = _FakeLightstreamerClient("https://ls.easytrader.ir/", "lsadapter-conf")
        auth = StreamAuth(user="CUST1", password="tok", cookie="cook")
        clk = clock or (lambda: 100.0)
        feed = BrokerStreamFeed(
            auth, isins, client_factory=lambda url, adap: fake_client,
            subscription_factory=_FakeSubscription,
            clock=clk, stale_after_s=stale_after_s,
        )
        return feed, fake_client

    def test_feed_subscribes_both_items_per_isin(self):
        feed, client = self._make_feed(["IRO1ZMYD0001", "IRO1FOLD0001"])
        self.assertEqual(len(client.subscriptions), 4)

        adapters = [s.data_adapter for s in client.subscriptions]
        self.assertEqual(adapters.count("BESTLIMIT_ADAPTER"), 2)
        self.assertEqual(adapters.count("RLC_ADAPTER"), 2)

        items = [s.items[0] for s in client.subscriptions]
        self.assertIn("bestlimit:IRO1ZMYD0001", items)
        self.assertIn("symbol:IRO1ZMYD0001", items)
        self.assertIn("bestlimit:IRO1FOLD0001", items)
        self.assertIn("symbol:IRO1FOLD0001", items)

    async def test_feed_start_connects_and_stop_disconnects(self):
        feed, client = self._make_feed(["IRO1ZMYD0001"])
        self.assertEqual(client.getStatus(), "DISCONNECTED")
        await feed.start()
        self.assertEqual(client.getStatus(), "CONNECTED:WS-STREAMING")
        await feed.stop()
        self.assertEqual(client.getStatus(), "DISCONNECTED")

    def test_feed_book_uses_handout_clock_ts(self):
        current_time = [100.0]
        feed, client = self._make_feed(["IRO1ZMYD0001"], clock=lambda: current_time[0])
        sub = client.subscriptions[0]  # bestlimit sub

        # Simulate update
        fields = {f: "0" for f in BOOK_FIELDS}
        fields.update({
            "buy-price-1": "2049", "buy-volume-1": "50000", "buy-order-count-1": "10",
            "sell-price-1": "2050", "sell-volume-1": "20000", "sell-order-count-1": "5",
        })
        sub.simulate_update("bestlimit:IRO1ZMYD0001", fields)

        key = WatchKey("IRO1ZMYD0001", "123")
        current_time[0] = 105.0
        book = feed.book(key)
        self.assertEqual(book.ts, 105.0)
        self.assertEqual(book.bids[0], Level(2049.0, 50000, 10))

    def test_feed_merges_partial_snapshots(self):
        feed, client = self._make_feed(["IRO1ZMYD0001"], clock=lambda: 100.0)
        sub = client.subscriptions[0]

        # First update: level 1 and level 2
        fields1 = {f: "0" for f in BOOK_FIELDS}
        fields1.update({
            "buy-price-1": "2049", "buy-volume-1": "50000", "buy-order-count-1": "10",
            "buy-price-2": "2048", "buy-volume-2": "10000", "buy-order-count-2": "2",
        })
        sub.simulate_update("bestlimit:IRO1ZMYD0001", fields1)

        # Second update: partial update modifying only level 1 volume
        sub.simulate_update("bestlimit:IRO1ZMYD0001", {"buy-volume-1": "60000"})

        key = WatchKey("IRO1ZMYD0001", "123")
        book = feed.book(key)
        self.assertEqual(book.bids[0], Level(2049.0, 60000, 10))
        self.assertEqual(book.bids[1], Level(2048.0, 10000, 2))

    def test_feed_raises_on_stale_data(self):
        current_time = [100.0]
        feed, client = self._make_feed(["IRO1ZMYD0001"], clock=lambda: current_time[0], stale_after_s=5.0)
        sub = client.subscriptions[0]

        fields = {f: "0" for f in BOOK_FIELDS}
        fields.update({"buy-price-1": "2049", "buy-volume-1": "50000", "buy-order-count-1": "10"})
        sub.simulate_update("bestlimit:IRO1ZMYD0001", fields)

        key = WatchKey("IRO1ZMYD0001", "123")
        # Fresh at t=102
        current_time[0] = 102.0
        book = feed.book(key)
        self.assertIsNotNone(book)

        # Stale at t=106 (> 5s since t=100)
        current_time[0] = 106.0
        with self.assertRaises(FeedError) as ctx:
            feed.book(key)
        self.assertIn("stale", str(ctx.exception).lower())

    def test_feed_healthy_only_when_connected_and_fresh(self):
        current_time = [100.0]
        feed, client = self._make_feed(["IRO1ZMYD0001"], clock=lambda: current_time[0], stale_after_s=5.0)
        # Not connected yet
        self.assertFalse(feed.healthy())

        client.connect()
        # Connected, but no updates received yet
        self.assertFalse(feed.healthy())

        # Update received at t=100
        sub = client.subscriptions[0]
        fields = {f: "0" for f in BOOK_FIELDS}
        fields.update({"buy-price-1": "2049", "buy-volume-1": "50000", "buy-order-count-1": "10"})
        sub.simulate_update("bestlimit:IRO1ZMYD0001", fields)

        # Fresh at t=103
        current_time[0] = 103.0
        self.assertTrue(feed.healthy())

        # Stale at t=106
        current_time[0] = 106.0
        self.assertFalse(feed.healthy())

        # Disconnected
        client.disconnect()
        current_time[0] = 100.0
        self.assertFalse(feed.healthy())
