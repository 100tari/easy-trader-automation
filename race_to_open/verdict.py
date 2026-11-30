"""Order verdicts specific to the EasyTrader opening-window policy."""

from broker.orders import classify_response, order_error_codes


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
