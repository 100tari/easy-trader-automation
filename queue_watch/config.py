"""Configuration models, validation and serialization for queue watch."""
import copy
from dataclasses import asdict, dataclass, field
from datetime import time
from typing import Any

from queue_watch.signals import SignalConfig
from queue_watch.sizing import effective_max_order, resolve_quantity, split_quantity

MAX_WATCHES = 10


@dataclass
class WatchSettings:
    id: str = ""
    symbol: str = ""
    isin: str = ""
    ins_code: str = ""
    name: str = ""
    queue_side: str = "sell"  # "buy" | "sell"
    action: str = "alarm"     # "alarm" | "sell" | "buy"
    signals: SignalConfig = field(default_factory=SignalConfig)
    qty_mode: str = "shares"  # "shares" | "percent"
    qty_value: float = 0.0
    holding: int = 0
    max_order: int = 0
    account: int = 1
    notify_on_form: bool = False
    armed: bool = False
    arm_id: int = 0


@dataclass
class GlobalSettings:
    dry_run: bool = True
    max_poll_age_s: float = 3.0
    step_interval_s: float = 0.25
    poll_interval_s: float = 1.0
    chunk_gap_s: float = 0.05
    session_start: str = "09:00:00"
    session_end: str = "12:30:00"


def resolved_quantity(w: WatchSettings) -> int:
    """Resolve watch size to shares. Buy enforces no holding bound."""
    if w.action == "buy":
        return resolve_quantity(w.qty_mode, w.qty_value, w.holding, enforce_holding=False)
    return resolve_quantity(w.qty_mode, w.qty_value, w.holding, enforce_holding=True)


def validate_watch(w: WatchSettings, broker_max_order: int | None = None) -> list[str]:
    """Validate a WatchSettings object; returns human-readable error messages."""
    errs = []
    if not str(w.symbol or "").strip():
        errs.append("Symbol must not be empty.")
    if not str(w.isin or "").strip():
        errs.append("ISIN must not be empty.")
    if not str(w.ins_code or "").strip():
        errs.append("TSETMC insCode must not be empty.")

    if w.queue_side not in ("buy", "sell"):
        errs.append(f"Invalid queue_side: {w.queue_side!r} (must be 'buy' or 'sell').")
    if w.action not in ("alarm", "sell", "buy"):
        errs.append(f"Invalid action: {w.action!r} (must be 'alarm', 'sell', or 'buy').")

    sig = w.signals
    if sig.mode not in ("any", "all"):
        errs.append(f"Invalid signal mode: {sig.mode!r} (must be 'any' or 'all').")

    thresholds = [
        sig.drop_from_peak_pct,
        sig.drop_rate_pct,
        sig.floor_shares,
        sig.floor_rials,
        sig.order_count_drop_pct,
    ]
    if all(t is None for t in thresholds):
        errs.append("At least one signal threshold must be set.")

    for name, pct in (
        ("drop_from_peak_pct", sig.drop_from_peak_pct),
        ("drop_rate_pct", sig.drop_rate_pct),
        ("order_count_drop_pct", sig.order_count_drop_pct),
    ):
        if pct is not None and not (0.0 < float(pct) <= 100.0):
            errs.append(f"{name} must be in (0, 100], got {pct}.")

    for name, floor in (
        ("floor_shares", sig.floor_shares),
        ("floor_rials", sig.floor_rials),
    ):
        if floor is not None and floor <= 0:
            errs.append(f"{name} must be > 0, got {floor}.")

    if sig.drop_rate_window_s <= 0:
        errs.append(f"drop_rate_window_s must be > 0, got {sig.drop_rate_window_s}.")
    if sig.confirm_polls < 1:
        errs.append(f"confirm_polls must be >= 1, got {sig.confirm_polls}.")
    if sig.min_queue_shares < 0:
        errs.append(f"min_queue_shares must be >= 0, got {sig.min_queue_shares}.")
    if sig.reference_size is not None and sig.reference_size <= 0:
        errs.append(f"reference_size must be > 0, got {sig.reference_size}.")
    if w.account < 1:
        errs.append(f"account must be >= 1, got {w.account}.")

    if w.action in ("sell", "buy"):
        try:
            val = float(w.qty_value)
        except (ValueError, TypeError):
            errs.append(f"Quantity value must be a number, got {w.qty_value!r}.")
            val = None

        if val is not None:
            if w.qty_mode == "shares" and not val.is_integer():
                errs.append(f"Quantity in shares mode must be a whole number, got {w.qty_value}.")
            try:
                qty = resolved_quantity(w)
            except ValueError as e:
                errs.append(f"Invalid quantity: {e}")
                qty = None

            try:
                eff_max = effective_max_order(w.max_order, broker_max_order)
            except ValueError as e:
                errs.append(f"Invalid max_order: {e}. Enter a per-order maximum or connect broker stream.")
                eff_max = None

            if qty is not None and eff_max is not None:
                try:
                    split_quantity(qty, eff_max)
                except ValueError as e:
                    errs.append(f"Order splitting failed: {e}")

        if w.action == "sell" and w.holding < 1:
            errs.append(f"Sell watch requires holding >= 1, got {w.holding}.")

    return errs


def _parse_time(s: str) -> time | None:
    try:
        parts = s.strip().split(":")
        if len(parts) != 3:
            return None
        return time(int(parts[0]), int(parts[1]), int(parts[2]))
    except Exception:
        return None


def validate_globals(g: GlobalSettings) -> list[str]:
    """Validate GlobalSettings; returns human-readable error messages."""
    errs = []
    if g.step_interval_s < 0.1:
        errs.append(f"step_interval_s must be >= 0.1, got {g.step_interval_s}.")
    if g.poll_interval_s < 0.5:
        errs.append(f"poll_interval_s must be >= 0.5, got {g.poll_interval_s}.")
    if g.max_poll_age_s <= 0:
        errs.append(f"max_poll_age_s must be > 0, got {g.max_poll_age_s}.")
    if g.chunk_gap_s < 0:
        errs.append(f"chunk_gap_s must be >= 0, got {g.chunk_gap_s}.")

    t_start = _parse_time(g.session_start)
    t_end = _parse_time(g.session_end)
    if t_start is None:
        errs.append(f"session_start invalid time: {g.session_start!r} (expected HH:MM:SS).")
    if t_end is None:
        errs.append(f"session_end invalid time: {g.session_end!r} (expected HH:MM:SS).")
    if t_start and t_end and not (t_start < t_end):
        errs.append(f"session_start ({g.session_start}) must be before session_end ({g.session_end}).")
    return errs


def validate_all(watches: list[WatchSettings], g: GlobalSettings) -> list[str]:
    """Validate all watches and globals together, enforcing cap and unique IDs."""
    errs = validate_globals(g)
    if len(watches) > MAX_WATCHES:
        errs.append(f"Watch count {len(watches)} exceeds maximum allowed {MAX_WATCHES}.")

    seen_ids = set()
    for w in watches:
        if w.id in seen_ids:
            errs.append(f"Duplicate watch id: {w.id!r}.")
        seen_ids.add(w.id)
        errs.extend(validate_watch(w))
    return errs


def combined_quantity_warnings(watches: list[WatchSettings]) -> list[str]:
    """Warn if multiple sell watches for same stock+account exceed holding."""
    by_stock_acc: dict[tuple[str, int], list[WatchSettings]] = {}
    for w in watches:
        if w.action == "sell":
            by_stock_acc.setdefault((w.isin, w.account), []).append(w)

    warnings = []
    for (isin, acc), group in by_stock_acc.items():
        if len(group) <= 1:
            continue
        total_qty = 0
        max_holding = 0
        for w in group:
            try:
                total_qty += resolved_quantity(w)
            except Exception:
                pass
            max_holding = max(max_holding, w.holding)
        if total_qty > max_holding:
            sym = group[0].symbol or isin
            warnings.append(
                f"Combined sell quantity ({total_qty:,}) for {sym} ({isin}) "
                f"on account #{acc} exceeds maximum declared holding ({max_holding:,})."
            )
    return warnings


def watch_to_dict(w: WatchSettings) -> dict:
    d = asdict(w)
    return d


def watch_from_dict(d: dict) -> WatchSettings:
    raw = dict(d)
    sig_raw = raw.pop("signals", None)
    if isinstance(sig_raw, dict):
        valid_fields = {f for f in SignalConfig.__dataclass_fields__}
        sig_clean = {k: v for k, v in sig_raw.items() if k in valid_fields}
        sig = SignalConfig(**sig_clean)
    else:
        sig = SignalConfig()

    valid_fields = {f for f in WatchSettings.__dataclass_fields__ if f != "signals"}
    w_clean = {k: v for k, v in raw.items() if k in valid_fields}
    return WatchSettings(signals=sig, **w_clean)


def globals_to_dict(g: GlobalSettings) -> dict:
    return asdict(g)


def globals_from_dict(d: dict) -> GlobalSettings:
    valid_fields = {f for f in GlobalSettings.__dataclass_fields__}
    clean = {k: v for k, v in d.items() if k in valid_fields}
    return GlobalSettings(**clean)


def strip_runtime(state: dict) -> dict:
    """Deep copy state dict and reset armed / arm_id fields to defaults."""
    res = copy.deepcopy(state)
    for w in res.get("watches", []):
        w["armed"] = False
        w["arm_id"] = 0
    return res
