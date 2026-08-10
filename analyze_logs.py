"""
Offline calibration tool. Run standalone after a real trading day:

    python3 analyze_logs.py
    python3 analyze_logs.py logs/run-2026-08-06.jsonl   # a specific file

Reads every logs/run-*.jsonl file (or the files given on the command line),
and reports:
  1. Per-account "acceptance offset" = first confirmed-accepted wall_time
     minus that run's TARGET_OPEN_TIME, aggregated as mean/stdev/min/max
     across every run found. This is the number to use for tuning
     RAMP_START_TIME / PEAK_HOLD_SECONDS / RATE_TAPER_SECONDS -- e.g. if the
     mean offset is +0.6s with a stdev of 0.2s, TARGET_OPEN_TIME is
     consistently ~0.6s early and the peak-rate window should be centered
     there, not directly on TARGET_OPEN_TIME.
  2. RTT distribution (min/median/mean/max), useful for sizing
     TAIL_MIN_SECONDS and WARMUP_LEAD_SECONDS.
  3. Every distinct "unknown" response body seen, with counts -- this is
     the marker-mining step: fold real recurring text into
     NOT_YET_OPEN_MARKERS / REAL_FAILURE_MARKERS in 4-concurrent-test.py
     once you know what each one means.

Does not import 4-concurrent-test.py (avoids pulling in auth_helper/
aiohttp just to read some JSON lines) -- it only depends on the stdlib.
"""

import glob
import json
import re
import statistics
import sys
from datetime import datetime

LABEL_RE = re.compile(r"acc#(\d+)-req#\d+")


def account_from_label(label):
    m = LABEL_RE.match(label or "")
    if m:
        return int(m.group(1))
    return 1  # older single-account runs used bare "req#N" labels


def parse_iso(ts):
    return datetime.fromisoformat(ts).timestamp()


def load_entries(paths):
    entries = []
    for path in paths:
        try:
            with open(path, encoding="utf-8") as f:
                for line_no, line in enumerate(f, 1):
                    line = line.strip()
                    if not line:
                        continue
                    try:
                        entries.append((path, line_no, json.loads(line)))
                    except json.JSONDecodeError as e:
                        print(f"  ! {path}:{line_no} - skipping unparseable line: {e}")
        except OSError as e:
            print(f"  ! could not read {path}: {e}")
    return entries


def analyze(paths):
    entries = load_entries(paths)
    if not entries:
        print("No log entries found.")
        return

    runs = []          # list of dicts: {target_epoch, ramp_epoch, attempts: [...]}
    current_run = None
    current_path = None
    unknown_bodies = {}  # response fingerprint -> count
    all_rtts = []

    for path, line_no, e in entries:
        if path != current_path:
            # New file with no run_meta seen yet in it -- don't silently
            # merge its bare attempt entries into a run bucket from a
            # different file/session.
            current_path = path
            if current_run is not None and current_run.get("target_epoch") is None and not current_run["attempts"]:
                pass  # empty placeholder from a previous file, safe to replace
            current_run = None
        if e.get("type") == "run_meta":
            current_run = {
                "target_epoch": parse_iso(e["target_time"]),
                "ramp_epoch": parse_iso(e["ramp_time"]),
                "attempts": [],
                "source": f"{path}:{line_no}",
            }
            runs.append(current_run)
            continue

        # Regular attempt entry
        if "classification" not in e:
            continue

        if current_run is None:
            # Attempts logged before any run_meta line (e.g. logs predating
            # this feature) -- bucket them into a synthetic run with no
            # known target_epoch so RTT/unknown-body stats still count them,
            # just not the offset calculation.
            current_run = {"target_epoch": None, "ramp_epoch": None, "attempts": [], "source": f"{path} (no run_meta)"}
            runs.append(current_run)

        current_run["attempts"].append(e)

        if e.get("rtt_ms") is not None:
            all_rtts.append(e["rtt_ms"])

        if e["classification"] == "unknown":
            body = json.dumps(e.get("response"), ensure_ascii=False, sort_keys=True)
            unknown_bodies[body] = unknown_bodies.get(body, 0) + 1

    # --- Acceptance offset ---
    offsets = []
    for run in runs:
        if run["target_epoch"] is None:
            continue
        first_accept_by_account = {}
        for a in run["attempts"]:
            if a["classification"] != "accepted":
                continue
            acc = account_from_label(a.get("label"))
            t = parse_iso(a["wall_time"])
            if acc not in first_accept_by_account or t < first_accept_by_account[acc]:
                first_accept_by_account[acc] = t
        for acc, t in first_accept_by_account.items():
            offsets.append(t - run["target_epoch"])

    print(f"Parsed {len(entries)} log lines across {len(paths)} file(s), {len(runs)} run(s) identified.\n")

    print("--- Acceptance offset (first accepted wall_time - TARGET_OPEN_TIME) ---")
    if offsets:
        print(f"  samples: {len(offsets)}")
        print(f"  mean:   {statistics.mean(offsets)*1000:+.1f} ms")
        if len(offsets) > 1:
            print(f"  stdev:  {statistics.stdev(offsets)*1000:.1f} ms")
        print(f"  min:    {min(offsets)*1000:+.1f} ms")
        print(f"  max:    {max(offsets)*1000:+.1f} ms")
        print("  -> use the mean to shift where PEAK_RATE_PER_SEC is centered,")
        print("     and the spread (max-min, or a few stdevs) to size")
        print("     PEAK_HOLD_SECONDS / RATE_TAPER_SECONDS / TAIL_MIN_SECONDS.")
    else:
        print("  No accepted attempts with a known run_meta target found yet.")
        print("  (Expected until a run captures a real market-open acceptance.)")
    print()

    print("--- RTT (ms) ---")
    if all_rtts:
        print(f"  samples: {len(all_rtts)}")
        print(f"  min:    {min(all_rtts):.1f}")
        print(f"  median: {statistics.median(all_rtts):.1f}")
        print(f"  mean:   {statistics.mean(all_rtts):.1f}")
        print(f"  max:    {max(all_rtts):.1f}")
    else:
        print("  No RTT samples found.")
    print()

    print("--- Unrecognized ('unknown') response bodies seen ---")
    if unknown_bodies:
        for body, count in sorted(unknown_bodies.items(), key=lambda kv: -kv[1]):
            print(f"  x{count:<4} {body}")
        print("\n  -> Fold recurring ones into NOT_YET_OPEN_MARKERS or")
        print("     REAL_FAILURE_MARKERS in 4-concurrent-test.py once you know")
        print("     which one each is. Match on the actual field text (e.g.")
        print("     the 'message' value), not the whole dict, to avoid the")
        print("     repr()-escaping issue noted in classify_response.")
    else:
        print("  None -- every response classified as accepted/not_yet_open/")
        print("  real_failure/network_error.")


if __name__ == "__main__":
    paths = sys.argv[1:] if len(sys.argv) > 1 else sorted(glob.glob("logs/run-*.jsonl"))
    if not paths:
        print("No logs/run-*.jsonl files found (and none given on the command line).")
        sys.exit(1)
    analyze(paths)
