"""F3: order slicing — split totals at per-ticket caps (verified live bt$2)."""
import asyncio
import unittest
from unittest.mock import AsyncMock, MagicMock, patch

from broker.orders import MAX_ORDERS_AFTER_DIVIDE, create_order_with_splitting, split_quantity

CORE = "https://api-mts.orbis.easytrader.ir/core/api"


def make_session(payload=None, status=200, capture=None):
    resp = MagicMock()
    resp.status = status
    resp.json = AsyncMock(return_value=payload if payload is not None else {"isSuccessful": True, "id": "o"})
    cm = MagicMock()
    cm.__aenter__ = AsyncMock(return_value=resp)
    cm.__aexit__ = AsyncMock(return_value=False)
    session = MagicMock()

    def post(url, **kwargs):
        if capture is not None:
            capture.append((url, kwargs))
        return cm

    session.post = post
    return session


class TestSplitQuantity(unittest.TestCase):
    def test_matches_live_bt2_algorithm(self):
        # bt$2(i,r): if !r||r<=0||i<=r -> [i]; else ceil(i/r) chunks: (n-1)*r + remainder
        self.assertEqual(split_quantity(10, 3), [3, 3, 3, 1])
        self.assertEqual(split_quantity(10, 10), [10])
        self.assertEqual(split_quantity(10, 5), [5, 5])
        self.assertEqual(split_quantity(9, 3), [3, 3, 3])
        self.assertEqual(split_quantity(1, 3), [1])
        self.assertEqual(split_quantity(2500, 1000), [1000, 1000, 500])

    def test_no_cap_returns_single_chunk(self):
        self.assertEqual(split_quantity(100, None), [100])
        self.assertEqual(split_quantity(100, 0), [100])
        self.assertEqual(split_quantity(100, -1), [100])

    def test_total_preserved(self):
        for total in (1, 7, 999, 1000, 1001, 2500):
            for cap in (3, 100, 1000):
                self.assertEqual(sum(split_quantity(total, cap)), total)

    def test_chunk_count_guard(self):
        with self.assertRaises(ValueError):
            split_quantity(10**9, 1)  # > MaxOrdersAfterDivide chunks

    def test_max_orders_after_divide_1000(self):
        self.assertEqual(MAX_ORDERS_AFTER_DIVIDE, 1000)
        chunks = split_quantity(MAX_ORDERS_AFTER_DIVIDE * 3, 3)
        self.assertEqual(len(chunks), MAX_ORDERS_AFTER_DIVIDE)


class TestCreateOrderWithSplitting(unittest.TestCase):
    BASE = {"price": 100, "symbolIsin": "IRO1X", "symbolName": "X", "side": 0, "validityType": 0}

    def test_splits_quantity_preserving_total_and_fields(self):
        captured = []
        session = make_session(capture=captured)
        results = asyncio.run(
            create_order_with_splitting(session, dict(self.BASE, quantity=2500), {}, per_ticket_cap=1000, url=CORE + "/v2/order")
        )
        self.assertEqual(len(captured), 3)
        qtys = [c[1]["json"]["order"]["quantity"] for c in captured]
        self.assertEqual(qtys, [1000, 1000, 500])
        self.assertEqual(sum(qtys), 2500)
        for _, kwargs in captured:
            o = kwargs["json"]["order"]
            self.assertEqual(o["price"], 100)
            self.assertEqual(o["symbolIsin"], "IRO1X")
        self.assertEqual(len(results), 3)

    def test_side_aware_cap_buy_vs_sell(self):
        captured = []
        session = make_session(capture=captured)
        asyncio.run(create_order_with_splitting(session, dict(self.BASE, quantity=10, side=1), {}, per_ticket_cap=4, url=CORE + "/v2/order"))
        self.assertEqual([c[1]["json"]["order"]["quantity"] for c in captured], [4, 4, 2])
        self.assertEqual(captured[0][1]["json"]["order"]["side"], 1)

    def test_no_cap_single_order(self):
        captured = []
        session = make_session(capture=captured)
        asyncio.run(create_order_with_splitting(session, dict(self.BASE, quantity=999999), {}, per_ticket_cap=None, url=CORE + "/v2/order"))
        self.assertEqual(len(captured), 1)

    def test_cap_from_stream_limits_param(self):
        captured = []
        session = make_session(capture=captured)
        asyncio.run(
            create_order_with_splitting(session, dict(self.BASE, quantity=10), {}, max_valid_buy_volume=4, url=CORE + "/v2/order")
        )
        self.assertEqual(len(captured), 3)

    def test_explicit_cap_wins_over_limits(self):
        captured = []
        session = make_session(capture=captured)
        asyncio.run(
            create_order_with_splitting(session, dict(self.BASE, quantity=10), {}, per_ticket_cap=10, max_valid_buy_volume=4, url=CORE + "/v2/order")
        )
        self.assertEqual(len(captured), 1)


if __name__ == "__main__":
    unittest.main()
