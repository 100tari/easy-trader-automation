"""Opening-window order submission, connection warm-up, and JSONL logging."""
import asyncio
from contextlib import contextmanager
from datetime import datetime
from functools import partial
import json
import os
from pathlib import Path
import time
from uuid import uuid4

from broker.orders import send_order
from broker.drafts import batch_create_orders, stage_drafts
from broker.clock import mts_base_from_order_url
from race_to_open.config import RunConfig
from race_to_open.scheduling import (
    accounts_to_send,
    compute_send_interval,
    next_slot,
    step_quantity,
)
from race_to_open.verdict import classify_open_attempt

# The observed broker minimum was 300 ms. Neither its scope nor its arrival
# clock is established, so use a conservative run-wide client dispatch floor.
MIN_DISPATCH_GAP_SECONDS = 0.350


class OpeningStateError(RuntimeError):
    pass


def opening_state_path() -> Path:
    return Path("logs/opening-unresolved.json").resolve()


@contextmanager
def opening_run_lock(state_path: Path):
    """Keep another opening runner or reconciliation out until this process exits."""
    state_path.parent.mkdir(parents=True, exist_ok=True)
    with state_path.with_suffix(".lock").open("a+b") as lock:
        try:
            if os.name == "nt":
                import msvcrt

                lock.seek(0)
                msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl

                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as exc:
            raise OpeningStateError("An opening run is active or its lock is unavailable.") from exc
        yield


def read_unresolved_opening_run(state_path: Path) -> str | None:
    try:
        return state_path.read_text(encoding="utf-8", errors="replace")
    except FileNotFoundError:
        return None


def reconcile_opening_run(state_path: Path, *, reviewed: str | None = None) -> bool:
    with opening_run_lock(state_path):
        current = read_unresolved_opening_run(state_path)
        if reviewed is not None and reviewed != current:
            raise OpeningStateError("The opening run changed; review its broker orders again.")
        if current is None:
            return False
        state_path.unlink()
        return True


def persist_opening_run(state_path: Path, config: RunConfig, orders: list[dict], target_epoch: float | None) -> None:
    with state_path.open("x", encoding="utf-8") as state:
        json.dump({
            "run_id": uuid4().hex,
            "started_at": datetime.now().astimezone().isoformat(timespec="seconds"),
            "target": "Now" if target_epoch is None else datetime.fromtimestamp(target_epoch).astimezone().isoformat(),
            "configured_accounts": list(range(1, config.num_accounts + 1)),
            "orders": [
                {key: order[key] for key in ("symbol", "symbolIsin", "side", "price", "quantity") if key in order}
                for order in orders
            ],
        }, state, ensure_ascii=False, indent=2)
        state.flush()
        os.fsync(state.fileno())
    if os.name == "posix":
        directory = os.open(state_path.parent, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(directory)
        finally:
            os.close(directory)


async def warm_up_connections(session, headers_list: list[dict], url: str) -> None:
    """Pre-establish TCP+TLS connections to the broker before the real burst."""
    async def _warm(headers, idx):
        try:
            async with session.head(url, headers=headers) as resp:
                await resp.read()
        except Exception:
            try:
                async with session.get(url, headers=headers) as resp:
                    await resp.read()
            except Exception as e:
                print(f"[warmup acc#{idx+1}] failed (non-fatal): {e}")

    await asyncio.gather(*(_warm(h, i) for i, h in enumerate(headers_list)))


def log_attempt(
    label,
    wall_send_time,
    rtt,
    status,
    data,
    classification,
    *,
    send_mono_offset_ms: float | None = None,
    send_server_epoch_ms: float | None = None,
) -> None:
    os.makedirs("logs", exist_ok=True)
    entry = {
        "label": label,
        "wall_time": datetime.fromtimestamp(wall_send_time).astimezone().isoformat(timespec="milliseconds"),
        "rtt_ms": round(rtt * 1000, 1),
        "status": status,
        "classification": classification,
        "response": data,
    }
    if send_mono_offset_ms is not None:
        entry["send_mono_offset_ms"] = round(send_mono_offset_ms, 1)
    if send_server_epoch_ms is not None:
        entry["send_server_epoch_ms"] = round(send_server_epoch_ms, 1)
    date_str = datetime.now().strftime("%Y-%m-%d")
    with open(f"logs/run-{date_str}.jsonl", "a", encoding="utf-8") as f:
        f.write(json.dumps(entry, ensure_ascii=False) + "\n")


def log_run_meta(
    ramp_epoch: float,
    target_epoch: float,
    config: RunConfig,
    clock_offset: float = 0.0,
    *,
    clock_source: str = "local",
    clock_rtt: float | None = None,
    clock_samples: int | None = None,
    clock_best_rtt_ms: float | None = None,
    clock_spread_ms: float | None = None,
    lead_ms: float = 0.0,
) -> None:
    """Log one metadata line per run_open_window invocation for offline calibration."""
    os.makedirs("logs", exist_ok=True)
    entry = {
        "type": "run_meta",
        "ramp_time": datetime.fromtimestamp(ramp_epoch).astimezone().isoformat(timespec="milliseconds"),
        "target_time": datetime.fromtimestamp(target_epoch).astimezone().isoformat(timespec="milliseconds"),
        "safe_rate_per_sec": config.safe_rate_per_sec,
        "base_rate_per_sec": config.base_rate_per_sec,
        "peak_rate_per_sec": config.peak_rate_per_sec,
        "order_cap": config.order_cap,
        "num_accounts": config.num_accounts,
        "skip_missed_slots": config.skip_missed_slots,
        "send_end_time": config.send_end_time or None,
        "max_sends": config.max_sends,
        "account_stagger_ms": config.account_stagger_seconds * 1000.0,
        "volume_step": config.volume_step,
        "volume_step_reset": config.volume_step_reset,
        "send_jitter_pct": config.send_jitter_pct,
        "ramp_lead_sends": config.ramp_lead_sends,
        "clock_offset_ms": round(clock_offset * 1000, 1),
        "clock_source": clock_source,
        "clock_rtt_ms": None if clock_rtt is None else round(clock_rtt * 1000, 1),
        "clock_samples": clock_samples,
        "clock_best_rtt_ms": None if clock_best_rtt_ms is None else round(clock_best_rtt_ms, 1),
        "clock_spread_ms": None if clock_spread_ms is None else round(clock_spread_ms, 1),
        "lead_ms": round(lead_ms, 1),
        "min_dispatch_gap_ms": round(MIN_DISPATCH_GAP_SECONDS * 1000),
    }
    date_str = datetime.now().strftime("%Y-%m-%d")
    with open(f"logs/run-{date_str}.jsonl", "a", encoding="utf-8") as f:
        f.write(json.dumps(entry, ensure_ascii=False) + "\n")


async def run_open_window(
    session,
    ramp_epoch: float,
    target_epoch: float,
    orders: list[dict],
    headers_list: list[dict],
    config: RunConfig | None = None,
    *,
    send_fn=None,
    log_fn=None,
    raise_on_uncertain: bool = False,
    before_first_dispatch=None,
    clock_offset: float = 0.0,
) -> tuple[int, list[int]]:
    """Dispatch serially from the target until the monotonic cutoff."""
    cfg = config if config is not None else RunConfig()
    _send = send_fn if send_fn is not None else partial(send_order, url=cfg.url)
    _log = log_fn if log_fn is not None else log_attempt

    wall_start = time.time()
    mono_start = time.perf_counter()
    deadline = target_epoch + cfg.tail_min_seconds
    if cfg.send_end_epoch is not None:
        deadline = min(deadline, cfg.send_end_epoch)
    cutoff = mono_start + (deadline - wall_start)
    next_tick = mono_start + max(0.0, target_epoch - wall_start)
    next_dispatch = mono_start
    sent_count = 0
    num_accs = len(headers_list)
    accepted_counts = [0] * num_accs
    consecutive_failures = [0] * num_accs
    active_accounts = set(range(num_accs)) if cfg.order_cap > 0 else set()
    in_flight = [0] * num_accs
    in_flight_tasks = set()
    stop_scheduling = False
    terminal_exception = None
    uncertain_message = None

    async def wait_for_slot(slot):
        if stop_scheduling or slot >= cutoff:
            return False
        while not stop_scheduling and (remaining := slot - time.perf_counter()) > 0:
            await asyncio.sleep(remaining)
        return not stop_scheduling and time.perf_counter() < cutoff

    async def _dispatch_order(
        idx: int,
        order_spec: dict,
        headers: dict,
        label: str,
        dispatch_mono: float,
        mono_offset_ms: float,
        server_epoch_ms: float,
    ) -> None:
        nonlocal stop_scheduling, terminal_exception, uncertain_message
        wall_send_time = time.time()
        try:
            status, data = await _send(session, order_spec, headers, label)
        except Exception as e:
            status, data = None, str(e)
        finally:
            in_flight[idx] -= 1

        elapsed = time.perf_counter() - dispatch_mono
        classification = classify_open_attempt(status, data)
        try:
            _log(
                label,
                wall_send_time,
                elapsed,
                status,
                data,
                classification,
                send_mono_offset_ms=mono_offset_ms,
                send_server_epoch_ms=server_epoch_ms,
            )
        except Exception as e:
            print(f"[{label}] log_attempt failed: {e}")

        if classification in ("network_error", "unknown"):
            msg = (f"[{label}] Outcome uncertain ({classification}). "
                   "Reconcile this order with the broker before running again.")
            uncertain_message = msg
            stop_scheduling = True
            if raise_on_uncertain:
                terminal_exception = OpeningStateError(msg)
        elif classification in ("order_interval", "submission_hours"):
            print(f"[{label}] Broker rejected submission ({classification}); stopping this run.")
            stop_scheduling = True
        elif classification == "invalid_price":
            print(f"[{label}] Broker rejected the price; check the order's price band before rerunning.")
            active_accounts.discard(idx)
        elif classification == "accepted":
            accepted_counts[idx] += 1
            consecutive_failures[idx] = 0
            if accepted_counts[idx] >= cfg.order_cap:
                active_accounts.discard(idx)
        elif classification == "real_failure":
            consecutive_failures[idx] += 1
            if consecutive_failures[idx] >= cfg.max_consecutive_real_failures:
                print(f"[{label}] Account reached the failure limit; stopping submissions for it.")
                active_accounts.discard(idx)

    # ponytail: non-blocking monotonic dispatch; in-flight tasks drain with hard timeout.
    while not stop_scheduling and active_accounts and (not cfg.max_sends or sent_count < cfg.max_sends):
        available = accounts_to_send(active_accounts, accepted_counts, in_flight, cfg.order_cap)
        if not available:
            if in_flight_tasks:
                remaining_cutoff = max(0.0, cutoff - time.perf_counter())
                if remaining_cutoff <= 0:
                    break
                done, _ = await asyncio.wait(
                    in_flight_tasks, timeout=remaining_cutoff, return_when=asyncio.FIRST_COMPLETED
                )
                if not done:
                    break
                in_flight_tasks.difference_update(done)
                for t in done:
                    if not t.cancelled():
                        exc = t.exception()
                        if exc is not None:
                            print(f"[runner] In-flight task error: {exc}")
                continue
            else:
                break

        tick_start = max(next_tick, next_dispatch)
        if not await wait_for_slot(tick_start):
            break
        tick_start = time.perf_counter()
        order_spec = orders[sent_count % len(orders)]
        if cfg.volume_step:
            order_spec = dict(
                order_spec,
                quantity=step_quantity(
                    order_spec["quantity"], sent_count, cfg.volume_step, cfg.volume_step_reset
                ),
            )
        tick_counted = False
        available = accounts_to_send(active_accounts, accepted_counts, in_flight, cfg.order_cap)
        for idx in available:
            if stop_scheduling:
                break
            if accepted_counts[idx] + in_flight[idx] >= cfg.order_cap:
                continue
            slot = max(next_dispatch, tick_start + idx * cfg.account_stagger_seconds)
            if not await wait_for_slot(slot):
                stop_scheduling = True
                break
            if before_first_dispatch is not None:
                before_first_dispatch()
                before_first_dispatch = None
                if time.perf_counter() >= cutoff:
                    stop_scheduling = True
                    break
            if not tick_counted:
                sent_count += 1
                tick_counted = True
            label = f"acc#{idx+1}-req#{sent_count}"
            started = time.perf_counter()
            next_dispatch = started + MIN_DISPATCH_GAP_SECONDS
            mono_offset_ms = (started - mono_start) * 1000.0
            server_epoch_ms = (time.time() + clock_offset) * 1000.0

            in_flight[idx] += 1
            task = asyncio.create_task(
                _dispatch_order(
                    idx,
                    order_spec,
                    headers_list[idx],
                    label,
                    started,
                    mono_offset_ms,
                    server_epoch_ms,
                )
            )
            in_flight_tasks.add(task)
            task.add_done_callback(in_flight_tasks.discard)
            await asyncio.sleep(0)

        next_tick = next_slot(
            tick_start,
            compute_send_interval(
                wall_start + (tick_start - mono_start),
                ramp_epoch,
                target_epoch,
                base_rate=cfg.base_rate_per_sec,
                peak_rate=cfg.peak_rate_per_sec,
                peak_hold_s=cfg.peak_hold_seconds,
                rate_taper_s=cfg.rate_taper_seconds,
                jitter_pct=cfg.send_jitter_pct,
            ),
            time.perf_counter(),
            cfg.skip_missed_slots,
        )

    drain_deadline = time.perf_counter() + cfg.in_flight_drain_seconds
    cancelled_exc = None
    if in_flight_tasks:
        try:
            while in_flight_tasks:
                remaining_drain = max(0.0, drain_deadline - time.perf_counter())
                if remaining_drain <= 0:
                    print("[drain] Timeout waiting for in-flight requests to complete.")
                    break
                done, _ = await asyncio.wait(
                    in_flight_tasks, timeout=remaining_drain, return_when=asyncio.FIRST_COMPLETED
                )
                if not done:
                    print("[drain] Timeout waiting for in-flight requests to complete.")
                    break
                in_flight_tasks.difference_update(done)
                for t in done:
                    if t.cancelled():
                        cancelled_exc = asyncio.CancelledError()
                    else:
                        exc = t.exception()
                        if isinstance(exc, (asyncio.CancelledError, KeyboardInterrupt)):
                            cancelled_exc = exc
                        elif exc is not None:
                            print(f"[drain] In-flight task error: {exc}")
        except Exception as e:
            print(f"[drain] Error during task drain: {e}")

    if in_flight_tasks:
        for t in in_flight_tasks:
            t.cancel()
        await asyncio.wait(in_flight_tasks)
        msg = (
            f"[drain] {len(in_flight_tasks)} in-flight request(s) timed out during shutdown. "
            "Reconcile with broker before running again."
        )
        uncertain_message = msg
        if raise_on_uncertain:
            terminal_exception = OpeningStateError(msg)

    if cancelled_exc is not None:
        raise cancelled_exc
    if terminal_exception is not None:
        raise terminal_exception
    if uncertain_message is not None:
        print(uncertain_message)

    return sent_count, accepted_counts

async def run_open_window_batch_create(
    session,
    target_epoch: float,
    orders: list[dict],
    headers_list: list[dict],
    config: RunConfig | None = None,
    *,
    order_from: int = 34,
    remove_draft_after_create: bool = True,
) -> tuple[int, list[dict]]:
    """F2 fast path: stage one draft per (order, account) during warmup, then fire
    ONE core/api/order/batchCreate per account at target_epoch (single network RTT).

    Returns (accepted_count, per_account_results). Atomicity parked P4; the
    concurrent N-parallel send_order path (run_open_window) remains fallback.
    """
    cfg = config if config is not None else RunConfig()
    base = mts_base_from_order_url(cfg.url)
    easy_url = base + "/easy/api"
    core_url = base + "/core/api"

    num_accs = len(headers_list)
    per_account_drafts: list[list[str]] = [[] for _ in range(num_accs)]

    # Stage drafts per account (round-robin over orders; one per account per order slot).
    for idx, headers in enumerate(headers_list):
        draft_ids = await stage_drafts(session, orders, headers, easy_url=easy_url)
        per_account_drafts[idx] = draft_ids

    # Wait until target (re-check loop; no busy-wait beyond 1ms).
    while True:
        remaining = target_epoch - time.time()
        if remaining <= 0:
            break
        await asyncio.sleep(min(remaining, 0.05))

    results: list[dict] = []
    accepted = 0
    for idx, headers in enumerate(headers_list):
        draft_ids = per_account_drafts[idx]
        status, data, verdict = await batch_create_orders(
            session, draft_ids, headers,
            remove_draft_after_create=remove_draft_after_create,
            order_from=order_from,
            core_url=core_url,
        )
        ok = verdict == "accepted"
        accepted += 1 if ok else 0
        results.append({"account": idx + 1, "status": status, "verdict": verdict, "data": data})
    return accepted, results

