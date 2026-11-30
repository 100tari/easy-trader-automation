import asyncio
import time
import unittest

from broker.orders import NOT_YET_OPEN_MARKERS
from race_to_open.config import RunConfig
from race_to_open.runner import run_open_window


class _FakeResponse:
    status = 200

    def __init__(self, body):
        self._body = body

    async def json(self):
        return self._body

    async def text(self):
        return str(self._body)


class _FakePost:
    def __init__(self, session):
        self._session = session

    async def __aenter__(self):
        s = self._session
        s.sent += 1
        s.in_flight += 1
        s.max_in_flight = max(s.max_in_flight, s.in_flight)
        await asyncio.sleep(s.rtt)
        s.in_flight -= 1
        if s.open_event.is_set():
            s.accepted += 1
            return _FakeResponse({"isSuccessful": True, "id": f"o{s.accepted}", "message": "", "omsError": None})
        return _FakeResponse({
            "isSuccessful": False, "id": "", "omsError": None,
            "message": NOT_YET_OPEN_MARKERS[0],
        })

    async def __aexit__(self, *exc):
        return False


class _FakeSession:
    """Broker that accepts every order once open_event is set, with fixed RTT."""

    def __init__(self, rtt, open_event):
        self.rtt = rtt
        self.open_event = open_event
        self.sent = self.accepted = self.in_flight = self.max_in_flight = 0

    def post(self, *a, **kw):
        return _FakePost(self)


class TestOrderCapHolds(unittest.TestCase):
    def setUp(self):
        self.cfg = RunConfig(
            order_cap=2,
            base_rate_per_sec=100.0,
            peak_rate_per_sec=100.0,
            tail_min_seconds=1.0,
        )

    def test_cap_not_exceeded_with_high_rtt(self):
        # Even with a high requested rate, the next request waits for the verdict.
        async def go():
            open_event = asyncio.Event()
            open_event.set()
            session = _FakeSession(0.2, open_event)
            orders = [{"price": 10, "quantity": 1, "side": 0, "symbolIsin": "X", "symbolName": "Y"}]
            now = time.time()
            sent, accepted = await run_open_window(
                session, now, now, orders, [{}], config=self.cfg, log_fn=lambda *a, **kw: None
            )
            return session, sent, accepted

        session, sent, accepted = asyncio.run(go())
        self.assertEqual(accepted, [2])
        self.assertEqual(session.accepted, 2)
        self.assertEqual(session.max_in_flight, 1)

    def test_definitive_group_rejection_does_not_count_toward_order_cap(self):
        # The symbol can stay closed beyond the configured target.
        async def go():
            open_event = asyncio.Event()
            session = _FakeSession(0.02, open_event)
            orders = [{"price": 10, "quantity": 1, "side": 0, "symbolIsin": "X", "symbolName": "Y"}]
            now = time.time()
            task = asyncio.create_task(
                run_open_window(
                    session, now, now + 0.05, orders, [{}], config=self.cfg, log_fn=lambda *a, **kw: None
                )
            )
            await asyncio.sleep(0.2)
            open_event.set()
            sent, accepted = await task
            return session, sent, accepted

        session, sent, accepted = asyncio.run(go())
        self.assertEqual(accepted, [2])
        self.assertEqual(session.sent, 3)

    def test_cap_not_exceeded_with_overlapping_in_flight_sends(self):
        # T1.2: When RTT > min_dispatch_gap, multiple orders are in-flight concurrently,
        # but in_flight counts against order_cap so total sent never exceeds order_cap.
        async def go():
            open_event = asyncio.Event()
            open_event.set()
            # RTT of 0.8s with gap of 0.35s allows overlapping in-flight sends
            session = _FakeSession(0.8, open_event)
            orders = [{"price": 10, "quantity": 1, "side": 0, "symbolIsin": "X", "symbolName": "Y"}]
            now = time.time()
            sent, accepted = await run_open_window(
                session, now, now, orders, [{}], config=self.cfg, log_fn=lambda *a, **kw: None
            )
            return session, sent, accepted

        session, sent, accepted = asyncio.run(go())
        self.assertEqual(accepted, [2])
        self.assertEqual(session.accepted, 2)
        self.assertEqual(session.sent, 2)
        self.assertGreaterEqual(session.max_in_flight, 2)


if __name__ == "__main__":
    unittest.main()
