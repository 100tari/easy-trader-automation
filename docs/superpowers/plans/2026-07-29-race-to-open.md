# Race-to-Open Continuous Retry Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Replace `4-concurrent-test.py`'s fixed-duration flat-rate send loop with a continuous, rate-capped retry loop that runs through the market-open boundary, classifies each response (accepted / not-yet-open / real failure), stops on an order cap or failure breaker instead of a blind duration, and logs every attempt for manual cross-day tuning.

**Architecture:** Single-file change to `4-concurrent-test.py` (no new source modules — matches the repo's existing single-file-per-script convention). One new test file for the one piece of pure, consequential logic (`classify_response`). No new dependencies — everything used is already imported or stdlib.

**Tech Stack:** Python 3.12, `asyncio`, `aiohttp`, stdlib `unittest`/`json`/`os`.

## Global Constraints

- Target file: `4-concurrent-test.py` only. `clock_test.py` is explicitly out of scope — do not touch it.
- `SAFE_RATE_PER_SEC = 30` — confirmed safe pre-open by the user's own real-world testing (not a guess; do not "conservatively" lower it).
- No new dependencies. `json` and `os` are stdlib; `aiohttp`/`asyncio`/`datetime` are already imported in the target file.
- `logs/` is git-ignored (already added to the repo's root `.gitignore`) — the logging this plan adds must write there, never committed.
- Out of scope, do not touch even though related: `ORDERS_TO_PLACE` contents, `make_order_payload`, `send_order`'s body, any language rewrite, colocation/VPS changes, a dry-run mode.
- Source spec: `docs/superpowers/specs/2026-07-29-race-to-open-design.md` — read it if anything below is ambiguous, it has the full rationale.
- **Hard prerequisite gate — read Task 1 before doing anything else.** A git repository now exists in this project (initialized 2026-07-29, previously there was none). `4-concurrent-test.py` currently contains a hardcoded live bearer token in the `HEADERS` dict. `plans/001-secure-auth-token.md` (a separate, already-written plan) externalizes it. **Committing this file before that lands would bake a live secret into permanent git history.**

---

### Task 1: Verify the token-externalization prerequisite before touching this file

**Files:** none modified — verification only.

**Interfaces:** none.

- [ ] **Step 1: Check whether the hardcoded token is still present**

Run: `grep -n '"authorization"' 4-concurrent-test.py`

Expected: the line shows a variable/expression (e.g. reads from `os.environ`), **not** a literal string starting with `"Bearer ey`.

- [ ] **Step 2: Gate on the result**

If the grep output still shows a literal `"Bearer ey..."` string: **STOP.** Do not proceed to Task 2 or any later task in this plan. Either execute `plans/001-secure-auth-token.md` first, or get explicit confirmation from the user that they accept a live token entering git history before continuing. This is not optional — it's the difference between a rotatable mistake and a permanent one.

If the grep output shows the token is already externalized (plan 001 has landed): proceed to Task 2.

---

### Task 2: Add `classify_response` with tests

**Files:**
- Modify: `4-concurrent-test.py` (add new function + two module-level constants, right after `send_order`, before the `# Rate-limited pacing loop` section header — i.e. after the current line 138, before current line 141)
- Test: `test_classify_response.py` (create, repo root)

**Interfaces:**
- Produces: `classify_response(status: int | None, data) -> str`, returning one of `"accepted"`, `"not_yet_open"`, `"real_failure"`. Also produces module-level `ACCEPT_ID_FIELDS` and `NOT_YET_OPEN_MARKERS` tuples in `4-concurrent-test.py`. Task 4 (`run_open_window`) consumes this function by name.

- [ ] **Step 1: Write the failing test**

Create `test_classify_response.py`:

```python
import importlib.util
import os
import unittest

os.environ.setdefault("EASYTRADER_BEARER_TOKEN", "test-dummy-token")

_spec = importlib.util.spec_from_file_location(
    "concurrent_test_module",
    os.path.join(os.path.dirname(os.path.abspath(__file__)), "4-concurrent-test.py"),
)
concurrent_test_module = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(concurrent_test_module)
classify_response = concurrent_test_module.classify_response


class TestClassifyResponse(unittest.TestCase):
    def test_accepted_with_id_field(self):
        self.assertEqual(classify_response(200, {"id": 123}), "accepted")

    def test_accepted_with_orderId_field(self):
        self.assertEqual(classify_response(201, {"orderId": "abc"}), "accepted")

    def test_accepted_with_order_id_snake_case(self):
        self.assertEqual(classify_response(200, {"order_id": "abc"}), "accepted")

    def test_2xx_without_id_field_is_real_failure(self):
        self.assertEqual(classify_response(200, {"message": "ok"}), "real_failure")

    def test_not_yet_open_market_marker(self):
        self.assertEqual(classify_response(400, {"error": "Market is not open"}), "not_yet_open")

    def test_not_yet_open_closed_marker(self):
        self.assertEqual(classify_response(400, {"error": "Exchange closed"}), "not_yet_open")

    def test_network_error_string_is_real_failure(self):
        self.assertEqual(classify_response(None, "Connection timeout"), "real_failure")

    def test_empty_dict_is_real_failure(self):
        self.assertEqual(classify_response(400, {}), "real_failure")


if __name__ == "__main__":
    unittest.main()
```

Note the `os.environ.setdefault("EASYTRADER_BEARER_TOKEN", ...)` before importing the module — plan 001 makes the module raise `SystemExit` at import time if that variable is unset, which would otherwise crash test collection.

- [ ] **Step 2: Run test to verify it fails**

Run: `python3 -m unittest test_classify_response.py -v`

Expected: FAIL/ERROR — `AttributeError: module 'concurrent_test_module' has no attribute 'classify_response'` (the function doesn't exist yet).

- [ ] **Step 3: Write the implementation**

In `4-concurrent-test.py`, insert this new section immediately after the `send_order` function (after the current line 138) and before the `# Rate-limited pacing loop` comment block:

```python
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
```

- [ ] **Step 4: Run test to verify it passes**

Run: `python3 -m unittest test_classify_response.py -v`

Expected: PASS, 8 tests, 0 failures.

- [ ] **Step 5: Commit**

```bash
git add 4-concurrent-test.py test_classify_response.py
git commit -m "feat: add classify_response for accepted/not_yet_open/real_failure"
```

---

### Task 3: Add `_epoch_today_at` and `log_attempt` helpers

**Files:**
- Modify: `4-concurrent-test.py` (add two new functions; no deletions in this task)

**Interfaces:**
- Consumes: nothing from Task 2.
- Produces: `_epoch_today_at(time_str: str) -> float` and `log_attempt(label: str, wall_send_time: float, rtt: float, status, data, classification: str) -> None`. Task 4 consumes both by name.

- [ ] **Step 1: Add `_epoch_today_at`**

Insert near the top of the file, directly after the `sleep_until` function (after current line 105):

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

This is a straight extraction of the existing inline logic currently in `main` (the day-rollover handling is identical) — it doesn't change behavior, just makes it reusable for two different time strings later.

- [ ] **Step 2: Add `log_attempt`, right after the `classify_response` section added in Task 2**

```python
# ---------------------------------------------------------------------------
# Structured logging (one JSONL file per day, under logs/ — gitignored)
# ---------------------------------------------------------------------------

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

Add `import json` and `import os` to the top of the file alongside the existing `import asyncio` / `import aiohttp` / `import time` lines (current lines 10-13).

- [ ] **Step 3: Verify the file still compiles**

Run: `python3 -m py_compile 4-concurrent-test.py`

Expected: exit 0, no output. (These are additive changes — nothing calls the new functions yet, so behavior is unchanged; this step only confirms no syntax errors.)

- [ ] **Step 4: Run the Task 2 test suite again to confirm nothing broke**

Run: `python3 -m unittest test_classify_response.py -v`

Expected: PASS, 8 tests, 0 failures (unaffected by this task's additions).

- [ ] **Step 5: Commit**

```bash
git add 4-concurrent-test.py
git commit -m "feat: add _epoch_today_at and log_attempt helpers"
```

---

### Task 4: Replace config, delete `check_clock`/`paced_run`, add `run_open_window`, rewire `main`

This is one task, not split further, because `main()` currently depends on `check_clock`, `paced_run`, and the three globals being replaced — splitting the deletion from the rewiring would leave the file in a broken runtime state partway through (py_compile would still pass, since Python doesn't statically check name references, but `main()` would raise `NameError` if run).

**Files:**
- Modify: `4-concurrent-test.py` (replace the module docstring, replace the config globals, delete `check_clock` + its header comment, delete `paced_run` + its header comment, replace `main`)

**Note on locating things:** the line numbers quoted below (36-38, 47-87, etc.) are from the *original* file, before Tasks 2-3 inserted new content earlier in the file. By this task, those insertions have shifted everything after them. Locate each target by its name/content (grep for the function or variable name) rather than trusting the quoted line numbers — they're there to help you find the right original block conceptually, not as literal current coordinates.

**Interfaces:**
- Consumes: `classify_response` (Task 2), `_epoch_today_at` and `log_attempt` (Task 3), and the existing unchanged `sleep_until`, `send_order`, `ORDERS_TO_PLACE`.
- Produces: `run_open_window(session, target_epoch, orders) -> (sent_count: int, accepted_count: int)`, and a rewired `main()`. Nothing later in this plan consumes these further — this is the last functional task.

- [ ] **Step 1: Update the module docstring**

It's the first thing in the file (lines 1-8 originally — still accurate since nothing before it has changed yet). Replace:

```python
"""
Precision-timed order submission script.
- Target: 08:44:59.000 local time
- Runs for 2 seconds, respecting the configured rate limit
- Uses a coarse-sleep + spin-wait hybrid for precision
- Reports clock offset for reference only (not used as a correction, since
  Date-header-based offset has ~1s quantization noise - see notes below)
"""
```

with:

```python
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
"""
```

- [ ] **Step 2: Replace the config globals**

Locate it: `grep -n "TARGET_TIME_STR\|RUN_DURATION_SEC\|REQUESTS_PER_SECOND" 4-concurrent-test.py` (originally lines 36-38). Replace:

```python
TARGET_TIME_STR = "08:44:57.500"   # local system time to begin sending
RUN_DURATION_SEC = 1.0            # how long to keep sending after target time
REQUESTS_PER_SECOND = 30          # <-- set to your broker's documented rate limit
```

with:

```python
RAMP_START_TIME = "08:44:57.500"   # start of continuous retry attempts
TARGET_OPEN_TIME = "08:45:00.000"  # true market open (server-side)
SAFE_RATE_PER_SEC = 30              # confirmed safe pre-open by real-world testing; applies to ALL attempts
ORDER_CAP = 8                        # stop once this many orders are CONFIRMED ACCEPTED
MAX_CONSECUTIVE_REAL_FAILURES = 5   # circuit breaker - "not_yet_open" does NOT count toward this
TAIL_MIN_SECONDS = 1.0               # floor for the post-open grace window before any RTT sample exists
```

Leave `ORDERS_TO_PLACE` (current lines 40-45) untouched.

- [ ] **Step 3: Delete `check_clock`**

Locate it: `grep -n "Clock check\|async def check_clock" 4-concurrent-test.py`. Delete the `# Clock check ...` header comment block immediately above it and the entire `check_clock` function body (originally lines 47-87 — see the note under "Files" above about why not to trust that number directly). Nothing else references `check_clock` after this task's `main()` rewrite in Step 5, so this is safe to remove outright.

- [ ] **Step 4: Delete `paced_run`, add `run_open_window` in its place**

Locate it: `grep -n "Rate-limited pacing loop\|async def paced_run" 4-concurrent-test.py`. Delete that header comment and the entire `paced_run` function (originally lines 141-166). Replace with:

```python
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
            consecutive_real_failures += 1

        log_attempt(label, wall_send_time, rtt, status, data, classification)

        order_idx += 1
        sent_count += 1
        next_send += interval

    return sent_count, accepted_count
```

- [ ] **Step 5: Rewire `main`**

Locate it: `grep -n "^async def main" 4-concurrent-test.py` (originally lines 173-199). Replace the whole function with:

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

- [ ] **Step 6: Verify the file compiles**

Run: `python3 -m py_compile 4-concurrent-test.py`

Expected: exit 0, no output.

- [ ] **Step 7: Verify no dangling references to deleted names**

Run: `grep -n "check_clock\|paced_run\|TARGET_TIME_STR\|RUN_DURATION_SEC\|REQUESTS_PER_SECOND" 4-concurrent-test.py`

Expected: no matches.

- [ ] **Step 8: Re-run the Task 2 test suite**

Run: `python3 -m unittest test_classify_response.py -v`

Expected: PASS, 8 tests, 0 failures — this task didn't touch `classify_response`.

- [ ] **Step 9: Manual trace (no live broker available outside real market hours — this replaces an automated integration test)**

Trace `run_open_window` by hand against each scenario and confirm the code produces the stated result:
- All responses classify `not_yet_open`, then eventually `accepted` × 8 → loop stops at Step 1's "Order cap reached" branch, `accepted_count == 8`.
- 5 consecutive `real_failure` responses (e.g. simulated auth error) → loop stops at the consecutive-failures branch before reaching `ORDER_CAP`.
- Wall clock passes `target_epoch + tail` with zero accepted and failures below threshold → loop stops at the tail-window branch.
- Zero RTT samples ever recorded (`latest_rtt` stays `None`) → confirm `tail` falls back to `TAIL_MIN_SECONDS` rather than raising (guards against `2 * None`).

- [ ] **Step 10: Commit**

```bash
git add 4-concurrent-test.py
git commit -m "feat: replace fixed-duration pacing with rate-capped retry loop through open"
```

---

### Task 5: Final full-file verification

**Files:** none modified — verification only.

**Interfaces:** none.

- [ ] **Step 1: Full syntax check**

Run: `python3 -m py_compile 4-concurrent-test.py`

Expected: exit 0.

- [ ] **Step 2: Full test suite**

Run: `python3 -m unittest test_classify_response.py -v`

Expected: PASS, 8 tests, 0 failures.

- [ ] **Step 3: Confirm scope boundaries held**

Run: `git diff --stat main -- clock_test.py` (or `git log --stat` if this is the first commit range) — expect no output / no changes to `clock_test.py`.

Run: `grep -n "ORDERS_TO_PLACE\s*=" -A6 4-concurrent-test.py` — expect the same 4 order entries as before this plan started (unchanged content), confirming `ORDERS_TO_PLACE` wasn't touched.

- [ ] **Step 4: Confirm `logs/` is ignored**

Run: `git check-ignore -v logs/run-test.jsonl 2>/dev/null || (mkdir -p logs && touch logs/run-test.jsonl && git check-ignore -v logs/run-test.jsonl && rm logs/run-test.jsonl)`

Expected: prints a match against the root `.gitignore`'s `logs/` line, confirming the log files this plan produces won't accidentally get committed.

- [ ] **Step 5: Report completion**

No commit needed for this task (verification only). Summarize to the user:
- All tasks done.
- `classify_response`'s two response-shape assumptions (`ACCEPT_ID_FIELDS`,
  `NOT_YET_OPEN_MARKERS`) still need correcting against the first real run's
  `logs/run-*.jsonl` output — don't silently assume they're correct.
- Reminder (not this plan's job, not code): verify/install `chrony` on
  whatever machine runs this script, and check `chronyc tracking` shows a
  small "System time" offset before relying on this for a real market open
  — see the "Operational prerequisite" section of
  `docs/superpowers/specs/2026-07-29-race-to-open-design.md`.
