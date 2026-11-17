"""Quantity resolution and order splitting for queue watch. Pure functions."""
import math

MAX_CHUNKS = 20


def resolve_quantity(
    mode: str, value: float, holding: int, enforce_holding: bool = True
) -> int:
    """Turn a user size (shares or percent of holding) into a share count.

    enforce_holding=False is for buy watches: there is no holding, so only
    "shares" is allowed and there is no upper bound.
    """
    if mode not in ("shares", "percent"):
        raise ValueError(f"unknown quantity mode: {mode!r}")
    if not math.isfinite(value):
        raise ValueError(f"quantity value must be finite: {value!r}")
    if mode == "percent":
        if not enforce_holding:
            raise ValueError("percent sizing needs a holding")
        qty = math.floor(holding * value / 100)
    else:
        qty = int(value)
    if qty < 1:
        raise ValueError(f"quantity must be at least 1, got {qty}")
    if enforce_holding and qty > holding:
        raise ValueError(f"quantity {qty} exceeds holding {holding}")
    return qty


def effective_max_order(manual: int, broker: int | None) -> int:
    """Per-order maximum: manual wins (clamped to broker when known); 0 means broker."""
    broker_ok = broker is not None and broker > 0
    if manual > 0:
        return min(manual, broker) if broker_ok else manual
    if manual == 0 and broker_ok:
        return broker
    raise ValueError("no usable max order size")


def split_quantity(total: int, max_order: int, max_chunks: int = MAX_CHUNKS) -> list[int]:
    """Split total into full chunks of max_order, remainder last."""
    if total < 1:
        raise ValueError(f"total must be at least 1, got {total}")
    if max_order < 1:
        raise ValueError(f"max_order must be at least 1, got {max_order}")
    count = -(-total // max_order)
    if count > max_chunks:
        raise ValueError(f"{count} chunks exceeds limit {max_chunks}")
    full, rest = divmod(total, max_order)
    return [max_order] * full + ([rest] if rest else [])
