# Queue Watch Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Add a "Queue Watch" feature: watch TSE buy/sell queues through the user's authenticated EasyTrader session and fire an alarm, a sell, or a buy when the queue volume collapses, configured from the GUI and verifiable offline with replay and dry-run.

**Architecture:** A pure-Python `queue_watch/` package (models, parsers, signals, engine, sizing, executor, config, feeds, tools) plus a shared `order_core.py` extracted from `4-concurrent-test.py`. The primary market-data feed is EasyTrader's own Lightstreamer push stream (needs the user's login, which the app already performs); public TSETMC polling is the fallback and the source of exchange price limits. A separate watcher process steps one engine per armed watch, writes JSONL events, and reads its configuration from an atomically written state file. The PyQt6 GUI gains a "Queue Watch" tab that makes sure a valid token exists (existing Playwright login), writes the state file, starts the watcher, and tails its events.

**Tech Stack:** Python 3.13, aiohttp, `lightstreamer-client-lib==2.2.3` (official client, added in Task 0), PyQt6, `unittest` (run with `.venv/bin/python -m unittest discover -p "test_*.py"`; no pytest).

**Spec:** `docs/superpowers/specs/2026-10-29-queue-watch-design.md`, including its "Update 2026-11-14: broker stream" section (read both first; this plan only records decisions the spec leaves to the implementer).

Work on branch `feat/queue-watch` (create from `main`). All existing tests must keep passing unchanged after every task.

## Global Constraints

- Orders use `side` 0 = buy, 1 = sell, and the existing order endpoint and sender (`order_core`).
- **Auth (existing):** `auth_helper.get_valid_token(account_idx, min_valid_seconds)` opens the Playwright persistent session `.playwright_session_<n>` if the token in `.env` (`EASYTRADER_BEARER_TOKEN_<n>`) is missing or too short-lived. The JWT payload has a `customer_isin` claim. Tokens are never written to profiles, state files, recordings or event logs. The watcher process never opens a browser; the GUI does the login before starting it.
- **Broker stream (Lightstreamer), read from the site's public JavaScript on 2026-11-14 and confirmed live only by Task 0:** server `https://ls.easytrader.ir/`, adapter set `lsadapter-conf`, user = JWT claim `customer_isin`, MERGE mode with snapshot requested, item = `<topic>:<ISIN>`.
  - `bestlimit:<ISIN>`, data adapter `BESTLIMIT_ADAPTER`, fields `timestamp` plus, for N in 1..5, `buy-price-N`, `buy-volume-N`, `buy-order-count-N`, `sell-price-N`, `sell-volume-N`, `sell-order-count-N`.
  - `symbol:<ISIN>`, data adapter `RLC_ADAPTER`, fields `min-daily-price`, `max-daily-price`, `state-code`, `min-dealable-price`, `min-valid-buy-volume`, `max-valid-buy-volume`, `min-valid-sell-volume`, `max-valid-sell-volume`, `last-trade-price`, `prev-closing-price`, `trade-date2`.
  - Other topics exist (`order`, `money`, `login` on `SLE_ADAPTER`); out of scope.
- **Per-order maximum** = `max-valid-sell-volume` (sell) / `max-valid-buy-volume` (buy) from the `symbol` item. Observed for عیار in the sell form: 100,000.
- **Price bands differ by source.** The broker order form's range is `min-daily-price`/`max-daily-price` (for ETF عیار on 2026-11-14: 601,699 to 735,409, the static ±10% band); TSETMC `GetClosingPriceInfo` gave 672,222 to 677,950. Queue detection uses the TSETMC exchange limits; the order price is the tighter of the two bands (sell: the higher floor; buy: the lower ceiling).
- **TSETMC (fallback and limits):** live book `GET https://cdn.tsetmc.com/api/BestLimits/{insCode}` → `bestLimits[]` (`number` 1..5, `pMeDem/qTitMeDem/zOrdMeDem`, `pMeOf/qTitMeOf/zOrdMeOf`; no timestamp; median round trip about 12 ms, 5 requests/s sustained without throttling); limits `GET .../api/ClosingPrice/GetClosingPriceInfo/{insCode}` → `closingPriceInfo.{priceMin,priceMax,instrumentState.cEtaval}`; history `GET .../api/BestLimits/{insCode}/{yyyymmdd}` → `bestLimitsHistory[]` (`hEven` int HHMMSS, e.g. `60125` = 06:01:25; rows within one `hEven` are NOT ordered by `number`; today's history only exists after the session). Requests must bypass the environment proxy (`trust_env=False`; the machine's `http_proxy` points at a dead local port). Names are stored with Arabic letters (`عيار`, not `عیار`): normalize ی→ي and ک→ك when matching. A body can occasionally be empty or non-JSON: retry.
- Buy queue: best bid price == limit max, bid qty > 0, no ask at or below that price. Sell queue is the mirror. Frozen or untraded instruments have `priceMax == priceMin` (518 of 3,681 rows on 2026-11-14): never a queue.
- Defaults: confirm N = 2 steps; max poll age = 3 s; stream stepping cadence 0.25 s (minimum 0.1); TSETMC polling interval 1.0 s (minimum 0.5); watch cap = 10; dry-run ON by default; alarm is the default action; at most 20 chunks per fire (plan decision, constant `MAX_CHUNKS`).
- Budget counts shares ordered (accepted + in-flight + unknown), never filled; an unknown or network-error chunk is never resent automatically.
- Arm state (`armed`, `arm_id`) is never persisted in profiles.
- GUI follows the project's PyQt6 rules: signals/slots, no blocking work on the UI thread, QSS `role` properties (no inline stylesheets), layout managers.
- Files: recordings `logs/queue-<yyyy-mm-dd>-<symbol>.jsonl`; events `logs/queue-events-<yyyy-mm-dd>.jsonl`; state `logs/queue-watch-state.json`; fixtures under `fixtures/`.
- Commit messages follow the repo's `type: summary` style and end with the `Co-Authored-By` trailer given in the session.

## Review Focus

Failure modes the spec implies but a straightforward implementation would miss (each is pinned by a test in the named task):

1. Empty or partial book (no bids, price 0, missing levels, MERGE snapshot with only some fields): no queue, no crash, no stale partial data. — Tasks 2 and 9
2. Stream disconnect or TSETMC 403/429/garbage mid-session: fall back, go stale, back off, never trade on unhealthy data, alarm once, recover. — Tasks 9 and 10
3. Token expired or rejected at fire time: the fire still alarms, failed chunks show as unknown/network_error, nothing is resent. — Tasks 6 and 10
4. Nonsense quantities (zero, more than holding, above the broker's per-order maximum, thousands of chunks): refused before arming. — Tasks 3 and 7
5. Different price bands per source (ETF) and limits that change between updates: queue detection uses exchange limits, order price uses the tighter band, both follow fresh values. — Tasks 6 and 10

## File Structure

| File | Responsibility |
|---|---|
| `order_core.py` (new) | Order payload, send, response classification, headers; shared by the race script and the watcher |
| `4-concurrent-test.py` (modify) | Imports the above from `order_core` and re-exports the same names |
| `tools/broker_probe.py` (new) | One-off probe: connect to the broker stream, record frames, measure lag, discover the holdings source |
| `fixtures/` (new) | Recorded market-data frames used by tests (no user identifiers) |
| `queue_watch/models.py` | `Level`, `Book`, `Limits`, `Side`, `Queue`, `WatchKey`, `detect_queue`, state-code sets |
| `queue_watch/parsers.py` | TSETMC and stream payload parsers |
| `queue_watch/feed.py` | `Feed` protocol, `LiveFeed` (TSETMC), `ReplayFeed`, `Backoff`, `FeedError` |
| `queue_watch/broker_stream.py` | `BrokerStreamFeed` (Lightstreamer), `CompositeFeed` (stream first, TSETMC fallback and exchange limits) |
| `queue_watch/sizing.py`, `signals.py`, `engine.py`, `executor.py`, `config.py`, `tokens.py`, `broker_info.py`, `synthetic.py`, `recorder.py`, `lag.py`, `finder.py` | As named |
| `queue_watch/watcher.py` | The watcher process: `Watcher`, `main(argv)` |
| `gui/paths.py`, `gui/main.py`, `gui/watcher_runner.py`, `gui/alerts.py`, `gui/panels/queue_watch_panel.py` | GUI side |
| `gui/panels/orders_panel.py`, `gui/profiles.py`, `gui/main_window.py`, `gui/theme.qss`, `auth_helper.py`, `pyproject.toml`, `build/app.spec`, `README.md` (modify) | Integration |
| `test_*.py` | One test file per task |

---

### Task 0: Broker stream probe (gate for Tasks 2, 9 and 10)

**Files:**
- Create: `tools/broker_probe.py`, `fixtures/ls_bestlimit_sample.jsonl`, `fixtures/ls_symbol_sample.jsonl`, `docs/superpowers/specs/2026-11-broker-stream-findings.md`
- Modify: `pyproject.toml` / `uv.lock` (add `lightstreamer-client-lib==2.2.3` with `uv add`)

This task runs against the live broker during market hours (funds such as عیار trade late in the day) and needs the user to be able to log in when the browser opens. It is exploratory: no unit tests; the deliverable is the findings document plus fixtures.

**Interfaces:**
- Produces `tools/broker_probe.py` with subcommands: `stream --account N --isin ISIN --seconds S --out PATH` and `holdings --account N --seconds S`.
- Produces the findings document answering, with evidence: (a) does the stream connect with only `customer_isin` as user, or does it need the session cookie; (b) the raw format and timezone of `bestlimit` `timestamp` and the median/p95 difference between local time and that timestamp (publisher lag); (c) update rate for an active instrument; (d) whether MERGE updates carry only changed fields (and that the client library returns the full merged state); (e) real `state-code` values seen; (f) whether `max-valid-*-volume` values appear in the snapshot and match the order form; (g) the REST or stream source of holdings (endpoint path, JSON key names for symbol and quantity).

- [ ] **Step 1: Add the dependency** `uv add lightstreamer-client-lib==2.2.3`; verify `.venv/bin/python -c "import lightstreamer_client"` (use the module name the package actually installs; record it in the findings document).
- [ ] **Step 2: Implement `stream`:** obtain the token via `auth_helper.get_valid_token(account, min_valid_seconds=900)`; read `customer_isin` from the JWT payload (print only that the claim exists, never its value); create `LightstreamerClient("https://ls.easytrader.ir/", "lsadapter-conf")`, set the user, add a status listener that logs every status string, subscribe MERGE with snapshot to `bestlimit:<ISIN>` (adapter `BESTLIMIT_ADAPTER`, the 31 fields above) and `symbol:<ISIN>` (adapter `RLC_ADAPTER`); append one JSON line per update `{"local_ts", "item", "changed": {...}, "full": {...}}` to `--out`; at the end print the (a)-(f) summary computed from the recording. Run it for 60 s on عیار (`IRTKMOFD0001`) while the market is open.
- [ ] **Step 3: If (a) fails with an authentication error,** add `capture_ls_cookie` to `auth_helper.get_token_via_browser` that stores the cookie header for `https://ls.easytrader.ir` from the persistent browser context into `.env` as `EASYTRADER_LS_COOKIE_<n>` (never logged), and make the probe pass it through the client's extra HTTP headers; re-run and record that cookie handling is required. If (a) succeeds without a cookie, record that and add nothing to `auth_helper`.
- [ ] **Step 4: Implement `holdings`:** reuse the persistent Playwright session, log every request URL path and, for JSON responses, only the key names (never values, headers or bodies), while the user opens the portfolio page for `--seconds`; print the candidate endpoints whose response keys include an ISIN-like and a quantity-like name. If none appears, also dump the Lightstreamer topics subscribed during that time and test whether any carries holdings.
- [ ] **Step 5: Write fixtures:** copy up to 200 market-data updates per item into `fixtures/ls_*_sample.jsonl`, keeping only market fields (strip any value that matches the user's `customer_isin`).
- [ ] **Step 6: Write the findings document** with the (a)-(g) answers and a "constants to change" list. If a finding contradicts the Global Constraints, edit that section of this plan before starting Task 2.
- [ ] **Step 7: Commit** `chore: broker stream probe, fixtures and findings`.

---

### Task 1: Extract shared order code into `order_core.py`

**Files:**
- Create: `order_core.py`, `test_order_core.py`
- Modify: `4-concurrent-test.py` (lines ~259-302 `format_create_datetime`, `make_order_payload`, `send_order`; ~335-402 markers and `classify_response`; ~671-679 `build_headers`)

**Interfaces:**
- Produces (all in `order_core`): `ORDER_URL_DEFAULT: str`, `order_url() -> str` (reads env `URL` at call time), `format_create_datetime(epoch: float) -> str`, `make_order_payload(order_spec: dict) -> dict`, `async send_order(session, order_spec: dict, headers: dict, label: str = "", url: str | None = None) -> tuple[int | None, object]`, `ACCEPT_ID_FIELDS`, `NOT_YET_OPEN_MARKERS`, `REAL_FAILURE_MARKERS`, `classify_response(status, data) -> str`, `build_headers(token: str) -> dict`.

- [ ] **Step 1: Write the failing test** `test_order_core.py`: `test_script_reexports_same_objects` loads `4-concurrent-test.py` by path exactly as `test_order_cap.py` does and asserts `m.classify_response is order_core.classify_response`, `m.make_order_payload is order_core.make_order_payload`, `m.build_headers is order_core.build_headers`, `m.NOT_YET_OPEN_MARKERS is order_core.NOT_YET_OPEN_MARKERS`; `test_order_url_reads_env_at_call_time` sets `os.environ["URL"]="https://x/o"` and asserts `order_core.order_url() == "https://x/o"` then restores; `test_send_order_posts_to_given_url` uses a fake session (copy the `_FakeResponse/_FakePost` pattern from `test_order_cap.py`, recording the URL passed to `post`) and asserts the recorded URL equals the `url` argument and the return value is `(200, {...body})`.
- [ ] **Step 2: Run** `.venv/bin/python -m unittest test_order_core -v` — expect ImportError.
- [ ] **Step 3: Move** the listed definitions verbatim (comments included) into `order_core.py`; `send_order` uses `url or order_url()`. In `4-concurrent-test.py` replace the moved bodies with `from order_core import (...)` placed after `load_env()`; keep `URL` (still used by `warm_up_connections`); keep `send_order` call sites unchanged.
- [ ] **Step 4: Run** `.venv/bin/python -m unittest discover -p "test_*.py"` — all existing tests plus the new ones pass unchanged.
- [ ] **Step 5: Commit** `refactor: extract order construction/sending/classification into order_core`.

---

### Task 2: Models and payload parsers

**Files:**
- Create: `queue_watch/__init__.py`, `queue_watch/models.py`, `queue_watch/parsers.py`, `test_queue_watch_models.py`

**Interfaces:**
- Produces in `models`:
  - `@dataclass(frozen=True) Level(price: float, qty: int, orders: int)`; `Book(ts: float, bids: tuple[Level, ...], asks: tuple[Level, ...], source_ts: float | None = None)` (best first, empty levels dropped; `ts` = local receipt time, `source_ts` = publisher time when known).
  - `Limits(price_min: float, price_max: float, state: str, order_min: float | None = None, order_max: float | None = None, max_buy_volume: int | None = None, max_sell_volume: int | None = None)` (`price_*` = exchange limits used for queue detection, `order_*` = the broker's accepted band, volumes = broker per-order maximums).
  - `WatchKey(isin: str, ins_code: str)` (frozen, hashable; the stream needs `isin`, TSETMC needs `ins_code`).
  - `Side(str, Enum)` `BUY="buy"`, `SELL="sell"`; `Queue(side: Side, qty: int, orders: int, price: float)`; `detect_queue(book: Book, limits: Limits) -> Queue | None` (returns `None` when `limits.price_max <= limits.price_min`).
  - `TRADING_STATES = {"A"}`; `NON_TRADING_STATES = {"AG","AS","AR","I","IG","IS","IR"}` (comment: unverified list; only `"A"` / title مجاز was observed on 2026-11-14; confirm others at the first live session and from Task 0's `state-code` findings); `classify_state(state: str) -> str` → `"trading" | "non_trading" | "unknown"`.
- Produces in `parsers`: `parse_tsetmc_book(payload: dict, ts: float) -> Book` (reads `bestLimits`); `parse_tsetmc_limits(payload: dict) -> Limits` (state = `closingPriceInfo.instrumentState.cEtaval.strip()`; `ValueError` if `priceMin`/`priceMax` missing or ≤ 0); `group_history(payload: dict, day: datetime.date) -> list[Book]` (groups `bestLimitsHistory` by `hEven`, sorts levels by `number`, local-time `ts`, sorted by `ts`); `parse_stream_book(fields: dict, ts: float) -> Book` (reads the `bestlimit` fields; levels with qty 0 or price 0 dropped; sets `source_ts` using the timestamp format recorded in `docs/superpowers/specs/2026-11-broker-stream-findings.md`); `parse_stream_limits(fields: dict) -> Limits | None` (builds `order_*` and volumes from the `symbol` fields; `price_min/price_max` initially equal the broker band and are overridden by the composite feed with exchange limits; `None` if `min-daily-price`/`max-daily-price` are missing or non-positive).

- [ ] **Step 1: Write failing tests:** `test_parse_tsetmc_book_orders_levels_and_drops_empty` (levels `number` 2 before 1 and a zero-qty bid level → `book.bids[0].price == 1424.0`, no zero-qty bids); `test_parse_book_handles_empty_side_and_missing_levels` for both parsers (`{"bestLimits": []}`, a single ask-only level, a stream dict with only `buy-price-1` present → no exception; incomplete level-1 stream data yields `None`-safe behavior documented as: `parse_stream_book` raises `ValueError` when any level-1 field is missing); `test_detect_buy_queue` (`Limits(1389, 1444, "A")`, bid 1444×1,000,000 (50 orders), no asks → `Queue(Side.BUY, 1_000_000, 50, 1444.0)`); `test_detect_sell_queue`; `test_no_queue_when_ask_present_at_limit_price`; `test_no_queue_when_book_empty_or_bid_price_zero`; `test_no_queue_when_limits_collapsed` (`price_min == price_max`); `test_group_history_sorts_and_converts_time` (rows `hEven` 60125 with `number` 2,4,3,1 → one `Book`, levels ordered by `number`, `ts == datetime(day, 6,1,25).timestamp()`); `test_classify_state`; `test_parse_stream_book_from_fixture` (first full update of `fixtures/ls_bestlimit_sample.jsonl` parses and `bids[0].price >= bids[1].price`); `test_parse_stream_limits_reads_broker_band_and_volumes` (a fixture `symbol` update yields `order_min < order_max` and a positive `max_sell_volume`).
- [ ] **Step 2: Run** `.venv/bin/python -m unittest test_queue_watch_models -v` — expect ImportError.
- [ ] **Step 3: Implement** the signatures above.
- [ ] **Step 4: Run** — PASS.
- [ ] **Step 5: Commit** `feat: queue-watch models, TSETMC and broker-stream parsers, queue detection`.

---

### Task 3: Sizing and splitting

**Files:**
- Create: `queue_watch/sizing.py`, `test_queue_watch_sizing.py`

**Interfaces:**
- Produces: `MAX_CHUNKS = 20`; `resolve_quantity(mode: str, value: float, holding: int) -> int` (`"shares"` → `int(value)`; `"percent"` → `floor(holding * value / 100)`; anything else `ValueError`; result must be ≥ 1 and ≤ `holding`, else `ValueError`); `effective_max_order(manual: int, broker: int | None) -> int` (manual > 0 wins but is clamped to `broker` when known; manual 0 uses `broker`; `ValueError` when both are unusable); `split_quantity(total: int, max_order: int, max_chunks: int = MAX_CHUNKS) -> list[int]` (full chunks of `max_order`, remainder last; `ValueError` if `total < 1`, `max_order < 1`, or chunk count > `max_chunks`).

- [ ] **Step 1: Write failing tests:** `test_split_exact` (`split_quantity(200_000, 50_000) == [50_000]*4`); `test_split_with_remainder` (`(130_000, 50_000) == [50_000, 50_000, 30_000]`); `test_split_single_order` (`(10, 50_000) == [10]`); `test_split_sum_equals_total` over a loop of totals; `test_split_rejects_bad_inputs` (`0`, `-1`, `max_order=0`, and `split_quantity(1_000_000, 1_000)` raising for 1000 chunks); `test_percent_rounds_down` (`resolve_quantity("percent", 33.3, 1000) == 333`); `test_quantity_rejects_over_holding_and_zero`; `test_effective_max_order` (`(0, 100_000) == 100_000`, `(50_000, 100_000) == 50_000`, `(500_000, 100_000) == 100_000`, `(0, None)` and `(-1, None)` raise).
- [ ] **Step 2: Run** `.venv/bin/python -m unittest test_queue_watch_sizing -v` — expect ImportError.
- [ ] **Step 3: Implement** the functions.
- [ ] **Step 4: Run** — PASS.
- [ ] **Step 5: Commit** `feat: queue-watch quantity resolution and order splitting`.

---

### Task 4: Signals

**Files:**
- Create: `queue_watch/signals.py`, `test_queue_watch_signals.py`

**Interfaces:**
- Consumes: `models.Queue`, `models.Side`.
- Produces:
  - `@dataclass SignalConfig`: `drop_from_peak_pct: float | None = 50.0`, `drop_rate_pct: float | None = None`, `drop_rate_window_s: float = 10.0`, `floor_shares: int | None = None`, `floor_rials: int | None = None`, `order_count_drop_pct: float | None = None`, `mode: str = "any"` (`"any"|"all"`), `confirm_polls: int = 2`, `min_queue_shares: int = 0`, `reference_size: int | None = None`.
  - `@dataclass SignalResult`: `breached: bool`, `reasons: list[str]` (names `"drop_from_peak"`, `"drop_rate"`, `"floor"`, `"order_count_drop"`), `metrics: dict` (keys `volume`, `peak`, `pct_of_peak`, `drop_rate_pct`, `orders`, `peak_orders`).
  - `SignalTracker(cfg: SignalConfig)` with `reset() -> None` (clears peak/history; re-seeds peak from `reference_size`) and `update(queue: Queue, now: float) -> SignalResult` (one evaluation; confirmation is the engine's job).

- [ ] **Step 1: Write failing tests** (use `Queue(Side.BUY, qty, orders, 1444.0)`): `test_drop_from_peak` (peak 1,000,000 then 500,000 with threshold 50 → breached, reasons `["drop_from_peak"]`; 600,000 → not breached); `test_drop_rate_uses_window_max` (1,000,000 at t=0, 700,000 at t=5, 650,000 at t=12 with window 10 s and rate 30 %: breached at t=5; at t=12 the t=0 sample has left the window so max is 700,000 → drop 7.1 % → not breached); `test_floor_in_shares_and_rials` (qty 40,000 at price 1444 → rials 57,760,000; `floor_rials=60_000_000` breaches); `test_order_count_drop` (peak orders 50 → 20 with 50 % breaches); `test_all_of_requires_every_enabled_signal`; `test_reference_size_seeds_peak` (`reference_size=2_000_000`, first update qty 900,000 → `metrics["pct_of_peak"] == 45.0` and breached with 50 %); `test_reset_clears_peak`; `test_disabled_signals_never_breach`.
- [ ] **Step 2: Run** `.venv/bin/python -m unittest test_queue_watch_signals -v` — expect ImportError.
- [ ] **Step 3: Implement.** History is a `collections.deque` of `(t, qty)` pruned to the window; the first update after `reset()` sets peak to `max(qty, reference_size or 0)`.
- [ ] **Step 4: Run** — PASS.
- [ ] **Step 5: Commit** `feat: queue-watch signal tracker`.

---

### Task 5: Watch engine (state machine)

**Files:**
- Create: `queue_watch/engine.py`, `queue_watch/synthetic.py`, `test_queue_watch_engine.py`

**Interfaces:**
- Consumes: `Book`, `Limits`, `Side`, `detect_queue`, `classify_state`, `SignalConfig`, `SignalTracker`.
- Produces in `synthetic`: `make_book(ts: float, bid: tuple[float, int, int] | None = None, ask: tuple[float, int, int] | None = None) -> Book` and `collapse_series(limits: Limits, start_ts: float, volumes: list[int], orders: int = 50, step_s: float = 1.0, side: Side = Side.BUY, end_broken: bool = False) -> list[Book]` (one book per volume at the limit price; if `end_broken`, a final book where the price has left the limit).
- Produces in `engine`:
  - `WatchState(str, Enum)`: `WAITING`, `ARMED_ON_QUEUE`, `FIRED`.
  - `@dataclass Event`: `kind: str`, `ts: float`, `data: dict`. Engine kinds: `"queue_formed"` (only when `notify_on_form`), `"fired"`, `"stale"`, `"recovered"`, `"state_unknown"`.
  - `WatchEngine(watch_id: str, queue_side: Side, signals: SignalConfig, max_poll_age_s: float = 3.0, session_start: str = "08:45:00", session_end: str = "12:30:00", notify_on_form: bool = False)`; property `state: WatchState`; `step(now: float, book: Book | None, limits: Limits | None) -> list[Event]` (`book is None` means the feed is unhealthy or failed); `rearm() -> None`.
  - A `"fired"` event's `data`: `reasons: list[str]`, `metrics: dict`, `trade_allowed: bool`, `block_reason: str | None` (`"stale"` if `now - book.ts > max_poll_age_s`, `"state:<code>"` for unknown state codes, else `None`).

Behaviour (spec "Watch state machine" and the builder-check decisions): evaluate only inside `[session_start, session_end]` local time (default start mirrors the open-race `TARGET_OPEN_TIME`; the panel exposes both; Task 0 may refine the real hours); known non-trading state codes skip evaluation entirely; unknown codes evaluate and emit one `"state_unknown"` per new code but block trades; only a queue on `queue_side` counts (other side = no queue); `WAITING → ARMED_ON_QUEUE` when a queue exists with `qty >= signals.min_queue_shares` (tracker reset on entry); queue gone while `ARMED_ON_QUEUE` fires with reasons `["queue_broken"]` on that single step; otherwise fire after `confirm_polls` consecutive breached steps (a non-breached step resets the counter); `FIRED` is latched until `rearm()`, which resets tracker and counter and returns to `WAITING`; failures lasting longer than `max_poll_age_s` emit one `"stale"`, the next good book emits `"recovered"`.

- [ ] **Step 1: Write failing tests** with `Limits(1389.0, 1444.0, "A")`, a fixed `day` epoch inside the session, `SignalConfig(drop_from_peak_pct=50, confirm_polls=2)`: `test_queue_enters_armed_state`; `test_min_queue_keeps_waiting` (qty 5,000 vs `min_queue_shares=10_000`); `test_volume_collapse_fires_on_second_confirming_step` (volumes `[1_000_000, 400_000, 350_000]` → no event after the 2nd step, one `"fired"` after the 3rd with `"drop_from_peak" in data["reasons"]` and `data["trade_allowed"] is True`); `test_single_dip_resets_confirmation` (`[1_000_000, 400_000, 900_000, 400_000]` → no fire); `test_queue_broken_fires_on_first_step` (`collapse_series(..., [1_000_000, 900_000], end_broken=True)` → `reasons == ["queue_broken"]`); `test_fired_is_latched_until_rearm`; `test_rearm_resets_peak`; `test_stale_book_blocks_trade_but_still_fires` (book `ts = now - 10`, `max_poll_age_s=3` → `block_reason == "stale"`); `test_unknown_state_alarms_but_blocks_trade` (state `"ZZ"` → `"state_unknown"` once and `block_reason == "state:ZZ"`); `test_known_non_trading_state_is_skipped` (`"AG"`); `test_outside_session_is_skipped`; `test_wrong_side_queue_ignored`; `test_feed_failure_emits_stale_once_then_recovered`.
- [ ] **Step 2: Run** `.venv/bin/python -m unittest test_queue_watch_engine -v` — expect ImportError.
- [ ] **Step 3: Implement** `synthetic.py` and `engine.py` per the behaviour paragraph.
- [ ] **Step 4: Run** — PASS.
- [ ] **Step 5: Commit** `feat: queue-watch engine state machine and synthetic fixtures`.

---

### Task 6: Executor, budget and order plan

**Files:**
- Create: `queue_watch/executor.py`, `test_queue_watch_executor.py`

**Interfaces:**
- Consumes: `order_core.send_order`, `sizing.split_quantity`, `models.Limits`.
- Produces:
  - `@dataclass OrderPlan`: `symbol_isin: str`, `symbol_name: str`, `side: int` (0 buy / 1 sell), `price: float`, `chunks: list[int]`, `account: int`.
  - `trade_price(action: str, limits: Limits) -> float` (`"sell"` → `max(limits.price_min, limits.order_min or limits.price_min)`; `"buy"` → `min(limits.price_max, limits.order_max or limits.price_max)`; `ValueError` otherwise).
  - `build_plan(action: str, limits: Limits, isin: str, name: str, total: int, max_order: int, account: int) -> OrderPlan` (`"sell"` → side 1, `"buy"` → side 0, price from `trade_price`, chunks from `split_quantity`).
  - `OrderBudget(total: int)` with `reserve(qty: int) -> bool` (False if `committed + qty > total`), `release(qty: int) -> None`, property `committed: int`.
  - `@dataclass ChunkResult`: `qty: int`, `classification: str` (`order_core` classes plus `"dry_run"` and `"budget_blocked"`), `status: int | None`, `data: object`.
  - `async execute_plan(session, plan: OrderPlan, headers: dict, budget: OrderBudget, dry_run: bool, sender=send_order) -> list[ChunkResult]`: reserve each chunk before sending, send all reserved chunks concurrently, release a reservation only for `not_yet_open` and `real_failure`, keep it for `accepted`, `unknown`, `network_error`; dry-run sends nothing and keeps the reservation.

- [ ] **Step 1: Write failing tests** (copy the `_FakeResponse/_FakePost/_FakeSession` pattern from `test_order_cap.py`, making the response body configurable): `test_trade_price_takes_tighter_band` (limits 672,222–677,950 with order band 601,699–735,409 → sell 672,222.0, buy 677,950.0; with only `order_*` tighter, e.g. order band 680,000–690,000 and exchange 672,222–677,950 → sell 680,000.0 and buy 677,950.0); `test_trade_price_without_broker_band_uses_exchange_limits`; `test_build_plan_sell_side_1_and_buy_side_0`; `test_all_chunks_sent_and_sum_to_total` (4×50,000, budget 200,000 → `session.sent == 4`); `test_budget_blocks_overrun` (4×50,000 with budget 150,000 → `session.sent == 3`, one `"budget_blocked"`); `test_unknown_outcome_stays_committed_and_is_not_resent` (body `{"isSuccessful": False, "message": "???"}` → every result `"unknown"`, `budget.committed == total`); `test_network_error_not_resent` (sender returns `(None, "boom")`); `test_not_yet_open_releases_reservation`; `test_dry_run_sends_nothing`.
- [ ] **Step 2: Run** `.venv/bin/python -m unittest test_queue_watch_executor -v` — expect ImportError.
- [ ] **Step 3: Implement.** The order spec passed to the sender: `{"price", "quantity", "side", "symbolIsin", "symbolName"}`; label `f"qw#{account}-chunk{i}"`.
- [ ] **Step 4: Run** — PASS.
- [ ] **Step 5: Commit** `feat: queue-watch order plan, budget and executor`.

---

### Task 7: Config, validation, tokens, broker info

**Files:**
- Create: `queue_watch/config.py`, `queue_watch/tokens.py`, `queue_watch/broker_info.py`, `test_queue_watch_config.py`

**Interfaces:**
- Consumes: `SignalConfig`, `sizing.resolve_quantity`, `sizing.effective_max_order`, `sizing.split_quantity`.
- Produces in `config`:
  - `@dataclass WatchSettings`: `id: str`, `symbol: str`, `isin: str`, `ins_code: str`, `name: str`, `queue_side: str` (`"buy"|"sell"`), `action: str` (`"alarm"|"sell"|"buy"`, default `"alarm"`), `signals: SignalConfig`, `qty_mode: str = "shares"`, `qty_value: float = 0`, `holding: int = 0`, `max_order: int = 0` (0 = use the broker's maximum), `account: int = 1`, `notify_on_form: bool = False`, `armed: bool = False`, `arm_id: int = 0`.
  - `@dataclass GlobalSettings`: `dry_run: bool = True`, `max_poll_age_s: float = 3.0`, `step_interval_s: float = 0.25`, `poll_interval_s: float = 1.0`, `session_start: str = "08:45:00"`, `session_end: str = "12:30:00"`.
  - `MAX_WATCHES = 10`; `validate_watch(w: WatchSettings, broker_max_order: int | None = None) -> list[str]` (symbol/isin/ins_code present; at least one signal enabled; thresholds in (0, 100]; `confirm_polls >= 1`; `reference_size` positive if set; for `sell`/`buy`: `resolve_quantity`, `effective_max_order(w.max_order, broker_max_order)` and `split_quantity` succeed, a sell has `holding >= 1`); `validate_globals(g) -> list[str]` (`step_interval_s >= 0.1`, `poll_interval_s >= 0.5`, `max_poll_age_s > 0`, `HH:MM:SS` times with start < end); `validate_all(watches, g) -> list[str]` (adds the watch-count cap); `combined_quantity_warnings(watches) -> list[str]` (same `isin`, sell action, summed resolved quantities above the largest `holding`); `watch_to_dict`, `watch_from_dict`, `globals_to_dict`, `globals_from_dict`; `strip_runtime(state: dict) -> dict` (sets every watch's `armed` False and `arm_id` 0).
- Produces in `tokens`: `read_token(account_idx: int, env_path: str = ".env") -> str` (parses the file fresh, `""` when absent, strips quotes and a leading `Bearer `); `customer_isin(token: str) -> str` (JWT payload claim `customer_isin`, `""` if absent or the token is not a JWT); `read_ls_cookie(account_idx: int, env_path: str = ".env") -> str | None` (only meaningful if Task 0 found the cookie is required: reads `EASYTRADER_LS_COOKIE_<n>`, otherwise `None`).
- Produces in `broker_info`: `class BrokerInfo(Protocol)` with `max_order_size(isin: str, side: str) -> int | None`, `holding(isin: str) -> int | None`; `class ManualBrokerInfo` (from a plain dict); `class StreamBrokerInfo` (reads maximums from a `BrokerStreamFeed` cache, see Task 10; holdings through the source Task 0 identified, or `None`).

- [ ] **Step 1: Write failing tests:** `test_roundtrip_json`; `test_alarm_watch_needs_no_quantity`; `test_trade_watch_rejects_zero_quantity_and_overholding` (and 1000 chunks, and `max_order=0` with `broker_max_order=None` → error, but with `broker_max_order=100_000` valid); `test_requires_at_least_one_signal`; `test_threshold_ranges`; `test_reference_size_must_be_positive`; `test_watch_cap`; `test_globals_validation`; `test_combined_quantity_warning_for_two_watches_same_stock`; `test_strip_runtime_clears_arm_state`; `test_read_token_parses_env_file_fresh`; `test_customer_isin_claim` (build a JWT with `make_jwt`-style helper carrying `customer_isin`; absent claim and non-JWT give `""`).
- [ ] **Step 2: Run** `.venv/bin/python -m unittest test_queue_watch_config -v` — expect ImportError.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run** — PASS.
- [ ] **Step 5: Commit** `feat: queue-watch settings, validation, token claims, broker-info adapters`.

---

### Task 8: Feeds (TSETMC), recorder, replay, lag analysis, collapse finder

**Files:**
- Create: `queue_watch/feed.py`, `queue_watch/recorder.py`, `queue_watch/lag.py`, `queue_watch/finder.py`, `test_queue_watch_tools.py`

**Interfaces:**
- Produces in `feed`:
  - `class FeedError(Exception)` with `status: int | None`.
  - `Backoff(base: float = 1.0, cap: float = 30.0)` with `next_delay() -> float` (1, 2, 4, … capped) and `reset() -> None`.
  - `class Feed(Protocol)`: `async book(key: WatchKey) -> Book`, `async limits(key: WatchKey) -> Limits`, `healthy() -> bool`.
  - `LiveFeed(session, clock=time.time)`: the TSETMC implementation (`book` keyed by `key.ins_code`, ts = `clock()` at receipt; `limits` from `GetClosingPriceInfo`); the aiohttp session must be created with `trust_env=False`; raises `FeedError` on non-200, empty or invalid JSON; sends a browser-like `User-Agent`; `healthy()` is True after the last request succeeded.
  - `ReplayFeed(series: dict[str, list[Book]], limits: dict[str, Limits])` (keyed by `key.isin`): `async book(key)` returns the next book per key, repeating the last at the end; `limits(key)`; property `now: float` (ts of the most recently handed-out book); `exhausted(key) -> bool`; `healthy()` always True.
- Produces `recorder.Recorder(path_for: Callable[[str], str])` with `record(symbol: str, book: Book, queue: Queue | None, state: str, metrics: dict, source: str) -> None` appending `{"ts", "iso", "source_ts", "source", "bids": [[p,q,o],…], "asks": […], "queue": {...}|null, "state", "metrics"}` as one JSON line; creates `logs/` as needed.
- Produces `lag.measure_lag(polls: list[dict], history: list[Book]) -> dict` for TSETMC polling recordings (consider only polls whose top-two-level key differs from the previous poll's key; lag = poll `ts` − first history `ts` carrying that key; returns `{"n", "median_s", "p95_s", "max_s", "unmatched"}`, documented as an upper bound including up to one poll interval) and `lag.stream_lag(rows: list[dict]) -> dict` for recordings with `source_ts` (`{"n","median_s","p95_s","max_s"}` of `ts - source_ts`). CLI: `python -m queue_watch.lag --recording PATH [--ins-code CODE --day YYYYMMDD]`.
- Produces `finder.find_collapses(books: list[Book], limits: Limits, side: Side, drop_pct: float = 50.0, within_s: float = 120.0) -> list[dict]` (`{"start_ts","end_ts","peak","low"}`); CLI: `python -m queue_watch.finder --ins-code CODE --day YYYYMMDD [--price-min X --price-max Y]` (limits default to the live `GetClosingPriceInfo`, correct only for the latest session).

- [ ] **Step 1: Write failing tests:** `test_backoff_doubles_and_caps` and `reset`; `test_replay_feed_walks_series_then_repeats_last`; `test_replay_now_tracks_last_book_ts`; `test_livefeed_raises_on_empty_body` (fake session returning status 200 and an empty body → `FeedError`); `test_recorder_appends_one_json_line_per_poll` (temp dir, two records, both parse, UTF-8 symbol `"فولاد"` intact); `test_measure_lag_on_synthetic_history` (history changes at t=100; polls see it at t=102 → `median_s == 2`; a poll whose key never appears counts under `unmatched`); `test_stream_lag_median`; `test_find_collapses_detects_and_ignores_slow_decay` (a drop 1,000,000 → 300,000 in 10 s is found; a 1 %/s decay over 5 minutes is not).
- [ ] **Step 2: Run** `.venv/bin/python -m unittest test_queue_watch_tools -v` — expect failures/ImportError.
- [ ] **Step 3: Implement.** `LiveFeed` network code is thin (parsing lives in `parsers`, tested in Task 2).
- [ ] **Step 4: Run** — PASS. Smoke the CLI help: `.venv/bin/python -m queue_watch.finder --help` exits 0.
- [ ] **Step 5: Commit** `feat: queue-watch TSETMC feed, recorder, replay feed, lag analysis, collapse finder`.

---

### Task 9: Broker stream feed and composite feed

**Files:**
- Create: `queue_watch/broker_stream.py`, `test_queue_watch_stream.py`

**Interfaces:**
- Consumes: `parsers.parse_stream_book`, `parsers.parse_stream_limits`, `feed.Feed`, `feed.FeedError`, `feed.LiveFeed`, `tokens.customer_isin`, `tokens.read_ls_cookie`.
- Produces:
  - `@dataclass StreamAuth`: `user: str`, `cookie: str | None = None`.
  - `BrokerStreamFeed(auth: StreamAuth, loop: asyncio.AbstractEventLoop, clock=time.time, client_factory=None)` implementing `Feed` for `WatchKey`s: `start()`, `stop()`, `subscribe(key: WatchKey) -> None` (subscribes `bestlimit:<isin>` and `symbol:<isin>` as specified in Global Constraints; idempotent), `unsubscribe(key)`, `async book(key) -> Book` (latest merged book; `FeedError` when not streaming, never subscribed, or level-1 data incomplete), `async limits(key) -> Limits` (from the `symbol` item; `FeedError` until both limits and volumes are known), `healthy() -> bool` (status is a streaming status and a keep-alive or update arrived within `3 x` the expected interval), property `status: str`. `client_factory(url, adapter_set, auth) -> client` defaults to building the official `LightstreamerClient`; library callbacks run on the library's thread and hand data to the event loop with `loop.call_soon_threadsafe`.
  - `CompositeFeed(stream: BrokerStreamFeed | None, tsetmc: LiveFeed, limits_refresh_s: float = 30.0, clock=time.time)` implementing `Feed`: `book(key)` returns the stream book when the stream is healthy, otherwise the TSETMC book (and `source` is exposed via property `last_source: dict[WatchKey, str]` with values `"stream"|"tsetmc"`); `limits(key)` returns the TSETMC exchange limits (refreshed every `limits_refresh_s`) merged with the broker's `order_min/order_max` and per-order maximums from the stream when available; if TSETMC limits are unavailable it falls back to the broker band for `price_min/price_max` and sets `state` to the stream's `state-code`; `healthy()` is True when either source is healthy.

- [ ] **Step 1: Write failing tests** (a `FakeClient` implementing the small surface used by `BrokerStreamFeed`, driven with frames from `fixtures/*.jsonl`; use `asyncio` with `loop.run_until_complete`): `test_book_available_after_first_snapshot_updates`; `test_incomplete_snapshot_raises_feed_error` (feed only `buy-price-1` → `FeedError`) — Review Focus 1; `test_merge_update_changes_only_given_fields` (an update carrying only `buy-volume-1` keeps the other levels); `test_not_healthy_when_status_disconnected_and_book_raises`; `test_limits_include_broker_band_and_max_volumes`; `test_composite_prefers_stream_when_healthy`; `test_composite_falls_back_to_tsetmc_when_stream_down_and_reports_source` (stream `healthy() False` → book from a fake `LiveFeed`, `last_source[key] == "tsetmc"`) — Review Focus 2; `test_composite_limits_use_exchange_limits_and_broker_band` (exchange 672,222–677,950 with broker 601,699–735,409 → `Limits.price_min == 672_222`, `order_min == 601_699`) — Review Focus 5; `test_composite_limits_fall_back_to_broker_band_without_tsetmc`.
- [ ] **Step 2: Run** `.venv/bin/python -m unittest test_queue_watch_stream -v` — expect ImportError.
- [ ] **Step 3: Implement.** Keep all library-specific code inside `_default_client_factory`; everything else works against the fake.
- [ ] **Step 4: Run** — PASS.
- [ ] **Step 5: Commit** `feat: broker stream feed with TSETMC fallback`.

---

### Task 10: The watcher process

**Files:**
- Create: `queue_watch/watcher.py`, `test_queue_watch_watcher.py`

**Interfaces:**
- Consumes: everything above plus `order_core.build_headers`, `auth_helper.is_token_valid`.
- Produces:
  - `Watcher(state_path: str, events_path: str, feed: Feed, session=None, clock=time.time, token_reader=read_token, recorder=None, sleep=asyncio.sleep, broker_info=None)`; `async cycle() -> None` (one stepping round: reload the state file if its mtime changed; create engines for newly armed watches keyed by `(id, arm_id)` and drop disarmed ones; subscribe/unsubscribe on a `BrokerStreamFeed` through the composite; for each engine get `book`/`limits` from the feed (feed errors become `book=None`), step the engine, record, emit events; on a `"fired"` with action `sell`/`buy` run the trade path); `async run(stop: asyncio.Event) -> None` (loop of `cycle()` then `sleep(step_interval_s)` when the stream is the active source or `sleep(poll_interval_s)` for TSETMC; `Backoff` on `FeedError`; token check every 120 s per armed trade watch).
  - Events appended to `events_path` as JSON lines `{"kind", "watch_id", "ts", "data"}`; kinds beyond the engine's: `"watcher_started"`, `"status"` (every cycle per watch: `state`, `queue_side`, `volume`, `peak`, `pct_of_peak`, `book_source`, `source_age_s` (stream `source_ts` lag when known), `price`, `max_order` as resolved), `"order_plan"` (symbol, side, price, chunks, dry_run), `"order_result"` (per chunk: `qty`, `classification`), `"trade_blocked"` (reason), `"token_warning"`, `"feed_error"` (status, backoff delay), `"feed_source"` (when the active source changes).
  - Trade path: blocked (event `"trade_blocked"`, alarm still raised) when `data["trade_allowed"]` is False, the token for `account` is missing or does not cover `session_end` (`is_token_valid(token, buffer_seconds=session_end_epoch - now)`), the per-order maximum cannot be determined, or the plan/budget is invalid; otherwise `build_plan` from the freshest limits with `max_order = effective_max_order(w.max_order, limits.max_sell_volume or limits.max_buy_volume by side)`, `OrderBudget(total)` created at arm time, `execute_plan(..., dry_run=globals.dry_run)`.
  - `main(argv: list[str] | None = None) -> int` with args `--state PATH` (default `logs/queue-watch-state.json`), `--events PATH` (default today's file), `--replay-day YYYYMMDD`, `--replay-speed FLOAT` (0 = no sleeping), `--synthetic`. Live mode: for each armed account read the token, derive `customer_isin`, build `StreamAuth` (plus cookie when `read_ls_cookie` returns one), start `BrokerStreamFeed` and `CompositeFeed` over an aiohttp `ClientSession(trust_env=False)`; if a token is missing or expired emit `"token_warning"` and run on TSETMC only with trades blocked. Replay and synthetic force dry-run and use `ReplayFeed.now` as the clock. `--help` works without importing Qt. Warm the order connection (HEAD to `order_core.order_url()`) the first time a trade watch is armed.
  - State file schema: `{"globals": globals_to_dict(...), "watches": [watch_to_dict(...), ...]}`.

- [ ] **Step 1: Write failing tests** (temp dir for state/events; `ScriptedFeed` implementing `book/limits/healthy` from lists, clock advanced 0.25 s per `cycle()`; fake aiohttp session as in Task 6; `events = [json.loads(l) for l in open(events_path)]`): `test_synthetic_collapse_alarm_only` (one armed alarm watch → exactly one `"fired"`, no `"order_plan"`); `test_sell_dry_run_plans_tighter_floor_and_chunks` (sell 200,000 of holding 300,000, broker max 50,000 and `max_order=0`, limits with exchange floor above the broker floor → one `"order_plan"` with `side == 1`, `price == exchange floor`, `chunks == [50_000]*4`; four `"order_result"` with `classification == "dry_run"`; fake session `sent == 0`); `test_manual_max_order_clamped_to_broker_max`; `test_live_sell_sends_every_chunk_once` (dry-run off, `token_reader` returns a 2 h JWT built like `make_jwt`; fake session accepts → `sent == 4`, results `"accepted"`); `test_expired_token_blocks_trade_but_alarms` (`make_jwt(10)` → `"fired"` present, `"trade_blocked"` mentioning token, `session.sent == 0`) — Review Focus 3; `test_unknown_broker_max_blocks_trade_when_manual_zero`; `test_feed_error_marks_stale_and_blocks_trade` (feed raises `FeedError(403)` for 5 cycles then recovers → `"feed_error"` events with growing delay, one `"stale"`, one `"recovered"`, no order events) — Review Focus 2; `test_limits_refresh_changes_order_price` (limits change after the first refresh, then the fire happens → plan price follows the new value) — Review Focus 5; `test_disarm_drops_engine_and_rearm_with_new_arm_id_restarts`; `test_state_file_hot_reload_within_one_cycle`; `test_feed_source_event_on_switch`.
- [ ] **Step 2: Run** `.venv/bin/python -m unittest test_queue_watch_watcher -v` — expect ImportError.
- [ ] **Step 3: Implement.** The recorder writes one line per step per watch via `Recorder.record`; paths use `logs/queue-<date>-<symbol>.jsonl`.
- [ ] **Step 4: Run** `.venv/bin/python -m unittest test_queue_watch_watcher -v` — PASS; then `.venv/bin/python -m queue_watch.watcher --help` exits 0.
- [ ] **Step 5: Commit** `feat: queue-watch watcher process with stream, TSETMC, replay and synthetic feeds`.

---

### Task 11: Resolver returns `insCode`

**Files:**
- Modify: `gui/panels/orders_panel.py` (`_fetch_tse_ticker`, lines ~62-142), `test_orders_panel_resolve.py`

**Interfaces:**
- Produces: both result dicts of `_fetch_tse_ticker` gain `"insCode": str` — from `t.index` on the pytse path (a `Ticker` exposes `index`), from `inscode` (the search token) on the fallback path. The fallback search also tries the Arabic-letter spelling first for `ی`/`ک` (it already tries both; keep both).

- [ ] **Step 1: Write failing test** in `test_orders_panel_resolve.py`: `test_fetch_includes_ins_code` mocking `pytse_client.Ticker` with an object whose `index="778253364357513"` (and the other attributes the function reads) and asserting `_fetch_tse_ticker("x")["insCode"] == "778253364357513"`. Existing tests there stay unchanged.
- [ ] **Step 2: Run** `.venv/bin/python -m unittest test_orders_panel_resolve -v` — the new test fails.
- [ ] **Step 3: Implement** the two additions; callers that ignore the key are unaffected.
- [ ] **Step 4: Run** `.venv/bin/python -m unittest test_orders_panel_resolve test_run_panel -v` — PASS.
- [ ] **Step 5: Commit** `feat: symbol resolver also returns TSETMC insCode`.

---

### Task 12: Launching the watcher from the GUI (paths, runner, login)

**Files:**
- Modify: `gui/paths.py`, `gui/main.py`
- Create: `gui/watcher_runner.py`, `test_watcher_runner.py`
- Modify: `test_runner_command.py` (add cases; do not change existing ones)

**Interfaces:**
- Produces in `gui.paths`: `WATCHER_FLAG = "--run-queue-watcher"`; `watcher_args(argv: list[str]) -> list[str] | None`; `build_watcher_command(frozen: bool, executable: str, extra_args: list[str]) -> tuple[str, list[str]]` (source: `(executable, ["-m", "queue_watch.watcher", *extra_args])`; frozen: `(executable, [WATCHER_FLAG, *extra_args])`).
- `gui.main.main()` handles `WATCHER_FLAG` before importing Qt, calling `queue_watch.watcher.main(args)` and exiting with its code.
- Produces `WatcherRunner(QObject)`: signals `event = pyqtSignal(dict)`, `log_line = pyqtSignal(str)`, `finished = pyqtSignal(int)`; `start(extra_args: list[str] | None = None) -> None`; `stop() -> None`; `is_running() -> bool`; `write_state(state: dict) -> None` (atomic: temp file in the same directory + `os.replace`); `STATE_PATH = "logs/queue-watch-state.json"`; `events_path_today() -> str`. Tails the events file with `read_complete_lines` from the end-of-file offset at `start()` every 200 ms; a failed start emits `log_line` and `finished(-1)` like `TradingRunner`.
- Produces `EnsureTokenWorker(QThread)` in `gui/watcher_runner.py`: `finished_with_result = pyqtSignal(int, bool)` (account, ok); runs `asyncio.run(auth_helper.get_valid_token(account, min_valid_seconds=horizon))` off the UI thread exactly like `LoginWorker` in `gui/main_window.py` (which stays untouched); `horizon` is seconds until `session_end` plus 120.

- [ ] **Step 1: Write failing tests:** in `test_runner_command.py`: `test_build_watcher_command_source`, `_frozen`, `test_watcher_args_none_without_flag`; in `test_watcher_runner.py` (offscreen Qt as in `test_run_panel.py`): `test_write_state_is_atomic_and_valid_json`; `test_tail_emits_complete_events_only` (a full line plus a partial one → one `event`, then the second after completion); `test_ensure_token_worker_reports_ok_and_failure` (patch `get_valid_token` to return a token / `None`; assert the signal values).
- [ ] **Step 2: Run** both files — expect failures.
- [ ] **Step 3: Implement.** Reuse the `QProcess` setup from `gui/runner.py` (`PYTHONUNBUFFERED=1`); the working directory stays the app's cwd so relative `logs/` paths match.
- [ ] **Step 4: Run** `.venv/bin/python -m unittest test_runner_command test_watcher_runner -v` — PASS.
- [ ] **Step 5: Commit** `feat: GUI launcher, state writer and login worker for the queue watcher`.

---

### Task 13: Queue Watch panel

**Files:**
- Create: `gui/panels/queue_watch_panel.py`, `test_queue_watch_panel.py`
- Modify: `gui/theme.qss` (roles: `QLabel[role="banner-error"]`, `QLabel[role="hint"]`, `QPushButton[role="arm-btn"]`)

**Interfaces:**
- Consumes: `config` dataclasses/validators, `sizing`, `resolve_tse_ticker_cancellable` via `SymbolResolveTask`/`POOL`, `WatcherRunner` signals.
- Produces `QueueWatchPanel(QWidget)`:
  - Signals: `state_changed = pyqtSignal(dict)` (full state-file dict whenever anything editable changes, arm/disarm/dry-run included), `arm_requested = pyqtSignal(int)` (account, emitted when a watch is armed and the window must make sure a token exists first), `replay_requested = pyqtSignal(dict)` (keys `kind` = `"synthetic"|"day"`, `day`, `speed`), `ack_requested = pyqtSignal()`.
  - `get_state() -> dict`, `set_state(state: dict) -> None` (never arms), `handle_event(event: dict) -> None` (updates live columns from `"status"`, appends to the event log, highlights the row on `"fired"`/`"stale"`/`"trade_blocked"`/`"token_warning"`/`"feed_error"`), `set_watcher_running(running: bool) -> None` (shows the `banner-error` "Watcher not running" when any watch is armed and the watcher is down), `has_armed_trade_watch() -> bool`, `set_broker_limits(isin: str, max_buy: int | None, max_sell: int | None) -> None` (shows the broker per-order maximum next to the max-order field, "auto" when `max_order == 0`).
  - Layout: left, a `QTableWidget` of watches (symbol, queue side, action, state, volume, % of peak, source (stream/tsetmc), source age, price) with Add/Remove (cap `MAX_WATCHES`); right, a `QFormLayout` editor for the selected watch (symbol + Resolve, shown name/ISIN/insCode, queue side, action, each signal with an enable checkbox + value, combine mode, confirm polls, min queue, reference size, quantity mode/value, holding, max order with the "auto = broker maximum" hint, account, notify-on-form) with a live preview label such as "200,000 → 4 orders of 50,000 at 672,222 (sell)" or the validation error; below, Arm/Disarm/Re-arm, global controls (dry-run checkbox default checked, max poll age, step interval, poll interval, session start/end), Stop-watcher; bottom, the event log and a "Replay…" group (synthetic collapse, or a past day with speed).
  - Arm flow: Arm validates the watch and globals; for `sell`/`buy` it opens a confirmation `QMessageBox` listing symbol, name, ISIN, resolved share count, chunks, price, account and "DRY-RUN" or "LIVE" and requires Yes; alarm watches arm without a dialog but the symbol must have been resolved (Arm disabled until then). Arming increments `arm_id` and emits `arm_requested(account)`. Re-arm asks the user to confirm the holding again.

- [ ] **Step 1: Write failing tests** (offscreen; patch `QMessageBox.question`/`exec` to return Yes, patch `SymbolResolveTask` to deliver a fixed resolved dict synchronously): `test_dry_run_checked_by_default`; `test_arm_disabled_until_symbol_resolved`; `test_arm_alarm_watch_emits_state_with_armed_true_and_arm_requested`; `test_trade_arm_requires_confirmation`; `test_preview_shows_chunks_and_validation_error`; `test_auto_max_order_uses_broker_value_in_preview` (`max_order` 0 and `set_broker_limits(..., max_sell=100_000)` → preview chunks of 100,000); `test_set_state_never_arms`; `test_watch_cap_disables_add`; `test_status_event_updates_live_columns_including_source`; `test_fired_event_highlights_row_and_logs`; `test_banner_visible_only_when_armed_and_watcher_down`.
- [ ] **Step 2: Run** `.venv/bin/python -m unittest test_queue_watch_panel -v` — expect ImportError.
- [ ] **Step 3: Implement** the panel; keep widget construction in `__init__`, pure logic (state assembly, preview text) in small testable methods.
- [ ] **Step 4: Run** — PASS.
- [ ] **Step 5: Commit** `feat: Queue Watch GUI panel`.

---

### Task 14: Alerts

**Files:**
- Create: `gui/alerts.py`, `test_alerts.py`

**Interfaces:**
- Produces `AlertCenter(QObject)`: `AlertCenter(beep=QApplication.beep, interval_ms: int = 1000, notifier=None, parent=None)`; `raise_alert(title: str, body: str) -> None` (starts the repeating beep timer, calls `notifier(title, body)` if given); `acknowledge() -> None`; `set_muted(muted: bool) -> None`; property `active: bool`. The default notifier uses `QSystemTrayIcon.showMessage` when `QSystemTrayIcon.isSystemTrayAvailable()`, otherwise nothing.
- Wiring (Task 15): events `fired`, `stale`, `trade_blocked`, `token_warning`, `feed_error`, order results with classification `unknown`/`network_error`, and watcher exit while armed call `raise_alert`; the panel's `ack_requested` calls `acknowledge()`; a Mute button toggles `set_muted`.

- [ ] **Step 1: Write failing tests** with a counting fake `beep` and `interval_ms=10`: `test_beeps_repeat_until_acknowledged`; `test_mute_suppresses_beep_but_keeps_active`; `test_notifier_called_once_per_alert`.
- [ ] **Step 2: Run** `.venv/bin/python -m unittest test_alerts -v` — expect ImportError.
- [ ] **Step 3: Implement** with a `QTimer`.
- [ ] **Step 4: Run** — PASS.
- [ ] **Step 5: Commit** `feat: repeating alarm with acknowledge/mute`.

---

### Task 15: Main window tabs, login-before-start, profiles, close confirmation

**Files:**
- Modify: `gui/main_window.py`, `gui/profiles.py`
- Modify: `test_profiles.py` (add cases only); create `test_main_window_queue_watch.py`

**Interfaces:**
- `save_profile(name, orders, timing, dir="profiles", queue_watch: dict | None = None)` writes a `"queue_watch"` key only when given; `load_profile` unchanged (callers use `.get("queue_watch")`). Existing profile tests pass unchanged.
- `MainWindow`: central layout becomes a `QTabWidget` (tab "Open Race" holding the existing three panels; tab "Queue Watch" holding `QueueWatchPanel`) above the existing profile row and Save button. Owns a `WatcherRunner` and an `AlertCenter`.
  - On the panel's `arm_requested(account)`: if the watcher is not running or its token is stale, run an `EnsureTokenWorker` for that account (the Playwright browser opens if login is needed; the Accounts panel row shows the result, like the existing login flow); only when it reports ok write the state file and start the watcher; on failure show a warning, un-arm the watch in the panel and do not start.
  - On `state_changed`: write the state file (never auto-stop the watcher); `replay_requested` launches the watcher with `--synthetic` or `--replay-day`/`--replay-speed` against a copy of the state with every watch armed in dry-run (never the live file's arm state).
  - Runner `event` → `panel.handle_event` and alert wiring; the first `"status"` events with stream limits call `panel.set_broker_limits`; runner `finished` → `panel.set_watcher_running(False)` and an alert when any watch was armed.
  - Profiles save/load the panel state through `strip_runtime`.
  - `closeEvent`: if `panel.has_armed_trade_watch()` ask for confirmation (No cancels the close), then stop the watcher and any running `EnsureTokenWorker` (same interruption pattern as the existing `LoginWorker` handling).

- [ ] **Step 1: Write failing tests:** `test_save_profile_with_queue_watch_roundtrip` and `test_save_profile_without_key_unchanged` in `test_profiles.py`; in `test_main_window_queue_watch.py` (offscreen, temp cwd, temp `.env`; `WatcherRunner` and `EnsureTokenWorker` replaced by fakes): `test_two_tabs_present`; `test_arming_logs_in_first_then_writes_state_and_starts_watcher_once`; `test_failed_login_unarms_and_does_not_start_watcher`; `test_profile_save_excludes_arm_state`; `test_close_with_armed_trade_watch_asks_and_can_cancel`; `test_close_stops_watcher`; `test_runner_exit_while_armed_raises_alert`.
- [ ] **Step 2: Run** `.venv/bin/python -m unittest test_profiles test_main_window_queue_watch -v` — failures.
- [ ] **Step 3: Implement.** Keep the existing Open Race signal wiring intact; only the container changes.
- [ ] **Step 4: Run** the full suite: `.venv/bin/python -m unittest discover -p "test_*.py"` — all pass.
- [ ] **Step 5: Commit** `feat: Queue Watch tab, login before start, profile persistence, close confirmation`.

---

### Task 16: Packaging, docs, end-to-end verification

**Files:**
- Modify: `build/app.spec` (hiddenimports `queue_watch.watcher`, `order_core`, the Lightstreamer client module recorded in the Task 0 findings), `README.md` (new "Queue Watch" section: tabs, broker stream vs TSETMC fallback, signals, dry-run, alarm-only first session, replay, lag tools, finder, per-order maximum from the broker, holding source), `.env.example` (document `EASYTRADER_LS_COOKIE_<n>` only if Task 0 found it necessary)

- [ ] **Step 1: Offline end-to-end:** run `.venv/bin/python -m queue_watch.watcher --help`, then launch the GUI with `QT_QPA_PLATFORM=offscreen` in a scratch script that builds `MainWindow` (fake token worker), adds one resolved alarm watch and one sell watch (dry-run), arms both through the panel API, triggers the synthetic replay at speed 0, and asserts the events file contains `"fired"` for both and `"order_result"` entries with `classification == "dry_run"`. Run it and show the output.
- [ ] **Step 2: Live read-only check (market open):** with a valid login, run the watcher against عیار (`IRTKMOFD0001`, insCode `34144395039913458`) with one alarm-only watch for 5 minutes; confirm `"status"` events show `book_source == "stream"`, `source_age_s` values, the broker per-order maximum (100,000 expected) and no errors; run `python -m queue_watch.lag --recording logs/queue-<date>-<symbol>.jsonl` and report the stream lag. Do not arm any trade action.
- [ ] **Step 3: Real-data replay:** `.venv/bin/python -m queue_watch.watcher --replay-day 20261112 --replay-speed 0` (or the latest session with a published history) with a watch on that insCode; confirm it runs to the end without exceptions and report the `status` event count. Run `.venv/bin/python -m queue_watch.finder --ins-code 778253364357513 --day 20261028` and report whether it finds any collapse.
- [ ] **Step 4: Full suite:** `.venv/bin/python -m unittest discover -p "test_*.py"` — report count and result; all pre-existing tests unchanged.
- [ ] **Step 5: Build check (optional, large):** only if a build is wanted, `uv sync --group build` then PyInstaller from `build/app.spec` into the scratchpad, and run the built executable with `--run-queue-watcher --help`.
- [ ] **Step 6: Commit** `docs: Queue Watch usage; packaging hidden imports`; then stop and report to the user: what was built, the test count, what was verified live read-only, and the first-live-session checklist (alarm-only on real stocks, compare with the broker app, note `state_unknown` codes, confirm the lag numbers).

---

## Deferred (explicitly out of this plan)

- Order-status topics on the stream (`order`, `money`) for live fill tracking, and the `market watch` scan-for-queues feature (`GetMarketWatch` returns the 5-level book for all 3,681 instruments in one call, 0.77 s).
- Trade-volume deltas to tell cancellations from executions; tiered exits; phone alerts.

## Self-review notes

- Spec coverage: signals (Task 4), state machine incl. stale/non-trading/unknown (5), actions/price/sizing/splitting/budget/no-resend (3, 6), tokens and login-before-start (7, 10, 12, 15), broker stream, per-order maximum, holdings source and lag measurement (0, 2, 9, 10), alarms (14), safety rules 1-8 (arm dialog and symbol confirmation in 13; dry-run default 13/10; poll-age guard 5; latch 5; budget 6; close/crash visibility 15; backoff and cap 8/7/10), recording/replay/lag/finder (8, 10), architecture and refactor (1, 10, 12), tabs/profiles (15), rollout checklist (16).
- Type consistency: `Book`, `Limits`, `WatchKey`, `Queue`, `Side`, `SignalConfig`, `WatchSettings`, `OrderPlan`, `Event`, `Feed` are defined once (Tasks 2, 4, 5, 6, 7, 8) and referenced by those names later; the state-file schema is defined in Task 10 and produced by the panel in Task 13 through `watch_to_dict`/`globals_to_dict` from Task 7; `WatchSettings.isin`/`ins_code` feed `WatchKey` in Task 10.
