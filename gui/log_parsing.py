import json
import os
import re

LABEL_RE = re.compile(r"^acc#(\d+)-")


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

    with open(path, "r") as f:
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
