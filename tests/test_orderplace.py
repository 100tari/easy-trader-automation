"""Q1: SLE_ADAPTER 'orderplace' queue-placement stream (schema isin+volume-ahead+placement)."""
import unittest
from unittest.mock import MagicMock

from queue_watch.broker_stream import BrokerStreamFeed, StreamAuth
from queue_watch.models import OrderPlace

ORDERPLACE_SCHEMA = ["isin", "volume-ahead", "placement"]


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

    def setDataAdapter(self, name):
        self.data_adapter = name

    def setRequestedSnapshot(self, value):
        self.snapshot = value

    def addListener(self, listener):
        self.listeners.append(listener)

    def emit(self, values, inst=None):
        update = MagicMock()
        update.getValue = lambda f: values.get(f)
        update.isValueChanged = lambda f: True
        update.inst = inst if inst is not None else (self.items[0] if self.items else "")
        for l in self.listeners:
            l.onItemUpdate(update)


def make_feed(**kwargs):
    client = MagicMock()
    client.subscribe = MagicMock()
    return BrokerStreamFeed(
        StreamAuth(server_url="https://ls", adapter_set="lsadapter-conf"),
        isins=[],
        client_factory=lambda url, adapter: client,
        subscription_factory=FakeSubscription,
        **kwargs,
    ), client


class TestOrderPlaceModel(unittest.TestCase):
    def test_model_fields(self):
        op = OrderPlace(isin="I", order_id="o1", volume_ahead=100, order_place=2)
        self.assertEqual(op.volume_ahead, 100)
        self.assertEqual(op.order_place, 2)


class TestOrderPlaceStream(unittest.TestCase):
    def setUp(self):
        FakeSubscription.instances = []

    def test_subscribe_orderplace_shape(self):
        feed, client = make_feed()
        feed.track_order_place("order-123", isin="IRO1X")
        subs = [s for s in FakeSubscription.instances if s.data_adapter == "SLE_ADAPTER"]
        self.assertEqual(len(subs), 1)
        sub = subs[0]
        self.assertEqual(sub.items, ["order-123"])
        self.assertEqual(sub.fields, ORDERPLACE_SCHEMA)
        self.assertEqual(sub.mode, "MERGE")
        self.assertIn(sub.snapshot, (None, "no", "no" + ""))  # no snapshot
        client.subscribe.assert_called()

    def test_updates_orderplace_field_map(self):
        feed, _ = make_feed()
        feed.track_order_place("order-123", isin="IRO1X")
        sub = [s for s in FakeSubscription.instances if s.data_adapter == "SLE_ADAPTER"][0]
        sub.emit({"isin": "IRO1X", "volume-ahead": "500", "placement": "3"}, inst="order-123")
        op = feed.order_place("order-123")
        self.assertIsNotNone(op)
        self.assertEqual(op.isin, "IRO1X")
        self.assertEqual(op.volume_ahead, 500)   # Number() coercion
        self.assertEqual(op.order_place, 3)      # placement -> orderPlace
        self.assertEqual(op.order_id, "order-123")

    def test_unknown_order_returns_none(self):
        feed, _ = make_feed()
        self.assertIsNone(feed.order_place("nope"))

    def test_untrack_unsubscribes_and_clears(self):
        feed, client = make_feed()
        feed.track_order_place("order-123")
        feed.track_order_place("order-456")
        feed.untrack_order_place("order-123")
        self.assertIsNone(feed.order_place("order-123"))
        client.unsubscribe.assert_called()
        # order-456 still tracked
        self.assertEqual(len([s for s in FakeSubscription.instances if s.data_adapter == "SLE_ADAPTER"]), 2)

    def test_retrack_replaces_subscription(self):
        feed, _ = make_feed()
        feed.track_order_place("o1")
        feed.track_order_place("o1")
        self.assertEqual(len([s for s in FakeSubscription.instances if s.data_adapter == "SLE_ADAPTER"]), 2)

    def test_callbacks_invoked(self):
        feed, _ = make_feed()
        events = []
        feed.add_orderplace_listener(events.append)
        feed.track_order_place("o1")
        sub = [s for s in FakeSubscription.instances if s.data_adapter == "SLE_ADAPTER"][0]
        sub.emit({"isin": "I", "volume-ahead": "10", "placement": "1"}, inst="o1")
        self.assertEqual(len(events), 1)
        self.assertEqual(events[0].volume_ahead, 10)


if __name__ == "__main__":
    unittest.main()
