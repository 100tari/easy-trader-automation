import unittest

from race_to_open.scheduling import compute_send_interval


class TestComputeSendInterval(unittest.TestCase):
    def test_flat_when_base_equals_peak(self):
        ramp, target = 1000.0, 1003.0
        for t in (999.0, 1001.5, 1003.0, 1003.5, 1010.0):
            self.assertAlmostEqual(
                compute_send_interval(t, ramp, target, base_rate=30, peak_rate=30),
                1.0 / 30,
                places=6,
            )

    def test_before_ramp_is_base_rate(self):
        self.assertAlmostEqual(
            compute_send_interval(500.0, 1000.0, 1003.0, base_rate=10, peak_rate=50),
            1.0 / 10,
            places=6,
        )

    def test_at_target_is_peak_rate(self):
        self.assertAlmostEqual(
            compute_send_interval(1003.0, 1000.0, 1003.0, base_rate=10, peak_rate=50),
            1.0 / 50,
            places=6,
        )

    def test_ramp_is_monotonic_increasing_toward_target(self):
        ramp, target = 1000.0, 1003.0
        rates = [
            1.0 / compute_send_interval(t, ramp, target, base_rate=10, peak_rate=50)
            for t in (1000.0, 1000.5, 1001.0, 1001.5, 1002.0, 1002.5, 1003.0)
        ]
        self.assertEqual(rates, sorted(rates))  # non-decreasing as we approach target

    def test_holds_peak_for_configured_duration(self):
        target = 1003.0
        self.assertAlmostEqual(
            compute_send_interval(target + 0.49, 1000.0, target, base_rate=10, peak_rate=50, peak_hold_s=0.5),
            1.0 / 50,
            places=6,
        )

    def test_tapers_back_to_base_after_hold(self):
        target = 1003.0
        self.assertAlmostEqual(
            compute_send_interval(
                target + 0.3 + 1.0 + 0.5, 1000.0, target,
                base_rate=10, peak_rate=50, peak_hold_s=0.3, rate_taper_s=1.0,
            ),
            1.0 / 10,
            places=6,
        )

    def test_now_mode_zero_width_ramp_does_not_crash(self):
        # --now mode sets ramp_epoch == target_epoch; must not divide by zero.
        t = 1000.0
        interval = compute_send_interval(t, t, t, base_rate=10, peak_rate=50)
        self.assertGreater(interval, 0)


if __name__ == "__main__":
    unittest.main()
