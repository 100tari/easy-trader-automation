"""Pure timing, rate-shaping, slot-pacing, cap, and token-horizon math."""
from datetime import datetime, timedelta
import random
import time

from broker.auth import is_token_valid


def sleep_until(target_epoch_time: float, spin_wait_window: float = 0.015) -> None:
    """Coarse sleep followed by a short spin-wait to land tightly on target_epoch_time."""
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


def first_slot(
    target_epoch: float,
    clock_offset: float = 0.0,
    best_rtt: float | None = None,
    *,
    margin: float = 0.010,
    lead_max: float = 0.060,
    enabled: bool = False,
) -> tuple[float, float]:
    """Compute (compensated_target_epoch, lead_seconds).

    When enabled and best_rtt is known:
        one_way = best_rtt / 2.0
        lead = clamp(one_way - margin, 0, lead_max)
    Otherwise lead = 0.0.

    compensated_target = (target_epoch - clock_offset) - lead
    Returns (compensated_target, lead).
    """
    if not enabled or best_rtt is None or best_rtt <= 0:
        return target_epoch - clock_offset, 0.0

    one_way = best_rtt / 2.0
    lead = max(0.0, min(one_way - margin, lead_max))
    return (target_epoch - clock_offset) - lead, lead


def parse_time_today(time_str: str, now: datetime) -> datetime:
    """Parse HH:MM[:SS[.fraction]] on `now`'s date without rolling to tomorrow."""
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


def resolve_run_epochs(
    ramp_str: str,
    target_str: str,
    now: datetime | None = None,
    lead_sends: int = 0,
    base_rate: float = 30.0,
) -> tuple[float, float]:
    """Return (ramp_epoch, target_epoch).

    The day roll is decided by the target alone: if target has passed today,
    both move to tomorrow; otherwise both stay today even if ramp start is a
    few ms in the past. If lead_sends > 0 and base_rate > 0, ramp_dt is
    computed directly from target_dt - (lead_sends / base_rate).
    """
    now = now or datetime.now()
    target_dt = parse_time_today(target_str, now)
    target_rolled = target_dt < now
    if target_rolled:
        target_dt += timedelta(days=1)

    if lead_sends > 0 and base_rate > 0:
        lead_seconds = lead_sends / base_rate
        ramp_dt = target_dt - timedelta(seconds=lead_seconds)
    else:
        ramp_dt = parse_time_today(ramp_str, now)
        if target_rolled:
            ramp_dt += timedelta(days=1)

    return ramp_dt.timestamp(), target_dt.timestamp()


def compute_send_interval(
    now_wall: float,
    ramp_epoch: float,
    target_epoch: float,
    *,
    base_rate: float = 30.0,
    peak_rate: float = 30.0,
    peak_hold_s: float = 0.3,
    rate_taper_s: float = 1.0,
    jitter_pct: float = 0.0,
) -> float:
    """Return seconds until the next send tick along a piecewise-linear rate curve."""
    if now_wall <= ramp_epoch or target_epoch <= ramp_epoch:
        rate = base_rate
    elif now_wall < target_epoch:
        frac = (now_wall - ramp_epoch) / (target_epoch - ramp_epoch)
        rate = base_rate + frac * (peak_rate - base_rate)
    elif now_wall < target_epoch + peak_hold_s:
        rate = peak_rate
    elif now_wall < target_epoch + peak_hold_s + rate_taper_s:
        frac = (now_wall - (target_epoch + peak_hold_s)) / rate_taper_s
        rate = peak_rate - frac * (peak_rate - base_rate)
    else:
        rate = base_rate
    rate = max(rate, 0.1)
    interval = 1.0 / rate
    if jitter_pct > 0:
        interval *= 1.0 + random.uniform(0.0, jitter_pct)
    return interval


def next_slot(next_send: float, interval: float, now: float, skip_missed: bool = True) -> float:
    """Next send slot after `next_send`, skipping past slots when skip_missed is True."""
    nxt = next_send + interval
    if skip_missed and nxt <= now:
        nxt += (int((now - nxt) // interval) + 1) * interval
    return nxt


def send_stop_reason(
    now_wall: float,
    sent_count: int,
    end_epoch: float | None,
    max_sends: int,
) -> str | None:
    """Why NEW sends must stop (besides cap/breaker/tail), or None."""
    if end_epoch and now_wall >= end_epoch:
        return "end time"
    if max_sends and sent_count >= max_sends:
        return "max sends"
    return None


def step_quantity(base: int, send_index: int, step: int, reset_after: int) -> int:
    """Quantity for tick `send_index` (0-based), stepped down with floor 1."""
    if step <= 0:
        return base
    n = send_index % reset_after if reset_after > 0 else send_index
    return max(1, base - step * n)


def stagger_delays(account_indexes, per_account_seconds: float) -> dict[int, float]:
    """Delay before each account's send inside one tick, anchored to fixed account index."""
    return {idx: idx * per_account_seconds for idx in account_indexes}


def accounts_to_send(
    active_accounts,
    accepted_counts: list[int],
    in_flight: list[int],
    cap: int,
) -> list[int]:
    """Accounts allowed a NEW send this tick (accepted + in_flight < cap)."""
    return [
        idx for idx in sorted(active_accounts)
        if accepted_counts[idx] + in_flight[idx] < cap
    ]


def token_required_seconds(
    target_epoch: float,
    now: float | None = None,
    *,
    tail_min_s: float = 1.0,
    token_margin_s: float = 120.0,
) -> float:
    """How long a token must stay valid from `now` to cover target + tail + margin."""
    now = time.time() if now is None else now
    return max(0.0, target_epoch - now) + tail_min_s + token_margin_s


def token_covers_run(
    token: str,
    target_epoch: float,
    now: float | None = None,
    *,
    tail_min_s: float = 1.0,
) -> bool:
    """Hard check: token remains valid through target + minimum tail."""
    now = time.time() if now is None else now
    needed = max(0.0, target_epoch - now) + tail_min_s
    return bool(token) and is_token_valid(token, buffer_seconds=needed)
