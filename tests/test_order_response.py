import unittest

from broker import orders
from race_to_open.verdict import classify_open_attempt


class TestOrderResponseFacts(unittest.TestCase):
    def test_order_response_id_returns_first_truthy_alias_without_implying_success(self):
        self.assertEqual(
            orders.order_response_id(
                {"isSuccessful": False, "id": "", "orderId": 42, "order_id": "other"}
            ),
            42,
        )
        self.assertIsNone(orders.order_response_id({"id": 0, "orderId": ""}))
        self.assertIsNone(orders.order_response_id("no JSON body"))

    def test_oms_codes_combine_error_entries_and_message_prefix(self):
        body = {
            "message": " 8701: outside submission hours",
            "omsError": [{"code": "13021"}, "11000", {"code": 7003}, {"code": 13021}],
        }
        self.assertEqual(orders.order_error_codes(body), (7003, 8701, 13021))
        self.assertEqual(orders.order_error_codes("8701: not a JSON object"), ())

    def test_opening_and_queue_watch_keep_distinct_verdicts(self):
        for body, opening, queue_watch in (
            ({"orderId": "o1"}, "unknown", "accepted"),
            ({"details": {"name": "OrderIntervalError"}}, "order_interval", "unknown"),
            (
                {"omsError": [{"code": 11000, "name": "PriceIsNotInRangeError"}]},
                "not_yet_open",
                "real_failure",
            ),
        ):
            with self.subTest(body=body):
                self.assertEqual(classify_open_attempt(200, body), opening)
                self.assertEqual(orders.classify_response(200, body), queue_watch)
