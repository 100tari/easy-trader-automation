import json
import os


def read_env(path: str = ".env") -> dict[str, str]:
    """Parses a .env-style file into a flat dict. Missing file returns {}."""
    result: dict[str, str] = {}
    if not os.path.exists(path):
        return result
    with open(path, "r", encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            key, val = line.split("=", 1)
            key = key.strip()
            val = val.strip().strip("'\"")
            result[key] = val
    return result


def write_env(updates: dict[str, str], path: str = ".env") -> None:
    """Rewrites lines for keys in `updates` in place; appends any keys not
    already present. All other lines are preserved untouched."""
    lines: list[str] = []
    if os.path.exists(path):
        with open(path, "r", encoding="utf-8") as f:
            lines = f.readlines()

    seen = set()
    for i, line in enumerate(lines):
        stripped = line.strip()
        if not stripped or stripped.startswith("#") or "=" not in stripped:
            continue
        key = stripped.split("=", 1)[0].strip()
        if key in updates:
            lines[i] = f"{key}={updates[key]}\n"
            seen.add(key)

    for key, val in updates.items():
        if key not in seen:
            lines.append(f"{key}={val}\n")

    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        f.writelines(lines)
    os.replace(tmp, path)


def load_orders(env: dict) -> list:
    """Parses ORDERS_TO_PLACE JSON from an env dict. Missing/invalid -> []."""
    raw = env.get("ORDERS_TO_PLACE", "")
    if not raw:
        return []
    try:
        return json.loads(raw)
    except (json.JSONDecodeError, TypeError):
        return []


def dump_orders(orders: list) -> str:
    """Serializes a list of order dicts to the ORDERS_TO_PLACE JSON string."""
    return json.dumps(orders, ensure_ascii=False)
