"""Queue Watcher: concurrent book stepping, engine state management and event emission."""
import asyncio
import copy
from dataclasses import asdict, dataclass
import json
from pathlib import Path
import sys
import time
from typing import Any, Callable

# Sentinel: created by the GUI runner to request a graceful stop without a
# signal (Windows lacks SIGTERM support in asyncio's Proactor event loop).
# The watcher checks for this file each cycle and exits cleanly.
STOP_MARKER = ".watcher-stop"

from broker.orders import order_url
from broker.registry import DEFAULT_BROKER
from queue_watch.composite import CompositeFeed
from queue_watch.config import (
    GlobalSettings,
    WatchSettings,
    globals_from_dict,
    watch_from_dict,
)
from queue_watch.engine import WatchEngine, WatchState
from queue_watch.feed import BrokerRestFeed
from queue_watch.models import Book, Limits, Side, WatchKey, detect_queue
from queue_watch.recorder import Recorder
from queue_watch.trade import execute_watch_trade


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
        session: Any = None,
        token_reader: Callable[[int], str] | None = None,
        rest_feed: BrokerRestFeed | None = None,
        clock: Callable[[], float] = time.time,
        sleep: Callable[[float], Any] = asyncio.sleep,
        state_path: str | None = None,
        *,
        allow_trades: bool = True,
        broker_id: str = DEFAULT_BROKER,
        trade_handler=None,
    ):
        self.settings = copy.deepcopy(settings)
        self.watches = [copy.deepcopy(w) for w in watches]
        self.feed = feed
        self.on_event = on_event
        self.recorder = recorder
        self.session = session
        self.token_reader = token_reader
        self.rest_feed = rest_feed
        self._allow_trades = allow_trades
        self._broker_id = broker_id
        self._trade_handler = trade_handler
        self.clock = clock
        self.sleep = sleep
        self._state_path = Path(state_path) if state_path else None
        # Snapshot mtime at construction so only edits made *after* startup trigger reload.
        try:
            self._state_mtime = self._state_path.stat().st_mtime if self._state_path else 0.0
        except OSError:
            self._state_mtime = 0.0

        self._engines: dict[str, WatchEngine] = {}
        self._engine_specs: dict[str, tuple] = {}
        self._armed: dict[str, bool] = {}
        self._fired_arm_ids: dict[str, int] = {}
        self._last_status_ts: dict[str, float] = {}
        self._last_state: dict[str, str] = {}
        self._last_source: dict[str, str] = {}
        # (Limits, fetch_ts). Stale entries are refetched each cycle so price
        # bands, broker maximums and instrument state never freeze forever.
        self._limits_cache: dict[WatchKey, tuple[Limits, float]] = {}
        self._unhealthy_since: dict[str, float | None] = {}
        self._stale_emitted: dict[str, bool] = {}
        self._last_keep_warm_ts: float = 0.0
        # In-flight background trade tasks; kept referenced until done.
        self._trade_tasks: set = set()

        for w in self.watches:
            engine = self._build_engine(w, self.settings)
            self._engines[w.id] = engine
            self._engine_specs[w.id] = self._engine_spec(w, self.settings)
            self._armed[w.id] = self._can_arm(w) and bool(w.armed)
            self._last_state[w.id] = engine.state.value

    def _can_arm(self, watch: WatchSettings) -> bool:
        return self._allow_trades or watch.action == "alarm"

    @staticmethod
    def _engine_spec(w: WatchSettings, settings: GlobalSettings) -> tuple:
        return (
            w.isin,
            w.ins_code,
            w.queue_side.lower(),
            copy.deepcopy(w.signals),
            w.notify_on_form,
            settings.max_poll_age_s,
            settings.session_start,
            settings.session_end,
        )

    @staticmethod
    def _build_engine(w: WatchSettings, settings: GlobalSettings) -> WatchEngine:
        side = Side.BUY if w.queue_side.lower() == "buy" else Side.SELL
        return WatchEngine(
            watch_id=w.id,
            queue_side=side,
            signals=w.signals,
            max_poll_age_s=settings.max_poll_age_s,
            session_start=settings.session_start,
            session_end=settings.session_end,
            notify_on_form=w.notify_on_form,
        )

    def reload_state_if_changed(self) -> None:
        """Reload settings/watches from the state file if mtime changed."""
        if self._state_path is None or not self._state_path.is_file():
            return
        try:
            mtime = self._state_path.stat().st_mtime
        except OSError:
            return
        if mtime == self._state_mtime:
            return
        self._state_mtime = mtime
        try:
            raw = json.loads(self._state_path.read_text(encoding="utf-8"))
        except Exception:
            return
        try:
            new_globals = globals_from_dict(raw.get("globals", {}))
            new_watches = [watch_from_dict(w) for w in raw.get("watches", [])]
        except Exception:
            return

        self.settings = copy.deepcopy(new_globals)

        new_by_id = {w.id: w for w in new_watches}
        dead_ids = set(self._engines) - set(new_by_id)
        for wid in dead_ids:
            self._engines.pop(wid, None)
            self._engine_specs.pop(wid, None)
            self._armed.pop(wid, None)
            self._fired_arm_ids.pop(wid, None)
            self._last_state.pop(wid, None)

        self.watches = new_watches
        same_broker = raw.get("broker", DEFAULT_BROKER) == self._broker_id
        for w in self.watches:
            if w.id in self._fired_arm_ids:
                if w.armed and w.arm_id == self._fired_arm_ids[w.id]:
                    armed = False
                else:
                    self._fired_arm_ids.pop(w.id, None)
                    armed = bool(w.armed)
            else:
                armed = bool(w.armed)
            armed = self._can_arm(w) and armed and (w.action == "alarm" or same_broker)

            spec = self._engine_spec(w, self.settings)
            existing = self._engines.get(w.id)
            if (
                existing is None
                or self._engine_specs.get(w.id) != spec
                or (armed and existing.state is WatchState.FIRED)
            ):
                engine = self._build_engine(w, self.settings)
                self._engines[w.id] = engine
                self._engine_specs[w.id] = spec
                self._last_state[w.id] = engine.state.value

            self._armed[w.id] = armed

    def is_armed(self, watch_id: str) -> bool:
        return self._armed.get(watch_id, False)

    def current_interval(self) -> float:
        if getattr(self.feed, "stream_active", False):
            return self.settings.step_interval_s
        return self.settings.poll_interval_s

    def _emit(self, ev: Event) -> bool:
        """Emit an event; return False if the sink failed."""
        try:
            self.on_event(ev)
            return True
        except Exception:
            return False

    def _emit_fields(
        self,
        event: str,
        watch_id: str | None,
        symbol: str | None,
        payload: dict,
        ts: float,
    ) -> bool:
        return self._emit(Event(ts=ts, event=event, watch_id=watch_id, symbol=symbol, payload=payload))

    async def cycle(self) -> None:
        """One round of concurrent book polling, engine stepping, and event dispatch."""
        self.reload_state_if_changed()
        armed_watches = [w for w in self.watches if self._armed.get(w.id, False)]
        if not armed_watches:
            return

        loop_now = self.clock()
        distinct_keys = {WatchKey(w.isin, w.ins_code) for w in armed_watches}

        # Keep-warm HEAD every 20s if live session is present and a trade watch is armed.
        if (
            not self.settings.dry_run
            and self.session is not None
            and any(w.action in ("sell", "buy") for w in armed_watches)
        ):
            if loop_now - self._last_keep_warm_ts >= 20.0:
                self._last_keep_warm_ts = loop_now
                try:
                    await self.session.head(order_url())
                except Exception:
                    pass

        # 1. Fetch missing or stale limits concurrently and cache valid responses.
        limits_now = self.clock()
        ttl = self.settings.max_poll_age_s
        missing_keys = [
            k for k in distinct_keys
            if k not in self._limits_cache
            or (limits_now - self._limits_cache[k][1]) > ttl
        ]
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
                    self._limits_cache[k] = (lim, limits_now)

        # 2. Fetch books concurrently, tracking source per fetch.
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

        now = self.clock()

        # 3. Step engines and dispatch events.
        for w in armed_watches:
            k = WatchKey(w.isin, w.ins_code)
            b = books.get(k)
            err = errors.get(k)
            cached = self._limits_cache.get(k)
            lim = cached[0] if cached else None
            current_source = sources.get(k, "")

            engine = self._engines[w.id]
            prev_engine_state = engine.state.value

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

            fired_ev = None
            for ev in engine_events:
                if ev.kind == "fired":
                    fired_ev = ev
                    self._armed[w.id] = False
                    self._fired_arm_ids[w.id] = w.arm_id
                    w.armed = False
                    fired_emitted = self._emit(Event(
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
                    if w.action in ("sell", "buy") and fired_emitted:
                        if not ev.data.get("trade_allowed", True):
                            self._emit(Event(
                                ts=now,
                                event="trade_blocked",
                                watch_id=w.id,
                                symbol=w.symbol,
                                payload={"reason": ev.data.get("block_reason", "disallowed")},
                            ))
                        else:
                            task = asyncio.create_task(self._execute_trade(w, lim, now))
                            self._trade_tasks.add(task)
                            task.add_done_callback(self._trade_tasks.discard)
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

    async def _execute_trade(self, w: WatchSettings, lim: Limits | None, now: float) -> None:
        if self._trade_handler is not None:
            await self._trade_handler(w, lim, now, self.settings, self._emit_fields)
            return
        await execute_watch_trade(
            w,
            lim,
            now,
            settings=self.settings,
            session=self.session,
            token_reader=self.token_reader,
            rest_feed=self.rest_feed,
            clock=self.clock,
            sleep=self.sleep,
            emit=self._emit_fields,
        )

    async def drain_trade_tasks(self) -> None:
        """Wait for in-flight background trade tasks before shutdown."""
        while self._trade_tasks:
            await asyncio.gather(*list(self._trade_tasks), return_exceptions=True)

    async def run(self, stop_event: asyncio.Event) -> None:
        try:
            while not stop_event.is_set():
                # Platform-independent stop check: the GUI runner creates this
                # marker before waiting for the child to exit, so the watcher
                # can drain trade tasks before the process is killed.
                if Path(STOP_MARKER).is_file():
                    stop_event.set()
                    break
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
        finally:
            await self.drain_trade_tasks()


if __name__ == "__main__":
    from queue_watch.cli import main

    sys.exit(main())
