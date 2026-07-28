import importlib.util
import os
import unittest

os.environ.setdefault("EASYTRADER_BEARER_TOKEN", "test-dummy-token")

_spec = importlib.util.spec_from_file_location(
    "concurrent_test_module",
    os.path.join(os.path.dirname(os.path.abspath(__file__)), "4-concurrent-test.py"),
)
concurrent_test_module = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(concurrent_test_module)
classify_response = concurrent_test_module.classify_response


class TestClassifyResponse(unittest.TestCase):
    def test_accepted_with_id_field(self):
        self.assertEqual(classify_response(200, {"id": 123}), "accepted")

    def test_accepted_with_orderId_field(self):
        self.assertEqual(classify_response(201, {"orderId": "abc"}), "accepted")

    def test_accepted_with_order_id_snake_case(self):
        self.assertEqual(classify_response(200, {"order_id": "abc"}), "accepted")

    def test_2xx_without_id_field_is_real_failure(self):
        self.assertEqual(classify_response(200, {"message": "ok"}), "real_failure")

    def test_not_yet_open_market_marker(self):
        self.assertEqual(classify_response(400, {"error": "Market is not open"}), "not_yet_open")

    def test_not_yet_open_closed_marker(self):
        self.assertEqual(classify_response(400, {"error": "Exchange closed"}), "not_yet_open")

    def test_network_error_string_is_real_failure(self):
        self.assertEqual(classify_response(None, "Connection timeout"), "real_failure")

    def test_empty_dict_is_real_failure(self):
        self.assertEqual(classify_response(400, {}), "real_failure")

    def test_accepted_takes_precedence_over_not_yet_open_marker(self):
        self.assertEqual(
            classify_response(200, {"id": 1, "note": "market open"}),
            "accepted",
        )


if __name__ == "__main__":
    unittest.main()
