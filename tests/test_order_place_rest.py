"""Q2: REST order-place query (GET ms/api/MarketSheet/order-place, order-id header CSV)."""
import asyncio
import unittest
from unittest.mock import AsyncMock, MagicMock

from broker.orders import get_order_places

MS = "https://api-mts.orbis.easytrader.ir/ms/api"


def make_session(payload, status=200, capture=None):
    resp = MagicMock()
    resp.status = status
    resp.json = AsyncMock(return_value=payload)
    resp.text = AsyncMock(return_value=str(payload))
    cm = MagicMock()
    cm.__aenter__ = AsyncMock(return_value=resp)
    cm.__aexit__ = AsyncMock(return_value=False)
    session = MagicMock()

    def get(url, **kwargs):
        if capture is not None:
            capture.append((url, kwargs))
        return cm

    session.get = get
    return session


ORDER_PLACE = {
    "orderId": "o1", "symbolIsin": "IRO1X", "symbolName": "X",
    "hon": 3, "createDateTime": "2026-11-28T09:00:00", "side": 0, "price": 100, "quantity": 5,
}


class TestGetOrderPlaces(unittest.TestCase):
    def test_request_shape_csv_header(self):
        captured = []
        session = make_session({"orderPlaces": [ORDER_PLACE]}, capture=captured)
        asyncio.run(get_order_places(session, ["o1", "o2"], {"authorization": "Bearer X"}, ms_url=MS))
        url, kwargs = captured[0]
        self.assertIn(MS + "/MarketSheet/order-place", url)
        self.assertIn("actionType=get", url)
        self.assertEqual(kwargs["headers"]["order-id"], "o1,o2")
        self.assertEqual(kwargs["headers"]["authorization"], "Bearer X")

    def test_action_type_push(self):
        captured = []
        session = make_session({"orderPlaces": []}, capture=captured)
        asyncio.run(get_order_places(session, ["o1"], {}, action_type="push", ms_url=MS))
        self.assertIn("actionType=push", captured[0][0])

    def test_response_orderplaces_mapped(self):
        session = make_session({"orderPlaces": [ORDER_PLACE]})
        places = asyncio.run(get_order_places(session, ["o1"], {}, ms_url=MS))
        self.assertEqual(len(places), 1)
        self.assertEqual(places[0]["orderId"], "o1")

    def test_empty_ids_short_circuit(self):
        captured = []
        session = make_session({}, capture=captured)
        places = asyncio.run(get_order_places(session, [], {}, ms_url=MS))
        self.assertEqual(places, [])
        self.assertEqual(captured, [])

    def test_404_invalid_order_returns_empty(self):
        session = make_session({"title": "...", "detail": "Invalid OrderId! - cust - test"}, status=404)
        places = asyncio.run(get_order_places(session, ["test"], {}, ms_url=MS))
        self.assertEqual(places, [])

    def test_non_200_returns_empty(self):
        session = make_session({}, status=500)
        places = asyncio.run(get_order_places(session, ["o1"], {}, ms_url=MS))
        self.assertEqual(places, [])

    def test_missing_orderplaces_key_returns_empty(self):
        session = make_session({})
        self.assertEqual(asyncio.run(get_order_places(session, ["o1"], {}, ms_url=MS)), [])

    def test_falsy_ids_filtered(self):
        captured = []
        session = make_session({"orderPlaces": []}, capture=captured)
        asyncio.run(get_order_places(session, ["o1", "", None], {}, ms_url=MS))
        self.assertEqual(captured[0][1]["headers"]["order-id"], "o1")


if __name__ == "__main__":
    unittest.main()
