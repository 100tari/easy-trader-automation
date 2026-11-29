"""Async open-window order submission engine, connection warmup, and JSONL logging."""
import asyncio
from datetime import datetime
from functools import partial
import json
import os
import time

from broker.orders import classify_response, send_order
from broker.registry import get_broker
from race_to_open.config import RunConfig
from race_to_open.scheduling import (
    accounts_to_send,
    compute_send_interval,
    next_slot,
    send_stop_reason,
    stagger_delays,
    step_quantity,
)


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


def log_attempt(label, wall_send_time, rtt, status, data, classification) -> None:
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
    with open(f"logs/run-{date_str}.jsonl", "a", encoding="utf-8") as f:
        f.write(json.dumps(entry, ensure_ascii=False) + "\n")


def log_run_meta(
    ramp_epoch: float,
    target_epoch: float,
    config: RunConfig,
    clock_offset: float = 0.0,
) -> None:
    """Log one metadata line per run_open_window invocation for offline calibration."""
    os.makedirs("logs", exist_ok=True)
    entry = {
        "type": "run_meta",
        "broker": config.broker_id,
        "ramp_time": datetime.fromtimestamp(ramp_epoch).isoformat(timespec="milliseconds"),
        "target_time": datetime.fromtimestamp(target_epoch).isoformat(timespec="milliseconds"),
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
    }
    date_str = datetime.now().strftime("%Y-%m-%d")
    with open(f"logs/run-{date_str}.jsonl", "a", encoding="utf-8") as f:
        f.write(json.dumps(entry, ensure_ascii=False) + "\n")


async def handle_overfill(idx: int, label: str, data) -> None:
    """Loudly log any response that pushes an account past ORDER_CAP."""
    print(
        f"[{label}] *** OVERFILL *** account #{idx+1} accepted an order past "
        f"ORDER_CAP. No cancel endpoint is configured -- check the broker app "
        f"and cancel the excess manually if needed. Response: {data}"
    )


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
) -> tuple[int, list[int]]:
    """Fire orders on a rate-shaped schedule without waiting for responses between ticks."""
    cfg = config if config is not None else RunConfig()
    if not get_broker(cfg.broker_id).supports_live_orders:
        raise ValueError(f"Live ordering is not verified for {cfg.broker_id}.")
    _send = send_fn if send_fn is not None else partial(send_order, url=cfg.url)
    _log = log_fn if log_fn is not None else log_attempt

    order_idx = 0
    sent_count = 0
    latest_rtt = None

    num_accs = len(headers_list)
    accepted_counts = [0] * num_accs
    consecutive_failures = [0] * num_accs
    in_flight = [0] * num_accs
    active_accounts = set(range(num_accs))
    pending = set()

    next_send = time.perf_counter()
    send_end_passed = False
    scheduling_stopped = False

    async def _tracked_send(idx, label, wall_send_time, t0_perf, order_spec, headers, delay=0.0):
        if delay > 0:
            await asyncio.sleep(delay)
            wall_send_time = time.time()
            t0_perf = time.perf_counter()
        if idx not in active_accounts:
            return idx, label, wall_send_time, t0_perf, None, None
        if send_end_passed:
            return idx, label, wall_send_time, t0_perf, None, None
        status, data = await _send(session, order_spec, headers, label)
        return idx, label, wall_send_time, t0_perf, status, data

    async def _process(idx, label, wall_send_time, t0_perf, status, data):
        nonlocal latest_rtt
        if status is None:
            return
        rtt = time.perf_counter() - t0_perf
        latest_rtt = rtt
        classification = classify_response(status, data)
        if classification not in ("network_error", "unknown"):
            # Definitive outcome: release in-flight slot. Uncertain outcomes
            # keep the reservation so a new send never overshoots ORDER_CAP.
            in_flight[idx] -= 1

        if classification == "accepted":
            accepted_counts[idx] += 1
            consecutive_failures[idx] = 0
            if accepted_counts[idx] > cfg.order_cap:
                await handle_overfill(idx, label, data)
        elif classification in ("real_failure", "network_error"):
            if wall_send_time >= target_epoch:
                consecutive_failures[idx] += 1
        elif classification == "unknown":
            print(f"[{label}] UNCLASSIFIED response — not counted toward breaker: {data}")

        try:
            _log(label, wall_send_time, rtt, status, data, classification)
        except Exception as e:
            print(f"[{label}] log_attempt failed: {e}")

        if idx in active_accounts:
            if accepted_counts[idx] >= cfg.order_cap:
                print(
                    f"Account #{idx+1} order cap reached ({accepted_counts[idx]}/{cfg.order_cap}) "
                    "— no longer scheduling new sends."
                )
                active_accounts.discard(idx)
            elif consecutive_failures[idx] >= cfg.max_consecutive_real_failures:
                print(
                    f"Account #{idx+1} reached max failures ({consecutive_failures[idx]}) "
                    "— no longer scheduling new sends."
                )
                active_accounts.discard(idx)

    async def _reap(wait_for_all: bool = False):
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
        tail = max(cfg.tail_min_seconds, 2 * latest_rtt) if latest_rtt else cfg.tail_min_seconds
        past_tail = now_wall >= target_epoch + tail

        stop_reason = send_stop_reason(now_wall, sent_count, cfg.send_end_epoch, cfg.max_sends)
        if stop_reason:
            print(f"Stop condition ({stop_reason}) reached — no longer scheduling new sends.")
            if stop_reason == "end time":
                send_end_passed = True
                active_accounts.clear()
            elif stop_reason == "max sends":
                scheduling_stopped = True
            else:
                active_accounts.clear()

        if past_tail or not active_accounts or scheduling_stopped:
            if past_tail and active_accounts:
                print(f"Tail window elapsed ({tail:.2f}s past target) — no longer scheduling new sends.")
                active_accounts.clear()
            await _reap(wait_for_all=True)
            break

        now_perf = time.perf_counter()
        if now_perf < next_send:
            await _reap(wait_for_all=False)
            sleep_for = next_send - time.perf_counter()
            if sleep_for > 0:
                await asyncio.sleep(min(sleep_for, 0.01))
            continue

        eligible = accounts_to_send(active_accounts, accepted_counts, in_flight, cfg.order_cap)
        if not eligible:
            await _reap(wait_for_all=False)
            await asyncio.sleep(0.002)
            continue

        order_spec = orders[order_idx % len(orders)]
        if cfg.volume_step:
            order_spec = dict(
                order_spec,
                quantity=step_quantity(
                    order_spec["quantity"], sent_count, cfg.volume_step, cfg.volume_step_reset
                ),
            )
        wall_send_time = time.time()
        t0_perf = time.perf_counter()
        delays = stagger_delays(eligible, cfg.account_stagger_seconds)

        for idx in eligible:
            in_flight[idx] += 1
            label = f"acc#{idx+1}-req#{sent_count + 1}"
            task = asyncio.create_task(
                _tracked_send(idx, label, wall_send_time, t0_perf, order_spec, headers_list[idx], delays[idx])
            )
            pending.add(task)

        order_idx += 1
        sent_count += 1
        next_send = next_slot(
            next_send,
            compute_send_interval(
                wall_send_time,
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

        await _reap(wait_for_all=False)

    return sent_count, accepted_counts
