"""
Offline verdict replay. Run after a trading day:

    python -m tools.analyze_logs
    python -m tools.analyze_logs logs/run-2026-08-06.jsonl   # a specific file

Reports client timestamps for explicitly acknowledged orders, elapsed times,
and verdict counts. Never prints response bodies.
"""

import glob
import statistics
import sys
from collections import Counter

from race_to_open.run_records import account_from_label, parse_iso, read_run_records
from stdio import ensure_utf8_stdio


def analyze(paths):
    runs = []
    entry_count = 0
    for path in paths:
        file_runs, file_count = read_run_records(path, warn=print)
        runs.extend(file_runs)
        entry_count += file_count
    if not entry_count:
        print("No log entries found.")
        return

    verdict_counts = Counter()
    error_counts = Counter()
    label_changes = Counter()
    all_rtts = []
    offsets = []
    for run in runs:
        target_epoch = parse_iso((run.meta or {}).get("target_time"))
        first_accept_by_account = {}
        for attempt in run.attempts:
            verdict_counts[attempt.verdict] += 1
            error_counts.update(attempt.error_codes)
            if attempt.historical and attempt.historical != attempt.verdict:
                label_changes[(attempt.historical, attempt.verdict)] += 1
            if attempt.rtt_ms is not None:
                all_rtts.append(attempt.rtt_ms)

            if target_epoch is None or attempt.verdict != "accepted" or attempt.wall_epoch is None:
                continue
            acc = attempt.account if attempt.account is not None else 1
            t = attempt.wall_epoch
            first_accept_by_account[acc] = min(t, first_accept_by_account.get(acc, t))
        offsets.extend(t - target_epoch for t in first_accept_by_account.values())

    print(f"Parsed {entry_count} log lines across {len(paths)} file(s), {len(runs)} run(s) identified.\n")

    print("--- Per-run opening timing ---")
    for i, run in enumerate(runs, 1):
        target_iso = (run.meta or {}).get("target_time", "no-meta")
        if not run.attempts:
            continue
        first_att = min(
            run.attempts,
            key=lambda a: (
                a.send_mono_offset_ms if a.send_mono_offset_ms is not None
                else (a.send_server_epoch_ms if a.send_server_epoch_ms is not None
                      else (a.wall_epoch or float("inf")))
            )
        )
        clock_offset_ms = (run.meta or {}).get("clock_offset_ms", 0.0) or 0.0
        lead_ms = (run.meta or {}).get("lead_ms", 0.0) or 0.0
        target_epoch = parse_iso((run.meta or {}).get("target_time"))

        first_send_str = "n/a"
        if target_epoch is not None:
            server_target_ms = target_epoch * 1000.0 + clock_offset_ms + lead_ms
            if first_att.send_server_epoch_ms is not None:
                first_send_diff = first_att.send_server_epoch_ms - server_target_ms
                first_send_str = f"{first_send_diff:+.1f} ms"
            elif first_att.wall_epoch is not None:
                local_target = target_epoch + (lead_ms / 1000.0)
                first_send_diff = (first_att.wall_epoch - local_target) * 1000.0
                first_send_str = f"{first_send_diff:+.1f} ms"

        first_accept = next((a for a in run.attempts if a.verdict == "accepted"), None)
        if first_accept and first_accept.rtt_ms is not None:
            accept_rtt = f"{first_accept.rtt_ms:.1f} ms"
            if target_epoch is not None and first_accept.wall_epoch is not None:
                local_target = target_epoch + (lead_ms / 1000.0)
                resp_arrival = ((first_accept.wall_epoch + first_accept.rtt_ms / 1000.0) - local_target) * 1000.0
                accept_str = f"{accept_rtt} (resp at {resp_arrival:+.1f} ms vs target)"
            else:
                accept_str = accept_rtt
        else:
            accept_str = "none accepted"

        print(f"  Run #{i} ({target_iso}): First send vs target: {first_send_str} | First accepted response: {accept_str}")
    print()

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
