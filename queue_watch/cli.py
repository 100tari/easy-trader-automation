"""CLI entrypoint and replay harness for the Queue Watcher daemon."""
import argparse
import asyncio
import base64
import datetime as dt
import json
import os
from pathlib import Path
import signal
import sys
import time
from typing import Any, Callable

import aiohttp

from broker.registry import BROKERS, DEFAULT_BROKER, FARABI_BROKER, get_broker
from queue_watch.broker_stream import BrokerStreamFeed, StreamAuth
from queue_watch.composite import CompositeFeed
from queue_watch.config import GlobalSettings, globals_from_dict, watch_from_dict
from queue_watch.feed import BrokerRestFeed, LiveFeed, ReplayFeed, fetch_history
from queue_watch.models import Book, Limits, Side, WatchKey
from queue_watch.recorder import Recorder, default_path
from queue_watch.synthetic import collapse_series
from queue_watch.tokens import customer_isin, read_env_file, read_ls_cookie, read_token, token_valid_for
from queue_watch.watcher import Event, Watcher
from stdio import ensure_utf8_stdio


async def run_replay(
    watcher: Watcher,
    feed: ReplayFeed,
    keys: list[WatchKey],
    speed: float = 0.0,
    sleep: Callable[[float], Any] = asyncio.sleep,
) -> int:
    """Run replay or synthetic feed stepping until all armed keys are exhausted."""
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
    h = base64.urlsafe_b64encode(b'{"alg":"HS256"}').decode().rstrip("=")
    p = base64.urlsafe_b64encode(
        f'{{"exp":{exp},"customer_isin":"SYNTHETIC"}}'.encode()
    ).decode().rstrip("=")
    return f"{h}.{p}.dummy_sig"


def main(argv: list[str] | None = None) -> int:
    ensure_utf8_stdio()
    parser = argparse.ArgumentParser(description="Queue Watcher daemon process")
    parser.add_argument("--state", default="logs/queue-watch-state.json", help="Path to state JSON file")
    parser.add_argument(
        "--events",
        default=f"logs/queue-events-{dt.date.today().isoformat()}.jsonl",
        help="Path to events JSONL log",
    )
    parser.add_argument("--env", default=".env", help="Path to .env credentials file")
    parser.add_argument("--broker", choices=BROKERS, help="Override BROKER for live mode.")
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
    state_broker = DEFAULT_BROKER
    if state_path.is_file():
        try:
            raw = json.loads(state_path.read_text(encoding="utf-8"))
            state_broker = raw.get("broker", DEFAULT_BROKER)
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
        start_ts = dt.datetime.combine(today, start_hms).timestamp() + 60.0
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
            series_dict[w.isin] = collapse_series(lim, start_ts, volumes, side=side)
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
                    series_dict[w.isin] = await fetch_history(session, w.ins_code, day_date)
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
    broker_id = args.broker
    if broker_id is None:
        broker_id = os.environ.get("BROKER")
    if broker_id is None:
        broker_id = read_env_file(args.env).get("BROKER")
    try:
        broker = get_broker(broker_id)
    except ValueError as e:
        print(f"Error: {e}", file=sys.stderr)
        return 1

    mofid = broker.id == DEFAULT_BROKER
    farabi = broker.id == FARABI_BROKER
    allow_trades = mofid or farabi
    if state_broker != broker.id:
        for watch in watches:
            if watch.action != "alarm":
                watch.armed = False
    if not allow_trades:
        print(f"{broker.name}: Queue Watch uses public TSETMC alerts only. Trade watches are disabled.")

    armed_accs = [w.account for w in watches if w.armed]
    data_account = min(armed_accs) if armed_accs else 1

    async def _run_live():
        async with aiohttp.ClientSession(trust_env=False) as session:
            live_feed = LiveFeed(session)
            farabi_broker = None
            rest_feed = None
            if farabi:
                from queue_watch.farabi import FarabiWatchBroker

                farabi_broker = FarabiWatchBroker(Path(args.env).absolute().parent, data_account)
            if mofid and not args.no_rest:
                rest_feed = BrokerRestFeed(session, lambda n: read_token(n, args.env), data_account)

            stream_feed = None
            if mofid and not args.no_stream:
                tok = read_token(data_account, args.env)
                now = time.time()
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

            composite = CompositeFeed(stream_feed, rest_feed or (farabi_broker if not args.no_rest else None), live_feed)
            rec = Recorder(default_path)
            watcher = Watcher(
                g,
                watches,
                composite,
                on_event=_append_event,
                recorder=rec,
                session=session if mofid else None,
                token_reader=(lambda n: read_token(n, args.env)) if mofid else None,
                rest_feed=rest_feed,
                state_path=args.state,
                allow_trades=allow_trades,
                broker_id=broker.id,
                trade_handler=farabi_broker.trade if farabi_broker else None,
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
                if farabi_broker is not None:
                    await farabi_broker.close()
                if stream_feed is not None:
                    await stream_feed.stop()

    asyncio.run(_run_live())
    return 0
