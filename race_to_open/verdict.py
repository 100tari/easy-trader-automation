"""Order verdicts specific to the EasyTrader opening-window policy."""
import re

from broker.orders import classify_response

_CODE_PREFIX = re.compile(r"^\s*(\d{4,6}):")


def order_error_codes(data) -> tuple[int, ...]:
    if not isinstance(data, dict):
        return ()
    codes = set()
    errors = data.get("omsError")
    if isinstance(errors, list):
        for error in errors:
            if isinstance(error, dict):
                code = str(error.get("code", ""))
                if re.fullmatch(r"[0-9]{4,6}", code):
                    codes.add(int(code))
    message = data.get("message")
    if isinstance(message, str) and (match := _CODE_PREFIX.match(message)):
        codes.add(int(match[1]))
    return tuple(sorted(codes))


def classify_open_attempt(status, data) -> str:
    if status is None:
        return "network_error"
    if status == 429:
        return "order_interval"

    # Count only explicit broker acknowledgements, not IDs on their own.
    if 200 <= status < 300 and isinstance(data, dict) and data.get("isSuccessful") is True:
        return "accepted"
    codes = order_error_codes(data)
    if 13021 in codes or "orderintervalerror" in str(data).lower():
        return "order_interval"
    if 8701 in codes:
        return "submission_hours"
    if 7003 in codes:
        return "invalid_price"
    if 11000 in codes:
        return "not_yet_open"
    verdict = classify_response(status, data)
    return "unknown" if verdict == "accepted" else verdict
