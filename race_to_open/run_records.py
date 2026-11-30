"""Read daily JSONL logs as individual runs and replay broker evidence."""

import json
import math
import re
from dataclasses import dataclass, field
from datetime import datetime

from race_to_open.verdict import classify_open_attempt, order_error_codes

_LABEL_RE = re.compile(r"^(?:acc#(\d+)-)?req#\d+")


@dataclass
class AttemptRecord:
    account: int | None
    verdict: str
    historical: str | None
    error_codes: tuple[int, ...]
    wall_epoch: float | None
    rtt_ms: float | None
    send_mono_offset_ms: float | None = None
    send_server_epoch_ms: float | None = None


@dataclass
class RunRecord:
    meta: dict | None
    attempts: list[AttemptRecord] = field(default_factory=list)


def account_from_label(label):
    match = _LABEL_RE.match(label) if isinstance(label, str) else None
    if match:
        return int(match[1]) if match[1] else 1
    return None


def parse_iso(ts):
    if isinstance(ts, str):
        try:
            return datetime.fromisoformat(ts).timestamp()
        except (ValueError, OverflowError, OSError):
            pass
    return None


def _replay(entry: dict) -> AttemptRecord:
    status = entry.get("status")
    response = entry.get("response")
    verdict = "unverified"
    if "status" in entry and (status is None or type(status) is int):
        verdict = classify_open_attempt(status, response)
        if verdict == "unknown" and response is None:
            verdict = "unverified"
    historical = entry.get("classification")
    rtt = entry.get("rtt_ms")
    mono_off = entry.get("send_mono_offset_ms")
    server_epoch = entry.get("send_server_epoch_ms")
    return AttemptRecord(
        account=account_from_label(entry.get("label")),
        verdict=verdict,
        historical=historical if isinstance(historical, str) else None,
        error_codes=order_error_codes(response) if verdict != "accepted" else (),
        wall_epoch=parse_iso(entry.get("wall_time")),
        rtt_ms=rtt if type(rtt) in (int, float) and math.isfinite(rtt) else None,
        send_mono_offset_ms=float(mono_off) if type(mono_off) in (int, float) and math.isfinite(mono_off) else None,
        send_server_epoch_ms=float(server_epoch) if type(server_epoch) in (int, float) and math.isfinite(server_epoch) else None,
    )


def read_run_records(path, warn=None) -> tuple[list[RunRecord], int]:
    """Return runs in file order and the count of readable JSON objects."""
    runs = []
    entry_count = 0
    try:
        with open(path, "rb") as f:
            for line_no, line in enumerate(f, 1):
                if not line.strip():
                    continue
                try:
                    entry = json.loads(line.decode("utf-8"))
                except (json.JSONDecodeError, UnicodeDecodeError) as e:
                    if warn is not None:
                        warn(f"  ! {path}:{line_no} - skipping unparseable line: {e}")
                    continue
                if not isinstance(entry, dict):
                    continue
                entry_count += 1

                if entry.get("type") == "run_meta":
                    runs.append(RunRecord(entry))
                elif "classification" in entry or "status" in entry:
                    # Pre-metadata attempts belong to an implicit legacy run.
                    if not runs:
                        runs.append(RunRecord(None))
                    runs[-1].attempts.append(_replay(entry))
    except OSError as e:
        if warn is not None:
            warn(f"  ! could not read {path}: {e}")
    return runs, entry_count
