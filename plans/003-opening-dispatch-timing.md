# Plan 003: Opening-window dispatch timing

Status: implemented (Phases 0-3, 5 complete; 2026-11-30). Owner: unassigned.
Scope: `race_to_open/`, `broker/clock.py`, `tools/analyze_logs.py`, tests, README.

## 1. Problem

Live run 2026-11-30 (کاوان, 1 account, cap 10, `BASE_RATE_PER_SEC=4`):

- Result: 1 of 10 accepted. Queue position about 8,150, with 195,849,650 shares ahead. The exchange stamped the order `08:45:00`.
- Log facts (`logs/run-2026-11-30.jsonl`):
  - Clock sync: `offset=+180.9ms`, `rtt=240.4ms`, source `server-time`, measured on a cold connection.
  - Local target `08:44:59.819`. First send stamped `08:44:59.834`, i.e. about `08:45:00.015` server time.
  - First send's response time: `rtt_ms=1186.2`.
  - Run ended right after with `Done`, `accepted 1/10`.
- The same pattern occurred on 2026-11-29: 1.16 s response, 1 order.

### Root causes (ranked)

| # | Cause | Evidence | Code |
|---|---|---|---|
| C1 | First order is sent at or after server `T`, not before it. | Sent `+15 ms` local after target; offset correction is only as good as the cold, high-RTT sample. | `cli.py` clock sync, `runner.run_open_window` |
| C2 | Serial dispatch: the loop `await`s each response before scheduling the next send. A 1.1 s accept response pushes the next slot past `cutoff = target + tail_min_seconds (1.0 s)`, so the loop exits. | `runner.py` lines 236 and 205-207; only 1 order sent. | `runner.py` |
| C3 | Clock offset is unstable and biased. | Offsets across runs: -142, +157, +181, +925, +1041 ms. Cold-connection RTT is 240-250 ms; warm is 84 ms. The estimator assumes symmetric delay from a single sample. | `broker/clock.py` `query_server_time`, `get_clock_offset` |
| C4 | Early probing is penalised. A rejected early order arms the broker's 300 ms interval throttle (`13021`). | `docs/cheetahplus-market-open-investigation.md`; Nov 25 run: `11000` then `13021` 34 ms later. | Do not add probing. |

### Not established (must not be assumed)

- Whether the 1.1 s accept latency is broker-side or exchange-side. Whether `--batch-create` shortens it is unknown.
- Whether the 300 ms throttle is per account, per session, or per IP, and whether it counts arrival time or send time.
- Whether the broker checks "group state" before "interval". Orders arriving before open can return `11000` and still arm the throttle.

## 2. Goals and non-goals

Goals
1. The first order's server-side arrival lands within about 0-30 ms after `T`, with no order arriving before `T`.
2. A slow accepted response never ends the run early.
3. Clock offset estimate has a bounded, logged error.
4. Every run logs enough data to evaluate (1)-(3) offline.

Non-goals
- No probing before `T`.
- No raising order volume or lowering the 350 ms gap.
- No multi-account stagger (Phase 6) until throttle scope is measured.
- No change to token, lock or reconcile logic (`opening_run_lock`, `persist_opening_run`).

## 3. Process rules (project `AGENTS.md`)

- Strict red-green-refactor. Failing test first. No production code without one.
- One commit per phase task. Run `python -m unittest discover -p "test_*.py"` green before each commit.
- No live credentials, network or sleeps in tests. Use fakes and an injected clock.
- Every simplification gets a `ponytail:` comment naming its ceiling.

## 4. Phases

Do the phases in order. Each is independently shippable.

### Phase 0: Telemetry (no behaviour change)

Purpose: measure before and after. Everything below is judged by these fields.

Tasks
- T0.1 `log_attempt` (`runner.py`): add `send_mono_offset_ms` and `send_server_epoch_ms`. The latter is `wall_send_time + clock_offset`, so the server-side send time is visible per attempt. `run_open_window` needs to receive `clock_offset`. Add it as a keyword argument with default `0.0`.
- T0.2 `log_run_meta`: add `clock_samples` (count), `clock_best_rtt_ms`, `clock_spread_ms` (max-min of sampled offsets). Defaults are `None` until Phase 2.
- T0.3 `tools/analyze_logs.py`: print per-run `first_send_server - target_server` in ms and the time to first accepted response. Keep the existing no-payload-printing rule.

Tests: extend the log tests (`tests/test_log_parsing.py` or the closest existing file) to assert the new keys. Existing consumers must tolerate missing keys.

Done when: a simulated run produces the new fields and `analyze_logs` prints them for old logs without crashing.

### Phase 1: Non-blocking dispatch (fixes C2)

Design
- Replace "await send, then advance" with "schedule send, keep the slot clock". Slots are monotonic: `slot[k] = first_slot + k * gap`, where `gap = max(MIN_DISPATCH_GAP_SECONDS, interval)`.
- Each slot spawns `asyncio.create_task(_send_and_record(...))` and does not await it before the next slot.
- Cap accounting counts in-flight sends. Use the existing `scheduling.accounts_to_send(active, accepted_counts, in_flight, cap)`. An account stops receiving slots when `accepted + in_flight >= cap`.
- Cutoff applies to dispatch time only (`slot >= cutoff` stops scheduling). Wait for in-flight tasks to finish before returning, bounded by a hard timeout (`IN_FLIGHT_DRAIN_SECONDS`, default 5.0).
- Keep the safety behaviours from the serial loop, now evaluated as results land:
  - `order_interval` or `submission_hours`: stop scheduling new slots, drain in-flight, return.
  - `network_error` or `unknown`: stop scheduling new slots, drain, then raise `OpeningStateError` when `raise_on_uncertain` is set. State is persisted before the first dispatch as today (`before_first_dispatch`).
  - `invalid_price`: discard that account.
  - `real_failure`: per-account consecutive-failure limit.
- Keep the 350 ms floor between dispatch starts across accounts (shared, as today).

Tasks (each starts with a failing test)
- T1.1 Test: with a fake `send_fn` that sleeps 1.2 s on the first call, at least 2 sends are dispatched inside the cutoff window. Fails on the current code.
- T1.2 Test: in-flight accounting never exceeds `order_cap` (extend `tests/test_order_cap.py`, in particular `test_cap_not_exceeded_with_high_rtt`).
- T1.3 Test: `order_interval` on one in-flight result stops further scheduling. Slots after the stop are not sent.
- T1.4 Test: `network_error` / `unknown` raises `OpeningStateError` after the drain, and no new dispatch happens after the verdict is known.
- T1.5 Implement the loop, then refactor `run_open_window` into small functions (slot scheduling, result handling).
- T1.6 Re-run `tests/test_open_scheduling.py`, `tests/test_order_cap.py`, `tests/test_open_cli.py`, `tests/test_order_lifecycle.py`; update only assertions that encoded the serial behaviour, and note each in the commit message.

Risk: with sends no longer serial, a second send can leave before the first response. If the broker rejects it with `13021`, the run stops (existing rule). Mitigate by validating on the live run (Section 6) and keeping `MIN_DISPATCH_GAP_SECONDS >= 0.350`.

Done when: simulated 1.2 s accept latency yields multiple dispatches, the cap holds, safety stops still stop.

### Phase 2: Robust clock offset (fixes C3)

Design
- New `broker/clock.py` function `sample_server_time(session, base_url, token, n=8, spacing=0.15)`:
  - Runs on an already-warm connection (do one throwaway request first, discard it).
  - Returns all `(offset, rtt)` samples.
- Pure function `best_offset(samples)`:
  - Choose the sample with minimum RTT. Optionally median of the 3 lowest RTTs.
  - Return `(offset, rtt, spread)` where spread is max-min of offsets among the selected samples. It acts as the error bound.
- Estimator ordering stays: `server-time` first, NTP and HTTP Date as fallbacks. If spread exceeds `CLOCK_MAX_SPREAD_MS` (default 40), log a warning and fall back to the best available source. Never block the run.
- Time budget: sampling must finish before ramp; budget = `warmup_lead_seconds - 1.0`. Use `asyncio.wait_for`; keep the partial samples already collected.
- Wire into `cli.py` where `get_clock_offset` is called today. `warm_up_connections` should happen before sampling, so the offset and the order use the same connection.

Tasks
- T2.1 Test `best_offset`: picks min RTT; reports spread; empty list raises.
- T2.2 Test `sample_server_time` with a fake session: discards the first call, returns n samples, tolerates failures (returns what it has).
- T2.3 Test: `cli` uses sampled offset and logs `clock_samples`, `clock_best_rtt_ms`, `clock_spread_ms`.
- T2.4 Implement; add env `CLOCK_SAMPLES` (default 8) and `CLOCK_MAX_SPREAD_MS`.

Done when: on a fake session with asymmetric cold-start RTT, the chosen offset is the low-RTT warm one.

### Phase 3: Latency-compensated first shot (fixes C1)

Design
- Estimate one-way delay: `one_way = best_rtt / 2` from Phase 2 warm samples.
- First send slot (server time) = `T - lead`, where `lead = clamp(one_way - margin, 0, LEAD_MAX)`.
  - `margin` default 10 ms (`LEAD_MARGIN_MS`). `LEAD_MAX` default 60 ms (`LEAD_MAX_MS`).
  - Target is an arrival at about `T + 0..margin`, never before `T`. C4 says early arrival costs 300 ms.
- Setting `LEAD_COMPENSATION=0` disables it (lead = 0). Default on only after the live validation in Section 6. Until then ship default off.
- Implement as one pure function `first_slot(target_epoch, clock_offset, best_rtt, margin, lead_max)` in `scheduling.py`. `cli` passes its result as `target_epoch` to the runner.
- Remove the duplicated `ramp_epoch`-based first tick for the non-ramp case: when `BASE_RATE`-based ramp is off (`ramp_lead_sends == 0`), the first dispatch must be exactly `first_slot`.

Tasks
- T3.1 Test `first_slot`: lead is `clamp(rtt/2 - margin, 0, max)`, correct sign with offset, disabled returns the plain target.
- T3.2 Test: with the compensated target, the fake first dispatch happens at `T - lead` on the injected clock.
- T3.3 Test: a huge RTT (e.g. 1.2 s) is clamped to `LEAD_MAX`, not `600 ms`.
- T3.4 Implement; log `lead_ms` in `run_meta`.

Done when: unit tests green; `run_meta` shows `lead_ms`.

### Phase 4: Existing-path check, `--batch-create` evaluation

No code change unless the evaluation shows a win.

- T4.1 Using Phase 0 telemetry, run `--batch-create` and the normal path on separate trading days with identical configs.
- T4.2 Compare: time to first accepted response, server-time arrival, and final queue position (screenshot from the "جایگاه لحظه‌ای" popover via the `browse` tool, or `analyze_logs`).
- T4.3 Record the findings in `docs/superpowers/specs/` as a new findings note. Decide default path from the data.

### Phase 5: Docs

- T5.1 README: update "Dispatch" (step 5) and "Offline Log Calibration" sections: non-blocking dispatch, the new env vars (`CLOCK_SAMPLES`, `CLOCK_MAX_SPREAD_MS`, `LEAD_COMPENSATION`, `LEAD_MARGIN_MS`, `LEAD_MAX_MS`, `IN_FLIGHT_DRAIN_SECONDS`).
- T5.2 `.env.example` entries for each new variable.
- T5.3 Update `plans/README.md` with this plan.

### Phase 6: Multi-account stagger (deferred)

Prerequisite: measured throttle scope (per account vs shared). Test on a non-critical symbol during a live session with two accounts: send A, send B 50 ms later, read both results. Only then relax the shared gap in `runner.py`. Do not start before the evidence exists.

## 5. Order of work and commits

1. Phase 0 (T0.1-T0.3), 1 commit.
2. Phase 1 (T1.1-T1.6), 1-2 commits.
3. Phase 2 (T2.1-T2.4), 1 commit.
4. Phase 3 (T3.1-T3.4), 1 commit. Default off.
5. Phase 5 docs, 1 commit.
6. Live validation (Section 6), then flip the Phase 3 default if the data supports it.
7. Phase 4 and Phase 6 as evidence allows.

## 6. Live validation protocol (08:45 opening, real money)

Run one opening per variant. Order sizes stay at current config; do not raise caps.

| Run | Config | Collect |
|---|---|---|
| A | Phase 0-2 only, `LEAD_COMPENSATION=0` | `analyze_logs` output, `clock_spread_ms`, number of dispatches, time to first accepted response |
| B | Phase 3 on, `LEAD_MARGIN_MS=10` | same, plus any `11000` or `13021` replies |
| C (optional) | B + `--batch-create` | same |

Always take a screenshot of the order's "جایگاه لحظه‌ای" and "حجم پیش رو" after the run (browse tool: EasyTrader orders tab, hover the order row).

Pass criteria
- No order is rejected with `11000` caused by arriving before open in B.
- First dispatch server time is within `T - LEAD_MAX` to `T`.
- Number of dispatches in the window is greater than 1 when the first response is slow.
- Rank (حجم پیش رو) is better than the 2026-11-30 baseline of 195,849,650. A single run is noisy; treat this as supporting evidence, not proof.

Rollback: set `LEAD_COMPENSATION=0`. Phase 1 has no flag; if it misbehaves, revert its commit.

## 7. Risks

| Risk | Mitigation |
|---|---|
| Early arrival rejected (`11000`) and the 300 ms throttle arms. | Margin 10 ms, lead clamp, default off until validated, rollback flag. |
| Second send before the first response triggers `13021`. | Existing stop rule; 350 ms floor retained; live validation. |
| Offset sampling uses time needed by warm-up. | Time-boxed with `wait_for`, partial samples kept, fallback sources. |
| Warm RTT (reject path, about 50 ms) underestimates the accept path (about 1.1 s). | Lead is clamped to `LEAD_MAX`; accept-path latency is not used for lead. |
| Test flakiness from real time. | Inject clock and sleep functions; no real sleeps over 50 ms. |

## 8. Acceptance (whole plan)

- All new unit tests green plus the full suite (`python -m unittest discover -p "test_*.py"`).
- Simulated slow-accept run: at least 2 dispatches within the cutoff window; cap never exceeded.
- `analyze_logs` prints first-send-vs-target and time-to-first-accept for new and old logs.
- README and `.env.example` document every new setting.
