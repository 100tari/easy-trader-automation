import unittest

from queue_watch.sizing import (
    MAX_CHUNKS,
    effective_max_order,
    resolve_quantity,
    split_quantity,
)


class SplitTests(unittest.TestCase):
    def test_split_exact(self):
        self.assertEqual(split_quantity(200_000, 50_000), [50_000] * 4)

    def test_split_with_remainder(self):
        self.assertEqual(split_quantity(130_000, 50_000), [50_000, 50_000, 30_000])

    def test_split_single_order(self):
        self.assertEqual(split_quantity(10, 50_000), [10])

    def test_split_sum_equals_total(self):
        for total in (1, 7, 999, 50_000, 50_001, 123_457, 999_999):
            chunks = split_quantity(total, 50_000)
            self.assertEqual(sum(chunks), total)
            self.assertTrue(all(1 <= c <= 50_000 for c in chunks))

    def test_split_rejects_bad_inputs(self):
        with self.assertRaises(ValueError):
            split_quantity(0, 50_000)
        with self.assertRaises(ValueError):
            split_quantity(-1, 50_000)
        with self.assertRaises(ValueError):
            split_quantity(100, 0)
        with self.assertRaises(ValueError):
            split_quantity(1_000_000, 1_000)

    def test_max_chunks_boundary(self):
        self.assertEqual(len(split_quantity(MAX_CHUNKS * 10, 10)), MAX_CHUNKS)
        with self.assertRaises(ValueError):
            split_quantity(MAX_CHUNKS * 10 + 1, 10)


class QuantityTests(unittest.TestCase):
    def test_shares(self):
        self.assertEqual(resolve_quantity("shares", 500, 1000), 500)

    def test_percent_rounds_down(self):
        self.assertEqual(resolve_quantity("percent", 33.3, 1000), 333)

    def test_quantity_rejects_over_holding_and_zero(self):
        with self.assertRaises(ValueError):
            resolve_quantity("shares", 1001, 1000)
        with self.assertRaises(ValueError):
            resolve_quantity("shares", 0, 1000)
        with self.assertRaises(ValueError):
            resolve_quantity("percent", 0.01, 1000)
        with self.assertRaises(ValueError):
            resolve_quantity("percent", 101, 1000)
        with self.assertRaises(ValueError):
            resolve_quantity("lots", 1, 1000)

    def test_buy_quantity_without_holding(self):
        self.assertEqual(
            resolve_quantity("shares", 5000, 0, enforce_holding=False), 5000
        )

    def test_buy_percent_rejected(self):
        with self.assertRaises(ValueError):
            resolve_quantity("percent", 10, 0, enforce_holding=False)

    def test_buy_zero_rejected(self):
        with self.assertRaises(ValueError):
            resolve_quantity("shares", 0, 0, enforce_holding=False)


class EffectiveMaxOrderTests(unittest.TestCase):
    def test_effective_max_order(self):
        self.assertEqual(effective_max_order(0, 100_000), 100_000)
        self.assertEqual(effective_max_order(50_000, 100_000), 50_000)
        self.assertEqual(effective_max_order(500_000, 100_000), 100_000)
        self.assertEqual(effective_max_order(50_000, None), 50_000)
        with self.assertRaises(ValueError):
            effective_max_order(0, None)
        with self.assertRaises(ValueError):
            effective_max_order(-1, None)


if __name__ == "__main__":
    unittest.main()
