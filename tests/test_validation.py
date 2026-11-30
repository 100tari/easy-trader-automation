import unittest

from gui.validation import validate_orders, validate_timing


GOOD_TIMING = {
    "RAMP_START_TIME": "08:44:57.500",
    "TARGET_OPEN_TIME": "08:45:00.000",
    "SAFE_RATE_PER_SEC": "30",
    "ORDER_CAP": "8",
    "MAX_CONSECUTIVE_REAL_FAILURES": "5",
}


class TestValidateTiming(unittest.TestCase):
    def test_good_config_has_no_errors(self):
        self.assertEqual(validate_timing(GOOD_TIMING), [])

    def test_now_ignores_unused_schedule_but_still_validates_order_cap(self):
        timing = dict(GOOD_TIMING, RAMP_START_TIME="invalid", TARGET_OPEN_TIME="")
        self.assertEqual(validate_timing(timing, now_mode=True), [])
        self.assertEqual(len(validate_timing(dict(timing, ORDER_CAP="0"), now_mode=True)), 1)

    def test_short_time_formats_allowed(self):
        t = dict(GOOD_TIMING, RAMP_START_TIME="08:44", TARGET_OPEN_TIME="08:45:00")
        self.assertEqual(validate_timing(t), [])

    def test_bad_time(self):
        errs = validate_timing(dict(GOOD_TIMING, RAMP_START_TIME="8h45"))
        self.assertEqual(len(errs), 1)
        self.assertIn("Ramp start", errs[0])

    def test_ramp_after_target_rejected(self):
        errs = validate_timing(dict(GOOD_TIMING, RAMP_START_TIME="08:45:01", TARGET_OPEN_TIME="08:45:00"))
        self.assertEqual(len(errs), 1)
        self.assertIn("before target open", errs[0])

    def test_out_of_range_time(self):
        self.assertEqual(len(validate_timing(dict(GOOD_TIMING, TARGET_OPEN_TIME="25:00:00"))), 1)

    def test_rate_must_be_positive_number(self):
        self.assertEqual(len(validate_timing(dict(GOOD_TIMING, SAFE_RATE_PER_SEC="0"))), 1)
        self.assertEqual(len(validate_timing(dict(GOOD_TIMING, SAFE_RATE_PER_SEC="abc"))), 1)

    def test_cap_and_breaker_must_be_positive_ints(self):
        self.assertEqual(len(validate_timing(dict(GOOD_TIMING, ORDER_CAP="0"))), 1)
        self.assertEqual(len(validate_timing(dict(GOOD_TIMING, ORDER_CAP="2.5"))), 1)
        self.assertEqual(len(validate_timing(dict(GOOD_TIMING, MAX_CONSECUTIVE_REAL_FAILURES="-1"))), 1)

    def test_multiple_errors_reported(self):
        errs = validate_timing(dict(GOOD_TIMING, ORDER_CAP="x", SAFE_RATE_PER_SEC="-3"))
        self.assertEqual(len(errs), 2)


class TestValidateOrders(unittest.TestCase):
    def test_empty_list_is_error(self):
        self.assertEqual(len(validate_orders([])), 1)

    def test_good_order(self):
        self.assertEqual(validate_orders([{"symbol": "وبملت", "price": 2413, "quantity": 100, "side": 0}]), [])

    def test_isin_only_ok(self):
        self.assertEqual(validate_orders([{"symbolIsin": "IRO1", "price": 5, "quantity": 1, "side": 1}]), [])

    def test_zero_price_rejected(self):
        errs = validate_orders([{"symbol": "x", "price": 0.0, "quantity": 100, "side": 0}])
        self.assertEqual(len(errs), 1)
        self.assertIn("Order 1", errs[0])

    def test_explicit_daily_limit_needs_no_fixed_price(self):
        order = {"symbol": "x", "quantity": 100, "side": 0, "price_mode": "daily_limit"}
        self.assertEqual(validate_orders([order]), [])

    def test_zero_quantity_rejected(self):
        self.assertEqual(len(validate_orders([{"symbol": "x", "price": 10, "quantity": 0, "side": 0}])), 1)

    def test_missing_symbol_and_isin_rejected(self):
        self.assertEqual(len(validate_orders([{"price": 10, "quantity": 5, "side": 0}])), 1)

    def test_errors_numbered_by_order(self):
        errs = validate_orders([
            {"symbol": "a", "price": 10, "quantity": 5, "side": 0},
            {"symbol": "b", "price": 0, "quantity": 5, "side": 0},
        ])
        self.assertEqual(len(errs), 1)
        self.assertIn("Order 2", errs[0])


if __name__ == "__main__":
    unittest.main()
