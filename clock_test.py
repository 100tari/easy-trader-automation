"""
Standalone clock-offset / RTT test script.
Run this any time to check how well your local clock is aligned to the
broker's server clock, and how much round-trip latency to expect.
"""

import os
import asyncio
import aiohttp
import time
from datetime import datetime, timezone
from auth_helper import load_env
from broker_clock import get_clock_offset, query_ntp_pools

load_env()
URL = os.environ.get("URL", "https://api-mts.orbis.easytrader.ir/core/api/v2/order")
SAMPLES = 10
DELAY_BETWEEN_SAMPLES = 0.2  # seconds


async def sync_clock(session, url, samples=SAMPLES):
    measurements = []

    print(f"Taking {samples} samples against {url}\n")
    print(f"{'#':>3} {'RTT (ms)':>10} {'Offset (ms)':>13} {'Server Date header'}")
    print("-" * 60)

    for i in range(1, samples + 1):
        t0 = time.perf_counter()
        wall_t0 = time.time()
        date_header = None
        status = None
        try:
            async with session.head(url) as resp:
                date_header = resp.headers.get("Date")
                status = resp.status
        except Exception:
            try:
                async with session.get(url) as resp:
                    date_header = resp.headers.get("Date")
                    status = resp.status
            except Exception as e:
                print(f"{i:>3}  request failed: {e}")
                await asyncio.sleep(DELAY_BETWEEN_SAMPLES)
                continue

        t1 = time.perf_counter()
        rtt = t1 - t0

        if not date_header:
            print(f"{i:>3} {rtt*1000:>10.1f}  (no Date header, status={status})")
            await asyncio.sleep(DELAY_BETWEEN_SAMPLES)
            continue

        server_time = datetime.strptime(date_header, "%a, %d %b %Y %H:%M:%S %Z") \
            .replace(tzinfo=timezone.utc).timestamp()
        estimated_server_at_t1 = server_time + rtt / 2
        local_at_t1 = wall_t0 + rtt
        offset = estimated_server_at_t1 - local_at_t1

        measurements.append((offset, rtt))
        print(f"{i:>3} {rtt*1000:>10.1f} {offset*1000:>13.1f}  {date_header}  (status={status})")

        await asyncio.sleep(DELAY_BETWEEN_SAMPLES)

    if not measurements:
        print("\nNo usable samples — check connectivity / whether the endpoint returns a Date header.")
        return None, None

    measurements.sort(key=lambda m: m[1])  # sort by RTT ascending
    best = measurements[:3]
    avg_offset = sum(m[0] for m in best) / len(best)
    avg_rtt = sum(m[1] for m in best) / len(best)
    all_rtt = [m[1] for m in measurements]

    print("\n--- Summary ---")
    print(f"Samples collected: {len(measurements)}/{samples}")
    print(f"Min RTT: {min(all_rtt)*1000:.1f}ms | Max RTT: {max(all_rtt)*1000:.1f}ms")
    print(f"Best-3-of-{len(measurements)} avg RTT: {avg_rtt*1000:.1f}ms")
    print(f"Best-3-of-{len(measurements)} avg offset: {avg_offset*1000:.1f}ms "
          f"({'local clock is behind server' if avg_offset > 0 else 'local clock is ahead of server'})")
    print(f"\nNote: HTTP Date headers only carry 1-second resolution, so this offset")
    print(f"estimate is only reliable to about ±0.5-1s — good for catching gross clock")
    print(f"drift, not for sub-second precision. If the order endpoint returns a finer")
    print(f"timestamp in its JSON body somewhere, that would give a tighter estimate.")

    return avg_offset, avg_rtt


async def main():
    print("--- Network Time Protocol (NTP) Check ---")
    try:
        ntp_offset, ntp_rtt, ntp_host = query_ntp_pools()
        print(f"NTP server ({ntp_host}): offset = {ntp_offset*1000:+.1f} ms | RTT = {ntp_rtt*1000:.1f} ms")
        print(f"  ({'local clock behind NTP' if ntp_offset > 0 else 'local clock ahead of NTP'})\n")
    except Exception as e:
        print(f"NTP query failed: {e}\n")

    print("--- Broker HTTP Date Header Samples ---")
    async with aiohttp.ClientSession() as session:
        await sync_clock(session, URL)


if __name__ == "__main__":
    asyncio.run(main())