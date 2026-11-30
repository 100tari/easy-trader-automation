import unittest

from broker.orders import classify_response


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

    def test_failed_response_with_tracking_id_is_not_accepted(self):
        # Confirmed 2026 EasyTrader bug: broker returns tracking id even on failure
        resp = {
            "isSuccessful": False,
            "id": "1121BX6ce3gw;oDF",
            "message": "some unknown error",
            "omsError": None,
        }
        self.assertNotEqual(classify_response(200, resp), "accepted")

    def test_price_not_in_range_is_real_failure(self):
        resp = {
            "isSuccessful": False,
            "id": "1121BX6ce3gw;oDF",
            "message": "7003: قیمت خارج از محدوده مجاز می\u200cباشد",
            "omsError": [{"name": "PriceIsNotInRangeError", "error": "قیمت خارج از محدوده مجاز می\u200cباشد", "code": 7003}],
        }
        self.assertEqual(classify_response(200, resp), "real_failure")

    def test_order_interval_error_is_real_failure(self):
        resp = {
            "isSuccessful": False,
            "id": "1121BX6ce3s{DcmS",
            "message": "13021: ارسال سفارش با فاصله کمتراز 300 میلی\u200cثانیه مجاز نمی\u200cباشد",
            "omsError": [{"name": "OrderIntervalError", "error": "ارسال سفارش با فاصله کمتراز 300 میلی\u200cثانیه مجاز نمی\u200cباشد", "code": 13021}],
        }
        self.assertEqual(classify_response(200, resp), "real_failure")

    def test_group_state_not_allow_is_not_yet_open(self):
        # Confirmed 2026 EasyTrader pre-open response: group state not open yet
        resp = {
            "isSuccessful": False,
            "id": "1121Cm9gRd3aQ1:c",
            "message": "11000: وضعیت گروه اجازه فعالیت نمی\u200cدهد",
            "omsError": [{"name": "GroupStateNotAllowError", "error": "وضعیت گروه اجازه فعالیت نمی\u200cدهد", "code": 11000}],
        }
        self.assertEqual(classify_response(200, resp), "not_yet_open")

    def test_group_state_not_allow_without_zwnj_is_not_yet_open(self):
        resp = {
            "isSuccessful": False,
            "id": "1121Cm9gRd3aQ1:c",
            "message": "11000: وضعیت گروه اجازه فعالیت نمیدهد",
            "omsError": None,
        }
        self.assertEqual(classify_response(200, resp), "not_yet_open")

    def test_regular_hours_time_window_is_not_yet_open(self):
        # Confirmed 2026 EasyTrader error 8701/8702
        resp = {
            "isSuccessful": False,
            "id": "1121BX6ce3izk]XC",
            "message": "8702: ساعت مجاز ثبت سفارش از 8:45 تا 12:30 است.",
            "omsError": [{"error": "ساعت مجاز ثبت سفارش از 8:45 تا 12:30 است.", "code": 8702, "name": "OmsCustomError"}],
        }
        self.assertEqual(classify_response(200, resp), "not_yet_open")

    def test_tal_hours_time_window_is_not_yet_open(self):
        # Confirmed 2026 EasyTrader error 8603 for TAL phase
        resp = {
            "isSuccessful": False,
            "id": "1121BX6ce37eno4F",
            "message": "8603: ساعت مجاز معاملات مرحله پایانی از ساعت 12:45 الی 13:00 است.",
            "omsError": [{"error": "ساعت مجاز معاملات مرحله پایانی از ساعت 12:45 الی 13:00 است.", "code": 8603, "name": "OmsCustomError"}],
        }
        self.assertEqual(classify_response(200, resp), "not_yet_open")

    def test_minimum_buy_order_value_is_real_failure(self):
        # Confirmed 2026 EasyTrader error 8006
        resp = {
            "isSuccessful": False,
            "id": "1121BX6ce3RATE!C",
            "message": "8006: حداقل سفارش خرید ۵۰۰ هزار تومان است.",
            "omsError": [{"error": "حداقل سفارش خرید ۵۰۰ هزار تومان است.", "code": 8006, "name": "OmsCustomError"}],
        }
        self.assertEqual(classify_response(200, resp), "real_failure")


if __name__ == "__main__":
    unittest.main()
