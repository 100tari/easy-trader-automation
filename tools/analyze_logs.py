"""
Offline verdict replay. Run after a trading day:

    python -m tools.analyze_logs
    python -m tools.analyze_logs logs/run-2026-08-06.jsonl   # a specific file

Reports client timestamps for explicitly acknowledged orders, elapsed times,
and verdict counts. Never prints response bodies.
"""

import glob
import json
import re
import statistics
import sys
from datetime import datetime
from collections import Counter

from race_to_open.verdict import classify_open_attempt, order_error_codes
from stdio import ensure_utf8_stdio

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
                        entry = json.loads(line)
                        if isinstance(entry, dict):
                            entries.append((path, line_no, entry))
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
    verdict_counts = Counter()
    error_counts = Counter()
    label_changes = Counter()
    all_rtts = []

    for path, line_no, e in entries:
        if path != current_path:
            # New file with no run_meta seen yet in it -- don't silently
            # merge its bare attempt entries into a run bucket from a
            # different file/session.
            current_path = path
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
        if "classification" not in e and "status" not in e:
            continue

        if current_run is None:
            # Attempts logged before any run_meta line (e.g. logs predating
            # this feature) -- bucket them into a synthetic run with no
            # known target_epoch so RTT/unknown-body stats still count them,
            # just not the offset calculation.
            current_run = {"target_epoch": None, "ramp_epoch": None, "attempts": [], "source": f"{path} (no run_meta)"}
            runs.append(current_run)

        data = e.get("response")
        verdict = classify_open_attempt(e.get("status"), data) if "status" in e else "unverified"
        current_run["attempts"].append((e, verdict))
        verdict_counts[verdict] += 1
        if verdict != "accepted":
            error_counts.update(order_error_codes(data))
        historical = e.get("classification")
        if historical and historical != verdict:
            label_changes[(historical, verdict)] += 1

        if e.get("rtt_ms") is not None:
            all_rtts.append(e["rtt_ms"])

    # --- Acceptance offset ---
    offsets = []
    for run in runs:
        if run["target_epoch"] is None:
            continue
        first_accept_by_account = {}
        for a, verdict in run["attempts"]:
            if verdict != "accepted" or not a.get("wall_time"):
                continue
            acc = account_from_label(a.get("label"))
            t = parse_iso(a["wall_time"])
            if acc not in first_accept_by_account or t < first_accept_by_account[acc]:
                first_accept_by_account[acc] = t
        for acc, t in first_accept_by_account.items():
            offsets.append(t - run["target_epoch"])

    print(f"Parsed {len(entries)} log lines across {len(paths)} file(s), {len(runs)} run(s) identified.\n")

    print("--- Client start offset for first acknowledged order vs. TARGET_OPEN_TIME ---")
    if offsets:
        print(f"  samples: {len(offsets)}")
        print(f"  mean:   {statistics.mean(offsets)*1000:+.1f} ms")
        if len(offsets) > 1:
            print(f"  stdev:  {statistics.stdev(offsets)*1000:.1f} ms")
        print(f"  min:    {min(offsets)*1000:+.1f} ms")
        print(f"  max:    {max(offsets)*1000:+.1f} ms")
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

    print("--- Replayed verdicts ---")
    for verdict, count in sorted(verdict_counts.items()):
        print(f"  {verdict}: {count}")
    print("--- Broker rejection codes ---")
    for code, count in sorted(error_counts.items()):
        print(f"  {code}: {count}")
    print("--- Changed historical labels ---")
    for (old, new), count in sorted(label_changes.items()):
        print(f"  {old} -> {new}: {count}")


if __name__ == "__main__":
    ensure_utf8_stdio()
    paths = sys.argv[1:] if len(sys.argv) > 1 else sorted(glob.glob("logs/run-*.jsonl"))
    if not paths:
        print("No logs/run-*.jsonl files found (and none given on the command line).")
        sys.exit(1)
    analyze(paths)
