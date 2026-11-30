import os
import re

from race_to_open.run_records import read_run_records

LABEL_RE = re.compile(r"^acc#(\d+)-")


def read_complete_lines(path: str, offset: int) -> tuple[list[str], int]:
    """Reads newline-terminated lines appended to `path` after byte `offset`.
    Returns (lines, new_offset). A trailing partial line (writer mid-write) is
    left unconsumed so it is read whole on the next call; text-mode tell()
    would have skipped past it and lost the entry."""
    if not os.path.exists(path):
        return [], offset
    with open(path, "rb") as f:
        f.seek(offset)
        data = f.read()
    end = data.rfind(b"\n")
    if end < 0:
        return [], offset
    chunk = data[: end + 1]
    lines = [ln for ln in chunk.decode("utf-8", errors="replace").splitlines() if ln.strip()]
    return lines, offset + len(chunk)


def parse_jsonl_file(path: str) -> list[dict]:
    records, _ = read_run_records(path)
    runs = []
    for record in records:
        accounts = {}
        for attempt in record.attempts:
            if attempt.account is None:
                continue
            counts = accounts.setdefault(attempt.account, {"sent": 0, "accepted": 0, "unverified": 0})
            counts["sent"] += 1
            if attempt.verdict in ("accepted", "unverified"):
                counts[attempt.verdict] += 1
        runs.append({"run_meta": record.meta, "accounts": accounts})
    return runs
