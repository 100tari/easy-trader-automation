import unittest

from queue_watch.models import Queue, Side
from queue_watch.signals import SignalConfig, SignalResult, SignalTracker


def _q(qty, orders=10, price=1444.0):
    return Queue(Side.BUY, qty, orders, price)


def _cfg(**kw):
    """Config with every signal disabled unless overridden."""
    base = dict(drop_from_peak_pct=None, drop_rate_pct=None, floor_shares=None,
                floor_rials=None, order_count_drop_pct=None)
    base.update(kw)
    return SignalConfig(**base)


class SignalTests(unittest.TestCase):
    def test_defaults(self):
        cfg = SignalConfig()
        self.assertEqual(cfg.drop_from_peak_pct, 50.0)
        self.assertIsNone(cfg.drop_rate_pct)
        self.assertEqual(cfg.drop_rate_window_s, 10.0)
        self.assertIsNone(cfg.floor_shares)
        self.assertIsNone(cfg.floor_rials)
        self.assertIsNone(cfg.order_count_drop_pct)
        self.assertEqual(cfg.mode, "any")
        self.assertEqual(cfg.confirm_polls, 2)
        self.assertEqual(cfg.min_queue_shares, 0)
        self.assertIsNone(cfg.reference_size)

    def test_drop_from_peak(self):
        t = SignalTracker(_cfg(drop_from_peak_pct=50.0))
        t.update(_q(1_000_000), 0.0)
        res = t.update(_q(500_000), 1.0)
        self.assertIsInstance(res, SignalResult)
        self.assertTrue(res.breached)
        self.assertEqual(res.reasons, ["drop_from_peak"])
        self.assertEqual(res.metrics["peak"], 1_000_000)
        self.assertEqual(res.metrics["volume"], 500_000)
        self.assertEqual(res.metrics["pct_of_peak"], 50.0)

        t2 = SignalTracker(_cfg(drop_from_peak_pct=50.0))
        t2.update(_q(1_000_000), 0.0)
        res = t2.update(_q(600_000), 1.0)
        self.assertFalse(res.breached)
        self.assertEqual(res.reasons, [])

    def test_peak_tracks_maximum(self):
        t = SignalTracker(_cfg(drop_from_peak_pct=50.0))
        t.update(_q(400_000), 0.0)
        t.update(_q(1_000_000), 1.0)
        res = t.update(_q(450_000), 2.0)
        self.assertTrue(res.breached)
        self.assertEqual(res.metrics["peak"], 1_000_000)

    def test_drop_rate_uses_window_max(self):
        t = SignalTracker(_cfg(drop_rate_pct=30.0, drop_rate_window_s=10.0))
        t.update(_q(1_000_000), 0.0)
        res = t.update(_q(700_000), 5.0)
        self.assertTrue(res.breached)
        self.assertEqual(res.reasons, ["drop_rate"])
        self.assertAlmostEqual(res.metrics["drop_rate_pct"], 30.0)
        res = t.update(_q(650_000), 12.0)
        self.assertFalse(res.breached)
        self.assertAlmostEqual(res.metrics["drop_rate_pct"], 100 * 50_000 / 700_000)

    def test_floor_in_shares_and_rials(self):
        t = SignalTracker(_cfg(floor_shares=30_000))
        self.assertFalse(t.update(_q(40_000), 0.0).breached)
        self.assertEqual(t.update(_q(30_000), 1.0).reasons, ["floor"])

        # 40,000 shares * 1444 = 57,760,000 rials
        t = SignalTracker(_cfg(floor_rials=60_000_000))
        res = t.update(_q(40_000), 0.0)
        self.assertTrue(res.breached)
        self.assertEqual(res.reasons, ["floor"])
        t = SignalTracker(_cfg(floor_rials=50_000_000))
        self.assertFalse(t.update(_q(40_000), 0.0).breached)

    def test_floor_reported_once_when_both_breach(self):
        t = SignalTracker(_cfg(floor_shares=50_000, floor_rials=60_000_000))
        res = t.update(_q(40_000), 0.0)
        self.assertEqual(res.reasons, ["floor"])

    def test_order_count_drop(self):
        t = SignalTracker(_cfg(order_count_drop_pct=50.0))
        t.update(_q(1_000_000, orders=50), 0.0)
        res = t.update(_q(1_000_000, orders=20), 1.0)
        self.assertTrue(res.breached)
        self.assertEqual(res.reasons, ["order_count_drop"])
        self.assertEqual(res.metrics["orders"], 20)
        self.assertEqual(res.metrics["peak_orders"], 50)

        t = SignalTracker(_cfg(order_count_drop_pct=50.0))
        t.update(_q(1_000_000, orders=50), 0.0)
        self.assertFalse(t.update(_q(1_000_000, orders=30), 1.0).breached)

    def test_any_mode_breaches_on_single_signal(self):
        t = SignalTracker(_cfg(drop_from_peak_pct=50.0, floor_shares=1,
                               mode="any"))
        t.update(_q(1_000_000), 0.0)
        res = t.update(_q(400_000), 1.0)
        self.assertTrue(res.breached)
        self.assertEqual(res.reasons, ["drop_from_peak"])

    def test_all_of_requires_every_enabled_signal(self):
        cfg = dict(drop_from_peak_pct=50.0, floor_shares=450_000, mode="all")
        t = SignalTracker(_cfg(**cfg))
        t.update(_q(1_000_000), 0.0)
        # drop breached (50%), floor not (500,000 > 450,000)
        res = t.update(_q(500_000), 1.0)
        self.assertFalse(res.breached)
        self.assertEqual(res.reasons, [])
        t = SignalTracker(_cfg(**cfg))
        t.update(_q(1_000_000), 0.0)
        res = t.update(_q(600_000), 1.0)  # neither breached
        self.assertFalse(res.breached)
        t = SignalTracker(_cfg(**cfg))
        t.update(_q(2_000_000), 0.0)
        res = t.update(_q(1_000_000), 1.0)  # drop breached, floor not
        self.assertFalse(res.breached)
        self.assertEqual(res.reasons, [])
        t = SignalTracker(_cfg(**cfg))
        t.update(_q(1_000_000), 0.0)
        res = t.update(_q(400_000), 1.0)  # both breached
        self.assertTrue(res.breached)
        self.assertEqual(res.reasons, ["drop_from_peak", "floor"])

    def test_all_mode_ignores_disabled_signals(self):
        t = SignalTracker(_cfg(drop_from_peak_pct=50.0, mode="all"))
        t.update(_q(1_000_000), 0.0)
        self.assertTrue(t.update(_q(500_000), 1.0).breached)

    def test_reference_size_seeds_peak(self):
        t = SignalTracker(_cfg(drop_from_peak_pct=50.0,
                               reference_size=2_000_000))
        res = t.update(_q(900_000), 0.0)
        self.assertEqual(res.metrics["pct_of_peak"], 45.0)
        self.assertEqual(res.metrics["peak"], 2_000_000)
        self.assertTrue(res.breached)

    def test_reference_size_smaller_than_first_qty(self):
        t = SignalTracker(_cfg(reference_size=100))
        res = t.update(_q(900_000), 0.0)
        self.assertEqual(res.metrics["peak"], 900_000)

    def test_reset_clears_peak(self):
        t = SignalTracker(_cfg(drop_from_peak_pct=50.0))
        t.update(_q(1_000_000), 0.0)
        t.reset()
        res = t.update(_q(400_000), 100.0)
        self.assertFalse(res.breached)
        self.assertEqual(res.metrics["peak"], 400_000)

    def test_reset_clears_history_and_reseeds_reference(self):
        t = SignalTracker(_cfg(drop_rate_pct=30.0, reference_size=500_000))
        t.update(_q(1_000_000), 0.0)
        t.reset()
        res = t.update(_q(600_000), 1.0)
        self.assertFalse(res.breached)  # old 1,000,000 sample is gone
        self.assertEqual(res.metrics["peak"], 600_000)
        t.reset()
        res = t.update(_q(100_000), 0.0)
        self.assertEqual(res.metrics["peak"], 500_000)

    def test_disabled_signals_never_breach(self):
        for mode in ("any", "all"):
            t = SignalTracker(_cfg(mode=mode))
            t.update(_q(1_000_000, orders=50), 0.0)
            res = t.update(_q(0, orders=0), 1.0)
            self.assertFalse(res.breached)
            self.assertEqual(res.reasons, [])

    def test_zero_peak_does_not_divide_by_zero(self):
        t = SignalTracker(_cfg(drop_from_peak_pct=50.0, drop_rate_pct=10.0,
                               order_count_drop_pct=10.0))
        res = t.update(_q(0, orders=0), 0.0)
        self.assertFalse(res.breached)


if __name__ == "__main__":
    unittest.main()
