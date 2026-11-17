"""Queue Watcher: concurrent book stepping, engine state management and event emission."""
import asyncio
import copy
from dataclasses import asdict, dataclass
import datetime as dt
import json
from pathlib import Path
import signal
import sys
import time
from typing import Any, Callable

import aiohttp

from broker.orders import build_headers, order_url
from queue_watch.broker_stream import BrokerStreamFeed, StreamAuth
from queue_watch.composite import CompositeFeed
from queue_watch.config import (
    GlobalSettings,
    WatchSettings,
    globals_from_dict,
    resolved_quantity,
    watch_from_dict,
)
from queue_watch.engine import WatchEngine, WatchState
from queue_watch.executor import ChunkResult, OrderBudget, OrderPlan, build_plan, execute_plan
from queue_watch.feed import BrokerRestFeed, LiveFeed, ReplayFeed, fetch_history
from queue_watch.models import Book, Limits, Side, WatchKey, detect_queue
from queue_watch.recorder import Recorder, default_path
from queue_watch.sizing import effective_max_order
from queue_watch.synthetic import collapse_series
from queue_watch.tokens import customer_isin, read_ls_cookie, read_token, token_valid_for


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
    ):
        self.settings = copy.deepcopy(settings)
        self.watches = [copy.deepcopy(w) for w in watches]
        self.feed = feed
        self.on_event = on_event
        self.recorder = recorder
        self.session = session
        self.token_reader = token_reader
        self.rest_feed = rest_feed
        self.clock = clock
        self.sleep = sleep
        self._state_path = Path(state_path) if state_path else None
        # Snapshot the mtime at construction so only changes made *after* the
        # watcher started (e.g. GUI Disarm / dry-run toggles) trigger a reload.
        # This preserves in-memory arming done by main() (synthetic/replay
        # modes arm watches after reading disk) while still honoring external
        # state-file edits during a live run.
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
        # In-flight background trade tasks; kept referenced so they are not
        # garbage-collected, and discarded on completion.
        self._trade_tasks: set = set()

        for w in self.watches:
            engine = self._build_engine(w, self.settings)
            self._engines[w.id] = engine
            self._engine_specs[w.id] = self._engine_spec(w, self.settings)
            self._armed[w.id] = bool(w.armed)
            self._last_state[w.id] = engine.state.value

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
        """Reload settings/watches from the state file if it has changed.

        Lets the GUI (or any external writer) disarm watches, toggle
        dry-run, edit parameters, re-arm, add or delete watches while the
        watcher process is running. Reads are mtime-gated so an unchanged
        file costs only a stat call.
        """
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

        # Apply global settings (dry_run, session times). read at execution
        # time via self.settings, so toggling dry_run takes effect immediately.
        self.settings = copy.deepcopy(new_globals)

        # Reconcile watches and engines. Rebuild an engine when its watch is
        # new, when its config/global parameters changed, or when a FIRED
        # watch is explicitly re-armed with a fresh arm_id.
        new_by_id = {w.id: w for w in new_watches}
        dead_ids = set(self._engines) - set(new_by_id)
        for wid in dead_ids:
            self._engines.pop(wid, None)
            self._engine_specs.pop(wid, None)
            self._armed.pop(wid, None)
            self._fired_arm_ids.pop(wid, None)
            self._last_state.pop(wid, None)

        self.watches = new_watches
        for w in self.watches:
            if w.id in self._fired_arm_ids:
                if w.armed and w.arm_id == self._fired_arm_ids[w.id]:
                    armed = False
                else:
                    self._fired_arm_ids.pop(w.id, None)
                    armed = bool(w.armed)
            else:
                armed = bool(w.armed)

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
        """Emit an event. Returns True if the callback accepted it, False if
        the sink failed (disk full, permissions, etc.). Callers must check the
        return value before proceeding with actions that depend on the event
        being recorded (e.g. live trade after 'fired')."""
        try:
            self.on_event(ev)
            return True
        except Exception:
            return False

    async def cycle(self) -> None:
        """One round of concurrent book polling, engine stepping, and event dispatch."""
        self.reload_state_if_changed()
        armed_watches = [w for w in self.watches if self._armed.get(w.id, False)]
        if not armed_watches:
            return

        loop_now = self.clock()
        distinct_keys = {WatchKey(w.isin, w.ins_code) for w in armed_watches}

        # Keep-warm HEAD every 20s if live session is present and at least one
        # armed watch has trade action.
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
        # A cached limit is refetched once it is older than max_poll_age_s so
        # price bands, broker maximums and instrument state never freeze forever.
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

        # Fresh clock sampled after all awaited fetches so freshness, token
        # validity and trade authorization are not decided on a stale value.
        now = self.clock()

        # 3. Step engines and dispatch events
        for w in armed_watches:
            k = WatchKey(w.isin, w.ins_code)
            b = books.get(k)
            err = errors.get(k)
            cached = self._limits_cache.get(k)
            lim = cached[0] if cached else None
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
                    self._fired_arm_ids[w.id] = w.arm_id
                    w.armed = False
                    # If the event sink failed (disk full, permissions), do
                    # not proceed to live trade — there would be no audit
                    # trail (CORE-13).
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
                            # Fire the trade in the background so one slow
                            # order/fill round-trip cannot block polling of
                            # every other watch (CORE-4).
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
        if lim is None:
            self._emit(Event(
                ts=now,
                event="trade_blocked",
                watch_id=w.id,
                symbol=w.symbol,
                payload={"reason": "limits_unavailable"},
            ))
            return

        try:
            total_qty = resolved_quantity(w)
        except Exception as e:
            self._emit(Event(
                ts=now,
                event="trade_blocked",
                watch_id=w.id,
                symbol=w.symbol,
                payload={"reason": f"invalid_quantity: {e}"},
            ))
            return

        tok = self.token_reader(w.account) if self.token_reader else read_token(w.account)
        if not token_valid_for(tok, seconds=60.0, now=now):
            self._emit(Event(
                ts=now,
                event="token_warning",
                watch_id=w.id,
                symbol=w.symbol,
                payload={"account": w.account, "reason": "expired_or_too_short"},
            ))
            return

        broker_max = lim.max_sell_volume if w.action == "sell" else lim.max_buy_volume
        try:
            eff_max = effective_max_order(w.max_order, broker_max)
        except ValueError as e:
            self._emit(Event(
                ts=now,
                event="trade_blocked",
                watch_id=w.id,
                symbol=w.symbol,
                payload={"reason": str(e)},
            ))
            return

        try:
            plan = build_plan(
                action=w.action,
                limits=lim,
                isin=w.isin,
                name=w.name or w.symbol,
                total=total_qty,
                max_order=eff_max,
                account=w.account,
            )
        except Exception as e:
            self._emit(Event(
                ts=now,
                event="trade_blocked",
                watch_id=w.id,
                symbol=w.symbol,
                payload={"reason": str(e)},
            ))
            return

        budget = OrderBudget(total_qty)
        self._emit(Event(
            ts=now,
            event="order_plan",
            watch_id=w.id,
            symbol=w.symbol,
            payload={"plan": asdict(plan), "dry_run": self.settings.dry_run},
        ))

        headers = build_headers(tok)
        chunk_results = await execute_plan(
            session=self.session,
            plan=plan,
            headers=headers,
            budget=budget,
            dry_run=self.settings.dry_run,
            gap_s=self.settings.chunk_gap_s,
            sleep=self.sleep,
        )

        for idx, res in enumerate(chunk_results):
            self._emit(Event(
                ts=self.clock(),
                event="order_result",
                watch_id=w.id,
                symbol=w.symbol,
                payload={
                    "index": idx,
                    "qty": res.qty,
                    "classification": res.classification,
                    "status": res.status,
                    "order_id": res.order_id,
                },
            ))

        if not self.settings.dry_run and self.rest_feed is not None:
            try:
                await self.sleep(1.0)
                orders = await self.rest_feed.orders(account=w.account)
                order_ids = list(dict.fromkeys(c.order_id for c in chunk_results if c.order_id))
                if order_ids:
                    for oid in order_ids:
                        matching = next(
                            (o for o in orders if str(o.get("id")) == str(oid) or str(o.get("orderId")) == str(oid)),
                            None,
                        )
                        if matching:
                            self._emit(Event(
                                ts=self.clock(),
                                event="order_status",
                                watch_id=w.id,
                                symbol=w.symbol,
                                payload={
                                    "order_id": oid,
                                    "executed_qty": matching.get("executedQuantity", 0),
                                    "order_state": matching.get("orderState"),
                                    "order_state_str": matching.get("orderStateStr", ""),
                                },
                            ))
                else:
                    for matching in (
                        o for o in orders
                        if o.get("symbolIsin") == w.isin
                        and o.get("side") == plan.side
                        and o.get("price") == plan.price
                    ):
                        self._emit(Event(
                            ts=self.clock(),
                            event="order_status",
                            watch_id=w.id,
                            symbol=w.symbol,
                            payload={
                                "order_id": str(matching.get("id", "")),
                                "executed_qty": matching.get("executedQuantity", 0),
                                "order_state": matching.get("orderState"),
                                "order_state_str": matching.get("orderStateStr", ""),
                            },
                        ))
            except Exception as e:
                self._emit(Event(
                    ts=self.clock(),
                    event="order_status",
                    watch_id=w.id,
                    symbol=w.symbol,
                    payload={"error": str(e)},
                ))

    async def drain_trade_tasks(self) -> None:
        """Wait for in-flight background trade tasks.

        Called on shutdown (`run()` and `run_replay()`) and by tests so
        detached trade/fill tasks finish before closing the HTTP session.
        """
        while self._trade_tasks:
            await asyncio.gather(*list(self._trade_tasks), return_exceptions=True)

    async def run(self, stop_event: asyncio.Event) -> None:
        try:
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
        finally:
            await self.drain_trade_tasks()


async def run_replay(
    watcher: Watcher,
    feed: ReplayFeed,
    keys: list[WatchKey],
    speed: float = 0.0,
    sleep: Callable[[float], Any] = asyncio.sleep,
) -> int:
    """Run replay or synthetic feed stepping until all armed keys are exhausted, then one final cycle."""
    def _active_unexhausted():
        return [
            WatchKey(w.isin, w.ins_code)
            for w in watcher.watches
            if watcher.is_armed(w.id) and not feed.exhausted(WatchKey(w.isin, w.ins_code))
        ]

    while _active_unexhausted():
        await watcher.cycle()

        active = _active_unexhausted()
        if not active:
            break

        if speed > 0:
            next_ts_candidates = []
            for k in active:
                idx = feed._indices.get(k.isin, 0)
                series = feed.series.get(k.isin, [])
                if idx < len(series):
                    next_ts_candidates.append(series[idx].ts)

            if next_ts_candidates:
                next_ts = min(next_ts_candidates)
                gap = max(0.0, next_ts - feed.now)
                if gap > 0:
                    await sleep(gap / speed)

    await watcher.cycle()
    await watcher.drain_trade_tasks()
    return 0


def _make_synthetic_jwt(exp: float) -> str:
    import base64
    h = base64.urlsafe_b64encode(b'{"alg":"HS256"}').decode().rstrip("=")
    p = base64.urlsafe_b64encode(f'{{"exp":{exp},"customer_isin":"SYNTHETIC"}}'.encode()).decode().rstrip("=")
    return f"{h}.{p}.dummy_sig"


def main(argv: list[str] | None = None) -> int:
    import argparse

    parser = argparse.ArgumentParser(description="Queue Watcher daemon process")
    parser.add_argument("--state", default="logs/queue-watch-state.json", help="Path to state JSON file")
    parser.add_argument(
        "--events",
        default=f"logs/queue-events-{dt.date.today().isoformat()}.jsonl",
        help="Path to events JSONL log",
    )
    parser.add_argument("--env", default=".env", help="Path to .env credentials file")
    parser.add_argument("--synthetic", action="store_true", help="Run synthetic collapse replay")
    parser.add_argument("--replay-day", help="Replay day in YYYYMMDD format")
    parser.add_argument("--replay-speed", type=float, default=0.0, help="Replay playback speed factor")
    parser.add_argument("--price-min", type=float, help="Explicit price min for replay")
    parser.add_argument("--price-max", type=float, help="Explicit price max for replay")
    parser.add_argument("--no-stream", action="store_true", help="Disable broker stream feed")
    parser.add_argument("--no-rest", action="store_true", help="Disable broker REST feed")
    parser.add_argument("--stream-url", default="https://ls.easytrader.ir/", help="Lightstreamer server URL")
    args = parser.parse_args(argv)

    state_path = Path(args.state)
    if state_path.is_file():
        try:
            raw = json.loads(state_path.read_text(encoding="utf-8"))
            g = globals_from_dict(raw.get("globals", {}))
            watches = [watch_from_dict(w) for w in raw.get("watches", [])]
        except Exception as e:
            print(f"Error reading state file {state_path}: {e}", file=sys.stderr)
            return 1
    else:
        g = GlobalSettings()
        watches = []

    events_path = Path(args.events)
    events_path.parent.mkdir(parents=True, exist_ok=True)

    def _append_event(ev: Event) -> None:
        with events_path.open("a", encoding="utf-8") as f:
            f.write(ev.to_json() + "\n")

    # 1. Synthetic mode
    if args.synthetic:
        g.dry_run = True
        for w in watches:
            w.armed = True

        limits_dict: dict[str, Limits] = {}
        series_dict: dict[str, list[Book]] = {}
        keys: list[WatchKey] = []

        today = dt.date.today()
        try:
            start_hms = dt.time.fromisoformat(g.session_start)
        except Exception:
            start_hms = dt.time(9, 0, 0)
        start_dt = dt.datetime.combine(today, start_hms)
        start_ts = start_dt.timestamp() + 60.0
        volumes = [1_000_000] * 3 + [900_000, 400_000, 300_000, 200_000]

        for w in watches:
            lim = Limits(
                1000.0,
                1100.0,
                "A",
                order_min=1000.0,
                order_max=1100.0,
                max_buy_volume=100_000,
                max_sell_volume=100_000,
            )
            limits_dict[w.isin] = lim
            side = Side.BUY if w.queue_side.lower() == "buy" else Side.SELL
            books = collapse_series(lim, start_ts, volumes, side=side)
            series_dict[w.isin] = books
            keys.append(WatchKey(w.isin, w.ins_code))

        feed = ReplayFeed(series_dict, limits_dict)
        watcher = Watcher(
            g,
            watches,
            feed,
            on_event=_append_event,
            token_reader=lambda acc: _make_synthetic_jwt(feed.now + 86400),
            clock=lambda: feed.now,
            state_path=args.state,
        )
        return asyncio.run(run_replay(watcher, feed, keys, args.replay_speed))

    # 2. Replay mode
    if args.replay_day:
        g.dry_run = True
        for w in watches:
            w.armed = True

        day_date = dt.datetime.strptime(args.replay_day, "%Y%m%d").date()
        limits_dict = {}
        series_dict = {}
        keys = []

        async def _setup_replay():
            async with aiohttp.ClientSession(trust_env=False) as session:
                live = LiveFeed(session)
                for w in watches:
                    key = WatchKey(w.isin, w.ins_code)
                    keys.append(key)
                    books = await fetch_history(session, w.ins_code, day_date)
                    series_dict[w.isin] = books
                    if args.price_min is not None and args.price_max is not None:
                        lim = Limits(args.price_min, args.price_max, "A")
                    else:
                        lim = await live.limits(key)
                    limits_dict[w.isin] = lim

        asyncio.run(_setup_replay())
        feed = ReplayFeed(series_dict, limits_dict)
        watcher = Watcher(
            g,
            watches,
            feed,
            on_event=_append_event,
            token_reader=lambda acc: _make_synthetic_jwt(feed.now + 86400),
            clock=lambda: feed.now,
            state_path=args.state,
        )
        return asyncio.run(run_replay(watcher, feed, keys, args.replay_speed))

    # 3. Live mode
    armed_accs = [w.account for w in watches if w.armed]
    data_account = min(armed_accs) if armed_accs else 1

    async def _run_live():
        async with aiohttp.ClientSession(trust_env=False) as session:
            live_feed = LiveFeed(session)
            rest_feed = None
            if not args.no_rest:
                rest_feed = BrokerRestFeed(session, lambda n: read_token(n, args.env), data_account)

            tok = read_token(data_account, args.env)
            stream_feed = None
            now = time.time()
            if not args.no_stream:
                if token_valid_for(tok, 60.0, now) and customer_isin(tok):
                    auth = StreamAuth(
                        server_url=args.stream_url,
                        user=customer_isin(tok),
                        password=tok,
                        cookie=read_ls_cookie(data_account, args.env),
                    )
                    stream_feed = BrokerStreamFeed(auth, [w.isin for w in watches])
                else:
                    _append_event(Event(
                        ts=now,
                        event="token_warning",
                        watch_id=None,
                        symbol=None,
                        payload={"account": data_account, "reason": "missing_or_expired_for_stream"},
                    ))

            composite = CompositeFeed(stream_feed, rest_feed, live_feed)
            rec = Recorder(default_path)
            watcher = Watcher(
                g,
                watches,
                composite,
                on_event=_append_event,
                recorder=rec,
                session=session,
                token_reader=lambda n: read_token(n, args.env),
                rest_feed=rest_feed,
                state_path=args.state,
            )

            stop_event = asyncio.Event()
            loop = asyncio.get_running_loop()
            for sig in (signal.SIGINT, signal.SIGTERM):
                try:
                    loop.add_signal_handler(sig, stop_event.set)
                except (NotImplementedError, RuntimeError):
                    pass

            if stream_feed is not None:
                await stream_feed.start()

            try:
                await watcher.run(stop_event)
            finally:
                if stream_feed is not None:
                    await stream_feed.stop()

    asyncio.run(_run_live())
    return 0


if __name__ == "__main__":
    sys.exit(main())


