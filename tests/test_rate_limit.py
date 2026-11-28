"""F6: 429 rate-limit classification + per-account hourly sliding window."""
import unittest

from broker.orders import classify_response
from broker.ratelimit import (
    ORDER_RATE_LIMIT_PER_HOUR,
    HourlyRateLimiter,
    is_rate_limited,
)


class TestRateLimitedClassification(unittest.TestCase):
    def test_http_429_is_rate_limited(self):
        self.assertEqual(classify_response(429, {}), "rate_limited")

    def test_429_with_persian_message_is_rate_limited(self):
        resp = {
            "isSuccessful": False,
            "id": "",
            "message": "خطا، محدودیت 1000 سفارش در ساعت، لطفاً بعد از یک ساعت مجدداً تلاش کنید",
            "omsError": None,
        }
        self.assertEqual(classify_response(429, resp), "rate_limited")

    def test_200_with_rate_limit_message_is_rate_limited(self):
        # Broker sometimes wraps throttle in HTTP 200 (confirmed schema style).
        resp = {"isSuccessful": False, "id": "", "message": "خطا، محدودیت 1000 سفارش در ساعت، لطفاً بعد از یک ساعت مجدداً تلاش کنید"}
        self.assertEqual(classify_response(200, resp), "rate_limited")

    def test_rate_limited_beats_real_failure_markers(self):
        resp = {"isSuccessful": False, "message": "محدودیت 1000 سفارش در ساعت ارسال سفارش با فاصله کمتراز"}
        self.assertEqual(classify_response(429, resp), "rate_limited")

    def test_accepted_not_rate_limited(self):
        self.assertEqual(classify_response(200, {"isSuccessful": True, "id": "x"}), "accepted")

    def test_is_rate_limited_helper(self):
        self.assertTrue(is_rate_limited(429, {}))
        self.assertTrue(is_rate_limited(200, {"message": "محدودیت 1000 سفارش در ساعت"}))
        self.assertFalse(is_rate_limited(200, {"isSuccessful": True}))
        self.assertFalse(is_rate_limited(None, None))


class TestHourlyRateLimiter(unittest.TestCase):
    def make_clock(self, start=0.0):
        now = [start]

        def clock():
            return now[0]

        return now, clock

    def test_default_cap_is_broker_1000_per_hour(self):
        self.assertEqual(ORDER_RATE_LIMIT_PER_HOUR, 1000)

    def test_acquire_within_cap_then_blocks_at_cap(self):
        now, clock = self.make_clock()
        lim = HourlyRateLimiter(max_per_hour=3, clock=clock)
        self.assertTrue(lim.try_acquire())
        self.assertTrue(lim.try_acquire(2))
        self.assertEqual(lim.used(), 3)
        self.assertFalse(lim.try_acquire())
        self.assertEqual(lim.remaining(), 0)

    def test_sliding_window_prunes_after_3600s(self):
        now, clock = self.make_clock()
        lim = HourlyRateLimiter(max_per_hour=2, clock=clock)
        self.assertTrue(lim.try_acquire(2))
        self.assertFalse(lim.try_acquire())
        now[0] += 3599.9
        self.assertFalse(lim.try_acquire())
        now[0] += 0.2  # first events now older than 3600s
        self.assertTrue(lim.try_acquire(2))

    def test_batch_n_counts_n_events(self):
        now, clock = self.make_clock()
        lim = HourlyRateLimiter(max_per_hour=10, clock=clock)
        self.assertTrue(lim.try_acquire(6))
        self.assertFalse(lim.try_acquire(5))
        self.assertTrue(lim.try_acquire(4))
        self.assertEqual(lim.remaining(), 0)

    def test_oversized_batch_never_acquires(self):
        lim = HourlyRateLimiter(max_per_hour=10)
        self.assertFalse(lim.try_acquire(11))
        self.assertEqual(lim.used(), 0)

    def test_failed_attempts_do_not_consume_budget(self):
        now, clock = self.make_clock()
        lim = HourlyRateLimiter(max_per_hour=2, clock=clock)
        self.assertFalse(lim.try_acquire(5))
        self.assertTrue(lim.try_acquire(2))

    def test_accounts_independent(self):
        a = HourlyRateLimiter(max_per_hour=1)
        b = HourlyRateLimiter(max_per_hour=1)
        self.assertTrue(a.try_acquire())
        self.assertTrue(b.try_acquire())


if __name__ == "__main__":
    unittest.main()
