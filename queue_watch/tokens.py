"""Token parsing and JWT claim helpers for queue watch.

No auth_helper or Playwright imports here: the watcher process remains lightweight
and headless without Qt or browser dependencies.
"""
import base64
import json
import math
from pathlib import Path


def _parse_env_file(env_path: str) -> dict[str, str]:
    path = Path(env_path)
    if not path.is_file():
        return {}
    res = {}
    try:
        content = path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        return {}
    for line in content.splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        k = k.strip()
        v = v.strip().strip("'\"")
        res[k] = v
    return res


def read_token(account_idx: int, env_path: str = ".env") -> str:
    """Read EasyTrader bearer token for account_idx, parsing env_path fresh."""
    env = _parse_env_file(env_path)
    key = f"EASYTRADER_BEARER_TOKEN_{account_idx}"
    val = env.get(key)
    if (val is None or not val.strip()) and account_idx == 1:
        val = env.get("EASYTRADER_BEARER_TOKEN", "")
    if not val:
        return ""
    val = val.strip().strip("'\"")
    if val.lower().startswith("bearer "):
        val = val[7:].strip().strip("'\"")
    return val


def _decode_jwt_payload(token: str) -> dict | None:
    if not isinstance(token, str):
        return None
    parts = token.strip().split(".")
    if len(parts) != 3:
        return None
    payload_b64 = parts[1]
    padded = payload_b64 + "=" * (-len(payload_b64) % 4)
    try:
        raw = base64.urlsafe_b64decode(padded.encode("ascii"))
        data = json.loads(raw.decode("utf-8"))
        if isinstance(data, dict):
            return data
    except Exception:
        return None
    return None


def token_expiry(token: str) -> float | None:
    """Return JWT exp claim as float epoch timestamp, or None if invalid."""
    payload = _decode_jwt_payload(token)
    if payload is None:
        return None
    exp = payload.get("exp")
    if exp is None:
        return None
    try:
        n = float(exp)
        return n if math.isfinite(n) else None
    except (ValueError, TypeError):
        return None


def token_valid_for(token: str, seconds: float, now: float) -> bool:
    """True only when token is a decodable JWT with exp - now >= seconds."""
    exp = token_expiry(token)
    if exp is None:
        return False
    return (exp - now) >= seconds


def customer_isin(token: str) -> str:
    """Extract customer_isin JWT claim, or '' if missing/invalid."""
    payload = _decode_jwt_payload(token)
    if payload is None:
        return ""
    return str(payload.get("customer_isin", "")).strip()


def read_ls_cookie(account_idx: int, env_path: str = ".env") -> str | None:
    """Read Lightstreamer session cookie for account_idx from env_path."""
    env = _parse_env_file(env_path)
    key = f"EASYTRADER_LS_COOKIE_{account_idx}"
    val = env.get(key)
    if val is None or not val.strip():
        return None
    return val.strip().strip("'\"")
