import importlib.util
import os
import unittest

os.environ.setdefault("EASYTRADER_BEARER_TOKEN", "test-dummy-token")

_spec = importlib.util.spec_from_file_location(
    "concurrent_test_module",
    os.path.join(os.path.dirname(os.path.abspath(__file__)), "4-concurrent-test.py"),
)
m = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(m)


class TestComputeSendInterval(unittest.TestCase):
    def setUp(self):
        # Save/restore module-level rate config since tests mutate it.
        self._orig = (m.BASE_RATE_PER_SEC, m.PEAK_RATE_PER_SEC, m.PEAK_HOLD_SECONDS, m.RATE_TAPER_SECONDS)

    def tearDown(self):
        m.BASE_RATE_PER_SEC, m.PEAK_RATE_PER_SEC, m.PEAK_HOLD_SECONDS, m.RATE_TAPER_SECONDS = self._orig

    def test_flat_when_base_equals_peak(self):
        m.BASE_RATE_PER_SEC = 30
        m.PEAK_RATE_PER_SEC = 30
        ramp, target = 1000.0, 1003.0
        for t in (999.0, 1001.5, 1003.0, 1003.5, 1010.0):
            self.assertAlmostEqual(m.compute_send_interval(t, ramp, target), 1.0 / 30, places=6)

    def test_before_ramp_is_base_rate(self):
        m.BASE_RATE_PER_SEC = 10
        m.PEAK_RATE_PER_SEC = 50
        self.assertAlmostEqual(m.compute_send_interval(500.0, 1000.0, 1003.0), 1.0 / 10, places=6)

    def test_at_target_is_peak_rate(self):
        m.BASE_RATE_PER_SEC = 10
        m.PEAK_RATE_PER_SEC = 50
        self.assertAlmostEqual(m.compute_send_interval(1003.0, 1000.0, 1003.0), 1.0 / 50, places=6)

    def test_ramp_is_monotonic_increasing_toward_target(self):
        m.BASE_RATE_PER_SEC = 10
        m.PEAK_RATE_PER_SEC = 50
        ramp, target = 1000.0, 1003.0
        rates = []
        for t in (1000.0, 1000.5, 1001.0, 1001.5, 1002.0, 1002.5, 1003.0):
            rates.append(1.0 / m.compute_send_interval(t, ramp, target))
        self.assertEqual(rates, sorted(rates))  # non-decreasing as we approach target

    def test_holds_peak_for_configured_duration(self):
        m.BASE_RATE_PER_SEC = 10
        m.PEAK_RATE_PER_SEC = 50
        m.PEAK_HOLD_SECONDS = 0.5
        target = 1003.0
        self.assertAlmostEqual(m.compute_send_interval(target + 0.49, 1000.0, target), 1.0 / 50, places=6)

    def test_tapers_back_to_base_after_hold(self):
        m.BASE_RATE_PER_SEC = 10
        m.PEAK_RATE_PER_SEC = 50
        m.PEAK_HOLD_SECONDS = 0.3
        m.RATE_TAPER_SECONDS = 1.0
        target = 1003.0
        self.assertAlmostEqual(m.compute_send_interval(target + 0.3 + 1.0 + 0.5, 1000.0, target), 1.0 / 10, places=6)

    def test_now_mode_zero_width_ramp_does_not_crash(self):
        # --now mode sets ramp_epoch == target_epoch; must not divide by zero.
        m.BASE_RATE_PER_SEC = 10
        m.PEAK_RATE_PER_SEC = 50
        t = 1000.0
        interval = m.compute_send_interval(t, t, t)
        self.assertGreater(interval, 0)


if __name__ == "__main__":
    unittest.main()
