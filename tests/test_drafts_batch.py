"""F2: draft staging + atomic batch order placement (POST core/api/order/batchCreate)."""
import asyncio
import unittest
from unittest.mock import AsyncMock, MagicMock

from broker.drafts import (
    DRAFT_ORDER_MODEL_TYPE,
    batch_delete_drafts,
    MAX_DRAFTS_COUNT,
    batch_create_orders,
    create_draft,
    delete_draft,
    list_drafts,
    update_draft,
)

MTS = "https://api-mts.orbis.easytrader.ir"
EASY = MTS + "/easy/api"
CORE = MTS + "/core/api"

ORDER = {
    "price": 266_704, "quantity": 2500, "side": 0, "validityType": 0,
    "symbolIsin": "IRO5MYKT0001", "symbolName": "مایکت",
}


def make_session(payload=None, status=200, capture=None):
    resp = MagicMock()
    resp.status = status
    resp.json = AsyncMock(return_value=payload if payload is not None else {})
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

    session.get = _rec("GET")
    session.post = _rec("POST")
    session.put = _rec("PUT")
    session.delete = _rec("DELETE")
    return session


class TestConstants(unittest.TestCase):
    def test_max_drafts_count_50(self):
        self.assertEqual(MAX_DRAFTS_COUNT, 50)

    def test_draft_order_model_type_2(self):
        self.assertEqual(DRAFT_ORDER_MODEL_TYPE, 2)


class TestDrafts(unittest.TestCase):
    def test_create_draft_shape(self):
        captured = []
        session = make_session({"id": "d1"}, capture=captured)
        status, data = asyncio.run(create_draft(session, ORDER, {"authorization": "Bearer X"}, easy_url=EASY))
        method, url, kwargs = captured[0]
        self.assertEqual(method, "POST")
        self.assertEqual(url, EASY + "/draft")
        body = kwargs["json"]["draft"]
        self.assertEqual(body["orderModelType"], DRAFT_ORDER_MODEL_TYPE)
        self.assertEqual(body["price"], 266_704)
        self.assertEqual(body["symbolIsin"], "IRO5MYKT0001")

    def test_create_draft_success_requires_id(self):
        session = make_session({"id": "d1"})
        status, data = asyncio.run(create_draft(session, ORDER, {}, easy_url=EASY))
        self.assertTrue(data.get("id"))

    def test_update_draft_put(self):
        captured = []
        session = make_session({"id": "d1"}, capture=captured)
        asyncio.run(update_draft(session, dict(ORDER, id="d1"), {}, easy_url=EASY))
        self.assertEqual(captured[0][0], "PUT")
        self.assertEqual(captured[0][1], EASY + "/draft")

    def test_delete_draft(self):
        captured = []
        session = make_session({}, capture=captured)
        asyncio.run(delete_draft(session, "d1", {}, easy_url=EASY))
        self.assertEqual(captured[0][0], "DELETE")
        self.assertEqual(captured[0][1], EASY + "/draft/d1")

    def test_list_drafts(self):
        session = make_session([{"id": "d1"}, {"id": "d2"}])
        drafts = asyncio.run(list_drafts(session, {}, easy_url=EASY))
        self.assertEqual(len(drafts), 2)


class TestBatchCreate(unittest.TestCase):
    def test_payload_shape(self):
        captured = []
        session = make_session([{"isSuccessful": True}], capture=captured)
        asyncio.run(
            batch_create_orders(session, ["d1", "d2"], {"authorization": "Bearer X"}, core_url=CORE)
        )
        method, url, kwargs = captured[0]
        self.assertEqual(method, "POST")
        self.assertEqual(url, CORE + "/order/batchCreate")
        body = kwargs["json"]
        self.assertEqual(body["draftIds"], ["d1", "d2"])
        self.assertEqual(body["removeDraftAfterCreate"], True)
        self.assertEqual(body["orderFrom"], 34)

    def test_remove_draft_after_create_false(self):
        captured = []
        session = make_session([], capture=captured)
        asyncio.run(batch_create_orders(session, ["d1"], {}, remove_draft_after_create=False, core_url=CORE))
        self.assertFalse(captured[0][2]["json"]["removeDraftAfterCreate"])

    def test_order_from_override(self):
        captured = []
        session = make_session([], capture=captured)
        asyncio.run(batch_create_orders(session, ["d1"], {}, order_from=111, core_url=CORE))
        self.assertEqual(captured[0][2]["json"]["orderFrom"], 111)

    def test_empty_draft_ids_no_http(self):
        captured = []
        session = make_session(capture=captured)
        result = asyncio.run(batch_create_orders(session, [], {}, core_url=CORE))
        self.assertEqual(captured, [])
        self.assertEqual(result[2], "unknown")

    def test_over_max_drafts_rejected(self):
        session = make_session()
        with self.assertRaises(ValueError):
            asyncio.run(batch_create_orders(session, [f"d{i}" for i in range(MAX_DRAFTS_COUNT + 1)], {}, core_url=CORE))

    def test_per_order_results_returned(self):
        results = [{"isSuccessful": True, "id": "o1"}, {"isSuccessful": False, "message": "x"}]
        session = make_session(results)
        status, data, verdict = asyncio.run(batch_create_orders(session, ["d1", "d2"], {}, core_url=CORE))
        self.assertEqual(data, results)
        self.assertEqual(status, 200)

    def test_network_error_classified(self):
        session = make_session()
        session.post = MagicMock(side_effect=asyncio.TimeoutError("timeout"))
        status, data, verdict = asyncio.run(batch_create_orders(session, ["d1"], {}, core_url=CORE))
        self.assertIsNone(status)
        self.assertEqual(verdict, "network_error")


class TestBatchDeleteDrafts(unittest.TestCase):
    def test_batch_delete_drafts(self):
        captured = []
        session = make_session({}, capture=captured)
        asyncio.run(batch_delete_drafts(session, ["d1", "d2"], {}, easy_url=EASY))
        method, url, kwargs = captured[0]
        self.assertEqual(method, "DELETE")
        self.assertEqual(url, EASY + "/draft/batch")
        self.assertEqual(kwargs["json"], {"draftIds": ["d1", "d2"]})

if __name__ == "__main__":
    unittest.main()
