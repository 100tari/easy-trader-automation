import importlib.util
import os
import time
import unittest
from datetime import datetime

os.environ.setdefault("EASYTRADER_BEARER_TOKEN", "test-dummy-token")

_spec = importlib.util.spec_from_file_location(
    "concurrent_test_module",
    os.path.join(os.path.dirname(os.path.abspath(__file__)), "4-concurrent-test.py"),
)
m = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(m)


class TestFormatCreateDatetime(unittest.TestCase):
    def test_morning_no_leading_zeros(self):
        ts = datetime(2026, 8, 5, 8, 45, 3).timestamp()
        self.assertEqual(m.format_create_datetime(ts), "8/5/2026, 8:45:03 AM")

    def test_afternoon(self):
        ts = datetime(2026, 12, 25, 15, 4, 9).timestamp()
        self.assertEqual(m.format_create_datetime(ts), "12/25/2026, 3:04:09 PM")

    def test_midnight_and_noon(self):
        self.assertEqual(
            m.format_create_datetime(datetime(2026, 1, 2, 0, 0, 0).timestamp()),
            "1/2/2026, 12:00:00 AM",
        )
        self.assertEqual(
            m.format_create_datetime(datetime(2026, 1, 2, 12, 30, 0).timestamp()),
            "1/2/2026, 12:30:00 PM",
        )

    def test_payload_uses_it(self):
        spec = {"price": 10, "quantity": 5, "symbolIsin": "X", "symbolName": "Y"}
        payload = m.make_order_payload(spec)
        self.assertRegex(payload["createDateTime"], r"^\d{1,2}/\d{1,2}/\d{4}, \d{1,2}:\d{2}:\d{2} (AM|PM)$")


class TestResolveRunEpochs(unittest.TestCase):
    def test_both_ahead_stay_today(self):
        now = datetime(2026, 8, 5, 8, 0, 0)
        ramp, target = m.resolve_run_epochs("08:44:57.500", "08:45:00.000", now=now)
        self.assertEqual(datetime.fromtimestamp(target).day, 5)
        self.assertEqual(datetime.fromtimestamp(ramp).day, 5)
        self.assertAlmostEqual(target - ramp, 2.5, places=3)

    def test_both_passed_roll_together(self):
        now = datetime(2026, 8, 5, 9, 0, 0)
        ramp, target = m.resolve_run_epochs("08:44:57.500", "08:45:00.000", now=now)
        self.assertEqual(datetime.fromtimestamp(target).day, 6)
        self.assertEqual(datetime.fromtimestamp(ramp).day, 6)

    def test_ramp_just_passed_target_ahead_do_not_split_days(self):
        now = datetime(2026, 8, 5, 8, 44, 58, 0)
        ramp, target = m.resolve_run_epochs("08:44:57.500", "08:45:00.000", now=now)
        self.assertEqual(datetime.fromtimestamp(target).day, 5)
        self.assertEqual(datetime.fromtimestamp(ramp).day, 5)
        self.assertLess(ramp, now.timestamp())  # ramp in the past -> start immediately

    def test_lead_sends_derives_ramp_from_target(self):
        now = datetime(2026, 8, 5, 8, 0, 0)
        # 60 sends at 30/s = 2.0 seconds lead
        ramp, target = m.resolve_run_epochs(
            "08:44:00.000", "08:45:00.000", now=now, lead_sends=60, base_rate=30.0
        )
        self.assertAlmostEqual(target - ramp, 2.0, places=3)


class TestTokenHorizon(unittest.TestCase):
    def setUp(self):
        self._orig = (m.TAIL_MIN_SECONDS, m.TOKEN_MARGIN_SECONDS)
        m.TAIL_MIN_SECONDS = 1.0
        m.TOKEN_MARGIN_SECONDS = 120.0

    def tearDown(self):
        m.TAIL_MIN_SECONDS, m.TOKEN_MARGIN_SECONDS = self._orig

    def test_required_seconds_spans_to_target_plus_tail_and_margin(self):
        self.assertAlmostEqual(m.token_required_seconds(1000.0, now=400.0), 600 + 1 + 120)

    def test_required_seconds_when_target_passed(self):
        self.assertAlmostEqual(m.token_required_seconds(1000.0, now=2000.0), 1 + 120)

    def test_token_covers_run(self):
        from test_auth_helper import make_jwt
        now = time.time()
        # run ends (target + tail) 1 h from now
        self.assertTrue(m.token_covers_run(make_jwt(7200), now + 3600, now=now))
        self.assertFalse(m.token_covers_run(make_jwt(1800), now + 3600, now=now))
        self.assertFalse(m.token_covers_run("", now + 3600, now=now))


class TestAccountsToSend(unittest.TestCase):
    def test_all_below_cap(self):
        self.assertEqual(m.accounts_to_send({0, 1}, [0, 0], [0, 0], 8), [0, 1])

    def test_in_flight_counts_against_cap(self):
        # acc0: 3 accepted + 5 in flight = 8 -> blocked. acc1: 0 + 2 -> ok.
        self.assertEqual(m.accounts_to_send({0, 1}, [3, 0], [5, 2], 8), [1])

    def test_accepted_at_cap_blocked(self):
        self.assertEqual(m.accounts_to_send({0}, [8], [0], 8), [])

    def test_inactive_account_never_sent(self):
        self.assertEqual(m.accounts_to_send({1}, [0, 0], [0, 0], 8), [1])


class TestComputeSendIntervalJitter(unittest.TestCase):
    def test_jitter_zero_is_exact(self):
        interval = m.compute_send_interval(0.0, 10.0, 20.0, jitter_pct=0.0)
        self.assertAlmostEqual(interval, 1.0 / m.BASE_RATE_PER_SEC)

    def test_jitter_positive_stretches_interval_within_bounds(self):
        base = 1.0 / m.BASE_RATE_PER_SEC
        for _ in range(50):
            interval = m.compute_send_interval(0.0, 10.0, 20.0, jitter_pct=0.1)
            self.assertGreaterEqual(interval, base)
            self.assertLessEqual(interval, base * 1.1000001)


if __name__ == "__main__":
    unittest.main()
