"""Pre-run checks for the GUI. Pure functions, no Qt, so they are unit-testable."""

import math

from race_to_open.config import order_price_intent, positive_whole


def _valid_time(text: str) -> bool:
    """HH:MM[:SS[.fraction]] with in-range fields (same grammar as
    parse_time_today in race_to_open/scheduling.py)."""
    parts = text.strip().split(":")
    if len(parts) < 2 or len(parts) > 3:
        return False
    try:
        h, m = int(parts[0]), int(parts[1])
        if len(parts) == 3:
            sec_part = parts[2]
            if "." in sec_part:
                s_str, frac = sec_part.split(".", 1)
                s = int(s_str) if s_str else 0
                if frac and not frac.isdigit():
                    return False
            else:
                s = int(sec_part)
        else:
            s = 0
    except ValueError:
        return False
    return 0 <= h < 24 and 0 <= m < 60 and 0 <= s < 60


def _parse_seconds(text: str) -> float:
    parts = text.strip().split(":")
    h, m = int(parts[0]), int(parts[1])
    s = float(parts[2]) if len(parts) == 3 else 0.0
    return h * 3600.0 + m * 60.0 + s


def _positive_int(text: str) -> bool:
    try:
        return int(text.strip()) > 0
    except ValueError:
        return False


def _positive_float(text: str) -> bool:
    try:
        value = float(text.strip())
        return math.isfinite(value) and value > 0
    except ValueError:
        return False


def validate_timing(timing: dict, *, now_mode: bool = False) -> list[str]:
    errors = []
    if not now_mode:
        ramp_valid = _valid_time(timing.get("RAMP_START_TIME", ""))
        target_valid = _valid_time(timing.get("TARGET_OPEN_TIME", ""))
        if not ramp_valid:
            errors.append("Ramp start must look like HH:MM:SS or HH:MM:SS.mmm")
        if not target_valid:
            errors.append("Target open must look like HH:MM:SS or HH:MM:SS.mmm")
        if ramp_valid and target_valid:
            if _parse_seconds(timing["RAMP_START_TIME"]) > _parse_seconds(timing["TARGET_OPEN_TIME"]):
                errors.append("Ramp start time must be before target open time")
    if not _positive_float(timing.get("SAFE_RATE_PER_SEC", "")):
        errors.append("Rate/sec must be a number greater than 0")
    if not _positive_int(timing.get("ORDER_CAP", "")):
        errors.append("Order cap must be a whole number greater than 0")
    if not _positive_int(timing.get("MAX_CONSECUTIVE_REAL_FAILURES", "")):
        errors.append("Failure breaker must be a whole number greater than 0")
    return errors


def validate_orders(orders: list) -> list[str]:
    if not orders:
        return ["Add at least one order"]
    errors = []
    for n, order in enumerate(orders, 1):
        label = f"Order {n}"
        if not isinstance(order, dict):
            errors.append(f"{label}: order must be an object")
            continue
        if not order.get("symbol") and not order.get("symbolIsin"):
            errors.append(f"{label}: symbol or ISIN is required")
        try:
            _, fixed_price = order_price_intent(order)
            if fixed_price is None and not order.get("symbol") and order.get("symbolIsin"):
                errors.append(f"{label}: a ticker symbol is required for a daily price limit")
        except ValueError as exc:
            errors.append(f"{label}: {exc}")
        try:
            positive_whole(order.get("quantity"), "quantity")
        except ValueError as exc:
            errors.append(f"{label}: {exc}")
    return errors
