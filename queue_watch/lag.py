"""Lag analysis tools: publisher lag on stream and poll lag against past history."""
import argparse
import asyncio
import datetime as dt
import json
import statistics
import sys
from pathlib import Path

import aiohttp

from queue_watch.feed import fetch_history
from queue_watch.models import Book


def _stats(samples: list[float]) -> dict:
    if not samples:
        return {"n": 0, "median_s": None, "p95_s": None, "max_s": None}
    s = sorted(samples)
    n = len(s)
    med = statistics.median(s)
    p95_idx = int(0.95 * (n - 1))
    p95 = s[p95_idx]
    mx = s[-1]
    return {"n": n, "median_s": med, "p95_s": p95, "max_s": mx}


def stream_lag(rows: list[dict]) -> dict:
    """Compute lag distribution (receipt ts minus publisher source_ts) for stream rows."""
    diffs = [
        r["ts"] - r["source_ts"]
        for r in rows
        if r.get("source_ts") is not None and r.get("ts") is not None
    ]
    return _stats(diffs)


def measure_lag(polls: list[dict], history: list[Book]) -> dict:
    """Measure polling lag against historical delta books based on top 2 levels."""
    history_first_ts: dict[tuple, float] = {}
    for b in history:
        k = (
            tuple((l.price, l.qty) for l in b.bids[:2]),
            tuple((l.price, l.qty) for l in b.asks[:2]),
        )
        if k not in history_first_ts:
            history_first_ts[k] = b.ts

    diffs: list[float] = []
    unmatched = 0
    prev_key = None

    for p in polls:
        bids = p.get("bids") or []
        asks = p.get("asks") or []
        k = (
            tuple((lvl[0], lvl[1]) for lvl in bids[:2]),
            tuple((lvl[0], lvl[1]) for lvl in asks[:2]),
        )
        if k == prev_key:
            continue
        prev_key = k

        if k in history_first_ts:
            diffs.append(p["ts"] - history_first_ts[k])
        else:
            unmatched += 1

    res = _stats(diffs)
    res["unmatched"] = unmatched
    return res


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Queue Watch lag analysis tool")
    parser.add_argument("--recording", required=True, help="Path to recording JSONL file")
    parser.add_argument("--ins-code", help="TSETMC instrument code for history comparison")
    parser.add_argument("--day", help="Day in YYYYMMDD format for history comparison")
    args = parser.parse_args(argv)

    p = Path(args.recording)
    if not p.is_file():
        print(f"File not found: {p}", file=sys.stderr)
        return 1

    rows = []
    with p.open("r", encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if line:
                rows.append(json.loads(line))

    s_lag = stream_lag(rows)
    print(f"Stream lag: {s_lag}")

    if args.ins_code and args.day:
        day_date = dt.datetime.strptime(args.day, "%Y%m%d").date()

        async def _run():
            async with aiohttp.ClientSession(trust_env=False) as session:
                hist = await fetch_history(session, args.ins_code, day_date)
                m_lag = measure_lag(rows, hist)
                print(f"Polling vs history lag: {m_lag}")

        asyncio.run(_run())

    return 0


if __name__ == "__main__":
    sys.exit(main())
