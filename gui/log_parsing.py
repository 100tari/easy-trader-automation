import json
import os
import re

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


def classify_line(entry: dict):
    if entry.get("type") == "run_meta":
        return ("run_meta", None)
    label = entry.get("label", "")
    match = LABEL_RE.match(label)
    if not match:
        return None
    return ("attempt", int(match.group(1)))


def parse_jsonl_file(path: str) -> dict:
    result = {"run_meta": None, "accounts": {}}
    if not os.path.exists(path):
        return result

    with open(path, "r", encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            try:
                entry = json.loads(line)
            except json.JSONDecodeError:
                continue

            classification = classify_line(entry)
            if classification is None:
                continue
            entry_type, idx = classification

            if entry_type == "run_meta":
                if result["run_meta"] is None:
                    result["run_meta"] = entry
            else:
                account = result["accounts"].setdefault(idx, {"sent": 0, "accepted": 0})
                account["sent"] += 1
                if entry.get("classification") == "accepted":
                    account["accepted"] += 1

    return result
