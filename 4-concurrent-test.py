"""
Race-to-open order submission script.
- Sends continuously from RAMP_START_TIME through a tail window past
  TARGET_OPEN_TIME - no separate probe phase, no single calibrated burst
  instant. Every attempt is a real order submission; pre-open attempts are
  expected to come back "not yet open".
- Send rate is shaped (BASE_RATE_PER_SEC -> PEAK_RATE_PER_SEC -> back down),
  not flat, and sending does NOT wait for a request's response before the
  next one is scheduled (see run_open_window docstring for why: with the
  old wait-then-send pattern, the effective interval was
  max(configured interval, RTT), which can make a single request "straddle"
  a true acceptance window narrower than round-trip latency).
- Uses a coarse-sleep + spin-wait hybrid (sleep_until) once, to land
  precisely on RAMP_START_TIME. Pacing between send ticks after that uses
  plain asyncio.sleep - see docs/superpowers/specs/2026-07-29-race-to-open-design.md
  for why loop.call_at/the event loop's own clock is deliberately not used
  for the wall-clock target times here.
- Stops scheduling NEW sends on whichever comes first: ORDER_CAP confirmed-
  accepted orders, MAX_CONSECUTIVE_REAL_FAILURES real (non "not-yet-open")
  failures in a row, or the tail window past TARGET_OPEN_TIME elapsing --
  then drains whatever's still in flight. Sends don't wait for responses,
  but a new send is only allowed while accepted + in-flight < ORDER_CAP
  (see accounts_to_send), so the cap cannot be overshot; handle_overfill()
  remains as a safety net.
- Logs every attempt to logs/run-<date>.jsonl, plus one run_meta line per
  invocation (ramp/target time, rates, cap) -- see analyze_logs.py for
  turning several days of these into calibration numbers.
- Requires EASYTRADER_BEARER_TOKEN environment variable (see .env.example)
"""

import asyncio
import aiohttp
import time
import json
import os
import argparse
import pytse_client as tse
from datetime import datetime, timedelta

# ---------------------------------------------------------------------------
# CONFIGURATION LOADING
# ---------------------------------------------------------------------------

from auth_helper import get_valid_token, is_token_valid, load_env

load_env()

URL = os.environ.get("URL", "https://api-mts.orbis.easytrader.ir/core/api/v2/order")
RAMP_START_TIME = os.environ.get("RAMP_START_TIME", "08:44:57.500")
TARGET_OPEN_TIME = os.environ.get("TARGET_OPEN_TIME", "08:45:00.000")
SAFE_RATE_PER_SEC = float(os.environ.get("SAFE_RATE_PER_SEC", "30"))
ORDER_CAP = int(os.environ.get("ORDER_CAP", "8"))
MAX_CONSECUTIVE_REAL_FAILURES = int(os.environ.get("MAX_CONSECUTIVE_REAL_FAILURES", "5"))
TAIL_MIN_SECONDS = float(os.environ.get("TAIL_MIN_SECONDS", "1.0"))

# --- Rate shaping ---------------------------------------------------------
# Instead of one flat rate across the whole ramp, the send rate is a
# piecewise-linear curve: BASE_RATE_PER_SEC out at the edges, ramping up to
# PEAK_RATE_PER_SEC approaching TARGET_OPEN_TIME, held for PEAK_HOLD_SECONDS,
# then tapering back down to BASE_RATE_PER_SEC over RATE_TAPER_SECONDS. This
# spends more of the request budget where the true open is actually likely
# to be, instead of spreading it evenly across the whole ramp window.
# Defaults make PEAK == BASE == SAFE_RATE_PER_SEC, i.e. flat, matching the
# previous behavior -- there's no real calibration data yet (no logged run
# has captured an actual open event) to justify concentrating the rate
# anywhere specific. Once analyze_logs.py has a few real-open-day logs to
# work with, raise PEAK_RATE_PER_SEC and narrow the hold/taper based on the
# observed offset distribution.
BASE_RATE_PER_SEC = float(os.environ.get("BASE_RATE_PER_SEC", str(SAFE_RATE_PER_SEC)))
PEAK_RATE_PER_SEC = float(os.environ.get("PEAK_RATE_PER_SEC", str(SAFE_RATE_PER_SEC)))
PEAK_HOLD_SECONDS = float(os.environ.get("PEAK_HOLD_SECONDS", "0.3"))
RATE_TAPER_SECONDS = float(os.environ.get("RATE_TAPER_SECONDS", "1.0"))

# How long before RAMP_START_TIME to warm up connections. aiohttp's default
# keepalive_timeout is 15s, so warming up too early (e.g. right at script
# start, which can be 5-10 minutes before ramp start per the README) means
# the pooled connections go idle and get closed before they're ever used.
# We instead sleep to (ramp_epoch - WARMUP_LEAD_SECONDS), warm up there,
# then do the final precision sleep_until(ramp_epoch).
WARMUP_LEAD_SECONDS = float(os.environ.get("WARMUP_LEAD_SECONDS", "5.0"))
CONNECTOR_KEEPALIVE_SECONDS = float(os.environ.get("CONNECTOR_KEEPALIVE_SECONDS", "30.0"))

# Tokens must stay valid through target + tail + this margin. A cached
# token that would expire sooner is replaced before the run, and every token
# is re-checked TOKEN_REFRESH_LEAD_SECONDS before warm-up (long enough for an
# interactive re-login) in case the script was started hours early.
TOKEN_MARGIN_SECONDS = float(os.environ.get("TOKEN_MARGIN_SECONDS", "120"))
TOKEN_REFRESH_LEAD_SECONDS = float(os.environ.get("TOKEN_REFRESH_LEAD_SECONDS", "300"))

NUM_ACCOUNTS = int(os.environ.get("NUM_ACCOUNTS", "1"))

ORDERS_TO_PLACE_JSON = os.environ.get("ORDERS_TO_PLACE", "[]")
try:
    ORDERS_TO_PLACE = json.loads(ORDERS_TO_PLACE_JSON)
except Exception as e:
    raise SystemExit(f"Error parsing ORDERS_TO_PLACE JSON: {e}")


def resolve_orders(orders_list):
    """
    Resolves symbolIsin, symbolName, and price limits for any order specs
    that specify a "symbol" instead of direct details.
    """
    resolved_list = []
    for order in orders_list:
        resolved = dict(order)
        if "symbol" in resolved:
            symbol = resolved["symbol"]

            # Normalize side up front -- needed whether or not a live TSE
            # lookup happens below.
            side = resolved.get("side", 0)
            if isinstance(side, str):
                if side.lower() == "buy":
                    side = 0
                elif side.lower() == "sell":
                    side = 1
            resolved["side"] = side

            # A "symbol" key doesn't necessarily mean resolution is still
            # needed: the GUI's orders panel already resolves symbolIsin/
            # symbolName/price (via its own richer resolver, which has a
            # TSETMC HTTP fallback this pytse_client-only lookup below does
            # not) and saves all of it to ORDERS_TO_PLACE alongside "symbol"
            # for display purposes. Re-resolving here via bare tse.Ticker()
            # in that case is not just redundant -- it's *weaker* than the
            # GUI's resolution, so it can fail (SystemExit, aborting the
            # entire order batch) on a symbol the GUI already successfully
            # resolved via its fallback path. Only hit tse.Ticker() when
            # something is actually still missing.
            needs_lookup = (
                "symbolIsin" not in resolved
                or "symbolName" not in resolved
                or "price" not in resolved
                or resolved.get("price") in ("max_limit", "min_limit")
            )

            if not needs_lookup:
                resolved["price"] = int(resolved["price"])
                print(f"[TSE] Using already-resolved details for {symbol} -> {resolved['symbolName']} ({resolved['symbolIsin']}) | Price: {resolved['price']}")
                resolved_list.append(resolved)
                continue

            print(f"[TSE] Resolving details for symbol: {symbol} using pytse-client...")
            try:
                ticker = tse.Ticker(symbol)

                # Resolve ISIN
                if "symbolIsin" not in resolved:
                    if hasattr(ticker, "instrument_id") and ticker.instrument_id:
                        resolved["symbolIsin"] = ticker.instrument_id
                    else:
                        raise ValueError(f"Ticker {symbol} has no valid instrument_id.")

                # Resolve NAME
                if "symbolName" not in resolved:
                    resolved["symbolName"] = ticker.title if ticker.title else symbol

                # Resolve price
                if "price" not in resolved or resolved["price"] in ("max_limit", "min_limit"):
                    if side == 0:
                        resolved["price"] = int(ticker.sta_max)
                    else:
                        resolved["price"] = int(ticker.sta_min)
                else:
                    resolved["price"] = int(resolved["price"])

                print(f"[TSE] Resolved {symbol} -> {resolved['symbolName']} ({resolved['symbolIsin']}) | Price: {resolved['price']}")
            except Exception as e:
                raise SystemExit(f"Error: Failed to resolve symbol {symbol} details: {e}")
        else:
            required_fields = ("symbolIsin", "symbolName", "price", "quantity")
            for field in required_fields:
                if field not in resolved:
                    raise SystemExit(f"Error: Order spec must contain either 'symbol' or '{field}' key.")
            side = resolved.get("side", 0)
            if isinstance(side, str):
                if side.lower() == "buy":
                    side = 0
                elif side.lower() == "sell":
                    side = 1
            resolved["side"] = side
            resolved["price"] = int(resolved["price"])
            
        resolved_list.append(resolved)
    return resolved_list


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


def _dt_today_at(time_str, now):
    """Parses HH:MM[:SS[.fraction]] -- seconds and the fractional part are
    both optional so hand-typed times (e.g. from the GUI) don't need to
    match the .env.example format exactly. Returns today's datetime at that
    time without rolling to tomorrow."""
    parts = time_str.strip().split(":")
    if len(parts) < 2:
        raise ValueError(f"Invalid time {time_str!r}: expected HH:MM[:SS[.fraction]]")

    h, m = int(parts[0]), int(parts[1])
    second = 0
    microsecond = 0
    if len(parts) >= 3:
        sec_part = parts[2]
        if "." in sec_part:
            s_str, frac_str = sec_part.split(".", 1)
            second = int(s_str) if s_str else 0
            microsecond = int((frac_str + "000000")[:6])
        else:
            second = int(sec_part)

    return now.replace(hour=h, minute=m, second=second, microsecond=microsecond)


def _epoch_today_at(time_str, now=None):
    now = now or datetime.now()
    target_dt = _dt_today_at(time_str, now)
    if target_dt < now:
        target_dt += timedelta(days=1)
    return target_dt.timestamp()


def resolve_run_epochs(ramp_str, target_str, now=None):
    """Returns (ramp_epoch, target_epoch). The day roll is decided by the
    target alone: if the target time has already passed today, both move to
    tomorrow; otherwise both stay today even if the ramp start is already a
    few ms in the past (then sending just starts immediately). Rolling each
    independently split them across days when run in the gap between ramp
    and target, and the script then silently waited ~24h."""
    now = now or datetime.now()
    ramp_dt = _dt_today_at(ramp_str, now)
    target_dt = _dt_today_at(target_str, now)
    if target_dt < now:
        ramp_dt += timedelta(days=1)
        target_dt += timedelta(days=1)
    return ramp_dt.timestamp(), target_dt.timestamp()


# ---------------------------------------------------------------------------
# Order construction + sending
# ---------------------------------------------------------------------------

def format_create_datetime(epoch):
    """Same output as strftime("%-m/%-d/%Y, %-I:%M:%S %p") but portable: the
    "%-" no-padding flag is glibc-only (raises on Windows) and %p follows the
    locale."""
    dt = datetime.fromtimestamp(epoch)
    hour12 = dt.hour % 12 or 12
    meridiem = "PM" if dt.hour >= 12 else "AM"
    return f"{dt.month}/{dt.day}/{dt.year}, {hour12}:{dt.minute:02d}:{dt.second:02d} {meridiem}"


def make_order_payload(order_spec):
    now_str = format_create_datetime(time.time())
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


async def send_order(session, order_spec, headers, label=""):
    t0 = time.perf_counter()
    try:
        payload = {"order": make_order_payload(order_spec)}
        async with session.post(URL, json=payload, headers=headers) as resp:
            try:
                data = await resp.json()
            except (aiohttp.ContentTypeError, json.JSONDecodeError):
                # Broker didn't send valid JSON (plain text, HTML error page,
                # etc.) — fall back to raw text so classify_response can
                # still see and match against the real body instead of an
                # exception message.
                data = await resp.text()
            elapsed = time.perf_counter() - t0
            print(f"[{label}] t+{elapsed*1000:.1f}ms HTTP {resp.status} -> {data}")
            return resp.status, data
    except Exception as e:
        print(f"[{label}] ERROR: {e}")
        return None, str(e)


async def warm_up_connections(session, headers_list):
    """Pre-establish TCP+TLS connections to the broker before the real burst.

    aiohttp connects lazily on first request, so without this the very
    first requests at RAMP_START_TIME would pay full DNS+TCP+TLS handshake
    cost — 50-300ms of unpredictable extra latency on exactly the requests
    that matter most. A HEAD (or GET, if HEAD isn't supported) is enough to
    populate the connection pool; aiohttp's pool is keyed by (host, port,
    ssl), not by auth header, so it doesn't matter which account's headers
    warm which pooled connection as long as enough connections are open
    concurrently to cover NUM_ACCOUNTS simultaneous requests per tick.
    """
    async def _warm(headers, idx):
        try:
            async with session.head(URL, headers=headers) as resp:
                await resp.read()
        except Exception:
            try:
                async with session.get(URL, headers=headers) as resp:
                    await resp.read()
            except Exception as e:
                print(f"[warmup acc#{idx+1}] failed (non-fatal): {e}")

    await asyncio.gather(*(_warm(h, i) for i, h in enumerate(headers_list)))


# ---------------------------------------------------------------------------
# Response classification
# ---------------------------------------------------------------------------

ACCEPT_ID_FIELDS = ("id", "orderId", "order_id")

# CONFIRMED 2026-08-03 (see logs/run-2026-08-03.jsonl): every attempt sent
# outside the valid submission window returns HTTP 200 with a body shaped
# like {"isSuccessful": false, "id": "", "message": "<this>", "omsError": null}.
# That run spanned 21:11-21:56 local time (well outside trading hours) and
# got this exact message on all 209/209 attempts, which is consistent with
# it being the broker's generic "not a valid time to submit this order"
# response rather than a hard/permanent rejection — so it's classified as
# not_yet_open, not real_failure. Note the zero-width non-joiner (U+200C)
# between "می" and "باشد" — an earlier version of this string was missing
# it and never matched anything as a result.
NOT_YET_OPEN_MARKERS = (
    "محدوده زمانی سفارش معتبر نمی\u200cباشد",
)

# No confirmed hard-rejection (bad price tick, insufficient funds, invalid
# symbol, etc.) message text yet. Deliberately left empty: an unmatched
# failure falls into "unknown" (see classify_response), not real_failure,
# so the circuit breaker can't be tripped by a message we haven't actually
# seen and verified. Populate this once a genuine hard rejection is
# captured during real market hours.
REAL_FAILURE_MARKERS = ()


def classify_response(status, data):
    """Returns "accepted" | "not_yet_open" | "real_failure" | "unknown" | "network_error".

    - "network_error": no HTTP response at all (exception in send_order,
      e.g. connection refused/timeout). Categorically different from the
      buckets below — the broker never got to render a verdict.
    - "accepted": broker confirmed the order. Checked via isSuccessful is
      True (the confirmed schema field) with a defensive fallback onto a
      truthy id/orderId/order_id for endpoints/brokers that signal success
      differently. Truthy, not just "key present" — an empty string id is
      NOT an accept (this exact case caused the 209/209 false-accept bug
      in the 2026-08-03 log).
    - "not_yet_open" / "real_failure": matched against confirmed marker
      text (see comments above). Anything else falls to "unknown" rather
      than being guessed at, since guessing wrong here has previously
      caused the breaker to fire on the wrong thing.
    """
    if status is None:
        return "network_error"

    if 200 <= status < 300 and isinstance(data, dict):
        if data.get("isSuccessful") is True:
            return "accepted"
        if any(data.get(field) for field in ACCEPT_ID_FIELDS):
            return "accepted"

    # IMPORTANT: don't build this via str(data) when data is a dict. str()
    # on a dict/list calls repr() on each nested string, and Python's
    # repr() escapes non-printable Unicode (e.g. the zero-width non-joiner,
    # U+200C, which is common in ordinary Persian text) as the literal
    # 6-character sequence \u200c instead of leaving the real character in
    # place. That silently breaks substring matching against exactly the
    # kind of text these markers need to match. Pull the actual string
    # fields out directly instead.
    if isinstance(data, dict):
        text = " ".join(str(v) for v in data.values() if isinstance(v, str)).lower()
    else:
        text = str(data).lower() if data is not None else ""
    if any(marker.lower() in text for marker in REAL_FAILURE_MARKERS):
        return "real_failure"
    if any(marker.lower() in text for marker in NOT_YET_OPEN_MARKERS):
        return "not_yet_open"
    return "unknown"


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


def log_run_meta(ramp_epoch, target_epoch):
    """Logs one metadata line per invocation of run_open_window, so an
    offline pass (analyze_logs.py) can later compute each account's actual
    acceptance offset relative to *this run's* TARGET_OPEN_TIME/ramp config
    without having to hardcode it. Kept in the same JSONL file/format as
    log_attempt (distinguished by "type": "run_meta") for simplicity."""
    os.makedirs("logs", exist_ok=True)
    entry = {
        "type": "run_meta",
        "ramp_time": datetime.fromtimestamp(ramp_epoch).isoformat(timespec="milliseconds"),
        "target_time": datetime.fromtimestamp(target_epoch).isoformat(timespec="milliseconds"),
        "safe_rate_per_sec": SAFE_RATE_PER_SEC,
        "base_rate_per_sec": BASE_RATE_PER_SEC,
        "peak_rate_per_sec": PEAK_RATE_PER_SEC,
        "order_cap": ORDER_CAP,
        "num_accounts": NUM_ACCOUNTS,
    }
    date_str = datetime.now().strftime("%Y-%m-%d")
    with open(f"logs/run-{date_str}.jsonl", "a") as f:
        f.write(json.dumps(entry, ensure_ascii=False) + "\n")


# ---------------------------------------------------------------------------
# Rate shaping
# ---------------------------------------------------------------------------

def compute_send_interval(now_wall, ramp_epoch, target_epoch):
    """Returns seconds until the next send tick, given a piecewise-linear
    rate curve (see BASE_RATE_PER_SEC / PEAK_RATE_PER_SEC comments above)."""
    if now_wall <= ramp_epoch or target_epoch <= ramp_epoch:
        rate = BASE_RATE_PER_SEC
    elif now_wall < target_epoch:
        frac = (now_wall - ramp_epoch) / (target_epoch - ramp_epoch)
        rate = BASE_RATE_PER_SEC + frac * (PEAK_RATE_PER_SEC - BASE_RATE_PER_SEC)
    elif now_wall < target_epoch + PEAK_HOLD_SECONDS:
        rate = PEAK_RATE_PER_SEC
    elif now_wall < target_epoch + PEAK_HOLD_SECONDS + RATE_TAPER_SECONDS:
        frac = (now_wall - (target_epoch + PEAK_HOLD_SECONDS)) / RATE_TAPER_SECONDS
        rate = PEAK_RATE_PER_SEC - frac * (PEAK_RATE_PER_SEC - BASE_RATE_PER_SEC)
    else:
        rate = BASE_RATE_PER_SEC
    rate = max(rate, 0.1)  # guard against div-by-zero / negative from bad config
    return 1.0 / rate


# ---------------------------------------------------------------------------
# Overfill handling
# ---------------------------------------------------------------------------

async def handle_overfill(idx, label, data):
    """Fires when a completed response pushes an account's accepted count
    past ORDER_CAP -- possible now that requests are in flight concurrently
    rather than one-at-a-time (see run_open_window). This is NOT wired up
    to actually cancel the excess order: there is no confirmed cancel-order
    endpoint/payload for this broker in this codebase yet. Wire this up
    once you've captured one (network tab during a manual cancel in the
    broker's own app). Until then this only logs loudly so it isn't missed
    -- check/cancel manually in the broker app if it fires."""
    print(
        f"[{label}] *** OVERFILL *** account #{idx+1} accepted an order past "
        f"ORDER_CAP. No cancel endpoint is configured -- check the broker app "
        f"and cancel the excess manually if needed. Response: {data}"
    )


# ---------------------------------------------------------------------------
# Continuous rate-capped retry loop through the open boundary
# ---------------------------------------------------------------------------

def accounts_to_send(active_accounts, accepted_counts, in_flight, cap):
    """Accounts allowed a NEW send this tick. An account's worst-case
    exposure is accepted + still-in-flight (any in-flight request may yet be
    accepted), so a send is only allowed while that sum is below the cap.
    This is what makes ORDER_CAP a real bound: the old post-hoc check ran on
    response arrival, by which time RTT x rate requests were already out
    (logs of 2026-08-19/26: 21/27/30 orders accepted against a cap of 8)."""
    return [
        idx for idx in sorted(active_accounts)
        if accepted_counts[idx] + in_flight[idx] < cap
    ]


async def run_open_window(session, ramp_epoch, target_epoch, orders, headers_list):
    """
    Fires requests on a rate-shaped schedule WITHOUT waiting for each
    request's response before sending the next one. Previously, a batch of
    concurrent requests was `await asyncio.gather(...)`'d in the main loop
    before the next batch could be scheduled -- meaning the real pacing
    interval was effectively max(configured interval, RTT), not the
    configured interval. If the broker's true acceptance window is narrower
    than round-trip latency, a single request-then-wait stream can
    "straddle" it: sent just before the window, response lands just after,
    and nothing was ever in flight *at* the real instant.

    Now: a pacing loop just fires new requests as asyncio Tasks (fire and
    forget) according to the shaped rate, and a separate non-blocking reap
    step drains whichever tasks have already completed on each iteration.
    Multiple requests per account can be genuinely in flight at once. This
    trades a small new risk -- accepting more than one order for the same
    intended position if several concurrent in-flight requests all land
    inside the real window -- for a better chance of having *something* land
    inside a narrow window at all. See handle_overfill() for what happens
    if that trade-off actually fires.
    """
    order_idx = 0
    sent_count = 0
    latest_rtt = None

    num_accs = len(headers_list)
    accepted_counts = [0] * num_accs
    consecutive_failures = [0] * num_accs
    in_flight = [0] * num_accs  # sent, response not yet processed
    active_accounts = set(range(num_accs))  # still eligible for NEW sends
    pending = set()  # in-flight asyncio.Task objects not yet reaped

    next_send = time.perf_counter()

    async def _tracked_send(idx, label, wall_send_time, t0_perf, order_spec, headers):
        status, data = await send_order(session, order_spec, headers, label)
        return idx, label, wall_send_time, t0_perf, status, data

    async def _process(idx, label, wall_send_time, t0_perf, status, data):
        nonlocal latest_rtt
        rtt = time.perf_counter() - t0_perf
        latest_rtt = rtt
        in_flight[idx] -= 1
        classification = classify_response(status, data)

        if classification == "accepted":
            accepted_counts[idx] += 1
            consecutive_failures[idx] = 0
            if accepted_counts[idx] > ORDER_CAP:
                await handle_overfill(idx, label, data)
        elif classification in ("real_failure", "network_error"):
            # Only these two count toward the breaker -- see classify_response
            # comments for why "not_yet_open" and "unknown" don't.
            if wall_send_time >= target_epoch:
                consecutive_failures[idx] += 1
        elif classification == "unknown":
            print(f"[{label}] UNCLASSIFIED response — not counted toward breaker: {data}")

        try:
            log_attempt(label, wall_send_time, rtt, status, data, classification)
        except Exception as e:
            print(f"[{label}] log_attempt failed: {e}")

        if idx in active_accounts:
            if accepted_counts[idx] >= ORDER_CAP:
                print(f"Account #{idx+1} order cap reached ({accepted_counts[idx]}/{ORDER_CAP}) — no longer scheduling new sends.")
                active_accounts.discard(idx)
            elif consecutive_failures[idx] >= MAX_CONSECUTIVE_REAL_FAILURES:
                print(f"Account #{idx+1} reached max failures ({consecutive_failures[idx]}) — no longer scheduling new sends.")
                active_accounts.discard(idx)

    async def _reap(wait_for_all=False):
        nonlocal pending
        if not pending:
            return
        if wait_for_all:
            done, pending_ = await asyncio.wait(pending)
        else:
            done, pending_ = await asyncio.wait(pending, timeout=0)
        pending = pending_
        for task in done:
            idx, label, wall_send_time, t0_perf, status, data = await task
            await _process(idx, label, wall_send_time, t0_perf, status, data)

    while active_accounts or pending:
        now_wall = time.time()
        tail = max(TAIL_MIN_SECONDS, 2 * latest_rtt) if latest_rtt else TAIL_MIN_SECONDS
        past_tail = now_wall >= target_epoch + tail

        if past_tail or not active_accounts:
            if past_tail and active_accounts:
                print(f"Tail window elapsed ({tail:.2f}s past target) — no longer scheduling new sends.")
                active_accounts.clear()
            # Nothing left to schedule; just drain whatever's still in flight.
            await _reap(wait_for_all=True)
            break

        now_perf = time.perf_counter()
        if now_perf < next_send:
            await _reap(wait_for_all=False)
            sleep_for = next_send - time.perf_counter()
            if sleep_for > 0:
                await asyncio.sleep(min(sleep_for, 0.01))
            continue

        eligible = accounts_to_send(active_accounts, accepted_counts, in_flight, ORDER_CAP)
        if not eligible:
            # Every active account is at its accepted+in-flight budget; wait
            # for responses to free slots (or to confirm the cap) instead of
            # spending this tick.
            await _reap(wait_for_all=False)
            await asyncio.sleep(0.002)
            continue

        order_spec = orders[order_idx % len(orders)]
        wall_send_time = time.time()
        t0_perf = time.perf_counter()

        for idx in eligible:
            in_flight[idx] += 1
            label = f"acc#{idx+1}-req#{sent_count + 1}"
            task = asyncio.create_task(
                _tracked_send(idx, label, wall_send_time, t0_perf, order_spec, headers_list[idx])
            )
            pending.add(task)

        order_idx += 1
        sent_count += 1
        next_send += compute_send_interval(wall_send_time, ramp_epoch, target_epoch)

        await _reap(wait_for_all=False)

    return sent_count, accepted_counts


# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------

def token_required_seconds(target_epoch, now=None):
    """How long a token must remain valid, counted from `now`, to be safe for
    this run: until the target plus the minimum tail plus a margin."""
    now = time.time() if now is None else now
    return max(0.0, target_epoch - now) + TAIL_MIN_SECONDS + TOKEN_MARGIN_SECONDS


def token_covers_run(token, target_epoch, now=None):
    """Hard check: token is still valid when the minimum tail window past the
    target ends (the margin is only for deciding when to refresh)."""
    now = time.time() if now is None else now
    needed = max(0.0, target_epoch - now) + TAIL_MIN_SECONDS
    return bool(token) and is_token_valid(token, buffer_seconds=needed)


async def acquire_tokens(horizon_epoch):
    tokens = []
    for i in range(1, NUM_ACCOUNTS + 1):
        token = await get_valid_token(i, min_valid_seconds=token_required_seconds(horizon_epoch))
        if not token:
            raise SystemExit(f"Error: Failed to obtain valid token for Account #{i}")
        tokens.append(token)
    return tokens


def build_headers(token):
    return {
        "authorization": token if token.lower().startswith("bearer ") else f"Bearer {token}",
        "content-type": "application/json",
        "accept": "application/json, text/plain, */*",
        "accept-language": "fa",
        "referer": "https://d.easytrader.ir/",
        "user-agent": "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/149.0.0.0 Safari/537.36",
    }


async def main():
    parser = argparse.ArgumentParser(description="EasyTrader High-Precision Trading Automation")
    parser.add_argument("--now", action="store_true", help="Execute order burst immediately without waiting for start time.")
    args = parser.parse_args()

    # Resolve target orders using pytse-client at startup
    global ORDERS_TO_PLACE
    ORDERS_TO_PLACE = resolve_orders(ORDERS_TO_PLACE)

    if args.now:
        horizon_epoch = time.time()
    else:
        ramp_epoch, target_epoch = resolve_run_epochs(RAMP_START_TIME, TARGET_OPEN_TIME)
        horizon_epoch = target_epoch

    # Tokens: fetched now against the run's end time, then re-checked shortly
    # before warm-up so a long wait can't leave them expiring mid-run.
    tokens = await acquire_tokens(horizon_epoch)
    if not args.now:
        refresh_epoch = ramp_epoch - WARMUP_LEAD_SECONDS - TOKEN_REFRESH_LEAD_SECONDS
        if refresh_epoch > time.time():
            print(f"Waiting until token re-check (~{TOKEN_REFRESH_LEAD_SECONDS:.0f}s before warm-up)...")
            sleep_until(refresh_epoch)
        tokens = await acquire_tokens(horizon_epoch)
    for i, token in enumerate(tokens, 1):
        if not token_covers_run(token, horizon_epoch):
            raise SystemExit(f"Error: token for Account #{i} expires before the run ends. Log in again and retry.")
    headers_list = [build_headers(t) for t in tokens]

    connector = aiohttp.TCPConnector(
        # In-flight requests are bounded by ORDER_CAP per account (see
        # accounts_to_send), so a pool this size never queues a request
        # client-side. The old limit (10) silently queued sends once
        # rate x RTT exceeded it, inflating logged RTT and delaying sends.
        limit_per_host=max(NUM_ACCOUNTS * ORDER_CAP, 10),
        ttl_dns_cache=300,
        keepalive_timeout=CONNECTOR_KEEPALIVE_SECONDS,
    )
    async with aiohttp.ClientSession(connector=connector) as session:
        if args.now:
            ramp_epoch = time.time()
            target_epoch = time.time()
            print("Bypassing sleep wait and executing order burst immediately (--now mode)...")
            print("Warming up connections...")
            await warm_up_connections(session, headers_list)
        else:
            warmup_epoch = ramp_epoch - WARMUP_LEAD_SECONDS

            if warmup_epoch > time.time():
                print(f"Waiting until warm-up time (~{WARMUP_LEAD_SECONDS:.1f}s before ramp start)...")
                sleep_until(warmup_epoch)

            print("Warming up connections...")
            await warm_up_connections(session, headers_list)

            print(f"Waiting until ramp start {RAMP_START_TIME}...")
            sleep_until(ramp_epoch)

        print(f"Sending for {NUM_ACCOUNTS} accounts, rate-shaped {BASE_RATE_PER_SEC}->{PEAK_RATE_PER_SEC}/s, not waiting on responses between sends...")
        try:
            log_run_meta(ramp_epoch, target_epoch)
        except Exception as e:
            print(f"log_run_meta failed (non-fatal): {e}")
        sent_count, accepted_counts = await run_open_window(session, ramp_epoch, target_epoch, ORDERS_TO_PLACE, headers_list)

        print("Done.")
        for idx, count in enumerate(accepted_counts):
            print(f"Account #{idx+1}: accepted {count}/{ORDER_CAP} cap.")

if __name__ == "__main__":
    asyncio.run(main())
