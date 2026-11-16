"""Queue Watcher: concurrent book stepping, engine state management and event emission."""
import asyncio
import copy
from dataclasses import asdict, dataclass
import json
import time
from typing import Any, Callable

from queue_watch.composite import CompositeFeed
from queue_watch.config import GlobalSettings, WatchSettings
from queue_watch.engine import WatchEngine, WatchState
from queue_watch.models import Book, Limits, Side, WatchKey, detect_queue
from queue_watch.recorder import Recorder


@dataclass
class Event:
    ts: float
    event: str  # state_changed | fired | status | alarm | stale | stream_status | token_warning | order_plan | order_result | order_status
    watch_id: str | None
    symbol: str | None
    payload: dict

    def to_json(self) -> str:
        return json.dumps(asdict(self), ensure_ascii=False)


class Watcher:
    """Manages multi-watch stepping across feeds, recording and event dispatch."""

    def __init__(
        self,
        settings: GlobalSettings,
        watches: list[WatchSettings],
        feed: CompositeFeed,
        on_event: Callable[[Event], None],
        recorder: Recorder | None = None,
        clock: Callable[[], float] = time.time,
    ):
        self.settings = copy.deepcopy(settings)
        self.watches = [copy.deepcopy(w) for w in watches]
        self.feed = feed
        self.on_event = on_event
        self.recorder = recorder
        self.clock = clock

        self._engines: dict[str, WatchEngine] = {}
        self._armed: dict[str, bool] = {}
        self._last_status_ts: dict[str, float] = {}
        self._last_state: dict[str, str] = {}
        self._last_source: dict[str, str] = {}
        self._limits_cache: dict[WatchKey, Limits] = {}
        self._unhealthy_since: dict[str, float | None] = {}
        self._stale_emitted: dict[str, bool] = {}

        for w in self.watches:
            side = Side.BUY if w.queue_side.lower() == "buy" else Side.SELL
            engine = WatchEngine(
                watch_id=w.id,
                queue_side=side,
                signals=w.signals,
                max_poll_age_s=settings.max_poll_age_s,
                session_start=settings.session_start,
                session_end=settings.session_end,
                notify_on_form=w.notify_on_form,
            )
            self._engines[w.id] = engine
            self._armed[w.id] = bool(w.armed)
            self._last_state[w.id] = engine.state.value

    def is_armed(self, watch_id: str) -> bool:
        return self._armed.get(watch_id, False)

    def current_interval(self) -> float:
        if getattr(self.feed, "stream_active", False):
            return self.settings.step_interval_s
        return self.settings.poll_interval_s

    def _emit(self, ev: Event) -> None:
        try:
            self.on_event(ev)
        except Exception:
            pass

    async def cycle(self) -> None:
        """One round of concurrent book polling, engine stepping, and event dispatch."""
        armed_watches = [w for w in self.watches if self._armed.get(w.id, False)]
        if not armed_watches:
            return

        now = self.clock()
        distinct_keys = {WatchKey(w.isin, w.ins_code) for w in armed_watches}

        # 1. Fetch missing limits concurrently and cache valid responses
        missing_keys = [k for k in distinct_keys if k not in self._limits_cache]
        if missing_keys:
            async def _fetch_limit(k: WatchKey):
                try:
                    lim = await asyncio.wait_for(self.feed.limits(k), timeout=5.0)
                    return k, lim
                except Exception:
                    return k, None

            lim_results = await asyncio.gather(*[_fetch_limit(k) for k in missing_keys])
            for k, lim in lim_results:
                if lim is not None:
                    self._limits_cache[k] = lim

        # 2. Fetch books concurrently, tracking source per fetch
        async def _fetch_book(k: WatchKey):
            try:
                b = await asyncio.wait_for(self.feed.book(k), timeout=5.0)
                source = getattr(self.feed, "last_source", "")
                return k, b, source, None
            except Exception as e:
                source = getattr(self.feed, "last_source", "")
                return k, None, source, e

        fetch_results = await asyncio.gather(*[_fetch_book(k) for k in distinct_keys])
        books: dict[WatchKey, Book | None] = {}
        sources: dict[WatchKey, str] = {}
        errors: dict[WatchKey, Exception | None] = {}
        for k, b, src, err in fetch_results:
            books[k] = b
            sources[k] = src
            errors[k] = err

        # 3. Step engines and dispatch events
        for w in armed_watches:
            k = WatchKey(w.isin, w.ins_code)
            b = books.get(k)
            err = errors.get(k)
            lim = self._limits_cache.get(k)
            current_source = sources.get(k, "")

            engine = self._engines[w.id]
            prev_engine_state = engine.state.value

            # Feed health and stale tracking
            if err is not None or b is None or lim is None:
                engine_events = engine.step(now, None, lim)
                if self._unhealthy_since.get(w.id) is None:
                    self._unhealthy_since[w.id] = now
                elapsed = now - self._unhealthy_since[w.id]
                if elapsed > self.settings.max_poll_age_s and not self._stale_emitted.get(w.id, False):
                    self._stale_emitted[w.id] = True
                    self._emit(Event(
                        ts=now,
                        event="stale",
                        watch_id=w.id,
                        symbol=w.symbol,
                        payload={"age_s": elapsed, "error": str(err)},
                    ))
            else:
                self._unhealthy_since[w.id] = None
                self._stale_emitted[w.id] = False
                engine_events = engine.step(now, b, lim)

            current_engine_state = engine.state.value
            state_changed = (current_engine_state != prev_engine_state)
            if state_changed:
                self._emit(Event(
                    ts=now,
                    event="state_changed",
                    watch_id=w.id,
                    symbol=w.symbol,
                    payload={"from": prev_engine_state, "to": current_engine_state},
                ))
                self._last_state[w.id] = current_engine_state

            # Forward engine events
            fired_ev = None
            for ev in engine_events:
                if ev.kind == "fired":
                    fired_ev = ev
                    self._armed[w.id] = False
                    w.armed = False
                    self._emit(Event(
                        ts=now,
                        event="fired",
                        watch_id=w.id,
                        symbol=w.symbol,
                        payload=dict(ev.data),
                    ))
                    self._emit(Event(
                        ts=now,
                        event="alarm",
                        watch_id=w.id,
                        symbol=w.symbol,
                        payload={"reasons": ev.data.get("reasons", [])},
                    ))
                elif ev.kind in ("queue_formed", "recovered", "state_unknown"):
                    self._emit(Event(
                        ts=now,
                        event=ev.kind,
                        watch_id=w.id,
                        symbol=w.symbol,
                        payload=dict(ev.data),
                    ))

            source_changed = (current_source != self._last_source.get(w.id, ""))
            self._last_source[w.id] = current_source

            last_stat_ts = self._last_status_ts.get(w.id, 0.0)
            should_emit_status = (
                state_changed
                or source_changed
                or (fired_ev is not None)
                or (now - last_stat_ts >= 1.0)
            )

            q = detect_queue(b, lim) if (b and lim) else None
            if should_emit_status:
                self._last_status_ts[w.id] = now
                self._emit(Event(
                    ts=now,
                    event="status",
                    watch_id=w.id,
                    symbol=w.symbol,
                    payload={
                        "state": current_engine_state,
                        "queue_volume": q.qty if q else 0,
                        "queue_orders": q.orders if q else 0,
                        "queue_price": q.price if q else 0.0,
                        "source": current_source,
                        "source_ts": b.source_ts if b else None,
                        "stream_active": getattr(self.feed, "stream_active", False),
                        "rest_active": getattr(self.feed, "rest_active", False),
                    },
                ))

            if self.recorder and should_emit_status and b is not None:
                self.recorder.record(
                    symbol=w.symbol,
                    book=b,
                    queue=q,
                    state=current_engine_state,
                    metrics=getattr(engine, "_last_metrics", {}),
                    source=current_source,
                )

    async def run(self, stop_event: asyncio.Event) -> None:
        while not stop_event.is_set():
            try:
                await self.cycle()
            except Exception as e:
                self._emit(Event(
                    ts=self.clock(),
                    event="watcher_error",
                    watch_id=None,
                    symbol=None,
                    payload={"error": str(e)},
                ))
            interval = self.current_interval()
            try:
                await asyncio.wait_for(stop_event.wait(), timeout=interval)
            except asyncio.TimeoutError:
                pass

