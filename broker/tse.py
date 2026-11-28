"""Bounded TSETMC public symbol resolution with TTL caching."""
import threading
import time
import urllib.parse

import requests

# Successful lookups are cached briefly: every symbol edit, blur and row
# reload used to hit TSETMC again for the same data. Daily limits don't
# change intraday, so a minute is plenty fresh; Refresh passes force=True.
RESOLVE_CACHE_TTL_SECONDS = 60.0
_resolve_cache: dict[str, tuple[float, dict]] = {}
_resolve_cache_lock = threading.Lock()


def normalize_symbol(s: str) -> str:
    """Normalizes Persian/Arabic characters and whitespace."""
    if not s:
        return ""
    return s.replace("ي", "ی").replace("ك", "ک").replace("\u200c", "").strip()


def clear_resolve_cache() -> None:
    with _resolve_cache_lock:
        _resolve_cache.clear()


def resolve_tse_ticker_cancellable(
    symbol: str,
    cancel_event: threading.Event | None = None,
    force: bool = False,
    include_closing: bool = False,
) -> dict | None:
    """Cached wrapper around _fetch_tse_ticker.

    Only successes are cached, and callers get a copy so mutating a result
    can't poison the cache.
    """
    sym = normalize_symbol(symbol)
    if not sym:
        return None

    if not force:
        with _resolve_cache_lock:
            hit = _resolve_cache.get(sym)
        if hit is not None and time.monotonic() - hit[0] < RESOLVE_CACHE_TTL_SECONDS:
            return dict(hit[1])

    result = _fetch_tse_ticker(sym, cancel_event, include_closing=include_closing)
    if result is not None:
        with _resolve_cache_lock:
            _resolve_cache[sym] = (time.monotonic(), dict(result))
    return result


def _fetch_tse_ticker(
    sym: str,
    cancel_event: threading.Event | None = None,
    include_closing: bool = False,
) -> dict | None:
    """Resolve ticker metadata (ISIN, title, insCode, daily price band)
    using TSETMC public JSON endpoints (GetInstrumentSearch + GetInstrumentInfo)
    with a 4-second timeout and no proxy, checking cancel_event before each call.
    Only accepts an exact normalized symbol match.
    """
    if cancel_event is not None and cancel_event.is_set():
        return None

    norm_sym = normalize_symbol(sym)
    if not norm_sym:
        return None

    headers = {"User-Agent": "Mozilla/5.0"}
    no_proxy = {"http": None, "https": None}

    try:
        search_url = (
            "https://cdn.tsetmc.com/api/Instrument/GetInstrumentSearch/"
            + urllib.parse.quote(norm_sym)
        )
        resp = requests.get(search_url, headers=headers, timeout=4, proxies=no_proxy)
        if resp.status_code != 200:
            return None
        rows = (resp.json() or {}).get("instrumentSearch") or []
    except Exception:
        return None

    exact = [
        r for r in rows
        if isinstance(r, dict)
        and normalize_symbol(str(r.get("lVal18AFC") or "")) == norm_sym
        and r.get("insCode")
    ]
    is_tal = False
    if not exact and len(norm_sym) > 1 and norm_sym.endswith("3"):
        base_sym = norm_sym[:-1]
        try:
            base_url = (
                "https://cdn.tsetmc.com/api/Instrument/GetInstrumentSearch/"
                + urllib.parse.quote(base_sym)
            )
            base_resp = requests.get(base_url, headers=headers, timeout=4, proxies=no_proxy)
            if base_resp.status_code == 200:
                base_rows = (base_resp.json() or {}).get("instrumentSearch") or []
                base_exact = [
                    r for r in base_rows
                    if isinstance(r, dict)
                    and normalize_symbol(str(r.get("lVal18AFC") or "")) == base_sym
                    and r.get("insCode")
                ]
                if base_exact:
                    exact = base_exact
                    is_tal = True
        except Exception:
            pass

    if not exact:
        return None

    # Prefer active instrument (lastDate == 1) when multiple exact matches exist.
    exact.sort(key=lambda r: 0 if r.get("lastDate") == 1 else 1)
    chosen = exact[0]
    inscode = str(chosen["insCode"]).strip()
    matched_title = normalize_symbol(str(chosen.get("lVal30") or ""))
    matched_isin = str(chosen.get("instrumentID") or "").strip()
    if is_tal and matched_isin.endswith("0001"):
        matched_isin = matched_isin[:-4] + "0003"

    if cancel_event is not None and cancel_event.is_set():
        return None

    sta_min = None
    sta_max = None
    closing_price = None
    isin = matched_isin
    title = matched_title

    try:
        info_url = f"https://cdn.tsetmc.com/api/Instrument/GetInstrumentInfo/{inscode}"
        info_resp = requests.get(info_url, headers=headers, timeout=4, proxies=no_proxy)
        if info_resp.status_code == 200:
            info = (info_resp.json() or {}).get("instrumentInfo") or {}
            raw_id = str(info.get("instrumentID") or "").strip()
            if raw_id:
                isin = (raw_id[:-4] + "0003") if (is_tal and raw_id.endswith("0001")) else raw_id
            info_title = normalize_symbol(str(info.get("lVal30") or ""))
            if info_title:
                title = info_title
            thresh = info.get("staticThreshold") or {}
            raw_min = thresh.get("psGelStaMin")
            raw_max = thresh.get("psGelStaMax")
            if raw_min is not None and float(raw_min) > 0:
                sta_min = float(raw_min)
            if raw_max is not None and float(raw_max) > 0:
                sta_max = float(raw_max)
    except Exception:
        pass

    if is_tal or include_closing:
        try:
            cp_url = f"https://cdn.tsetmc.com/api/ClosingPrice/GetClosingPriceInfo/{inscode}"
            cp_resp = requests.get(cp_url, headers=headers, timeout=4, proxies=no_proxy)
            if cp_resp.status_code == 200:
                cp_data = (cp_resp.json() or {}).get("closingPriceInfo") or {}
                p_closing = cp_data.get("pClosing")
                if p_closing is not None and float(p_closing) > 0:
                    closing_price = float(p_closing)
                    if is_tal:
                        sta_min = closing_price
                        sta_max = closing_price
        except Exception:
            pass

    return {
        "symbol": norm_sym,
        "symbolIsin": isin,
        "symbolName": title or norm_sym,
        "insCode": inscode,
        "sta_min": sta_min,
        "sta_max": sta_max,
        "closing_price": closing_price,
        "yesterday_price": None,
        "last_price": None,
        "is_tal": is_tal,
    }


def resolve_tse_ticker(symbol: str) -> dict | None:
    """Non-cancellable convenience wrapper for CLI callers."""
    return resolve_tse_ticker_cancellable(symbol, cancel_event=None)
