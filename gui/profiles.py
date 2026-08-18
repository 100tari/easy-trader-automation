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
    with open(path, "r") as f:
        return json.load(f)


def save_profile(name: str, orders: list, timing: dict, dir: str = "profiles") -> None:
    os.makedirs(dir, exist_ok=True)
    path = os.path.join(dir, f"{name}.json")
    with open(path, "w") as f:
        json.dump({"orders": orders, "timing": timing}, f, ensure_ascii=False, indent=2)


def delete_profile(name: str, dir: str = "profiles") -> None:
    path = os.path.join(dir, f"{name}.json")
    if os.path.exists(path):
        os.remove(path)
