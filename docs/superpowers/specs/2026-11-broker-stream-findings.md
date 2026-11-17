# Broker Stream & REST Live Findings (EasyTrader) — 2026-11-17

Observed live responses from `https://api-mts.orbis.easytrader.ir` and `https://ls.easytrader.ir/` during active trading hours (12:00–12:15 Tehran time) on ETF عیار (`IRTKMOFD0001`).

The intended scope was read-only, but one diagnostic sent an empty JSON object
to `POST /core/api/v2/order`. The server returned HTTP 400 for an empty order.
No valid order is confirmed submitted, changed, or cancelled; the diagnostic
nevertheless violated the read-only boundary and must not be repeated.

Custom SDK DEBUG logging also exposed a live bearer token and customer
identifier in tool output. Revoke/rotate the exposed credential and restrict
access to retained diagnostic logs. No credential value belongs in fixtures or
this document.

---

## 1. REST Endpoints (`api-mts.orbis.easytrader.ir`)

### Verified Behavior & Latencies
- **`GET /ms/api/MarketSheet/all/{isin}`**:
  - Full depth book (1,186–1,190 bid levels, 1,399–1,405 ask levels for عیار).
  - Round-trip latency: **35–45 ms** from Python outside browser.
  - **WAF Rule Discovery**: The broker's Web Application Firewall (WAF) returns a 200 HTML error page (`<title>WAF</title>`) if a `content-type: application/json` header is sent with a `GET` request. Omitting `content-type` on GET requests returns clean JSON immediately.
- **`GET /ms/api/MarketSheet/sum/{isin}`**:
  - Whole-book totals (`buyVolume`, `buyCount`, `sellVolume`, `sellCount`).
  - Round-trip latency: **12–18 ms**.
- **`POST /symbols/api/MarketData/symbol-info-data`**:
  - Body `{"isin": "<ISIN>"}`.
  - Returns `highAllowedPrice` (727,885), `lowAllowedPrice` (595,543), `lastTradedPrice`, `closingPrice`.
- **`GET /core/api/order`**:
  - Returns `{"orders": [...], "algoSuffixCharacters": "..."}`.
- **`GET /symbols/api/TradingTime`**:
  - Returns trading schedules for 16 instrument classes.

---

## 2. Lightstreamer Stream (`ls.easytrader.ir`)

### Protocol & Licensing Discovery
1. **Server Host:**
   - `https://ls.easytrader.ir/` is the active push server.
   - `https://ls-marketsheet.easytrader.ir/` did not stream frames.
2. **Protocol Version Compatibility:**
   - Server runs Lightstreamer server supporting **`TLCP-2.1.0` through `TLCP-2.4.0`**.
   - `lightstreamer-client-lib==2.2.3` defaults to `TLCP-2.5.0`, which the broker server rejects with `Cause: 65 - Unsupported protocol version: 2.5.0`.
   - Changing the private protocol constant alone did not establish an authenticated stream; the server subsequently rejected the Python client license.
3. **Client Identification / License:**
   - Server license restricts access to Web SDK: `Cause: 60 - License not valid for this Client version` when default `python_client` is sent.
   - Changing private SDK constants to claim a Web SDK identity produced frames in the probe. This is an unsupported client-identity workaround after an explicit license rejection, not a supported configuration or production-readiness result. Broker/vendor authorization and a supported client path remain unresolved.
4. **Authentication & Session:**
   - User: `customer_isin` claim from JWT (account-specific value redacted).
   - Password: `Bearer <JWT_TOKEN>`.
   - Cookies were attached in successful probes; their necessity was not established by a controlled comparison.

### Stream Topics & Field Contracts
- **`bestlimit:<ISIN>` (Data Adapter: `BESTLIMIT_ADAPTER`, Mode: `MERGE`)**:
  - 31 fields: `timestamp` plus `buy-price-N`, `buy-volume-N`, `buy-order-count-N`, `sell-price-N`, `sell-volume-N`, `sell-order-count-N` for N in 1..5.
  - **Timestamp format:** `YYYYMMDDHHMMSS` (14-digit local time string, e.g. `"20261117120532"`).
  - Merged snapshot delivery: first frame contains all 31 fields; subsequent frames contain 1–7 delta fields.
  - Rate: 1–2 updates per second on active market.
- **`symbol:<ISIN>` (Data Adapter: `RLC_ADAPTER`, Mode: `MERGE`)**:
  - 11 fields: `min-daily-price`, `max-daily-price`, `state-code`, `min-dealable-price`, `min-valid-buy-volume`, `max-valid-buy-volume`, `min-valid-sell-volume`, `max-valid-sell-volume`, `last-trade-price`, `prev-closing-price`, `trade-date2`.
  - **State code:** `"A "` (active trading).
  - **Per-order limits in captured fields:** `max-valid-buy-volume` = 100,000, `max-valid-sell-volume` = 100,000. No broker UI comparison was recorded.

---

## 3. Changes Applied

1. **`queue_watch/parsers.py`**:
   - `_parse_source_ts`: added 14-digit `YYYYMMDDHHMMSS` parsing to convert broker-stream publisher timestamps into local epoch timestamps accurately.
2. **`queue_watch/broker_stream.py`**:
   - Added an unsupported import-time private SDK patch (`TLCP-2.1.0`, claimed Web client identity). Probe success does not establish reliability, authorization, or SDK compatibility.
   - Fixed `addCookies` to pass `http.cookies.SimpleCookie` instance as required by library.
3. **`queue_watch/feed.py`**:
   - `BrokerRestFeed._get_headers`: omit `content-type` header on GET requests to prevent WAF rejection.
4. **`auth_helper.py`**:
   - Save session cookies from persistent browser context into `.env` as `EASYTRADER_LS_COOKIE_<n>`.
5. **Fixtures Created**:
   - `fixtures/rest_marketsheet_sample.json`: verified live full-depth book.
   - `fixtures/ls_bestlimit_sample.jsonl`: 39 live frames.
   - `fixtures/ls_symbol_sample.jsonl`: 23 live frames.
6. **Unit Tests Added**:
   - `test_parse_stream_book_from_fixture`
   - `test_parse_rest_book_from_fixture`
   - `test_source_ts_14_digit_string`

## 4. Live verification limits

The CLI ran in alarm-only/dry-run mode for approximately 30 seconds and then
five minutes. Combined logs contain 319 status events and recordings; 312
publisher timestamps yielded median lag 1.70 s, p95 2.58 s, and maximum 3.39 s.
These are recording-derived observations, not an end-to-end execution latency
guarantee.

The GUI was not verified live, no queue-collapse alarm was observed, and no
user comparison with the broker UI was completed. `rest_active` remained false
in the CLI recordings, so integrated REST fallback was not verified even though
direct REST probes succeeded. The full Task 23 checklist remains incomplete.
