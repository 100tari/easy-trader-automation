import asyncio
import unittest

from queue_watch.config import GlobalSettings, WatchSettings
from queue_watch.feed import FeedError
from queue_watch.models import Book, Level, Limits, WatchKey
from queue_watch.signals import SignalConfig
from queue_watch.watcher import Event, Watcher


class _FakeCompositeFeed:
    def __init__(self, books: dict, limits: dict):
        self.books = books
        self.limits_dict = limits
        self.last_source = "stream"
        self.stream_active = True
        self.rest_active = False
        self.book_calls = []
        self._concurrent_calls = 0
        self.max_concurrent_calls = 0

    def healthy(self):
        return True

    async def book(self, key: WatchKey) -> Book:
        self._concurrent_calls += 1
        self.max_concurrent_calls = max(self.max_concurrent_calls, self._concurrent_calls)
        self.book_calls.append(key)
        await asyncio.sleep(0.01)  # small yield to test concurrency
        self._concurrent_calls -= 1
        res = self.books.get(key.isin)
        if isinstance(res, Exception):
            raise res
        return res

    async def limits(self, key: WatchKey) -> Limits:
        res = self.limits_dict.get(key.isin)
        if isinstance(res, Exception):
            raise res
        return res


class _FakeRecorder:
    def __init__(self):
        self.records = []

    def record(self, symbol, book, queue, state, metrics, source):
        self.records.append({
            "symbol": symbol, "book": book, "queue": queue,
            "state": state, "metrics": metrics, "source": source,
        })


class TestWatcherCore(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        # 10:00:00 AM on today
        self.now = 1770000000.0  # we use a controlled clock
        # Limits: buy queue at 2049.0
        self.lim = Limits(1931.0, 2049.0, "A")
        self.book_queue = Book(self.now, (Level(2049.0, 1_000_000, 100),), ())
        self.book_collapsed = Book(self.now + 1, (Level(2049.0, 300_000, 30),), ())
        self.book_broken = Book(self.now + 2, (Level(2040.0, 100_000, 10),), (Level(2049.0, 50_000, 5),))

    def _make_watch(self, wid="w1", isin="ISIN1", ins="INS1", sym="SYM1", armed=True, side="buy"):
        return WatchSettings(
            id=wid, symbol=sym, isin=isin, ins_code=ins, queue_side=side, action="alarm",
            signals=SignalConfig(drop_from_peak_pct=50.0, confirm_polls=1),
            armed=armed,
        )

    async def test_cycle_fetches_books_concurrently(self):
        w1 = self._make_watch(wid="w1", isin="ISIN1", ins="INS1")
        w2 = self._make_watch(wid="w2", isin="ISIN2", ins="INS2")
        feed = _FakeCompositeFeed(
            books={"ISIN1": self.book_queue, "ISIN2": self.book_queue},
            limits={"ISIN1": self.lim, "ISIN2": self.lim},
        )
        events = []
        watcher = Watcher(GlobalSettings(session_start="00:00:00", session_end="23:59:59"),
                          [w1, w2], feed, on_event=events.append, clock=lambda: self.now)
        await watcher.cycle()
        # Both fetched concurrently
        self.assertGreaterEqual(feed.max_concurrent_calls, 2)
        self.assertEqual(len(feed.book_calls), 2)

    async def test_cycle_advances_engine_and_emits_state_changed(self):
        w1 = self._make_watch(wid="w1", isin="ISIN1", ins="INS1")
        feed = _FakeCompositeFeed(
            books={"ISIN1": self.book_queue},
            limits={"ISIN1": self.lim},
        )
        events = []
        watcher = Watcher(GlobalSettings(session_start="00:00:00", session_end="23:59:59"),
                          [w1], feed, on_event=events.append, clock=lambda: self.now)
        await watcher.cycle()

        state_events = [e for e in events if e.event == "state_changed"]
        self.assertEqual(len(state_events), 1)
        self.assertEqual(state_events[0].payload["from"], "waiting")
        self.assertEqual(state_events[0].payload["to"], "armed_on_queue")

    async def test_fired_emits_fired_and_alarm_and_disarms(self):
        w1 = self._make_watch(wid="w1", isin="ISIN1", ins="INS1")
        feed = _FakeCompositeFeed(
            books={"ISIN1": self.book_queue},
            limits={"ISIN1": self.lim},
        )
        events = []
        current_time = [self.now]
        watcher = Watcher(GlobalSettings(session_start="00:00:00", session_end="23:59:59"),
                          [w1], feed, on_event=events.append, clock=lambda: current_time[0])

        # Cycle 1: armed on queue
        await watcher.cycle()
        self.assertTrue(watcher.is_armed("w1"))

        # Cycle 2: broken queue -> fires!
        current_time[0] += 1.0
        feed.books["ISIN1"] = Book(current_time[0], (Level(2040.0, 100, 1),), ())
        await watcher.cycle()

        self.assertFalse(watcher.is_armed("w1"))
        fired_events = [e for e in events if e.event == "fired"]
        alarm_events = [e for e in events if e.event == "alarm"]
        self.assertEqual(len(fired_events), 1)
        self.assertEqual(len(alarm_events), 1)

    async def test_feed_error_marks_stale_after_max_poll_age(self):
        w1 = self._make_watch(wid="w1", isin="ISIN1", ins="INS1")
        feed = _FakeCompositeFeed(
            books={"ISIN1": FeedError("503 server error")},
            limits={"ISIN1": self.lim},
        )
        events = []
        current_time = [self.now]
        settings = GlobalSettings(max_poll_age_s=2.0, session_start="00:00:00", session_end="23:59:59")
        watcher = Watcher(settings, [w1], feed, on_event=events.append, clock=lambda: current_time[0])

        # t = 0: first error, no stale yet
        await watcher.cycle()
        self.assertEqual([e.event for e in events if e.event == "stale"], [])

        # t = 1.0: < 2.0s age, no stale yet
        current_time[0] += 1.0
        await watcher.cycle()
        self.assertEqual([e.event for e in events if e.event == "stale"], [])

        # t = 3.0: > 2.0s age -> stale event emitted!
        current_time[0] += 2.0
        await watcher.cycle()
        stales = [e for e in events if e.event == "stale"]
        self.assertEqual(len(stales), 1)

        # t = 4.0: still failing, but stale not emitted again (throttled once per episode)
        current_time[0] += 1.0
        await watcher.cycle()
        stales2 = [e for e in events if e.event == "stale"]
        self.assertEqual(len(stales2), 1)

    async def test_status_and_recorder_throttled_to_one_second(self):
        w1 = self._make_watch(wid="w1", isin="ISIN1", ins="INS1")
        feed = _FakeCompositeFeed(
            books={"ISIN1": self.book_queue},
            limits={"ISIN1": self.lim},
        )
        events = []
        rec = _FakeRecorder()
        current_time = [self.now]
        watcher = Watcher(GlobalSettings(session_start="00:00:00", session_end="23:59:59"),
                          [w1], feed, on_event=events.append, recorder=rec, clock=lambda: current_time[0])

        # Cycle 1: state changes from waiting to armed_on_queue -> emits status & records
        await watcher.cycle()
        status1 = [e for e in events if e.event == "status"]
        self.assertEqual(len(status1), 1)
        self.assertEqual(len(rec.records), 1)

        # Cycle 2: 0.25s later, same state, same source -> throttled, no new status or record
        current_time[0] += 0.25
        feed.books["ISIN1"] = Book(current_time[0], (Level(2049.0, 1_000_000, 100),), ())
        await watcher.cycle()
        status2 = [e for e in events if e.event == "status"]
        self.assertEqual(len(status2), 1)
        self.assertEqual(len(rec.records), 1)

        # Cycle 3: 1.1s later (> 1.0s) -> emits status & records
        current_time[0] += 0.85
        feed.books["ISIN1"] = Book(current_time[0], (Level(2049.0, 1_000_000, 100),), ())
        await watcher.cycle()
        status3 = [e for e in events if e.event == "status"]
        self.assertEqual(len(status3), 2)
        self.assertEqual(len(rec.records), 2)

    async def test_status_emits_immediately_on_state_change_or_source_change(self):
        w1 = self._make_watch(wid="w1", isin="ISIN1", ins="INS1")
        feed = _FakeCompositeFeed(
            books={"ISIN1": self.book_queue},
            limits={"ISIN1": self.lim},
        )
        events = []
        current_time = [self.now]
        watcher = Watcher(GlobalSettings(session_start="00:00:00", session_end="23:59:59"),
                          [w1], feed, on_event=events.append, clock=lambda: current_time[0])

        # Cycle 1 (state change): emits status
        await watcher.cycle()
        self.assertEqual(len([e for e in events if e.event == "status"]), 1)

        # Cycle 2 (0.1s later, source changed): emits status immediately
        current_time[0] += 0.1
        feed.last_source = "tsetmc"
        feed.books["ISIN1"] = Book(current_time[0], (Level(2049.0, 1_000_000, 100),), ())
        await watcher.cycle()
        self.assertEqual(len([e for e in events if e.event == "status"]), 2)

    async def test_run_stops_on_event(self):
        w1 = self._make_watch(wid="w1", isin="ISIN1", ins="INS1")
        feed = _FakeCompositeFeed(
            books={"ISIN1": self.book_queue},
            limits={"ISIN1": self.lim},
        )
        watcher = Watcher(GlobalSettings(step_interval_s=0.01, session_start="00:00:00", session_end="23:59:59"),
                          [w1], feed, on_event=lambda e: None, clock=lambda: self.now)
        stop_event = asyncio.Event()

        async def _stopper():
            await asyncio.sleep(0.05)
            stop_event.set()

        asyncio.create_task(_stopper())
        await watcher.run(stop_event)
        self.assertTrue(stop_event.is_set())

    async def test_cadence_uses_step_interval_on_stream_and_poll_interval_on_tsetmc(self):
        w1 = self._make_watch(wid="w1", isin="ISIN1", ins="INS1")
        feed = _FakeCompositeFeed(
            books={"ISIN1": self.book_queue},
            limits={"ISIN1": self.lim},
        )
        settings = GlobalSettings(step_interval_s=0.1, poll_interval_s=0.5)
        watcher = Watcher(settings, [w1], feed, on_event=lambda e: None)

        feed.stream_active = True
        self.assertEqual(watcher.current_interval(), 0.1)

        feed.stream_active = False
        self.assertEqual(watcher.current_interval(), 0.5)

    def test_event_to_json(self):
        ev = Event(100.0, "status", "w1", "خزامیا", {"state": "armed_on_queue"})
        s = ev.to_json()
        self.assertIn('"ts": 100.0', s)
        self.assertIn('"symbol": "خزامیا"', s)

    async def test_lazy_limits_caching_and_retry_on_failure(self):
        w1 = self._make_watch(wid="w1", isin="ISIN1", ins="INS1")
        # Limits raises initially
        feed = _FakeCompositeFeed(
            books={"ISIN1": self.book_queue},
            limits={"ISIN1": FeedError("limits down")},
        )
        watcher = Watcher(GlobalSettings(session_start="00:00:00", session_end="23:59:59"),
                          [w1], feed, on_event=lambda e: None, clock=lambda: self.now)

        # Cycle 1: limits fails, not cached
        await watcher.cycle()
        self.assertNotIn(WatchKey("ISIN1", "INS1"), watcher._limits_cache)

        # Cycle 2: limits succeeds, now cached
        feed.limits_dict["ISIN1"] = self.lim
        await watcher.cycle()
        self.assertIn(WatchKey("ISIN1", "INS1"), watcher._limits_cache)

        # Cycle 3: feed limits broken, but cache satisfies it
        feed.limits_dict["ISIN1"] = FeedError("limits down again")
        await watcher.cycle()
        self.assertEqual(watcher._limits_cache[WatchKey("ISIN1", "INS1")][0], self.lim)

    async def test_expired_limits_failure_blocks_fresh_collapse_until_recovery(self):
        watch = self._make_watch()
        feed = _FakeCompositeFeed(books={"ISIN1": self.book_queue}, limits={"ISIN1": self.lim})
        settings = GlobalSettings(max_poll_age_s=2.0, session_start="00:00:00", session_end="23:59:59")
        events = []
        watcher = Watcher(settings, [watch], feed, on_event=events.append, clock=lambda: self.now)
        await watcher.cycle()

        feed.limits_dict["ISIN1"] = FeedError("limits down")
        for _ in range(2):
            self.now += 3.0
            feed.books["ISIN1"] = Book(self.now, self.book_collapsed.bids, ())
            await watcher.cycle()
            self.assertTrue(watcher.is_armed(watch.id))
            self.assertNotIn("fired", [e.event for e in events])

        self.assertEqual([e.payload["error"] for e in events if e.event == "stale"], ["limits unavailable"])

        feed.limits_dict["ISIN1"] = self.lim
        self.now += 1.0
        feed.books["ISIN1"] = Book(self.now, self.book_queue.bids, ())
        await watcher.cycle()
        self.assertIn("recovered", [e.event for e in events])
        self.assertTrue(watcher.is_armed(watch.id))

        self.now += 1.0
        feed.books["ISIN1"] = Book(self.now, self.book_collapsed.bids, ())
        await watcher.cycle()
        self.assertEqual([e.event for e in events].count("fired"), 1)
        self.assertFalse(watcher.is_armed(watch.id))

    async def test_limits_expiring_during_book_fetch_do_not_trigger(self):
        watch = self._make_watch()
        feed = _FakeCompositeFeed(books={"ISIN1": self.book_queue}, limits={"ISIN1": self.lim})
        settings = GlobalSettings(max_poll_age_s=2.0, session_start="00:00:00", session_end="23:59:59")
        events = []
        watcher = Watcher(settings, [watch], feed, on_event=events.append, clock=lambda: self.now)
        await watcher.cycle()
        self.now += 1.0

        async def slow_book(_):
            self.now += 2.0
            return Book(self.now, self.book_collapsed.bids, ())

        feed.book = slow_book
        await watcher.cycle()
        self.assertNotIn("fired", [e.event for e in events])
        self.assertTrue(watcher.is_armed(watch.id))

    async def test_unarmed_watches_ignored(self):
        w_unarmed = self._make_watch(wid="w1", isin="ISIN1", ins="INS1", armed=False)
        feed = _FakeCompositeFeed(books={}, limits={})
        watcher = Watcher(GlobalSettings(), [w_unarmed], feed, on_event=lambda e: None)
        await watcher.cycle()
        self.assertEqual(len(feed.book_calls), 0)

    async def test_forwarding_queue_formed_event(self):
        w1 = self._make_watch(wid="w1", isin="ISIN1", ins="INS1")
        w1.notify_on_form = True
        feed = _FakeCompositeFeed(
            books={"ISIN1": self.book_queue},
            limits={"ISIN1": self.lim},
        )
        events = []
        watcher = Watcher(GlobalSettings(session_start="00:00:00", session_end="23:59:59"),
                          [w1], feed, on_event=events.append, clock=lambda: self.now)
        await watcher.cycle()
        formed = [e for e in events if e.event == "queue_formed"]
        self.assertEqual(len(formed), 1)
        self.assertEqual(formed[0].payload["qty"], 1_000_000)

    async def test_run_survives_cycle_exception(self):
        w1 = self._make_watch(wid="w1", isin="ISIN1", ins="INS1")
        feed = _FakeCompositeFeed(
            books={"ISIN1": self.book_queue},
            limits={"ISIN1": self.lim},
        )
        events = []
        watcher = Watcher(GlobalSettings(step_interval_s=0.01, session_start="00:00:00", session_end="23:59:59"),
                          [w1], feed, on_event=events.append, clock=lambda: self.now)

        call_count = [0]
        orig_cycle = watcher.cycle

        async def exploding_cycle():
            call_count[0] += 1
            if call_count[0] == 1:
                raise RuntimeError("temporary cycle crash")
            return await orig_cycle()

        watcher.cycle = exploding_cycle
        stop_event = asyncio.Event()

        async def _stopper():
            await asyncio.sleep(0.05)
            stop_event.set()

        asyncio.create_task(_stopper())
        await watcher.run(stop_event)

        self.assertGreater(call_count[0], 1)
        err_events = [e for e in events if e.event == "watcher_error"]
        self.assertEqual(len(err_events), 1)
        self.assertIn("temporary cycle crash", err_events[0].payload["error"])

    async def test_reload_rearmed_watch_resets_fired_engine(self):
        # Regression 2: When a fired watch is re-armed on disk with a new arm_id,
        # reload_state_if_changed() must rebuild its WatchEngine (not leave it in FIRED).
        import json, os, tempfile
        from pathlib import Path
        from queue_watch.config import globals_to_dict, watch_to_dict

        with tempfile.TemporaryDirectory() as td:
            state_path = Path(td) / "state.json"
            g = GlobalSettings(session_start="00:00:00", session_end="23:59:59")
            w = self._make_watch(wid="w1", isin="ISIN1", ins="INS1")
            w.arm_id = 100
            state_path.write_text(
                json.dumps({"globals": globals_to_dict(g), "watches": [watch_to_dict(w)]}),
                encoding="utf-8",
            )

            t = [self.now]
            feed = _FakeCompositeFeed(
                books={"ISIN1": Book(t[0], (Level(2049.0, 1000, 1),), ())},
                limits={"ISIN1": self.lim},
            )
            events = []
            watcher = Watcher(g, [w], feed, on_event=events.append, clock=lambda: t[0], state_path=str(state_path))

            # Arm on queue then collapse -> fires
            await watcher.cycle()
            t[0] += 1.0
            feed.books["ISIN1"] = Book(t[0], (Level(2049.0, 200, 1),), ())
            await watcher.cycle()
            self.assertEqual(len([e for e in events if e.event == "fired"]), 1)
            self.assertFalse(watcher.is_armed("w1"))

            # User re-arms watch in GUI with a new arm_id
            w.armed = True
            w.arm_id = 200
            state_path.write_text(
                json.dumps({"globals": globals_to_dict(g), "watches": [watch_to_dict(w)]}),
                encoding="utf-8",
            )
            os.utime(state_path, (state_path.stat().st_atime + 2, state_path.stat().st_mtime + 2))

            # Queue forms again, then collapses -> must fire a second time
            t[0] += 1.0
            feed.books["ISIN1"] = Book(t[0], (Level(2049.0, 1000, 1),), ())
            await watcher.cycle()
            self.assertTrue(watcher.is_armed("w1"))

            t[0] += 1.0
            feed.books["ISIN1"] = Book(t[0], (Level(2049.0, 200, 1),), ())
            await watcher.cycle()
            self.assertEqual(len([e for e in events if e.event == "fired"]), 2)

    async def test_reload_stale_state_file_does_not_rearm_fired_watch(self):
        # Regression 2: If another watch is saved before the GUI persists w1's
        # fired disarm, w1 still has armed=True with the SAME arm_id on disk;
        # reload must keep w1 disarmed.
        import json, os, tempfile
        from pathlib import Path
        from queue_watch.config import globals_to_dict, watch_to_dict

        with tempfile.TemporaryDirectory() as td:
            state_path = Path(td) / "state.json"
            g = GlobalSettings(session_start="00:00:00", session_end="23:59:59")
            w1 = self._make_watch(wid="w1", isin="ISIN1", ins="INS1")
            w1.arm_id = 100
            w2 = self._make_watch(wid="w2", isin="ISIN2", ins="INS2", armed=False)
            state_path.write_text(
                json.dumps({"globals": globals_to_dict(g), "watches": [watch_to_dict(w1), watch_to_dict(w2)]}),
                encoding="utf-8",
            )

            t = [self.now]
            feed = _FakeCompositeFeed(
                books={"ISIN1": Book(t[0], (Level(2049.0, 1000, 1),), ())},
                limits={"ISIN1": self.lim},
            )
            watcher = Watcher(g, [w1, w2], feed, on_event=lambda e: None, clock=lambda: t[0], state_path=str(state_path))

            # w1 fires
            await watcher.cycle()
            t[0] += 1.0
            feed.books["ISIN1"] = Book(t[0], (Level(2049.0, 200, 1),), ())
            await watcher.cycle()
            self.assertFalse(watcher.is_armed("w1"))

            # State file rewritten with w2 changed, but w1 still carries old arm_id=100
            w2.symbol = "NEW"
            state_path.write_text(
                json.dumps({"globals": globals_to_dict(g), "watches": [watch_to_dict(w1), watch_to_dict(w2)]}),
                encoding="utf-8",
            )
            os.utime(state_path, (state_path.stat().st_atime + 2, state_path.stat().st_mtime + 2))

            watcher.reload_state_if_changed()
            self.assertFalse(watcher.is_armed("w1"), "stale state file must not re-arm already-fired arm_id")

    async def test_reload_updates_engine_when_watch_signals_change(self):
        # Regression 2: Editing a watch's signal threshold while running must
        # rebuild its engine so the updated threshold takes effect.
        import json, os, tempfile
        from pathlib import Path
        from queue_watch.config import globals_to_dict, watch_to_dict

        with tempfile.TemporaryDirectory() as td:
            state_path = Path(td) / "state.json"
            g = GlobalSettings(session_start="00:00:00", session_end="23:59:59")
            w = self._make_watch(wid="w1", isin="ISIN1", ins="INS1")
            w.signals = SignalConfig(drop_from_peak_pct=80.0, confirm_polls=1)
            state_path.write_text(
                json.dumps({"globals": globals_to_dict(g), "watches": [watch_to_dict(w)]}),
                encoding="utf-8",
            )

            t = [self.now]
            feed = _FakeCompositeFeed(
                books={"ISIN1": Book(t[0], (Level(2049.0, 1000, 1),), ())},
                limits={"ISIN1": self.lim},
            )
            events = []
            watcher = Watcher(g, [w], feed, on_event=events.append, clock=lambda: t[0], state_path=str(state_path))
            await watcher.cycle()

            # Lower threshold from 80% to 10% on disk
            w.signals = SignalConfig(drop_from_peak_pct=10.0, confirm_polls=1)
            state_path.write_text(
                json.dumps({"globals": globals_to_dict(g), "watches": [watch_to_dict(w)]}),
                encoding="utf-8",
            )
            os.utime(state_path, (state_path.stat().st_atime + 2, state_path.stat().st_mtime + 2))

            # Queue forms at 1000 on rebuilt engine, then drops 20% -> must fire under 10% threshold
            t[0] += 1.0
            feed.books["ISIN1"] = Book(t[0], (Level(2049.0, 1000, 1),), ())
            await watcher.cycle()
            t[0] += 1.0
            feed.books["ISIN1"] = Book(t[0], (Level(2049.0, 800, 1),), ())
            await watcher.cycle()

            self.assertEqual(len([e for e in events if e.event == "fired"]), 1)
