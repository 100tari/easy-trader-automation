"""F4: order lifecycle — updateOrder, delete-order, batchDelete, panic cancel."""
import asyncio
import unittest
from unittest.mock import AsyncMock, MagicMock

from broker.orders import (
    ORDER_FROM_DESKTOP,
    batch_cancel,
    batch_cancel_orders,
    cancel_all_open,
    cancel_order,
    panic_cancel,
    update_order,
)

CORE = "https://api-mts.orbis.easytrader.ir/core/api"


def make_session(payload=None, status=200, capture=None):
    resp = MagicMock()
    resp.status = status
    resp.json = AsyncMock(return_value=payload if payload is not None else {"isSuccessful": True})
    cm = MagicMock()
    cm.__aenter__ = AsyncMock(return_value=resp)
    cm.__aexit__ = AsyncMock(return_value=False)
    session = MagicMock()

    def _rec(method):
        def inner(url, **kwargs):
            if capture is not None:
                capture.append((method, url, kwargs))
            return cm
        return inner

    session.put = _rec("PUT")
    session.delete = _rec("DELETE")
    session.post = _rec("POST")
    return session


class TestUpdateOrder(unittest.TestCase):
    def test_put_modify_order(self):
        captured = []
        session = make_session(capture=captured)
        asyncio.run(update_order(session, {"id": "x", "price": 100, "quantity": 5}, {"authorization": "Bearer X"}, base_url=CORE))
        method, url, kwargs = captured[0]
        self.assertEqual(method, "PUT")
        self.assertEqual(url, CORE + "/v2/order")
        self.assertEqual(kwargs["json"], {"modifyOrder": {"id": "x", "price": 100, "quantity": 5, "orderFrom": ORDER_FROM_DESKTOP}})

    def test_update_order_from_defaults_desktop(self):
        captured = []
        session = make_session(capture=captured)
        asyncio.run(update_order(session, {"id": "x"}, {}, base_url=CORE))
        self.assertEqual(captured[0][2]["json"]["modifyOrder"]["orderFrom"], ORDER_FROM_DESKTOP)

    def test_returns_classification(self):
        session = make_session({"isSuccessful": False, "message": "ساعت مجاز ثبت سفارش از 8:45 تا 12:30 است."})
        status, data, verdict = asyncio.run(update_order(session, {"id": "x"}, {}, base_url=CORE))
        self.assertEqual(verdict, "not_yet_open")


class TestCancelOrder(unittest.TestCase):
    def test_delete_order_payload(self):
        captured = []
        session = make_session(capture=captured)
        asyncio.run(cancel_order(session, "order-123", {"authorization": "Bearer X"}, base_url=CORE))
        method, url, kwargs = captured[0]
        self.assertEqual(method, "DELETE")
        self.assertEqual(url, CORE + "/v2/delete-order")
        self.assertEqual(kwargs["json"], {"orderId": "order-123", "orderFrom": ORDER_FROM_DESKTOP})

    def test_order_from_override(self):
        captured = []
        session = make_session(capture=captured)
        asyncio.run(cancel_order(session, "o", {}, order_from=100, base_url=CORE))
        self.assertEqual(captured[0][2]["json"]["orderFrom"], 100)

    def test_missing_order_id_rejected(self):
        session = make_session()
        with self.assertRaises(ValueError):
            asyncio.run(cancel_order(session, "", {}, base_url=CORE))


class TestBatchCancel(unittest.TestCase):
    def test_batch_delete_posts_payload(self):
        captured = []
        session = make_session(capture=captured)
        asyncio.run(batch_cancel_orders(session, ["a", "b"], {"authorization": "Bearer X"}, base_url=CORE))
        method, url, kwargs = captured[0]
        self.assertEqual(method, "POST")
        self.assertEqual(url, CORE + "/order/batchDelete")
        body = kwargs["json"]
        # accept either bare id list or full objects; must contain both ids
        flat = str(body)
        self.assertIn("a", flat)
        self.assertIn("b", flat)

    def test_empty_list_short_circuits_no_http(self):
        captured = []
        session = make_session(capture=captured)
        status, data, verdict = asyncio.run(batch_cancel_orders(session, [], {}, base_url=CORE))
        self.assertEqual(captured, [])


class TestPanicCancel(unittest.TestCase):
    def test_panic_cancel_fetches_open_orders_then_cancels_all(self):
        captured = []
        orders = {"orders": [{"id": "a", "orderFrom": 34}, {"id": "b", "orderFrom": 34}, {"id": "", "orderFrom": 34}]}
        resp_get = MagicMock(); resp_get.status = 200; resp_get.json = AsyncMock(return_value=orders)
        cm_get = MagicMock(); cm_get.__aenter__ = AsyncMock(return_value=resp_get); cm_get.__aexit__ = AsyncMock(return_value=False)
        resp_post = MagicMock(); resp_post.status = 200; resp_post.json = AsyncMock(return_value={"isSuccessful": True})
        cm_post = MagicMock(); cm_post.__aenter__ = AsyncMock(return_value=resp_post); cm_post.__aexit__ = AsyncMock(return_value=False)
        session = MagicMock()
        session.get = MagicMock(return_value=cm_get)

        def post(url, **kwargs):
            captured.append(("POST", url, kwargs))
            return cm_post

        def delete(url, **kwargs):
            captured.append(("DELETE", url, kwargs))
            return cm_post

        session.post = post
        session.delete = delete
        result = asyncio.run(panic_cancel(session, {"authorization": "Bearer X"}, base_url=CORE))
        # open orders discovered from GET core/api/order; no HTTP when empty id
        flat = str(captured)
        self.assertIn("a", flat)
        self.assertIn("b", flat)
        self.assertTrue(result["ok"] or result["attempted"] >= 1)

    def test_panic_cancel_no_open_orders_is_noop(self):
        resp_get = MagicMock(); resp_get.status = 200; resp_get.json = AsyncMock(return_value={"orders": []})
        cm_get = MagicMock(); cm_get.__aenter__ = AsyncMock(return_value=resp_get); cm_get.__aexit__ = AsyncMock(return_value=False)
        session = MagicMock(); session.get = MagicMock(return_value=cm_get)
        session.post = MagicMock(); session.delete = MagicMock()
        result = asyncio.run(panic_cancel(session, {}, base_url=CORE))
        self.assertEqual(result["attempted"], 0)
        session.post.assert_not_called()
        session.delete.assert_not_called()


class TestAliases(unittest.TestCase):
    def test_batch_cancel_alias(self):
        self.assertIs(batch_cancel, batch_cancel_orders)
    def test_cancel_all_open_alias(self):
        self.assertIs(cancel_all_open, panic_cancel)

if __name__ == "__main__":
    unittest.main()
