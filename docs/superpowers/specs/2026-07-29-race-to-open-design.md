# Race-to-open: continuous rate-capped retries with cap/breaker/telemetry — Design

Status: approved by user 2026-07-29 (sections confirmed in conversation), ready
for `writing-plans`.

Target file: `4-concurrent-test.py`. `clock_test.py` is unaffected.

Supersedes: `docs/superpowers/specs/2026-07-28-adaptive-open-timing-design.md`
(see "Superseded design" note at the end of this file for what carried
forward and what changed).

## Problem

The account competes with many other traders to get an order in as close to
the exact market-open instant (server-side `08:45:00`) as possible, on a
FIFO/price-time-priority queue (confirmed via research: this matches how
"queued stock" allocation works — earlier genuinely wins, unlike randomized
consumer queue systems). This morning's manual/scripted attempt landed at
queue position ~300.

Constraints established in this design session:
- **No colocation available right now** — the script runs from a home
  connection; infra-location optimization is out of scope for this pass.
- **Rate limit**: the account has been tested at `30` requests/sec pre-open
  without errors (confirmed by the user), so `SAFE_RATE_PER_SEC = 30` is the
  basis for this design — not the more conservative `3/sec` considered
  earlier in this same conversation before that confirmation.
- **No programmatic queue-position signal** — the position (~300) is only
  visible in the broker's own app/website, not in the API response. Tuning
  across days has to happen by a human cross-referencing that UI number
  against this script's logs, not automatically.
- The existing manual process already sends real order attempts starting
  ~2.5s before open and expects early ones to be rejected as "not open yet"
  until one lands after the real open — this design automates exactly that
  process, it doesn't invent a new one.

Goal: replace the fixed-duration flat-rate `paced_run` with a continuous,
rate-capped retry loop that runs through the open boundary, classifies each
response (accepted / not-yet-open / real failure), stops on a sane cap or
failure condition instead of a blind fixed duration, and logs enough detail
per attempt for the user to manually tune timing across multiple trading
days.

## Current state (verified by reading the file directly before writing this)

`4-concurrent-test.py`, current on-disk content relevant to this plan:

```python
TARGET_TIME_STR = "08:44:57.500"   # local system time to begin sending
RUN_DURATION_SEC = 1.0            # how long to keep sending after target time
REQUESTS_PER_SECOND = 30          # <-- set to your broker's documented rate limit

ORDERS_TO_PLACE = [
    {"symbolIsin": "IRO7BTSP0001", "symbolName": "بتیس", "price": 2413, "quantity": 100000, "side": 0},
    {"symbolIsin": "IRO7BTSP0001", "symbolName": "بتیس", "price": 2413, "quantity": 100000, "side": 0},
    {"symbolIsin": "IRO7BTSP0001", "symbolName": "بتیس", "price": 2413, "quantity": 100000, "side": 0},
    {"symbolIsin": "IRO7BTSP0001", "symbolName": "بتیس", "price": 2413, "quantity": 100000, "side": 0},
]
```
(lines 36-45 as of this writing — **do not change `ORDERS_TO_PLACE` contents,
out of scope**.)

- `check_clock` (lines 52-87): one-shot latency/offset probe run once at
  startup, explicitly reference-only, result never used to adjust anything.
  **Deleted by this plan** — superseded by continuous per-attempt RTT
  tracking inside the new retry loop.
- `sleep_until` (lines 94-105): hybrid coarse-sleep + spin-wait, wall-clock
  based (`time.time()`). **Kept unchanged** — still the correct tool to land
  precisely on `ramp_epoch`. Confirmed in the prior design session that this
  should *not* be replaced with `asyncio.loop.call_at`, since that API uses
  the event loop's own monotonic clock (`loop.time()`), a different time
  domain than the wall-clock target this script computes from local system
  time — mixing them would silently miscalibrate.
- `make_order_payload` / `send_order` (lines 112-138): **unchanged**, still
  the single per-request send path.
- `paced_run` (lines 145-166): fixed-duration flat-rate loop. **Deleted**,
  replaced by the new continuous retry loop described below.
- `main` (lines 173-199): rewired per "Components" below.
- `HEADERS` (lines 21-34) still contains a hardcoded bearer token — this is
  the subject of `plans/001-secure-auth-token.md`, already written,
  **not yet executed**. This plan does not touch `HEADERS`. Recommended
  (not hard-blocking) to land plan 001 first since both plans touch the same
  file — reduces merge friction, not a functional dependency.

## Config changes

Replace the three removed globals with:

```python
RAMP_START_TIME = "08:44:57.500"   # start of continuous retry attempts
TARGET_OPEN_TIME = "08:45:00.000"  # true market open (server-side)
SAFE_RATE_PER_SEC = 30              # confirmed safe pre-open; applies to ALL attempts, pre- and post-open
ORDER_CAP = 8                        # stop once this many orders are CONFIRMED ACCEPTED
MAX_CONSECUTIVE_REAL_FAILURES = 5   # circuit breaker — "not_yet_open" does NOT count toward this
TAIL_MIN_SECONDS = 1.0               # floor for the post-open grace window before any RTT sample exists
```

`RUN_DURATION_SEC` and `REQUESTS_PER_SECOND` are removed — superseded by the
above. `ORDERS_TO_PLACE` is untouched.

## Components

### 1. `classify_response(status, data)` (new)

```python
ACCEPT_ID_FIELDS = ("id", "orderId", "order_id")

# ASSUMPTION — not yet verified against real captured responses from this
# broker. Both patterns below need correcting from the first real run's
# logged raw response bodies (see "Structured logging").
NOT_YET_OPEN_MARKERS = ("market", "not open", "closed")  # substring match, case-insensitive, over str(data)

def classify_response(status, data):
    """Returns "accepted" | "not_yet_open" | "real_failure"."""
    if status is not None and 200 <= status < 300 and isinstance(data, dict):
        if any(field in data for field in ACCEPT_ID_FIELDS):
            return "accepted"
    text = str(data).lower() if data is not None else ""
    if any(marker in text for marker in NOT_YET_OPEN_MARKERS):
        return "not_yet_open"
    return "real_failure"
```

Order of checks matters: accepted-detection first (a 2xx with an id field is
unambiguous), then the not-yet-open substring check, then everything else
(network exceptions, unexpected 4xx/5xx, malformed bodies) falls through to
`real_failure` — conservative by design, since we can't positively confirm
"this was just early" for anything that doesn't match the marker.

### 2. Continuous retry loop (replaces `paced_run`)

```python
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
            consecutive_real_failures += 1

        log_attempt(label, wall_send_time, rtt, status, data, classification)

        order_idx += 1
        sent_count += 1
        next_send += interval

    return sent_count, accepted_count
```

Note this `await`s `send_order` directly (sequential, not `create_task`
fire-and-forget) — at `SAFE_RATE_PER_SEC = 30` the interval is ~33ms, and RTT
to this broker has been observed in the tens-of-ms range in earlier
`check_clock` output, so requests mostly complete within their own slot.
This is a deliberate simplification vs. the previous design's concurrent
`create_task` approach: it makes response classification trivially ordered
(no double-counting risk — the bug caught in prior self-review can't recur
because there's no completed-task list to mis-scan), at the cost of
slightly under-shooting `SAFE_RATE_PER_SEC` if any single RTT exceeds the
interval. Acceptable tradeoff — correctness over squeezing the exact last
request/sec.

### 3. Structured logging (new)

```python
import json
import os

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
```

`logs/` is already covered by the `.gitignore` written for plan 001. One
JSONL file per calendar day, appended per attempt. This is the substitute
for a live queue-position signal: after checking the observed queue
position in the broker's app each morning, the user cross-references it
against this log to judge whether timing improved.

### 4. `main()` rewiring

`_epoch_today_at` is a faithful extraction of the existing inline parsing
logic at lines 178-186 of the current file (same day-rollover handling via
`if target_dt < now: target_dt += timedelta(days=1)`), just made reusable
for both `RAMP_START_TIME` and `TARGET_OPEN_TIME`:

```python
def _epoch_today_at(time_str):
    now = datetime.now()
    h, m, s_ms = time_str.split(":")[0], time_str.split(":")[1], time_str.split(":")[2]
    s, ms = s_ms.split(".")
    target_dt = now.replace(hour=int(h), minute=int(m), second=int(s), microsecond=int(ms) * 1000)
    if target_dt < now:
        target_dt += timedelta(days=1)
    return target_dt.timestamp()
```

```python
async def main():
    async with aiohttp.ClientSession() as session:
        ramp_epoch = _epoch_today_at(RAMP_START_TIME)
        target_epoch = _epoch_today_at(TARGET_OPEN_TIME)

        print(f"Waiting until ramp start {RAMP_START_TIME}...")
        sleep_until(ramp_epoch)

        print(f"Sending continuously at {SAFE_RATE_PER_SEC}/s until cap, failure breaker, or tail window ends...")
        sent_count, accepted_count = await run_open_window(session, target_epoch, ORDERS_TO_PLACE)
        print(f"Done. Sent {sent_count}, accepted {accepted_count}/{ORDER_CAP} cap.")
```

`_epoch_today_at(time_str)` is a small helper factored out of the existing
inline parsing logic currently in `main` (lines 178-186 in the current
file) so it can compute both `ramp_epoch` and `target_epoch` without
duplicating that parsing twice.

## Operational prerequisite (not code — do this yourself, not the executor)

Verify or install `chrony` on whatever machine runs this script; check
`chronyc tracking` shows a small "System time" offset before relying on
this for a real market open. This is the accuracy floor under everything
else in this design — no amount of code fixes a wrong wall clock. Typical
internet-synced accuracy is low-single-digit milliseconds; that's the
realistic floor without colocation or hardware timestamping.

## Data flow

```
sleep_until(ramp_epoch)                         [existing hybrid wait, unchanged]
  -> run_open_window(...)
       loop: send_order -> classify_response -> update counters -> log_attempt
       stops on: ORDER_CAP reached, OR consecutive_real_failures >= MAX, OR
                 wall-clock > target_epoch + max(TAIL_MIN_SECONDS, 2*latest_rtt)
  -> print summary
```

## Error handling

`send_order`'s existing try/except is unchanged (returns `(None, str(e))` on
network errors). `classify_response(None, "<error string>")` falls through
to `real_failure` — conservative, since we can't distinguish a network
error from a real rejection.

## Testing

No test framework exists in this repo generally (personal script,
single maintainer). This plan adds exactly one test file, because
`classify_response` is pure logic with real financial consequences if wrong
(misclassifying `accepted` as `real_failure` trips the breaker too early;
misclassifying the reverse could let a rejection silently count as
progress):

- `test_classify_response.py`, stdlib `unittest`, no new dependency.
- Cases: a 2xx body with each of the three `ACCEPT_ID_FIELDS`; a 2xx body
  with none of them (→ `real_failure`, not `not_yet_open`, since it doesn't
  match the not-yet-open markers either — worth a named test case to make
  this deliberate, not accidental); a body containing each `NOT_YET_OPEN_MARKERS`
  substring; a `None`/exception-string input (→ `real_failure`); an empty
  dict.
- Verification: `python3 -m unittest test_classify_response.py` → all pass.

Everything else: `python3 -m py_compile 4-concurrent-test.py`, plus manual
trace of `run_open_window` against the scenarios: all `not_yet_open` then
one `accepted`; cap hit early; failure breaker trips; tail window elapses
with zero samples ever received.

## Scope

**In scope**: `4-concurrent-test.py` (delete `check_clock`/`paced_run`, add
`classify_response`/`run_open_window`/`log_attempt`/`_epoch_today_at`,
rewire `main`, replace the three config globals). New file
`test_classify_response.py`. New `logs/` directory (created at runtime, not
committed — already gitignored via plan 001's `.gitignore`).

**Out of scope**:
- `clock_test.py` — untouched.
- `HEADERS` / the hardcoded token — `plans/001-secure-auth-token.md`'s job.
- `ORDERS_TO_PLACE` contents, `make_order_payload`, `send_order` bodies.
- Any language rewrite (Go/C++) — explicitly deferred pending real telemetry
  from this plan's logging.
- Colocation / VPS relocation — explicitly out of scope, not available now.
- A dry-run mode — declined in the prior design session; first live use is
  the real test, same as today's manual process.

## Superseded design

`2026-07-28-adaptive-open-timing-design.md` proposed a single calibrated
"fire instant" (`target_epoch - latest_rtt/2`) followed by a burst, sized
against a `REQUESTS_PER_SECOND = 20` assumption. Once the actual rate
constraint was confirmed in this session (`30/sec`, safe pre-open, per the
user's own testing) that model no longer fit: at that rate there's no
large burst to schedule — the right strategy is continuous attempts at the
max safe cadence straight through the boundary, which is simpler and
matches the user's existing manual process exactly. What carried forward
from the old design: connection reuse via a single `ClientSession` (already
true in the code, keeps TLS/TCP warm across attempts), and the
wall-clock-vs-monotonic-clock caution around `sleep_until`. The old spec
file should be marked superseded rather than left implying it's still the
plan of record.
