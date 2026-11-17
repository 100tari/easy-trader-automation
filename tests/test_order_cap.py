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
            order_cap=8,
            base_rate_per_sec=100.0,
            peak_rate_per_sec=100.0,
            tail_min_seconds=1.0,
        )

    def test_cap_not_exceeded_with_high_rtt(self):
        # 200 ms RTT x 100 req/s would have put ~20 requests in flight before
        # the first response; the old code accepted 21-30 against a cap of 8.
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
        self.assertEqual(accepted, [8])
        self.assertEqual(session.accepted, 8)
        self.assertLessEqual(session.max_in_flight, 8)

    def test_not_yet_open_probes_free_slots(self):
        # Rejections release their in-flight slot, so probing before the open
        # keeps going instead of stalling at the cap.
        async def go():
            open_event = asyncio.Event()
            session = _FakeSession(0.02, open_event)
            orders = [{"price": 10, "quantity": 1, "side": 0, "symbolIsin": "X", "symbolName": "Y"}]
            now = time.time()
            task = asyncio.create_task(
                run_open_window(
                    session, now, now + 0.5, orders, [{}], config=self.cfg, log_fn=lambda *a, **kw: None
                )
            )
            await asyncio.sleep(0.4)
            open_event.set()
            sent, accepted = await task
            return session, sent, accepted

        session, sent, accepted = asyncio.run(go())
        self.assertEqual(accepted, [8])
        self.assertGreater(session.sent, 8)  # kept probing while closed


if __name__ == "__main__":
    unittest.main()
