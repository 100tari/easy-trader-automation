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

    def test_accepted_via_is_successful_flag(self):
        self.assertEqual(
            classify_response(200, {"isSuccessful": True, "id": "9001"}),
            "accepted",
        )

    def test_2xx_without_id_field_is_unknown(self):
        # Previously asserted "real_failure" — that was the old catch-all
        # default. An unrecognized 2xx body with no known accept/failure
        # markers should NOT be assumed to be a real failure (see
        # classify_response docstring), so it now falls to "unknown".
        self.assertEqual(classify_response(200, {"message": "ok"}), "unknown")

    def test_empty_dict_is_unknown(self):
        self.assertEqual(classify_response(400, {}), "unknown")

    def test_network_error_is_network_error(self):
        # status=None means send_order caught an exception before getting
        # any HTTP response at all — categorically different from a broker
        # response we don't recognize, so it gets its own bucket rather
        # than being lumped into "real_failure" or "unknown".
        self.assertEqual(classify_response(None, "Connection timeout"), "network_error")

    def test_accepted_takes_precedence_over_not_yet_open_marker(self):
        self.assertEqual(
            classify_response(200, {"isSuccessful": True, "id": 1, "note": "market open"}),
            "accepted",
        )

    # --- Regression tests based on real captured broker responses ---
    # See logs/run-2026-08-03.jsonl: 209/209 attempts outside trading hours
    # returned this exact shape. This is also the exact case that produced
    # the original bug: `"id" in data` is True even when id is "", so all
    # 209 of these were being misclassified as "accepted".

    def test_real_captured_not_yet_open_response(self):
        real_response = {
            "isSuccessful": False,
            "id": "",
            "message": "محدوده زمانی سفارش معتبر نمی\u200cباشد!",
            "omsError": None,
        }
        self.assertEqual(classify_response(200, real_response), "not_yet_open")

    def test_empty_string_id_is_not_accepted(self):
        # Regression test for the confirmed 209/209 false-accept bug: an
        # empty-string id must NOT satisfy the accept check just because
        # the key is present.
        self.assertEqual(
            classify_response(200, {"isSuccessful": False, "id": "", "omsError": None}),
            "unknown",
        )

    def test_null_id_is_not_accepted(self):
        self.assertEqual(
            classify_response(200, {"isSuccessful": False, "id": None}),
            "unknown",
        )


if __name__ == "__main__":
    unittest.main()