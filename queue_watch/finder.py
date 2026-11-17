"""Collapse finder: scan historical or live book series for rapid queue collapses."""
import argparse
import asyncio
import datetime as dt
import sys
from collections import deque
from typing import Any

import aiohttp

from queue_watch.feed import LiveFeed, fetch_history
from queue_watch.models import Book, Limits, Side, WatchKey, detect_queue


def find_collapses(
    books: list[Book],
    limits: Limits,
    side: str,
    drop_pct: float = 50.0,
    within_s: float = 120.0,
) -> list[dict]:
    """Find queue collapses of at least drop_pct percent within within_s seconds."""
    target_side = Side.BUY if side.lower() == "buy" else Side.SELL
    collapses = []
    # Window of (ts, vol)
    window: deque[tuple[float, int]] = deque()

    for b in books:
        q = detect_queue(b, limits)
        vol = q.qty if (q is not None and q.side == target_side) else 0

        # Remove entries older than within_s
        cutoff = b.ts - within_s
        while window and window[0][0] < cutoff:
            window.popleft()

        window.append((b.ts, vol))

        if not window:
            continue

        # Find peak in the window
        peak_ts, peak_vol = max(window, key=lambda item: item[1])
        if peak_vol > 0 and b.ts >= peak_ts:
            drop = (peak_vol - vol) * 100.0 / peak_vol
            if drop >= drop_pct:
                collapses.append({
                    "start_ts": peak_ts,
                    "end_ts": b.ts,
                    "peak": peak_vol,
                    "low": vol,
                })
                # After a report the peak restarts from the current volume
                window.clear()
                window.append((b.ts, vol))

    return collapses


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Queue Watch collapse finder tool")
    parser.add_argument("--ins-code", required=True, help="TSETMC instrument code")
    parser.add_argument("--day", required=True, help="Date in YYYYMMDD format")
    parser.add_argument("--side", choices=["buy", "sell"], default="sell", help="Queue side")
    parser.add_argument("--price-min", type=float, help="Explicit price min limit")
    parser.add_argument("--price-max", type=float, help="Explicit price max limit")
    parser.add_argument("--drop-pct", type=float, default=50.0, help="Drop percentage")
    parser.add_argument("--within-s", type=float, default=120.0, help="Time window in seconds")
    args = parser.parse_args(argv)

    day_date = dt.datetime.strptime(args.day, "%Y%m%d").date()

    async def _run():
        async with aiohttp.ClientSession(trust_env=False) as session:
            if args.price_min is not None and args.price_max is not None:
                limits = Limits(args.price_min, args.price_max, "A")
            else:
                live = LiveFeed(session)
                key = WatchKey(isin="", ins_code=args.ins_code)
                limits = await live.limits(key)

            books = await fetch_history(session, args.ins_code, day_date)
            results = find_collapses(
                books, limits, args.side, drop_pct=args.drop_pct, within_s=args.within_s
            )
            print(f"Found {len(results)} collapses:")
            for r in results:
                print(f"  {r}")

    asyncio.run(_run())
    return 0


if __name__ == "__main__":
    sys.exit(main())
