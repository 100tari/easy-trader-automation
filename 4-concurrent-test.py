"""
Precision-timed order submission script.
- Target: 08:44:59.000 local time
- Runs for 2 seconds, respecting the configured rate limit
- Uses a coarse-sleep + spin-wait hybrid for precision
- Reports clock offset for reference only (not used as a correction, since
  Date-header-based offset has ~1s quantization noise - see notes below)
- Requires EASYTRADER_BEARER_TOKEN environment variable (see .env.example)
"""

import asyncio
import aiohttp
import time
import json
import os
from datetime import datetime, timedelta, timezone

# ---------------------------------------------------------------------------
# TOKEN SETUP
# ---------------------------------------------------------------------------

BEARER_TOKEN = os.environ.get("EASYTRADER_BEARER_TOKEN")
if not BEARER_TOKEN:
    raise SystemExit(
        "EASYTRADER_BEARER_TOKEN is not set. Copy .env.example to .env, "
        "fill in the token, and export it (e.g. `export $(cat .env | xargs)`) "
        "before running this script."
    )

# ---------------------------------------------------------------------------
# CONFIG
# ---------------------------------------------------------------------------

URL = "https://api-mts.orbis.easytrader.ir/core/api/v2/order"

HEADERS = {
    "authorization": f"Bearer {BEARER_TOKEN}" if not BEARER_TOKEN.lower().startswith("bearer ") else BEARER_TOKEN,
    "content-type": "application/json",
    "accept": "application/json, text/plain, */*",
    "accept-language": "fa",
    "referer": "https://d.easytrader.ir/",
    "user-agent": "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/149.0.0.0 Safari/537.36",
    # Confirm these from DevTools request headers and add if required:
    # "x-api-key": "...",
    # "x-device-id": "...",
    # "shard": "...",
    # "customer-isin": "...",
    # "national-id": "...",
}

TARGET_TIME_STR = "08:44:57.500"   # local system time to begin sending
RUN_DURATION_SEC = 1.0            # how long to keep sending after target time
REQUESTS_PER_SECOND = 30          # <-- set to your broker's documented rate limit

ORDERS_TO_PLACE = [
    {"symbolIsin": "IRO7BTSP0001", "symbolName": "بتیس", "price": 2413, "quantity": 100000, "side": 0},
    {"symbolIsin": "IRO7BTSP0001", "symbolName": "بتیس", "price": 2413, "quantity": 100000, "side": 0},
    {"symbolIsin": "IRO7BTSP0001", "symbolName": "بتیس", "price": 2413, "quantity": 100000, "side": 0},
    {"symbolIsin": "IRO7BTSP0001", "symbolName": "بتیس", "price": 2413, "quantity": 100000, "side": 0},
]

# ---------------------------------------------------------------------------
# Clock check (reference only — see notes in previous discussion about
# Date-header quantization). Not used to shift the sleep target automatically.
# ---------------------------------------------------------------------------

async def check_clock(session, url, samples=6):
    measurements = []
    for _ in range(samples):
        t0 = time.perf_counter()
        wall_t0 = time.time()
        try:
            async with session.head(url) as resp:
                date_header = resp.headers.get("Date")
        except Exception:
            async with session.get(url) as resp:
                date_header = resp.headers.get("Date")
        t1 = time.perf_counter()
        rtt = t1 - t0

        if date_header:
            server_time = datetime.strptime(date_header, "%a, %d %b %Y %H:%M:%S %Z") \
                .replace(tzinfo=timezone.utc).timestamp()
            estimated_server_at_t1 = server_time + rtt / 2
            local_at_t1 = wall_t0 + rtt
            offset = estimated_server_at_t1 - local_at_t1
            measurements.append((offset, rtt))
        await asyncio.sleep(0.15)

    if not measurements:
        print("Clock check: no usable samples (Date header missing / cached responses).")
        return None

    measurements.sort(key=lambda m: m[1])
    best = measurements[:3]
    avg_offset = sum(m[0] for m in best) / len(best)
    avg_rtt = sum(m[1] for m in best) / len(best)
    max_rtt = max(m[1] for m in measurements)

    print(f"Clock check: offset ≈ {avg_offset*1000:.0f}ms (±1s uncertainty, reference only), "
          f"best RTT ≈ {avg_rtt*1000:.0f}ms, worst RTT ≈ {max_rtt*1000:.0f}ms")
    return avg_rtt, max_rtt


# ---------------------------------------------------------------------------
# High-precision sleep until a target time
# ---------------------------------------------------------------------------

def sleep_until(target_epoch_time, spin_wait_window=0.015):
    while True:
        now = time.time()
        remaining = target_epoch_time - now
        if remaining <= 0:
            return
        if remaining > spin_wait_window:
            time.sleep(remaining - spin_wait_window)
        else:
            while time.time() < target_epoch_time:
                pass
            return


def _epoch_today_at(time_str):
    now = datetime.now()
    h, m, s_ms = time_str.split(":")[0], time_str.split(":")[1], time_str.split(":")[2]
    s, ms = s_ms.split(".")
    target_dt = now.replace(hour=int(h), minute=int(m), second=int(s), microsecond=int(ms) * 1000)
    if target_dt < now:
        target_dt += timedelta(days=1)
    return target_dt.timestamp()


# ---------------------------------------------------------------------------
# Order construction + sending
# ---------------------------------------------------------------------------

def make_order_payload(order_spec):
    now_str = time.strftime("%-m/%-d/%Y, %-I:%M:%S %p")
    return {
        "price": order_spec["price"],
        "quantity": order_spec["quantity"],
        "side": order_spec.get("side", 0),
        "validityType": 0,
        "createDateTime": now_str,
        "symbolIsin": order_spec["symbolIsin"],
        "symbolName": order_spec["symbolName"],
        "orderModelType": 1,
        "orderFrom": 34,
    }


async def send_order(session, order_spec, label=""):
    payload = {"order": make_order_payload(order_spec)}
    t0 = time.perf_counter()
    try:
        async with session.post(URL, json=payload, headers=HEADERS) as resp:
            data = await resp.json()
            elapsed = time.perf_counter() - t0
            print(f"[{label}] t+{elapsed*1000:.1f}ms HTTP {resp.status} -> {data}")
            return resp.status, data
    except Exception as e:
        print(f"[{label}] ERROR: {e}")
        return None, str(e)


# ---------------------------------------------------------------------------
# Response classification
# ---------------------------------------------------------------------------

ACCEPT_ID_FIELDS = ("id", "orderId", "order_id")

# ASSUMPTION — not yet verified against real captured responses from this
# broker. Both this and ACCEPT_ID_FIELDS above need correcting from the
# first real run's logged raw response bodies (see log_attempt).
NOT_YET_OPEN_MARKERS = ("market", "not open", "closed")


def classify_response(status, data):
    """Returns "accepted" | "not_yet_open" | "real_failure"."""
    if status is not None and 200 <= status < 300 and isinstance(data, dict):
        if any(field in data for field in ACCEPT_ID_FIELDS):
            return "accepted"
    text = str(data).lower() if data is not None else ""
    if any(marker in text for marker in NOT_YET_OPEN_MARKERS):
        return "not_yet_open"
    return "real_failure"


# ---------------------------------------------------------------------------
# Structured logging (one JSONL file per day, under logs/ — gitignored)
# ---------------------------------------------------------------------------

def log_attempt(label, wall_send_time, rtt, status, data, classification):
    os.makedirs("logs", exist_ok=True)
    entry = {
        "label": label,
        "wall_time": datetime.fromtimestamp(wall_send_time).isoformat(timespec="milliseconds"),
        "rtt_ms": round(rtt * 1000, 1),
        "status": status,
        "classification": classification,
        "response": data,
    }
    date_str = datetime.now().strftime("%Y-%m-%d")
    with open(f"logs/run-{date_str}.jsonl", "a") as f:
        f.write(json.dumps(entry, ensure_ascii=False) + "\n")


# ---------------------------------------------------------------------------
# Rate-limited pacing loop
# ---------------------------------------------------------------------------

async def paced_run(session, duration_sec, requests_per_sec, orders):
    interval = 1.0 / requests_per_sec
    start = time.perf_counter()
    end = start + duration_sec
    next_send = start
    tasks = []
    order_idx = 0
    sent_count = 0

    while time.perf_counter() < end:
        now = time.perf_counter()
        if now >= next_send:
            order_spec = orders[order_idx % len(orders)]
            label = f"req#{sent_count+1}"
            tasks.append(asyncio.create_task(send_order(session, order_spec, label)))
            order_idx += 1
            sent_count += 1
            next_send += interval
        else:
            await asyncio.sleep(max(0, next_send - now - 0.002))

    return await asyncio.gather(*tasks, return_exceptions=True)


# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------

async def main():
    async with aiohttp.ClientSession() as session:
        print("Checking clock / latency (reference only)...")
        rtt_info = await check_clock(session, URL)

        # Compute target epoch time for today, local clock, no offset correction applied
        now = datetime.now()
        h, m, s_ms = TARGET_TIME_STR.split(":")[0], TARGET_TIME_STR.split(":")[1], TARGET_TIME_STR.split(":")[2]
        s, ms = s_ms.split(".")
        target_dt = now.replace(hour=int(h), minute=int(m), second=int(s), microsecond=int(ms) * 1000)
        if target_dt < now:
            target_dt += timedelta(days=1)

        target_epoch = target_dt.timestamp()
        print(f"Target time: {target_dt.isoformat()} (local system clock, no offset correction applied)")

        wait_seconds = target_epoch - time.time()
        if wait_seconds < 0:
            print("Warning: target time already passed for today — sending immediately.")
        else:
            print(f"Waiting {wait_seconds:.3f}s until target...")

        sleep_until(target_epoch)

        print(f"Target reached. Sending requests for {RUN_DURATION_SEC}s at {REQUESTS_PER_SECOND} req/s...")
        results = await paced_run(session, RUN_DURATION_SEC, REQUESTS_PER_SECOND, ORDERS_TO_PLACE)
        print(f"Done. Sent {len(results)} requests.")


if __name__ == "__main__":
    asyncio.run(main())