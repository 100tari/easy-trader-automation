# Adaptive open-timing, burst pacing, and order cap — Design

**SUPERSEDED 2026-07-29 by
`docs/superpowers/specs/2026-07-29-race-to-open-design.md`.** This draft was
never fully reviewed/approved (a self-review caught a task double-counting
bug in the burst loop before user sign-off, and the conversation moved on to
a bigger redesign before it was fixed). The rate-limit assumption it was
built on (`REQUESTS_PER_SECOND = 20`, single calibrated burst instant) was
superseded once the real constraint was confirmed (`30/sec`, continuous
retries, no large burst to schedule). Kept here for history only — do not
implement from this file.

Target file: `4-concurrent-test.py`. `clock_test.py` is unaffected.

## Problem

`4-concurrent-test.py` currently:
- Measures latency once at script start (`check_clock`), explicitly "reference
  only" — never used to adjust anything, and typically measured minutes
  before the target time, so it says nothing about conditions at the moment
  that matters.
- Sends at a flat rate (`REQUESTS_PER_SECOND = 20`) spread evenly across a
  fixed `RUN_DURATION_SEC = 2.0` window starting at `TARGET_TIME_STR =
  "08:44:59.000"` — the pacing doesn't concentrate around the real open, and
  doesn't compensate for network latency at all.
- Never stops based on how many orders actually got placed — it always sends
  the full `RUN_DURATION_SEC` worth of requests regardless of outcome, using
  4 duplicate order specs cycled by index.

Goal: make timing "wiser" — measure latency close to the actual open instead
of once at startup, use that measurement to compensate send timing so
requests land at the broker as close to the true open as possible, burst
instead of pacing at a flat rate, and stop once a fixed number of orders are
confirmed placed (rather than running for a fixed duration regardless of
outcome).

## Config changes

```python
RAMP_START_TIME = "08:44:59.000"   # start latency probing + keep the connection warm
TARGET_OPEN_TIME = "08:45:00.000"  # true market open — the calibration target
ORDER_CAP = 8                       # stop once this many orders are CONFIRMED ACCEPTED
BURST_TAIL_MULTIPLIER = 2           # keep bursting until TARGET_OPEN_TIME + 2 x latest_rtt
MAX_CONSECUTIVE_FAILURES = 5        # circuit breaker: stop after N non-accepted in a row
```

`REQUESTS_PER_SECOND` (existing) is kept as-is and reused as the hard rate
ceiling during the burst — it's the broker's documented limit, not something
to exceed just because we're bursting instead of pacing evenly.

`TARGET_TIME_STR` and `RUN_DURATION_SEC` are removed — superseded by the
above.

## Components

### 1. Continuous latency probing (replaces the one-shot `check_clock` call in `main`)

`check_clock` (lines 52-87) currently runs once, before the long wait, and
its result is printed but not used. It's replaced by a probing loop that runs
*during* the final second before open (`RAMP_START_TIME` →
`TARGET_OPEN_TIME`), continuously updating a "latest sample" rather than
averaging across the whole run:

```python
async def probe_latency_until(session, url, stop_epoch, interval=0.1):
    """Continuously probes RTT/offset until stop_epoch (wall-clock epoch).
    Keeps only the most recent sample — no averaging, no outlier rejection.
    Congestion right before open is real signal, not noise, so the freshest
    reading is what calibration should use.
    Returns the last (rtt, offset) observed, or None if no sample landed.
    """
    latest = None
    while time.time() < stop_epoch:
        t0 = time.perf_counter()
        wall_t0 = time.time()
        try:
            async with session.head(url) as resp:
                date_header = resp.headers.get("Date")
        except Exception:
            date_header = None
        rtt = time.perf_counter() - t0
        if date_header:
            server_time = datetime.strptime(date_header, "%a, %d %b %Y %H:%M:%S %Z") \
                .replace(tzinfo=timezone.utc).timestamp()
            offset = (server_time + rtt / 2) - (wall_t0 + rtt)
            latest = (rtt, offset)
        else:
            # No Date header this sample — still keep RTT, no offset.
            latest = (rtt, latest[1] if latest else None)
        await asyncio.sleep(max(0, interval - (time.perf_counter() - t0)))
    return latest
```

This reuses the same `session` (and therefore the same `TCPConnector`) as the
rest of the run, so the TCP/TLS connection to the broker is kept warm right
up to the burst — no fresh handshake cost at the critical moment (confirmed
via aiohttp docs: a `ClientSession`'s connector pools and reuses connections
across requests by default).

`check_clock` itself is deleted — this loop supersedes it. `sync_clock` in
`clock_test.py` is untouched (separate standalone diagnostic script, out of
scope).

### 2. Calibration

```python
def compute_fire_time(target_epoch, latest_rtt):
    one_way = (latest_rtt / 2) if latest_rtt else 0.0
    return target_epoch - one_way
```

A plain duration (`latest_rtt / 2`) subtracted from a wall-clock instant —
no clock-domain mixing. `sleep_until()` (existing hybrid coarse-sleep +
spin-wait, lines 94-105) is reused unchanged to land on `fire_time`
precisely; it is **not** replaced with `asyncio.loop.call_at`, since that API
schedules against the event loop's own monotonic clock (`loop.time()`), a
different time domain than the wall-clock `TARGET_OPEN_TIME` this script
computes from local system time. Mixing those would silently miscalibrate
the fire time.

### 3. Adaptive burst (replaces `paced_run`, lines 145-166)

```python
async def adaptive_burst(session, target_epoch, latest_rtt, orders):
    interval = 1.0 / REQUESTS_PER_SECOND       # ceiling, not a spread-out cadence
    burst_end = target_epoch + BURST_TAIL_MULTIPLIER * (latest_rtt or 0.0)
    next_send = time.perf_counter()
    tasks = []
    order_idx = 0
    sent_count = 0
    accepted_count = 0
    consecutive_failures = 0

    while time.time() < burst_end:
        if accepted_count >= ORDER_CAP:
            print(f"Order cap reached ({accepted_count}/{ORDER_CAP} accepted) — stopping.")
            break
        if consecutive_failures >= MAX_CONSECUTIVE_FAILURES:
            print(f"{consecutive_failures} consecutive non-accepted responses — stopping burst.")
            break

        now = time.perf_counter()
        if now < next_send:
            await asyncio.sleep(next_send - now)
            continue

        order_spec = orders[order_idx % len(orders)]
        label = f"req#{sent_count + 1}"
        task = asyncio.create_task(send_order(session, order_spec, label))
        tasks.append(task)
        order_idx += 1
        sent_count += 1
        next_send += interval

        # Drain completed tasks to update accepted/failure counters as
        # responses arrive (requests may complete out of order).
        done = [t for t in tasks if t.done()]
        for t in done:
            status, data = t.result()
            if is_order_accepted(status, data):
                accepted_count += 1
                consecutive_failures = 0
            else:
                consecutive_failures += 1

    results = await asyncio.gather(*tasks, return_exceptions=True)
    return results, sent_count, accepted_count
```

In-flight requests already dispatched when a stop condition triggers are
allowed to finish naturally — nothing is force-cancelled, matching the
"cap counts sent/observed, no forced cancellation" choice already made for
this repo's risk profile.

### 4. Accept detection

```python
ACCEPT_ID_FIELDS = ("id", "orderId", "order_id")

def is_order_accepted(status, data):
    """2xx + an id-like field in the JSON body counts as accepted.
    ASSUMPTION — not yet verified against a real success response from this
    broker. Correct ACCEPT_ID_FIELDS (and this function) the first time a
    real accepted-order response is captured.
    """
    if status is None or not (200 <= status < 300):
        return False
    if not isinstance(data, dict):
        return False
    return any(field in data for field in ACCEPT_ID_FIELDS)
```

### 5. `main()` changes

```python
async def main():
    async with aiohttp.ClientSession() as session:
        ramp_epoch = _epoch_today_at(RAMP_START_TIME)
        target_epoch = _epoch_today_at(TARGET_OPEN_TIME)

        print(f"Waiting until ramp start {RAMP_START_TIME}...")
        sleep_until(ramp_epoch)

        print("Probing latency until open...")
        latest = await probe_latency_until(session, URL, target_epoch)
        latest_rtt = latest[0] if latest else None
        if latest_rtt:
            print(f"Latest RTT ≈ {latest_rtt*1000:.0f}ms")
        else:
            print("No usable latency sample — firing at target time uncompensated.")

        fire_time = compute_fire_time(target_epoch, latest_rtt)
        sleep_until(fire_time)

        print("Bursting...")
        results, sent_count, accepted_count = await adaptive_burst(
            session, target_epoch, latest_rtt, ORDERS_TO_PLACE
        )
        print(f"Done. Sent {sent_count}, accepted {accepted_count}/{ORDER_CAP} cap.")
```

`_epoch_today_at(time_str)` is a small helper factored out of the existing
inline `"%-m/%-d/%Y..."`-adjacent target-time parsing in the current `main`
(lines 178-186) so it can compute both `ramp_epoch` and `target_epoch` from
the two config strings without duplicating the parsing logic.

## Data flow

```
sleep_until(ramp_epoch)                      [blocking hybrid wait, existing]
  -> probe_latency_until(...)                [continuous, updates "latest" every ~100ms]
       -> latest_rtt
  -> compute_fire_time(target_epoch, latest_rtt)
  -> sleep_until(fire_time)                  [blocking hybrid wait, existing]
  -> adaptive_burst(...)                      [fires until cap OR tail window OR failure breaker]
       -> is_order_accepted() per response
```

## Error handling

- Per-request try/except in `send_order` is unchanged — network errors still
  return `(None, str(e))`, which `is_order_accepted` treats as not-accepted
  (counts toward the failure breaker).
- The failure breaker (`MAX_CONSECUTIVE_FAILURES = 5`) is the new safety net:
  protects against a run where the token is expired/invalid and no order
  will ever be accepted — without it, the cap logic alone would never
  trigger and the burst would run the entire tail window for nothing.
- If `probe_latency_until` gets zero usable samples (e.g. broker unreachable
  during the ramp window), `latest_rtt` is `None`, `compute_fire_time` falls
  back to firing exactly at `target_epoch` uncompensated, and the burst tail
  window falls back to just `target_epoch` (no tail extension) — this is
  called out explicitly in the printed output so it's visible at run time,
  not silently degraded.

## Testing

No test framework exists in this repo (personal live-trading utility, single
maintainer). Verification is:
- `python3 -m py_compile 4-concurrent-test.py` — syntax check.
- Manual dry-read: trace through `adaptive_burst` and `probe_latency_until`
  by hand against a few scenarios (all samples good; zero samples; cap hit
  early; all failures) since there's no live broker to test against outside
  real market hours.
- No dry-run mode is being added in this pass (explicitly declined) — first
  live use of this logic should be treated as the real test.

## Out of scope

- `clock_test.py` — untouched.
- The hardcoded-token issue — already tracked separately as
  `plans/001-secure-auth-token.md`.
- Any change to `ORDERS_TO_PLACE` contents/count, or to the order payload
  shape in `make_order_payload`.
- A dry-run/simulate mode (explicitly declined this round).
- Retrying/backoff on individual failed requests — the failure breaker stops
  the whole burst, it does not retry individual requests.

## Open assumption to verify

`is_order_accepted`'s field list (`id`, `orderId`, `order_id`) is a guess
pending a real captured success response from
`api-mts.orbis.easytrader.ir`. First real run's output should be used to
confirm or correct it.
