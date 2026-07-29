"""
Race-to-open order submission script.
- Sends continuously from RAMP_START_TIME through a tail window past
  TARGET_OPEN_TIME, at a fixed rate (SAFE_RATE_PER_SEC) - no separate probe
  phase, no single calibrated burst instant. Every attempt is a real order
  submission; pre-open attempts are expected to come back "not yet open".
- Uses a coarse-sleep + spin-wait hybrid (sleep_until) once, to land
  precisely on RAMP_START_TIME. Pacing between attempts after that uses
  plain asyncio.sleep - see docs/superpowers/specs/2026-07-29-race-to-open-design.md
  for why loop.call_at/the event loop's own clock is deliberately not used
  for the wall-clock target times here.
- Stops on whichever comes first: ORDER_CAP confirmed-accepted orders,
  MAX_CONSECUTIVE_REAL_FAILURES real (non "not-yet-open") failures in a
  row, or the tail window past TARGET_OPEN_TIME elapsing.
- Logs every attempt to logs/run-<date>.jsonl for manual cross-day tuning
  against the queue position observed in the broker's own app (not
  available programmatically).
- Requires EASYTRADER_BEARER_TOKEN environment variable (see .env.example)
"""

import asyncio
import aiohttp
import time
import json
import os
from datetime import datetime, timedelta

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

RAMP_START_TIME = "08:44:57.500"   # start of continuous retry attempts
TARGET_OPEN_TIME = "08:45:00.000"  # true market open (server-side)
SAFE_RATE_PER_SEC = 30              # confirmed safe pre-open by real-world testing; applies to ALL attempts
ORDER_CAP = 8                        # stop once this many orders are CONFIRMED ACCEPTED
MAX_CONSECUTIVE_REAL_FAILURES = 5   # circuit breaker - "not_yet_open" does NOT count toward this
TAIL_MIN_SECONDS = 1.0               # floor for the post-open grace window before any RTT sample exists

ORDERS_TO_PLACE = [
    {"symbolIsin": "IRO7BTSP0001", "symbolName": "بتیس", "price": 2413, "quantity": 100000, "side": 0},
    {"symbolIsin": "IRO7BTSP0001", "symbolName": "بتیس", "price": 2413, "quantity": 100000, "side": 0},
    {"symbolIsin": "IRO7BTSP0001", "symbolName": "بتیس", "price": 2413, "quantity": 100000, "side": 0},
    {"symbolIsin": "IRO7BTSP0001", "symbolName": "بتیس", "price": 2413, "quantity": 100000, "side": 0},
]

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
# Continuous rate-capped retry loop through the open boundary
# ---------------------------------------------------------------------------

async def run_open_window(session, target_epoch, orders):
    interval = 1.0 / SAFE_RATE_PER_SEC
    next_send = time.perf_counter()
    order_idx = 0
    sent_count = 0
    accepted_count = 0
    consecutive_real_failures = 0
    latest_rtt = None

    while True:
        now_wall = time.time()
        tail = max(TAIL_MIN_SECONDS, 2 * latest_rtt) if latest_rtt else TAIL_MIN_SECONDS
        if now_wall >= target_epoch + tail:
            print(f"Tail window elapsed ({tail:.2f}s past target) — stopping.")
            break
        if accepted_count >= ORDER_CAP:
            print(f"Order cap reached ({accepted_count}/{ORDER_CAP} accepted) — stopping.")
            break
        if consecutive_real_failures >= MAX_CONSECUTIVE_REAL_FAILURES:
            print(f"{consecutive_real_failures} consecutive real failures — stopping.")
            break

        now_perf = time.perf_counter()
        if now_perf < next_send:
            await asyncio.sleep(next_send - now_perf)
            continue

        order_spec = orders[order_idx % len(orders)]
        label = f"req#{sent_count + 1}"
        wall_send_time = time.time()
        t0 = time.perf_counter()
        status, data = await send_order(session, order_spec, label)
        rtt = time.perf_counter() - t0
        latest_rtt = rtt

        classification = classify_response(status, data)
        if classification == "accepted":
            accepted_count += 1
            consecutive_real_failures = 0
        elif classification == "not_yet_open":
            pass  # expected pre-open, not a failure
        else:
            if wall_send_time >= target_epoch:
                consecutive_real_failures += 1
            # else: pre-open real_failure — still logged below for later marker
            # calibration, but can't trip the breaker before the market has even
            # opened; we can't yet tell a genuine API problem from a marker miss.

        try:
            log_attempt(label, wall_send_time, rtt, status, data, classification)
        except Exception as e:
            print(f"[{label}] log_attempt failed (order sending continues): {e}")

        order_idx += 1
        sent_count += 1
        next_send += interval

    return sent_count, accepted_count


# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------

async def main():
    async with aiohttp.ClientSession() as session:
        ramp_epoch = _epoch_today_at(RAMP_START_TIME)
        target_epoch = _epoch_today_at(TARGET_OPEN_TIME)

        print(f"Waiting until ramp start {RAMP_START_TIME}...")
        sleep_until(ramp_epoch)

        print(f"Sending continuously at {SAFE_RATE_PER_SEC}/s until cap, failure breaker, or tail window ends...")
        sent_count, accepted_count = await run_open_window(session, target_epoch, ORDERS_TO_PLACE)
        print(f"Done. Sent {sent_count}, accepted {accepted_count}/{ORDER_CAP} cap.")


if __name__ == "__main__":
    asyncio.run(main())