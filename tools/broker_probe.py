"""Broker probe utility for read-only validation of EasyTrader REST and Lightstreamer stream."""
import argparse
import asyncio
import json
import os
import sys
import time
from pathlib import Path

# Ensure project root is on sys.path
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from typing import Any

import aiohttp

from broker import auth as auth_helper
from broker.orders import build_headers
from queue_watch.broker_stream import BOOK_FIELDS, SYMBOL_FIELDS, StreamAuth
from queue_watch.tokens import customer_isin, read_ls_cookie, read_token
from stdio import ensure_utf8_stdio


async def probe_rest(account: int, isin: str, seconds: int) -> int:
    """Read-only polling of MarketSheet/all and sum."""
    print(f"Acquiring valid token for account #{account} (min 900s)...")
    token = await auth_helper.get_valid_token(account, min_valid_seconds=900)
    if not token:
        print("Failed to obtain valid token.", file=sys.stderr)
        return 1

    headers = build_headers(token)
    headers.pop("content-type", None)
    base_url = "https://api-mts.orbis.easytrader.ir"
    all_url = f"{base_url}/ms/api/MarketSheet/all/{isin}"
    sum_url = f"{base_url}/ms/api/MarketSheet/sum/{isin}"

    fixtures_dir = Path("fixtures")
    fixtures_dir.mkdir(parents=True, exist_ok=True)
    sample_file = fixtures_dir / "rest_marketsheet_sample.json"

    print(f"Polling REST order book for {isin} for {seconds}s (1 req/s)...")
    sample_saved = False

    async with aiohttp.ClientSession(trust_env=False) as session:
        t_end = time.time() + seconds
        poll_count = 0
        while time.time() < t_end:
            poll_count += 1
            t0 = time.perf_counter()
            try:
                async with session.get(all_url, headers=headers, timeout=5.0) as resp_all:
                    t_all = (time.perf_counter() - t0) * 1000
                    status_all = resp_all.status
                    data_all = await resp_all.json() if status_all == 200 else await resp_all.text()

                t1 = time.perf_counter()
                async with session.get(sum_url, headers=headers, timeout=5.0) as resp_sum:
                    t_sum = (time.perf_counter() - t1) * 1000
                    status_sum = resp_sum.status
                    data_sum = await resp_sum.json() if status_sum == 200 else await resp_sum.text()

                buy_depth = len(data_all.get("buySheets", [])) if isinstance(data_all, dict) else 0
                sell_depth = len(data_all.get("sellSheets", [])) if isinstance(data_all, dict) else 0
                print(
                    f"[{poll_count}] all: HTTP {status_all} ({t_all:.1f}ms, bids={buy_depth}, asks={sell_depth}) | "
                    f"sum: HTTP {status_sum} ({t_sum:.1f}ms) -> {data_sum if isinstance(data_sum, dict) else data_sum[:50]}"
                )

                if not sample_saved and status_all == 200 and isinstance(data_all, dict):
                    sample_file.write_text(json.dumps(data_all, ensure_ascii=False, indent=2), encoding="utf-8")
                    sample_saved = True
                    print(f"Saved sample response to {sample_file}")

            except Exception as e:
                print(f"[{poll_count}] Error: {e}", file=sys.stderr)

            await asyncio.sleep(1.0)

    print("REST probe completed.")
    return 0


async def probe_stream(account: int, isin: str, seconds: int, out_path: str, server_url: str) -> int:
    """Read-only Lightstreamer stream probe recording frames to out_path."""
    print(f"Acquiring valid token for account #{account}...")
    token = await auth_helper.get_valid_token(account, min_valid_seconds=900)
    if not token:
        print("Failed to obtain valid token.", file=sys.stderr)
        return 1

    cust_isin = customer_isin(token)
    if not cust_isin:
        print("Token does not carry customer_isin claim.", file=sys.stderr)
        return 1

    cookie = read_ls_cookie(account)
    out_file = Path(out_path)
    out_file.parent.mkdir(parents=True, exist_ok=True)

    print(f"Connecting to Lightstreamer server: {server_url} (cookie={'present' if cookie else 'none'})...")

    from lightstreamer.client import ClientListener, ItemUpdate, LightstreamerClient, Subscription, SubscriptionListener

    client = LightstreamerClient(server_url, "lsadapter-conf")
    client.connectionDetails.setUser(cust_isin)
    client.connectionDetails.setPassword(token)

    if cookie:
        try:
            from http.cookies import SimpleCookie
            sc = SimpleCookie()
            sc.load(cookie)
            client.addCookies(server_url, sc)
            print("Attached session cookie to Lightstreamer client.")
        except Exception as e:
            print(f"Warning attaching cookie: {e}", file=sys.stderr)

    class _StatusListener(ClientListener):
        def onStatusChange(self, status: str) -> None:
            print(f"[LS status] -> {status}")

    client.addListener(_StatusListener())

    records_count = 0
    full_state: dict[str, dict[str, str]] = {f"bestlimit:{isin}": {}, f"symbol:{isin}": {}}

    class _SubListener(SubscriptionListener):
        def onItemUpdate(self, update: ItemUpdate) -> None:
            nonlocal records_count
            item = update.getItemName()
            changed = {}
            for f in (BOOK_FIELDS if "bestlimit" in item else SYMBOL_FIELDS):
                if update.isValueChanged(f):
                    v = update.getValue(f)
                    changed[f] = v
                    full_state[item][f] = v

            rec = {
                "local_ts": time.time(),
                "item": item,
                "changed": changed,
                "full": dict(full_state[item]),
            }
            with out_file.open("a", encoding="utf-8") as f:
                f.write(json.dumps(rec, ensure_ascii=False) + "\n")
            records_count += 1
            if records_count % 10 == 0 or records_count <= 5:
                print(f"[LS update #{records_count}] {item} ({len(changed)} changed fields)")

    bestlimit_sub = Subscription("MERGE", [f"bestlimit:{isin}"], BOOK_FIELDS)
    bestlimit_sub.setDataAdapter("BESTLIMIT_ADAPTER")
    bestlimit_sub.setRequestedSnapshot("yes")
    bestlimit_sub.addListener(_SubListener())
    client.subscribe(bestlimit_sub)

    symbol_sub = Subscription("MERGE", [f"symbol:{isin}"], SYMBOL_FIELDS)
    symbol_sub.setDataAdapter("RLC_ADAPTER")
    symbol_sub.setRequestedSnapshot("yes")
    symbol_sub.addListener(_SubListener())
    client.subscribe(symbol_sub)

    client.connect()
    print(f"Stream running for {seconds}s... recording to {out_file}")
    await asyncio.sleep(seconds)

    client.disconnect()
    print(f"Stream probe completed. Captured {records_count} updates in {out_file}.")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="EasyTrader Broker Probe")
    subparsers = parser.add_subparsers(dest="subcommand", required=True)

    # REST subcommand
    p_rest = subparsers.add_parser("rest", help="Probe broker REST endpoints")
    p_rest.add_argument("--account", type=int, default=1, help="Account index")
    p_rest.add_argument("--isin", default="IRTKMOFD0001", help="Instrument ISIN (default: عیار)")
    p_rest.add_argument("--seconds", type=int, default=15, help="Duration in seconds")

    # Stream subcommand
    p_stream = subparsers.add_parser("stream", help="Probe broker Lightstreamer push stream")
    p_stream.add_argument("--account", type=int, default=1, help="Account index")
    p_stream.add_argument("--isin", default="IRTKMOFD0001", help="Instrument ISIN (default: عیار)")
    p_stream.add_argument("--seconds", type=int, default=20, help="Duration in seconds")
    p_stream.add_argument("--out", default="fixtures/ls_sample.jsonl", help="Output JSONL path")
    p_stream.add_argument("--server", default="https://ls.easytrader.ir/", help="Lightstreamer server URL")

    args = parser.parse_args(argv)

    if args.subcommand == "rest":
        return asyncio.run(probe_rest(args.account, args.isin, args.seconds))
    elif args.subcommand == "stream":
        return asyncio.run(probe_stream(args.account, args.isin, args.seconds, args.out, args.server))

    return 0


if __name__ == "__main__":
    ensure_utf8_stdio()
    sys.exit(main())
