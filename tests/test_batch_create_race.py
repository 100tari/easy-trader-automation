"""F2 wiring: race_to_open --batch-create fast path."""
import asyncio
import unittest
from unittest.mock import AsyncMock, MagicMock

from race_to_open.config import RunConfig
from race_to_open.runner import run_open_window_batch_create

CORE = "https://api-mts.orbis.easytrader.ir/core/api"
ORDER = {"price": 100, "quantity": 1, "side": 0, "validityType": 0, "symbolIsin": "I", "symbolName": "X"}


def make_session(capture):
    resp = MagicMock(); resp.status = 200; resp.json = AsyncMock(return_value={"id": "d"})
    cm = MagicMock(); cm.__aenter__ = AsyncMock(return_value=resp); cm.__aexit__ = AsyncMock(return_value=False)
    session = MagicMock()

    def post(url, **kwargs):
        capture.append((url, kwargs))
        r = MagicMock(); r.status = 200
        if url.endswith("/draft"):
            r.json = AsyncMock(return_value={"id": "draft-" + str(len(capture))})
        else:
            r.json = AsyncMock(return_value=[{"isSuccessful": True}])
        c = MagicMock(); c.__aenter__ = AsyncMock(return_value=r); c.__aexit__ = AsyncMock(return_value=False)
        return c

    session.post = post
    return session


class TestRunOpenWindowBatchCreate(unittest.TestCase):
    def test_stages_drafts_then_one_batch_per_account(self):
        captured = []
        session = make_session(captured)
        cfg = RunConfig(url=CORE + "/v2/order", order_cap=1)
        accepted, results = asyncio.run(
            run_open_window_batch_create(
                session, target_epoch=0.0, orders=[ORDER], headers_list=[{"authorization": "Bearer A"}, {"authorization": "Bearer B"}],
                config=cfg,
            )
        )
        draft_posts = [c for c in captured if c[0].endswith("/draft")]
        batch_posts = [c for c in captured if c[0].endswith("/order/batchCreate")]
        self.assertEqual(len(draft_posts), 2)      # one draft per order per account
        self.assertEqual(len(batch_posts), 2)      # ONE batch per account
        # batch fires AFTER all drafts staged
        first_batch_idx = next(i for i, c in enumerate(captured) if c[0].endswith("/order/batchCreate"))
        self.assertTrue(all(c[0].endswith("/draft") for c in captured[:first_batch_idx]))

    def test_mts_base_derived_from_order_url(self):
        captured = []
        session = make_session(captured)
        cfg = RunConfig(url=CORE + "/v2/order", order_cap=1)
        asyncio.run(run_open_window_batch_create(session, 0.0, [ORDER], [{"authorization": "Bearer A"}], config=cfg))
        urls = [c[0] for c in captured]
        self.assertTrue(any(u == CORE.replace("/core/api", "/easy/api/draft") for u in urls))
        self.assertTrue(any(u == CORE + "/order/batchCreate" for u in urls))


if __name__ == "__main__":
    unittest.main()
