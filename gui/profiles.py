import json
import os


def list_profiles(dir: str = "profiles") -> list:
    if not os.path.isdir(dir):
        return []
    names = [
        f[:-5] for f in os.listdir(dir)
        if f.endswith(".json")
    ]
    return sorted(names)


def load_profile(name: str, dir: str = "profiles") -> dict:
    path = os.path.join(dir, f"{name}.json")
    with open(path, "r", encoding="utf-8") as f:
        return json.load(f)


def save_profile(name: str, orders: list, timing: dict, dir: str = "profiles", queue_watch: dict | None = None) -> None:
    os.makedirs(dir, exist_ok=True)
    path = os.path.join(dir, f"{name}.json")
    data = {"orders": orders, "timing": timing}
    if queue_watch is not None:
        from queue_watch.config import strip_runtime
        data["queue_watch"] = strip_runtime(queue_watch)
    with open(path, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)


def delete_profile(name: str, dir: str = "profiles") -> None:
    path = os.path.join(dir, f"{name}.json")
    if os.path.exists(path):
        os.remove(path)
