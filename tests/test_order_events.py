"""Q3: SLE_ADAPTER 'order' event stream (schema timestamp+meta, $-stripped types)."""
import unittest

from queue_watch.order_events import (
    ORDER_EVENT_MESSAGE_TYPES,
    ORDER_STREAM_ADD,
    ORDER_STREAM_DELETE,
    ORDER_STREAM_UPDATE,
    OrderEvent,
    parse_order_event,
)


class TestOrderEventParsing(unittest.TestCase):
    def test_schema_fields_exposed(self):
        self.assertEqual(ORDER_STREAM_ADD, "0001")
        self.assertEqual(ORDER_STREAM_UPDATE, "0002")
        self.assertEqual(ORDER_STREAM_DELETE, "0003")

    def test_message_types_match_live_app(self):
        self.assertEqual(
            set(ORDER_EVENT_MESSAGE_TYPES),
            {"OrderResult", "OrderError", "OrderElimination", "Trade", "SupervisorTrade", "TradeCancellation", "OrderEvent"},
        )

    def test_meta_json_parsed_and_dollar_stripped(self):
        raw = {"timestamp": "1795873649899", "meta": '{"type":"$OrderResult","id":"o1","orderState":3}'}
        ev = parse_order_event(raw, ts=1.0)
        self.assertIsInstance(ev, OrderEvent)
        self.assertEqual(ev.type, "OrderResult")
        self.assertEqual(ev.fields["id"], "o1")
        self.assertEqual(ev.fields["orderState"], 3)
        self.assertEqual(ev.ts, 1.0)

    def test_meta_already_dict(self):
        ev = parse_order_event({"timestamp": "1", "meta": {"type": "$Trade", "executedQuantity": 5}}, ts=2.0)
        self.assertEqual(ev.type, "Trade")
        self.assertEqual(ev.fields["executedQuantity"], 5)

    def test_stream_crud_type_passthrough(self):
        ev = parse_order_event({"timestamp": "1", "meta": '{"type":"0001"}'}, ts=0.0)
        self.assertEqual(ev.type, "0001")
        self.assertEqual(ev.crud, ORDER_STREAM_ADD)

    def test_dollar_add_update_delete_aliases_map_to_crud(self):
        for name, crud in (("Add","0001"),("Update","0002"),("Delete","0003")):
            ev = parse_order_event({"timestamp":"1","meta": '{"type":"$'+name+'"}'}, ts=0.0)
            self.assertEqual(ev.type, name)
            self.assertEqual(ev.crud, crud)

    def test_garbage_meta_returns_none_type(self):
        for meta in ("", "not json", "{", None, 123, []):
            ev = parse_order_event({"timestamp": "1", "meta": meta}, ts=0.0)
            self.assertIsNotNone(ev)
            self.assertIsNone(ev.type)

    def test_missing_meta_returns_empty(self):
        ev = parse_order_event({"timestamp": "1"}, ts=0.0)
        self.assertEqual(ev.fields, {})
        self.assertIsNone(ev.type)

    def test_source_timestamp_ms_parsed(self):
        ev = parse_order_event({"timestamp": "1795873649899", "meta": "{}"}, ts=0.0)
        self.assertAlmostEqual(ev.source_ts, 1795873649.899)

    def test_source_timestamp_seconds_passthrough(self):
        ev = parse_order_event({"timestamp": "1795873649.899", "meta": "{}"}, ts=0.0)
        self.assertAlmostEqual(ev.source_ts, 1795873649.899)

    def test_bad_timestamp_none(self):
        ev = parse_order_event({"timestamp": "abc", "meta": "{}"}, ts=0.0)
        self.assertIsNone(ev.source_ts)

    def test_non_dict_input_none(self):
        self.assertIsNone(parse_order_event(None, ts=0.0))
        self.assertIsNone(parse_order_event("x", ts=0.0))


if __name__ == "__main__":
    unittest.main()
