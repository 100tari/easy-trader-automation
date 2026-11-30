import unittest

from tools.simulated_broker import SimulatedBroker


def order(price=100):
    return {"order": {"symbolIsin": "SIM", "quantity": 1, "price": price}}


class TestSimulatedBroker(unittest.TestCase):
    def setUp(self):
        self.now = 0.0
        self.broker = SimulatedBroker(
            open_after=2, session_after=1, clock=lambda: self.now,
        )

    def attempt(self, at, price=100):
        self.now = at
        status, data = self.broker.submit(order(price))
        self.assertEqual(status, 200)
        return data

    def test_spacing_can_reject_before_open_and_failed_admission_counts(self):
        first = self.attempt(0)
        self.assertFalse(first["isSuccessful"])
        self.assertEqual(first["omsError"][0]["code"], 8701)
        too_close = self.attempt(0.1)
        self.assertEqual(too_close["omsError"][0]["code"], 13021)
        closed = self.attempt(1.0)
        self.assertEqual(closed["omsError"][0]["code"], 11000)
        self.assertEqual(self.attempt(1.25)["omsError"][0]["code"], 13021)
        first_ack = self.attempt(2.0)
        self.assertTrue(first_ack["isSuccessful"])
        self.assertEqual(first_ack["id"], "sim-order-1")
        self.assertEqual(self.attempt(2.4)["id"], "sim-order-2")

    def test_invalid_price_returns_a_rejected_verdict_with_tracking_id(self):
        rejected = self.attempt(2.0, price=200)
        self.assertFalse(rejected["isSuccessful"])
        self.assertEqual(rejected["omsError"][0]["code"], 7003)
        self.assertTrue(rejected["id"].startswith("sim-request-"))

    def test_malformed_request_does_not_consume_order_admission(self):
        self.now = 2.0
        status, body = self.broker.submit({"order": {"quantity": True}})
        self.assertEqual(status, 400)
        self.assertFalse(body["isSuccessful"])
        self.assertTrue(self.attempt(2.0)["isSuccessful"])
