import unittest
from datetime import datetime

from queue_watch.engine import Event, WatchEngine, WatchState
from queue_watch.models import Limits, Side
from queue_watch.signals import SignalConfig
from queue_watch.synthetic import collapse_series, make_book

LIMITS = Limits(1389.0, 1444.0, "A")
DAY = datetime(2026, 11, 15, 9, 0, 0).timestamp()  # local 09:00, inside session


def _cfg(**kw):
    base = dict(drop_from_peak_pct=50, confirm_polls=2)
    base.update(kw)
    return SignalConfig(**base)


def _engine(cfg=None, **kw):
    return WatchEngine("w1", Side.BUY, cfg or _cfg(), **kw)


def _run(engine, books, limits=LIMITS, start=DAY, step_s=1.0):
    """Feed books at now = start + i*step_s; return events per step."""
    return [engine.step(start + i * step_s, b, limits)
            for i, b in enumerate(books)]


def _kinds(events):
    return [e.kind for e in events]


class EngineTests(unittest.TestCase):
    def test_queue_enters_armed_state(self):
        eng = _engine()
        self.assertIs(eng.state, WatchState.WAITING)
        books = collapse_series(LIMITS, DAY, [1_000_000])
        events = _run(eng, books)
        self.assertEqual(events, [[]])
        self.assertIs(eng.state, WatchState.ARMED_ON_QUEUE)

    def test_queue_formed_event_only_when_notify_on_form(self):
        books = collapse_series(LIMITS, DAY, [1_000_000])
        events = _run(_engine(notify_on_form=True), books)
        self.assertEqual(_kinds(events[0]), ["queue_formed"])
        self.assertIsInstance(events[0][0], Event)
        # armed again later does not repeat
        eng = _engine(notify_on_form=True)
        books = collapse_series(LIMITS, DAY, [1_000_000, 900_000])
        events = _run(eng, books)
        self.assertEqual(_kinds(events[1]), [])

    def test_min_queue_keeps_waiting(self):
        eng = _engine(_cfg(min_queue_shares=10_000))
        events = _run(eng, collapse_series(LIMITS, DAY, [5_000]))
        self.assertEqual(events, [[]])
        self.assertIs(eng.state, WatchState.WAITING)

    def test_volume_collapse_fires_on_second_confirming_step(self):
        eng = _engine()
        books = collapse_series(LIMITS, DAY, [1_000_000, 400_000, 350_000])
        events = _run(eng, books)
        self.assertEqual(events[0], [])
        self.assertEqual(events[1], [])
        self.assertEqual(_kinds(events[2]), ["fired"])
        data = events[2][0].data
        self.assertIn("drop_from_peak", data["reasons"])
        self.assertIs(data["trade_allowed"], True)
        self.assertIsNone(data["block_reason"])
        self.assertEqual(data["metrics"]["volume"], 350_000)
        self.assertIs(eng.state, WatchState.FIRED)

    def test_single_dip_resets_confirmation(self):
        eng = _engine()
        books = collapse_series(
            LIMITS, DAY, [1_000_000, 400_000, 900_000, 400_000])
        events = _run(eng, books)
        self.assertEqual(events, [[], [], [], []])
        self.assertIs(eng.state, WatchState.ARMED_ON_QUEUE)

    def test_queue_broken_fires_on_first_step(self):
        eng = _engine()
        books = collapse_series(
            LIMITS, DAY, [1_000_000, 900_000], end_broken=True)
        self.assertEqual(len(books), 3)
        events = _run(eng, books)
        self.assertEqual(events[0], [])
        self.assertEqual(events[1], [])
        self.assertEqual(_kinds(events[2]), ["fired"])
        data = events[2][0].data
        self.assertEqual(data["reasons"], ["queue_broken"])
        self.assertEqual(data["metrics"]["volume"], 900_000)
        self.assertIs(data["trade_allowed"], True)

    def test_fired_is_latched_until_rearm(self):
        eng = _engine()
        books = collapse_series(LIMITS, DAY, [1_000_000, 400_000, 350_000])
        _run(eng, books)
        self.assertIs(eng.state, WatchState.FIRED)
        more = collapse_series(LIMITS, DAY + 10, [300_000, 200_000, 100_000])
        events = _run(eng, more, start=DAY + 10)
        self.assertEqual(events, [[], [], []])
        self.assertIs(eng.state, WatchState.FIRED)
        eng.rearm()
        self.assertIs(eng.state, WatchState.WAITING)

    def test_rearm_resets_peak(self):
        eng = _engine()
        _run(eng, collapse_series(LIMITS, DAY, [1_000_000, 400_000, 350_000]))
        eng.rearm()
        # fresh peak is 300_000; 200_000 is only a 33% drop, so no fire
        books = collapse_series(LIMITS, DAY + 20, [300_000, 200_000, 200_000])
        events = _run(eng, books, start=DAY + 20)
        self.assertEqual(events, [[], [], []])
        self.assertIs(eng.state, WatchState.ARMED_ON_QUEUE)

    def test_stale_book_blocks_trade_but_still_fires(self):
        eng = _engine(max_poll_age_s=3.0)
        events = []
        vols = [1_000_000, 400_000, 350_000]
        for i, b in enumerate(collapse_series(LIMITS, DAY, vols)):
            now = DAY + i
            old = make_book(now - 10, bid=(1444.0, b.bids[0].qty, 50))
            events.append(eng.step(now, old, LIMITS))
        self.assertEqual(_kinds(events[2]), ["fired"])
        data = events[2][0].data
        self.assertIs(data["trade_allowed"], False)
        self.assertEqual(data["block_reason"], "stale")

    def test_unknown_state_alarms_but_blocks_trade(self):
        eng = _engine()
        zz = Limits(1389.0, 1444.0, "ZZ")
        books = collapse_series(zz, DAY, [1_000_000, 400_000, 350_000])
        events = _run(eng, books, limits=zz)
        self.assertEqual(_kinds(events[0]), ["state_unknown"])
        self.assertEqual(events[0][0].data["state"], "ZZ")
        self.assertEqual(events[1], [])  # only one alarm per code
        self.assertEqual(_kinds(events[2]), ["fired"])
        data = events[2][0].data
        self.assertIs(data["trade_allowed"], False)
        self.assertEqual(data["block_reason"], "state:ZZ")

    def test_known_non_trading_state_is_skipped(self):
        eng = _engine()
        ag = Limits(1389.0, 1444.0, "AG")
        events = _run(eng, collapse_series(ag, DAY, [1_000_000, 100_000]),
                      limits=ag)
        self.assertEqual(events, [[], []])
        self.assertIs(eng.state, WatchState.WAITING)

    def test_outside_session_is_skipped(self):
        eng = _engine()
        early = datetime(2026, 11, 15, 7, 0, 0).timestamp()
        late = datetime(2026, 11, 15, 13, 0, 0).timestamp()
        for t in (early, late):
            events = _run(eng, collapse_series(LIMITS, t, [1_000_000]),
                          start=t)
            self.assertEqual(events, [[]])
            self.assertIs(eng.state, WatchState.WAITING)

    def test_session_bounds_are_inclusive(self):
        for hhmmss in ("08:45:00", "12:30:00"):
            h, m, s = map(int, hhmmss.split(":"))
            t = datetime(2026, 11, 15, h, m, s).timestamp()
            eng = _engine()
            _run(eng, collapse_series(LIMITS, t, [1_000_000]), start=t)
            self.assertIs(eng.state, WatchState.ARMED_ON_QUEUE, hhmmss)

    def test_wrong_side_queue_ignored(self):
        eng = _engine()
        books = collapse_series(
            LIMITS, DAY, [1_000_000, 100_000], side=Side.SELL)
        events = _run(eng, books)
        self.assertEqual(events, [[], []])
        self.assertIs(eng.state, WatchState.WAITING)

    def test_feed_failure_emits_stale_once_then_recovered(self):
        eng = _engine(max_poll_age_s=3.0)
        good = make_book(DAY, bid=(1444.0, 1_000_000, 50))
        self.assertEqual(eng.step(DAY, good, LIMITS), [])
        self.assertEqual(eng.step(DAY + 1, None, LIMITS), [])
        self.assertEqual(eng.step(DAY + 3, None, LIMITS), [])  # exactly 2s
        self.assertEqual(eng.step(DAY + 4, None, LIMITS), [])  # 3s, not over
        self.assertEqual(_kinds(eng.step(DAY + 5, None, LIMITS)), ["stale"])
        self.assertEqual(eng.step(DAY + 6, None, LIMITS), [])
        good2 = make_book(DAY + 7, bid=(1444.0, 900_000, 50))
        self.assertEqual(_kinds(eng.step(DAY + 7, good2, LIMITS)),
                         ["recovered"])
        self.assertEqual(eng.step(DAY + 8, good2, LIMITS), [])

    def test_missing_limits_is_feed_failure(self):
        eng = _engine(max_poll_age_s=3.0)
        good = make_book(DAY, bid=(1444.0, 1_000_000, 50))
        eng.step(DAY, good, LIMITS)
        self.assertEqual(eng.step(DAY + 1, good, None), [])
        self.assertEqual(_kinds(eng.step(DAY + 5, good, None)), ["stale"])
        self.assertEqual(_kinds(eng.step(DAY + 6, good, LIMITS)),
                         ["recovered"])

    def test_short_failure_does_not_emit_recovered(self):
        eng = _engine(max_poll_age_s=3.0)
        good = make_book(DAY, bid=(1444.0, 1_000_000, 50))
        eng.step(DAY, good, LIMITS)
        eng.step(DAY + 1, None, LIMITS)
        self.assertEqual(eng.step(DAY + 2, good, LIMITS), [])

    def test_unhealthy_step_does_not_evaluate_or_fire(self):
        eng = _engine()
        _run(eng, collapse_series(LIMITS, DAY, [1_000_000, 400_000]))
        self.assertEqual(eng.step(DAY + 2, None, LIMITS), [])
        self.assertIs(eng.state, WatchState.ARMED_ON_QUEUE)
        # the failed step must not count as a confirming breach
        b = make_book(DAY + 3, bid=(1444.0, 350_000, 50))
        self.assertEqual(eng.step(DAY + 3, b, LIMITS), [])

    def test_non_trading_step_resets_confirmation(self):
        eng = _engine()
        books = collapse_series(LIMITS, DAY, [1_000_000, 400_000])
        _run(eng, books)
        ag = Limits(1389.0, 1444.0, "AG")
        self.assertEqual(eng.step(DAY + 2, books[1], ag), [])
        b = make_book(DAY + 3, bid=(1444.0, 350_000, 50))
        self.assertEqual(eng.step(DAY + 3, b, LIMITS), [])

    def test_confirm_polls_one_fires_immediately(self):
        eng = _engine(_cfg(confirm_polls=1))
        events = _run(eng, collapse_series(LIMITS, DAY, [1_000_000, 400_000]))
        self.assertEqual(_kinds(events[1]), ["fired"])

    def test_sell_side_watch(self):
        eng = WatchEngine("w2", Side.SELL, _cfg())
        books = collapse_series(
            LIMITS, DAY, [1_000_000, 400_000, 350_000], side=Side.SELL)
        events = _run(eng, books)
        self.assertEqual(_kinds(events[2]), ["fired"])

    def test_invalid_session_rejected(self):
        with self.assertRaises(ValueError):
            _engine(session_start="nope")
        with self.assertRaises(ValueError):
            _engine(session_start="12:00:00", session_end="09:00:00")


class SyntheticTests(unittest.TestCase):
    def test_make_book_drops_missing_sides(self):
        b = make_book(5.0, bid=(1444.0, 10, 2))
        self.assertEqual(b.ts, 5.0)
        self.assertEqual(len(b.bids), 1)
        self.assertEqual(b.asks, ())
        self.assertEqual((b.bids[0].price, b.bids[0].qty, b.bids[0].orders),
                         (1444.0, 10, 2))

    def test_collapse_series_shape(self):
        books = collapse_series(LIMITS, 100.0, [3, 2, 1], orders=7,
                                step_s=2.0, end_broken=True)
        self.assertEqual([b.ts for b in books], [100.0, 102.0, 104.0, 106.0])
        self.assertEqual([b.bids[0].qty for b in books[:3]], [3, 2, 1])
        self.assertTrue(all(b.bids[0].price == 1444.0 for b in books[:3]))
        self.assertNotEqual(books[3].bids[0].price, 1444.0)


if __name__ == "__main__":
    unittest.main()
