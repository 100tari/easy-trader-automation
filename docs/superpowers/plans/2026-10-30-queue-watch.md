# Queue Watch Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Revision 2026-11-16 (full review).** Tasks 1–5 are built and reviewed (HEAD `e4ad567`). Every ruling from the execution ledger is now written into this plan, so the plan text alone is enough. The remaining work was re-cut into smaller tasks and **renumbered**: old 8 → 8 + 9, old 9 → 10 + 11, old 10 → 12 + 13 + 14, old 11–15 → 15, 16, 17 + 18, 19, 20, old 16 → 21, old 0 → 22, old 16 step 2 → 23. Task briefs generated before this revision are stale: regenerate them.

**Correction 2026-11-16 (c), verified against live TSETMC:** `closingPriceInfo.priceMin/priceMax` are the day's TRADED low/high, not the allowed band, and the day history is a delta feed keyed by `refID`. Both are bugs in the built Task 2 code. **Run Task 24 first, before Task 6.** Execution order: 24, 6, 7, …, 21, 25.

**Goal:** Add a "Queue Watch" feature: watch TSE buy/sell queues through the user's authenticated EasyTrader session and fire an alarm, a sell, or a buy when the queue volume collapses, configured from the GUI and verifiable offline with replay and dry-run.

**Architecture:** A pure-Python `queue_watch/` package plus the shared `order_core.py`. Market data comes from three sources in this order: EasyTrader's Lightstreamer push stream, EasyTrader's REST book, public TSETMC polling. TSETMC also supplies the exchange price limits. A separate watcher process steps one engine per armed watch, writes JSONL events, and reads its configuration from an atomically written state file. The PyQt6 GUI gains a "Queue Watch" tab that makes sure a valid token exists (existing Playwright login), writes the state file, starts the watcher, and tails its events.

**Tech Stack:** Python 3.13, aiohttp, `lightstreamer-client-lib==2.2.3` (added in Task 10), PyQt6, `unittest` (run with `.venv/bin/python -m unittest discover -p "test_*.py"`; no pytest).

**Spec:** `docs/superpowers/specs/2026-10-29-queue-watch-design.md` with its 2026-11-14 and 2026-11-16 updates, and `docs/superpowers/specs/2026-11-16-broker-rest-findings.md`. The spec is binding; this plan records the decisions the spec leaves open.

Work on branch `feat/queue-watch`. All existing tests must keep passing after every task (227 pass at the start of Task 6, including uncommitted race-bot tests in `test_open_scheduling.py`).

## Global Constraints

- **Safety, for every task and every test:** never place, change or cancel a real order; never call the live broker or TSETMC from a unit test; never open a browser. All network code is tested against fakes. Only Tasks 21 (step 3), 22 and 23 touch the network, and they are read-only.
- Never print or log a token or the `customer_isin` value. Tokens are never written to profiles, state files, recordings or event logs.
- Do not modify, stage or commit `4-concurrent-test.py`, `test_open_scheduling.py`, `README.md` or `.env.example` unless the task's Files list names them (they carry unrelated uncommitted work).
- Orders use `side` 0 = buy, 1 = sell, and `order_core.send_order`.
- **Auth (existing):** `await auth_helper.get_valid_token(account_idx, min_valid_seconds)` opens the Playwright session `.playwright_session_<n>` when the token in `.env` (`EASYTRADER_BEARER_TOKEN_<n>`; account 1 also falls back to `EASYTRADER_BEARER_TOKEN`) is missing or too short-lived. The JWT payload has a `customer_isin` claim. Only the GUI logs in; the watcher process never opens a browser.
- **Broker stream (Lightstreamer; names read from the site's JavaScript, NOT yet confirmed live, see Task 22):** server `https://ls.easytrader.ir/` (the page also opens `https://ls-marketsheet.easytrader.ir/`; which one carries `bestlimit` is unknown, so the server URL is a parameter), adapter set `lsadapter-conf`, user = JWT claim `customer_isin`, MERGE mode with snapshot, item = `<topic>:<ISIN>`.
  - `bestlimit:<ISIN>`, data adapter `BESTLIMIT_ADAPTER`, fields `timestamp` plus, for N in 1..5, `buy-price-N`, `buy-volume-N`, `buy-order-count-N`, `sell-price-N`, `sell-volume-N`, `sell-order-count-N`.
  - `symbol:<ISIN>`, data adapter `RLC_ADAPTER`, fields `min-daily-price`, `max-daily-price`, `state-code`, `min-dealable-price`, `min-valid-buy-volume`, `max-valid-buy-volume`, `min-valid-sell-volume`, `max-valid-sell-volume`, `last-trade-price`, `prev-closing-price`, `trade-date2`.
- **Broker REST (seen from the browser 2026-11-16; NOT yet confirmed from Python, see Task 22):** host `https://api-mts.orbis.easytrader.ir`, header `authorization: Bearer <token>`. Book `GET /ms/api/MarketSheet/all/<ISIN>` → `{"isin", "buySheets": [...], "sellSheets": [...]}`, best first, each level `{price, amount, volume, marketMaker}` where `amount` is the order count; all levels; no timestamp. Totals `GET /ms/api/MarketSheet/sum/<ISIN>` → `{buyVolume, buyCount, sellVolume, sellCount}`. Allowed band `POST /symbols/api/MarketData/symbol-info-data` body `{"isin": "<ISIN>"}` → `highAllowedPrice`, `lowAllowedPrice` (no state code). Orders `GET /core/api/order` → `{"orders": [...]}`, each with `id`, `symbolIsin`, `price`, `quantity`, `executedQuantity`, `side`, `orderState` (`6` OnBoard, `20` OrderExecuted; other codes unknown), `orderStateStr`. A locked queue can list far-side levels far outside the limit: never test "far side empty" on this book. This is the order host and its rate limits are unknown: at most one book read per watch per `poll_interval_s`, and after any REST failure skip REST for a `Backoff` delay.
- **TSETMC (public):** book `GET https://cdn.tsetmc.com/api/BestLimits/{insCode}` → `bestLimits[]` (`number` 1..5, `pMeDem/qTitMeDem/zOrdMeDem` bid, `pMeOf/qTitMeOf/zOrdMeOf` ask; no timestamp); allowed band `GET https://cdn.tsetmc.com/api/Instrument/GetInstrumentInfo/{insCode}` → `instrumentInfo.staticThreshold.{psGelStaMin, psGelStaMax}` (also `instrumentID` = ISIN, `lVal18AFC` = symbol, `lVal30` = name); state `GET https://cdn.tsetmc.com/api/ClosingPrice/GetClosingPriceInfo/{insCode}` → `closingPriceInfo.instrumentState.cEtaval` (`"A "` = trading; its `priceMin/priceMax` are the traded low/high and must NOT be used as limits; it has no `staticThreshold`); history `GET https://cdn.tsetmc.com/api/BestLimits/{insCode}/{yyyymmdd}` → `bestLimitsHistory[]`, a DELTA feed: rows grouped by `refID` are one event that carries only the changed levels (`number`), several events can share one `hEven` second (`hEven` int HHMMSS; today's history exists only after the session). A body can be empty or non-JSON: that is a `FeedError`, the caller retries next cycle. Names use Arabic letters (`عيار`): normalize ی→ي and ک→ك when matching.
- **HTTP sessions:** create every `aiohttp.ClientSession` with `trust_env=False` (the machine's proxy variables point at a dead port) and a total timeout of 5 s for market data.
- **Queue definition:** buy queue = best bid price == `price_max`, bid qty > 0, no ask at or below that price; sell queue is the mirror. `price_max <= price_min` (frozen instrument) is never a queue.
- **Price bands:** queue detection uses the exchange limits (`Limits.price_min/price_max`, from TSETMC). The order price is the tighter of the exchange band and the broker band (`Limits.order_min/order_max`): sell at the higher floor, buy at the lower ceiling.
- **Per-order maximum:** the broker's `max-valid-sell-volume` / `max-valid-buy-volume` (stream only). A watch's `max_order` of 0 means "use the broker's"; a manual value is clamped to the broker's when known. Until the stream is confirmed, a trade watch needs a manual `max_order` (validation refuses to arm otherwise).
- **Holdings:** entered by the user (manual field). No broker lookup in this plan.
- **Defaults:** confirm N = 2; max poll age 3 s; stream stepping interval 0.25 s (min 0.1); polling interval 1.0 s (min 0.5); session 09:00:00–12:30:00 (plan decision: the 08:45–09:00 pre-open is excluded because pre-open books are indicative; the user can widen it); watch cap 10; dry-run ON; action `alarm`; at most 20 chunks per fire (`MAX_CHUNKS`); 0.05 s between chunk sends.
- **Budget:** counts shares ordered (accepted + in flight + unknown), never filled. An `unknown` or `network_error` chunk is never resent.
- Arm state (`armed`, `arm_id`) is never persisted in profiles.
- GUI rules: signals/slots between widgets and logic, no blocking work on the UI thread, QSS `role` properties in `gui/theme.qss` (no inline stylesheets), layout managers only. GUI tests set `QT_QPA_PLATFORM=offscreen` as `test_run_panel.py` does.
- Files: recordings `logs/queue-<yyyy-mm-dd>-<symbol>.jsonl`; events `logs/queue-events-<yyyy-mm-dd>.jsonl`; state `logs/queue-watch-state.json`.
- Every task follows TDD: write the listed tests first, run them and see them fail, implement, run the task's test file, then the full suite. Test output must be clean (capture stdout where the code under test prints).
- Commit once per task with the message given in the task, ending with the `Co-Authored-By` trailer given in the session. Do not push.

## Review Focus

1. Empty or partial book (no bids, price 0, missing levels, partial stream snapshot): no queue, no crash, never a fire. — Tasks 8, 10, 12
2. Stream down, REST or TSETMC 401/403/429/garbage: fall back, back off, go stale, never trade on unhealthy data, alarm once, recover. — Tasks 11, 12
3. Token expired or rejected at fire time: the fire still alarms, the trade is blocked or its chunks show `unknown`/`network_error`, nothing is resent. — Tasks 6, 13
4. Nonsense quantities (zero, more than holding, above the broker's maximum, thousands of chunks): refused before arming. — Tasks 7, 17
5. Different price bands per source and limits that change between updates: detection uses exchange limits, order price uses the tighter band, both follow fresh values. — Tasks 6, 11, 13

## File Structure

| File | Responsibility | Task |
|---|---|---|
| `order_core.py` | Order payload, send, response classification, headers | 1 (done) |
| `queue_watch/models.py`, `parsers.py` | Data types, queue detection, payload parsers | 2 (done), 8 adds REST parsers |
| `queue_watch/sizing.py`, `signals.py`, `engine.py`, `synthetic.py` | As named | 3–5 (done) |
| `queue_watch/executor.py` | Order plan, budget, chunk sending | 6 |
| `queue_watch/config.py`, `tokens.py` | Settings, validation, token reading | 7 |
| `queue_watch/feed.py` | `FeedError`, `Backoff`, `Feed`, `LiveFeed` (TSETMC), `BrokerRestFeed`, `ReplayFeed`, `fetch_history` | 8 |
| `queue_watch/recorder.py`, `lag.py`, `finder.py` | Recording and analysis tools | 9 |
| `queue_watch/broker_stream.py` | `StreamAuth`, `BrokerStreamFeed` | 10 |
| `queue_watch/composite.py` | `CompositeFeed` | 11 |
| `queue_watch/watcher.py` | `Watcher`, `main(argv)` | 12–14 |
| `gui/panels/orders_panel.py` | Resolver also returns `insCode` | 15 |
| `gui/paths.py`, `gui/main.py`, `gui/watcher_runner.py` | Launching the watcher, login worker | 16 |
| `gui/panels/queue_watch_panel.py`, `gui/theme.qss` | The tab | 17, 18 |
| `gui/alerts.py` | Repeating alarm | 19 |
| `gui/main_window.py`, `gui/profiles.py` | Tabs, wiring, profiles | 20 |
| `build/app.spec`, `README.md` | Packaging, docs | 21 |
| `tools/broker_probe.py`, `fixtures/` | Live probe | 22 |

---

## Completed (Tasks 1–5) — interfaces as built

Do not re-implement. Read the files for details.

- **`order_core`** (`b326856`): `ORDER_URL_DEFAULT`, `order_url()`, `format_create_datetime(epoch)`, `make_order_payload(order_spec)`, `async send_order(session, order_spec, headers, label="", url=None) -> (status | None, data)` (prints one line per send), `ACCEPT_ID_FIELDS = ("id", "orderId", "order_id")`, `NOT_YET_OPEN_MARKERS`, `REAL_FAILURE_MARKERS = ()`, `classify_response(status, data) -> "accepted" | "not_yet_open" | "real_failure" | "unknown" | "network_error"`, `build_headers(token)`.
- **`queue_watch.models`** (`aaf4bd5`): frozen dataclasses `Level(price, qty, orders)`, `Book(ts, bids, asks, source_ts=None)` (tuples, best first), `Limits(price_min, price_max, state, order_min=None, order_max=None, max_buy_volume=None, max_sell_volume=None)`, `WatchKey(isin, ins_code)`, `Queue(side, qty, orders, price)`; `Side.BUY/SELL`; `detect_queue(book, limits) -> Queue | None`; `TRADING_STATES = {"A"}`; `NON_TRADING_STATES`; `classify_state(state) -> "trading" | "non_trading" | "unknown"`.
- **`queue_watch.parsers`** (`aaf4bd5`, `08b5bc1`): `parse_tsetmc_book(payload, ts)`, `parse_tsetmc_limits(payload)` (`ValueError` on bad limits), `group_history(payload, day) -> list[Book]`, `parse_stream_book(fields, ts)` (`ValueError` only when a level-1 key is absent from the dict; a present but empty/zero value is an empty level), `parse_stream_limits(fields) -> Limits | None`. Helpers `_num`, `_levels`, `_book_from_rows` are reusable inside the module.
- **`queue_watch.sizing`** (`09eac06`): `MAX_CHUNKS = 20`, `resolve_quantity(mode, value, holding, enforce_holding=True)` (with `enforce_holding=False` only mode `"shares"` is allowed), `effective_max_order(manual, broker)`, `split_quantity(total, max_order, max_chunks=MAX_CHUNKS)`. All raise `ValueError` on bad input.
- **`queue_watch.signals`** (`7311f5e`): `SignalConfig` (fields `drop_from_peak_pct=50.0`, `drop_rate_pct`, `drop_rate_window_s=10.0`, `floor_shares`, `floor_rials`, `order_count_drop_pct`, `mode="any"`, `confirm_polls=2`, `min_queue_shares=0`, `reference_size`), `SignalResult(breached, reasons, metrics)`, `SignalTracker(cfg)` with `reset()` and `update(queue, now)`.
- **`queue_watch.engine`** (`b4f2158`, `e4ad567`): `WatchState` (`WAITING`, `ARMED_ON_QUEUE`, `FIRED`), `Event(kind, ts, data)`, `WatchEngine(watch_id, queue_side, signals, max_poll_age_s=3.0, session_start="08:45:00", session_end="12:30:00", notify_on_form=False)` with `state`, `step(now, book, limits) -> list[Event]`, `rearm()`. Behaviour to rely on:
  - `book is None` or `limits is None` = feed unhealthy: no evaluation; one `"stale"` after `max_poll_age_s`, one `"recovered"` on the next good step.
  - Confirmation counts **distinct observations**: a book whose `ts` is not newer than the last one is ignored. So every feed must give each observation a fresh `ts` (receipt time for polls; hand-out time for the stream, see Task 10).
  - `"fired"` data: `reasons`, `metrics`, `trade_allowed`, `block_reason` (`"stale"`, `"state:<code>"` or `None`). `queue_broken` fires only on positive evidence (a bid below the limit or an ask at or below it); an empty book while armed takes the unhealthy path.
  - The arming step never fires. A step outside the session while armed returns to `WAITING`. `FIRED` is latched until `rearm()`.
- **`queue_watch.synthetic`**: `make_book(ts, bid=None, ask=None)`, `collapse_series(limits, start_ts, volumes, orders=50, step_s=1.0, side=Side.BUY, end_broken=False) -> list[Book]`.

Deferred minor findings from those reviews (for the final whole-branch review to triage): percent quantity uses a float floor (can be one share low); `resolve_quantity` accepts bool and truncates non-integral shares; a signal threshold of 0 always breaches; `block_reason` shows only `"stale"` when the state is also unknown; `group_history` does not catch `OverflowError`; `test_order_core` prints to stdout.

---

### Task 6: Executor, budget and order plan

**Files:**
- Create: `queue_watch/executor.py`, `test_queue_watch_executor.py`

**Interfaces:**
- Consumes: `order_core.send_order`, `order_core.classify_response`, `order_core.ACCEPT_ID_FIELDS`, `sizing.split_quantity`, `models.Limits`.
- Produces:
  - `@dataclass OrderPlan`: `symbol_isin: str`, `symbol_name: str`, `side: int` (0 buy / 1 sell), `price: float`, `chunks: list[int]`, `account: int`.
  - `trade_price(action: str, limits: Limits) -> float`: `"sell"` → `max(limits.price_min, limits.order_min or limits.price_min)`; `"buy"` → `min(limits.price_max, limits.order_max or limits.price_max)`; anything else `ValueError`.
  - `build_plan(action, limits, isin, name, total, max_order, account) -> OrderPlan`: `"sell"` → side 1, `"buy"` → side 0; price from `trade_price`; chunks from `split_quantity(total, max_order)`.
  - `OrderBudget(total: int)`: `reserve(qty) -> bool` (False when `committed + qty > total`), `release(qty)`, property `committed`.
  - `@dataclass ChunkResult`: `qty: int`, `classification: str` (the `order_core` classes plus `"dry_run"` and `"budget_blocked"`), `status: int | None`, `data: object`, `order_id: str | None = None` (the first truthy `ACCEPT_ID_FIELDS` value of an accepted response, as a string).
  - `async execute_plan(session, plan, headers, budget, dry_run, sender=send_order, gap_s: float = 0.0, sleep=asyncio.sleep) -> list[ChunkResult]` (results in chunk order): reserve each chunk in order before sending (a failed reserve gives `"budget_blocked"` and that chunk is not sent); start the reserved chunks as concurrent tasks, waiting `gap_s` between task starts; a sender exception counts as `(None, str(exc))`; release the reservation only for `not_yet_open` and `real_failure`; keep it for `accepted`, `unknown`, `network_error`. Dry-run sends nothing, returns `"dry_run"` for each reserved chunk and keeps the reservations.
  - The order spec passed to the sender: `{"price", "quantity", "side", "symbolIsin", "symbolName"}`; label `f"qw#{account}-chunk{i}"`.

- [ ] **Step 1: Write failing tests** (copy the `_FakeResponse/_FakePost/_FakeSession` pattern from `test_order_cap.py` with a configurable response body; wrap sends in `contextlib.redirect_stdout`): `test_trade_price_takes_tighter_band` (exchange 672,222–677,950 with order band 601,699–735,409 → sell 672,222.0, buy 677,950.0; order band 680,000–690,000 with the same exchange band → sell 680,000.0, buy 677,950.0); `test_trade_price_without_broker_band_uses_exchange_limits`; `test_trade_price_rejects_unknown_action`; `test_build_plan_sell_side_1_and_buy_side_0`; `test_all_chunks_sent_and_sum_to_total` (4×50,000, budget 200,000 → `session.sent == 4`, every result `"accepted"`, `order_id` set); `test_budget_blocks_overrun` (4×50,000 with budget 150,000 → `session.sent == 3`, the last result `"budget_blocked"`); `test_unknown_outcome_stays_committed_and_is_not_resent` (body `{"isSuccessful": False, "message": "???"}` → every result `"unknown"`, `budget.committed == 200_000`, `session.sent == 4`); `test_network_error_not_resent` (a sender returning `(None, "boom")` → `"network_error"`, called once per chunk, reservation kept); `test_sender_exception_is_network_error`; `test_not_yet_open_releases_reservation` (body with `NOT_YET_OPEN_MARKERS[0]` → `budget.committed == 0`); `test_dry_run_sends_nothing` (`session.sent == 0`, results `"dry_run"`, `budget.committed == total`); `test_gap_between_chunk_starts` (a fake `sleep` records calls; 4 chunks with `gap_s=0.05` → 3 sleeps of 0.05).
- [ ] **Step 2: Run** `.venv/bin/python -m unittest test_queue_watch_executor -v` — expect ImportError.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run** the test file, then the full suite — PASS.
- [ ] **Step 5: Commit** `feat: queue-watch order plan, budget and executor`.

---

### Task 7: Config, validation and tokens

**Files:**
- Create: `queue_watch/config.py`, `queue_watch/tokens.py`, `test_queue_watch_config.py`

**Interfaces:**
- Consumes: `SignalConfig`, `sizing.resolve_quantity`, `sizing.effective_max_order`, `sizing.split_quantity`.
- Produces in `config`:
  - `@dataclass WatchSettings`: `id: str`, `symbol: str`, `isin: str`, `ins_code: str`, `name: str`, `queue_side: str` (`"buy"|"sell"`), `action: str = "alarm"` (`"alarm"|"sell"|"buy"`), `signals: SignalConfig = field(default_factory=SignalConfig)`, `qty_mode: str = "shares"`, `qty_value: float = 0`, `holding: int = 0`, `max_order: int = 0`, `account: int = 1`, `notify_on_form: bool = False`, `armed: bool = False`, `arm_id: int = 0`.
  - `@dataclass GlobalSettings`: `dry_run: bool = True`, `max_poll_age_s: float = 3.0`, `step_interval_s: float = 0.25`, `poll_interval_s: float = 1.0`, `chunk_gap_s: float = 0.05`, `session_start: str = "09:00:00"`, `session_end: str = "12:30:00"`.
  - `MAX_WATCHES = 10`.
  - `resolved_quantity(w: WatchSettings) -> int`: sell → `resolve_quantity(w.qty_mode, w.qty_value, w.holding)`; buy → `resolve_quantity(w.qty_mode, w.qty_value, w.holding, enforce_holding=False)`.
  - `validate_watch(w, broker_max_order: int | None = None) -> list[str]` (empty list = valid; human-readable messages): `symbol`, `isin`, `ins_code` non-empty; `queue_side` and `action` from their allowed sets; `signals.mode` in `{"any", "all"}`; at least one of `drop_from_peak_pct`, `drop_rate_pct`, `floor_shares`, `floor_rials`, `order_count_drop_pct` is set; each percent threshold that is set is in (0, 100]; floors that are set are > 0; `drop_rate_window_s > 0`; `confirm_polls >= 1`; `min_queue_shares >= 0`; `reference_size` > 0 if set; `account >= 1`. For `sell`/`buy` also: `qty_value` is a finite number and, in `"shares"` mode, a whole number; `resolved_quantity` succeeds; `effective_max_order(w.max_order, broker_max_order)` succeeds (so `max_order == 0` with an unknown broker maximum is an error that tells the user to enter a per-order maximum); `split_quantity` succeeds; a sell has `holding >= 1`. An `alarm` watch needs no quantity.
  - `validate_globals(g) -> list[str]`: `step_interval_s >= 0.1`, `poll_interval_s >= 0.5`, `max_poll_age_s > 0`, `chunk_gap_s >= 0`, both times parse as `HH:MM:SS` and start < end.
  - `validate_all(watches, g) -> list[str]`: all of the above plus the watch-count cap and unique watch ids.
  - `combined_quantity_warnings(watches) -> list[str]`: for sell watches sharing an `isin` and `account`, a warning when the summed resolved quantities exceed the largest `holding` among them.
  - `watch_to_dict`, `watch_from_dict` (ignores unknown keys, fills defaults for missing ones, rebuilds the nested `SignalConfig` the same way), `globals_to_dict`, `globals_from_dict` (same tolerance), `strip_runtime(state: dict) -> dict` (a deep copy with every watch's `armed` False and `arm_id` 0).
  - State file schema: `{"globals": globals_to_dict(g), "watches": [watch_to_dict(w), ...]}`.
- Produces in `tokens` (no import of `auth_helper`, so no Playwright import in the watcher):
  - `read_token(account_idx: int, env_path: str = ".env") -> str`: parses the file on every call; key `EASYTRADER_BEARER_TOKEN_<n>`, and for account 1 the fallback key `EASYTRADER_BEARER_TOKEN`; strips quotes and a leading `Bearer `; `""` when absent.
  - `token_expiry(token: str) -> float | None`: the JWT `exp` claim, `None` if the token is not a decodable JWT.
  - `token_valid_for(token: str, seconds: float, now: float) -> bool`: True only when `token_expiry` is known and `exp - now >= seconds` (a token that is not a JWT is NOT valid here; this is stricter than `auth_helper.is_token_valid` on purpose).
  - `customer_isin(token: str) -> str`: the JWT claim, `""` if absent or not a JWT.
  - `read_ls_cookie(account_idx: int, env_path: str = ".env") -> str | None`: the value of `EASYTRADER_LS_COOKIE_<n>` or `None`.

- [ ] **Step 1: Write failing tests** (a local `make_jwt(payload: dict) -> str` helper that base64url-encodes a header and payload with a dummy signature): `test_roundtrip_json` (watch and globals survive `json.dumps`/`loads`); `test_from_dict_ignores_unknown_and_fills_missing`; `test_alarm_watch_needs_no_quantity`; `test_trade_watch_rejects_zero_quantity_and_overholding`; `test_trade_watch_rejects_too_many_chunks` (1,000,000 with `max_order` 1,000); `test_max_order_zero_needs_broker_max` (error with `broker_max_order=None`, valid with `100_000`); `test_buy_watch_valid_without_holding_and_rejects_percent`; `test_shares_must_be_whole_number`; `test_requires_at_least_one_signal`; `test_threshold_ranges`; `test_unknown_signal_mode_rejected`; `test_reference_size_must_be_positive`; `test_watch_cap_and_duplicate_ids`; `test_globals_validation`; `test_combined_quantity_warning_for_two_watches_same_stock`; `test_strip_runtime_clears_arm_state_without_mutating_input`; `test_read_token_parses_env_file_fresh` (temp file, rewrite it, second call returns the new value; quotes and `Bearer ` stripped; account-1 fallback key); `test_token_valid_for` (2 h token valid for 60 s; 10 s token not valid for 60 s; `"test-dummy-token"` not valid); `test_customer_isin_claim` (present, absent, non-JWT).
- [ ] **Step 2: Run** `.venv/bin/python -m unittest test_queue_watch_config -v` — expect ImportError.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run** the test file, then the full suite — PASS.
- [ ] **Step 5: Commit** `feat: queue-watch settings, validation and token helpers`.

---

### Task 8: Feeds (TSETMC, broker REST, replay)

**Files:**
- Create: `queue_watch/feed.py`, `test_queue_watch_feed.py`
- Modify: `queue_watch/parsers.py` (add two functions; existing functions and their tests unchanged)

**Interfaces:**
- Produces in `parsers`:
  - `parse_rest_book(payload: dict, ts: float) -> Book`: reads `buySheets`/`sellSheets` (already best first), maps `price`→price, `volume`→qty, `amount`→orders, drops levels with non-positive or non-finite price or qty, keeps the first 5 remaining levels of each side. A missing or non-list side is an empty side. `ValueError` if `payload` is not a dict.
  - `parse_rest_limits(payload: dict) -> Limits`: `low = lowAllowedPrice`, `high = highAllowedPrice`; `ValueError` if either is missing or not positive; returns `Limits(price_min=low, price_max=high, state="", order_min=low, order_max=high)` (this response has no state code; `""` classifies as unknown, which blocks trades).
- Produces in `feed`:
  - `class FeedError(Exception)`: `FeedError(message, status: int | None = None)` with attribute `status`.
  - `Backoff(base: float = 1.0, cap: float = 30.0)`: `next_delay() -> float` (1, 2, 4, … capped), `reset()`.
  - `class Feed(Protocol)`: `async book(key: WatchKey) -> Book`, `async limits(key: WatchKey) -> Limits`, `healthy() -> bool`.
  - Module helper `async _get_json(session, method, url, *, headers=None, json_body=None) -> object`: performs the request with `async with session.request(method, url, headers=..., json=...) as resp`, reads `await resp.text()`, raises `FeedError(..., status=resp.status)` on a non-200 status, `FeedError` on an empty body or invalid JSON, and wraps `aiohttp.ClientError` and `asyncio.TimeoutError` in `FeedError`.
  - `LiveFeed(session, clock=time.time)` (TSETMC): `book(key)` → `parse_tsetmc_book(payload, clock())` from `BestLimits/{key.ins_code}`; `limits(key)` → `parse_tsetmc_limits(info_payload, closing_payload)` using `GetInstrumentInfo/{key.ins_code}` (for `staticThreshold`) and `GetClosingPriceInfo/{key.ins_code}` (for `instrumentState`; a parser `ValueError` becomes `FeedError`); sends a browser-like `User-Agent`; `healthy()` is True after the last request succeeded (False before any request).
  - `BrokerRestFeed(session, token_reader, account: int = 1, clock=time.time, base_url: str = "https://api-mts.orbis.easytrader.ir")`: `token_reader(account) -> str` is called on every request; an empty token raises `FeedError("no token", status=401)`. `book(key)` → `parse_rest_book` from `MarketSheet/all/{key.isin}`; `totals(key) -> dict` with keys `buy_volume`, `buy_orders`, `sell_volume`, `sell_orders` from `MarketSheet/sum`; `limits(key)` → `parse_rest_limits`; `orders() -> list[dict]` (the raw `orders` list from `GET /core/api/order`); `healthy()` as for `LiveFeed`. Headers come from `order_core.build_headers(token)`.
  - `ReplayFeed(series: dict[str, list[Book]], limits: dict[str, Limits])` (both keyed by `key.isin`): `book(key)` returns the next book for that key and repeats the last one at the end; `limits(key)`; property `now: float` (the `ts` of the most recently handed-out book, 0.0 before any); `exhausted(key) -> bool`; `healthy()` always True. A repeated last book keeps its `ts`, so the engine ignores it.
  - `async fetch_history(session, ins_code: str, day: datetime.date) -> list[Book]`: `GET BestLimits/{ins_code}/{yyyymmdd}` through `_get_json`, then `parsers.group_history`.

- [ ] **Step 1: Write failing tests** (a `_FakeSession` whose `request(method, url, **kw)` returns an async context manager with `.status` and `async text()`, configurable per URL substring, recording calls): `test_backoff_doubles_and_caps` and `test_backoff_reset`; `test_parse_rest_book_maps_levels_and_order_counts` (the خزامیا shape: `buySheets` level 1 `{"price": 2049, "amount": 168, "volume": 89194977}`, three `sellSheets` levels at 3,300 and above; `bids[0] == Level(2049.0, 89194977, 168)`; with `Limits(1900, 2049, "A")`, `detect_queue` returns a buy queue); `test_parse_rest_book_keeps_five_levels`; `test_parse_rest_book_empty_side_and_missing_keys`; `test_parse_rest_limits` (values, `state == ""`, `ValueError` on missing or zero); `test_livefeed_book_and_limits` (fake TSETMC bodies → parsed objects, `ts` from the fake clock, `healthy()` True); `test_livefeed_raises_on_empty_body`, `_on_invalid_json`, `_on_non_200` (status carried), and `healthy()` False afterwards; `test_rest_feed_book_totals_limits_orders` (the authorization header is sent; the test never prints it); `test_rest_feed_raises_on_401_and_on_missing_token`; `test_rest_feed_reads_token_on_every_call`; `test_replay_feed_walks_series_then_repeats_last`; `test_replay_now_tracks_last_book_ts`; `test_fetch_history_groups_rows`.
- [ ] **Step 2: Run** `.venv/bin/python -m unittest test_queue_watch_feed -v` — expect ImportError.
- [ ] **Step 3: Implement.** Network code stays thin; all parsing is in `parsers`.
- [ ] **Step 4: Run** the test file, `test_queue_watch_models`, then the full suite — PASS.
- [ ] **Step 5: Commit** `feat: queue-watch TSETMC, broker REST and replay feeds`.

---

### Task 9: Recorder, lag analysis, collapse finder

**Files:**
- Create: `queue_watch/recorder.py`, `queue_watch/lag.py`, `queue_watch/finder.py`, `test_queue_watch_tools.py`

**Interfaces:**
- Consumes: `Book`, `Queue`, `Limits`, `Side`, `detect_queue`, `feed.fetch_history`, `feed.LiveFeed`.
- Produces:
  - `recorder.Recorder(path_for: Callable[[str], str])`: `record(symbol, book, queue, state, metrics, source) -> None` appends one JSON line `{"ts", "iso", "source_ts", "source", "bids": [[p, q, o], …], "asks": […], "queue": {"side", "qty", "orders", "price"} | null, "state", "metrics"}` with `ensure_ascii=False`; creates the directory as needed. `recorder.default_path(symbol: str, day: datetime.date | None = None) -> str` → `logs/queue-<yyyy-mm-dd>-<symbol>.jsonl`.
  - `lag.measure_lag(polls: list[dict], history: list[Book]) -> dict`: for polling recordings. A poll's key is its top two levels per side as `(price, qty)` tuples. Consider only polls whose key differs from the previous poll's key; lag = poll `ts` − the `ts` of the first history book carrying that key; returns `{"n", "median_s", "p95_s", "max_s", "unmatched"}` (an upper bound that includes up to one poll interval). `lag.stream_lag(rows: list[dict]) -> dict`: `{"n", "median_s", "p95_s", "max_s"}` of `ts - source_ts` over rows that have `source_ts`. With no samples both return `n == 0` and `None` for the statistics. CLI `python -m queue_watch.lag --recording PATH [--ins-code CODE --day YYYYMMDD]`: prints `stream_lag`; with `--ins-code` and `--day` it also fetches the history and prints `measure_lag`.
  - `finder.find_collapses(books, limits, side, drop_pct=50.0, within_s=120.0) -> list[dict]`: walks the books in time order, tracks the queue volume on `side` (0 when there is no queue), and reports `{"start_ts", "end_ts", "peak", "low"}` whenever the volume falls by at least `drop_pct` percent from a peak within `within_s` seconds; after a report the peak restarts from the current volume. CLI `python -m queue_watch.finder --ins-code CODE --day YYYYMMDD [--side buy|sell] [--price-min X --price-max Y]`: limits default to the live `LiveFeed.limits` (correct only for the latest session).

- [ ] **Step 1: Write failing tests:** `test_recorder_appends_one_json_line_per_poll` (temp dir, two records, both parse, symbol `"فولاد"` intact, `queue` null when `None`); `test_default_path_format`; `test_measure_lag_on_synthetic_history` (history changes at t=100; polls see it at t=102 → `median_s == 2`; a poll whose key never appears counts under `unmatched`); `test_measure_lag_empty`; `test_stream_lag_median`; `test_find_collapses_detects_fast_drop` (1,000,000 → 300,000 in 10 s); `test_find_collapses_ignores_slow_decay` (1 % per second over 5 minutes with `within_s=30`); `test_find_collapses_sell_side`.
- [ ] **Step 2: Run** `.venv/bin/python -m unittest test_queue_watch_tools -v` — expect ImportError.
- [ ] **Step 3: Implement.** The CLIs create their own `aiohttp.ClientSession(trust_env=False)`.
- [ ] **Step 4: Run** the test file and the full suite — PASS. Then `.venv/bin/python -m queue_watch.finder --help` and `.venv/bin/python -m queue_watch.lag --help` exit 0.
- [ ] **Step 5: Commit** `feat: queue-watch recorder, lag analysis and collapse finder`.

---

### Task 10: Broker stream feed (Lightstreamer)

**Files:**
- Create: `queue_watch/broker_stream.py`, `test_queue_watch_stream.py`
- Modify: `pyproject.toml`, `uv.lock` (run `uv add lightstreamer-client-lib==2.2.3`)

**Interfaces:**
- Consumes: `parsers.parse_stream_book`, `parsers.parse_stream_limits`, `feed.FeedError`.
- Produces:
  - `@dataclass StreamAuth`: `user: str`, `cookie: str | None = None`.
  - Constants: `SERVER_URL = "https://ls.easytrader.ir/"`, `ADAPTER_SET = "lsadapter-conf"`, `BESTLIMIT_FIELDS` (the 31 names), `SYMBOL_FIELDS` (the 11 names), and the two data-adapter names.
  - The **client surface** the feed depends on (so tests use a fake): an object with `connect()`, `disconnect()`, `subscribe(item: str, data_adapter: str, fields: list[str], on_update: Callable[[str, dict], None]) -> object` (returns a handle; `on_update(item, changed_fields)` gets only the fields that changed, values `str | None`), `unsubscribe(handle)`, and an attribute `on_status: Callable[[str], None] | None` the feed sets.
  - `BrokerStreamFeed(auth: StreamAuth, loop: asyncio.AbstractEventLoop, clock=time.time, client_factory=None, server_url: str = SERVER_URL, adapter_set: str = ADAPTER_SET)`:
    - `start()` builds the client with `client_factory(server_url, adapter_set, auth)` (default `_default_client_factory`), sets `on_status`, connects. `stop()` disconnects. Both are safe to call twice.
    - `subscribe(key: WatchKey)` subscribes `bestlimit:<isin>` and `symbol:<isin>` (idempotent); `unsubscribe(key)` removes both and drops the cached fields.
    - Every client callback (status and update) is handed to the event loop with `loop.call_soon_threadsafe`; all state is touched only on the loop thread. The feed merges the changed fields into a per-item dict itself.
    - `async book(key) -> Book`: `FeedError` when `healthy()` is False, the key was never subscribed, or `parse_stream_book` raises `ValueError` (snapshot incomplete). Otherwise `parse_stream_book(merged_fields, clock())`. The book's `ts` is the hand-out time on purpose: while the connection is healthy the merged state is the current state, and the engine needs a fresh `ts` per step to confirm a collapse that stays collapsed without further updates. `source_ts` still carries the publisher's `timestamp`.
    - `async limits(key) -> Limits`: `FeedError` when unhealthy, not subscribed, or `parse_stream_limits` returns `None`.
    - `healthy() -> bool`: the last status starts with `"CONNECTED:"` and is not `"CONNECTED:STREAM-SENSING"`. Property `status: str` (initially `"DISCONNECTED"`).
  - `_default_client_factory(server_url, adapter_set, auth)`: the only place that imports the Lightstreamer library. It wraps `LightstreamerClient` in a small adapter class with the surface above: sets the user from `auth.user`, registers a client listener that forwards status changes, creates `Subscription("MERGE", [item], fields)` with the data adapter and snapshot requested, and forwards each item update's changed fields. Before writing it, inspect the installed package (`.venv/bin/python -c "import lightstreamer.client as c; help(c.LightstreamerClient)"`, same for `Subscription` and the item-update class) and use the real method names. If `auth.cookie` is set, pass it with the library's cookie API. This function is not unit-tested (Task 22 exercises it live); keep it under 60 lines.

- [ ] **Step 1: Add the dependency** with `uv add lightstreamer-client-lib==2.2.3`; confirm the import name with `.venv/bin/python -c "import lightstreamer.client"` and write the working import name in the commit message body.
- [ ] **Step 2: Write failing tests** (a `FakeClient` with the surface above and helpers `push(item, fields)` and `set_status(text)` that call the stored callbacks directly; the feed is built with `client_factory=lambda *a: fake` and a real event loop; after each push run `loop.run_until_complete(asyncio.sleep(0))` so the scheduled callbacks execute): `test_book_available_after_full_snapshot` (all 30 level fields pushed → 5 bid and 5 ask levels, `ts` equals the fake clock); `test_incomplete_snapshot_raises_feed_error` (only `buy-price-1` pushed) — Review Focus 1; `test_empty_side_is_an_empty_book_not_an_error` (level-1 keys present with `""`); `test_merge_update_changes_only_given_fields` (a later push with only `buy-volume-1` changes that level and keeps the rest); `test_book_ts_advances_between_calls_without_updates` (advance the fake clock, call `book` twice → the second `ts` is larger); `test_not_healthy_when_disconnected_and_book_raises` (status `"DISCONNECTED:WILL-RETRY"`); `test_stream_sensing_is_not_healthy`; `test_limits_include_broker_band_and_max_volumes`; `test_limits_raise_until_symbol_data_arrives`; `test_subscribe_is_idempotent_and_unsubscribe_drops_cache`; `test_unsubscribed_key_raises`; `test_start_and_stop_twice_are_safe`.
- [ ] **Step 3: Run** `.venv/bin/python -m unittest test_queue_watch_stream -v` — expect ImportError.
- [ ] **Step 4: Implement.**
- [ ] **Step 5: Run** the test file, then the full suite — PASS.
- [ ] **Step 6: Commit** `feat: broker stream feed over Lightstreamer`.

---

### Task 11: Composite feed

**Files:**
- Create: `queue_watch/composite.py`, `test_queue_watch_composite.py`

**Interfaces:**
- Consumes: `feed.Feed`, `feed.FeedError`, `feed.Backoff`, `models.Limits`, `models.WatchKey`. It is written against the `Feed` protocol plus the extra methods named below, so tests pass plain fakes.
- Produces `CompositeFeed(tsetmc, stream=None, rest=None, limits_refresh_s: float = 30.0, clock=time.time)`:
  - `subscribe(key)` / `unsubscribe(key)`: forwarded to `stream` when there is one; `unsubscribe` also drops that key's cached limits and `last_source` entry.
  - `async book(key) -> Book`: (1) if `stream` exists and `stream.healthy()`, try `stream.book(key)`; (2) on `FeedError` or no healthy stream, if `rest` exists and is not cooling down, try `rest.book(key)`; a `FeedError` there starts a cooldown of `Backoff.next_delay()` seconds during which `rest` is skipped, and a success resets the backoff; (3) otherwise `tsetmc.book(key)`, whose `FeedError` propagates. Records the winner in `last_source[key]` (`"stream" | "rest" | "tsetmc"`).
  - `async limits(key) -> Limits`:
    - Exchange limits: `tsetmc.limits(key)`, cached per key and refreshed when older than `limits_refresh_s`; if a refresh fails, the cached value is kept for up to `5 * limits_refresh_s` since its last success, then dropped.
    - Broker limits: `stream.limits(key)` when the stream is healthy and the call succeeds, else none.
    - With exchange limits: return `Limits(price_min, price_max, state)` from the exchange plus `order_min`, `order_max`, `max_buy_volume`, `max_sell_volume` from the broker limits (all `None` without them).
    - Without exchange limits: return the stream's limits as they are; else `rest.limits(key)` (cached with the same refresh rule, subject to the same cooldown); else raise `FeedError`.
  - `healthy()`: True when any configured source reports healthy.
  - Property `last_source: dict[WatchKey, str]`; property `rest_status: int | None` (the status of the most recent REST `FeedError`, cleared on success) so the watcher can raise a token warning on 401.

- [ ] **Step 1: Write failing tests** (fakes with scripted results or `FeedError`s and call counters; a fake clock): `test_prefers_stream_when_healthy`; `test_falls_back_to_rest_then_tsetmc_and_reports_source` — Review Focus 2; `test_stream_book_error_falls_through`; `test_rest_cooldown_after_failure` (REST fails once → not called again until the backoff delay has passed on the fake clock; then called again; a success resets the delay); `test_tsetmc_error_propagates_when_last_resort`; `test_works_with_tsetmc_only`; `test_limits_use_exchange_limits_and_broker_band` (exchange 672,222–677,950 state `"A"`, stream band 601,699–735,409 with max volumes → `price_min == 672_222`, `order_min == 601_699`, `max_sell_volume` set, `state == "A"`) — Review Focus 5; `test_limits_cached_and_refreshed` (two calls inside 30 s → one TSETMC call; after 30 s → a second call with new values returned); `test_limits_keep_last_good_then_expire`; `test_limits_fall_back_to_stream_then_rest_without_tsetmc`; `test_limits_raise_when_no_source`; `test_rest_status_reports_401`; `test_subscribe_forwarded_and_unsubscribe_clears_cache`.
- [ ] **Step 2: Run** `.venv/bin/python -m unittest test_queue_watch_composite -v` — expect ImportError.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run** the test file, then the full suite — PASS.
- [ ] **Step 5: Commit** `feat: composite feed (stream, broker REST, TSETMC)`.

---

### Task 12: Watcher core (state file, engines, events, alarm path)

**Files:**
- Create: `queue_watch/watcher.py`, `test_queue_watch_watcher.py`
- Modify (only if needed, see the last interface bullet): `queue_watch/engine.py`, `test_queue_watch_engine.py`

**Interfaces:**
- Consumes: `config` (settings, `watch_from_dict`, `globals_from_dict`), `engine.WatchEngine`, `models`, `feed.FeedError`, `feed.Backoff`, `recorder.Recorder`, `tokens.read_token`.
- Produces:
  - `Watcher(state_path: str, events_path: str, feed, session=None, clock=time.time, token_reader=read_token, recorder=None, sleep=asyncio.sleep, rest=None)`. `session`, `token_reader`, `sleep` and `rest` are stored now and used by Task 13.
  - Event line format: `{"kind", "watch_id", "ts", "data"}` appended to `events_path` with `ensure_ascii=False`, flushed per line; `watch_id` is `""` for process-level events. A method `emit(kind, watch_id, data)` does this.
  - `async cycle() -> None`, one stepping round:
    1. Reload the state file when its mtime or size changed (a missing or unparsable file keeps the previous state and emits one `"state_error"` per distinct error text).
    2. For each watch with `armed` True and no engine for `(id, arm_id)`: create `WatchEngine(id, Side(queue_side), signals, max_poll_age_s, session_start, session_end, notify_on_form)` from the current globals, call `feed.subscribe(key)` if the feed has that method, and emit `"armed"`. Drop the engines of watches that are no longer armed or whose `arm_id` changed (call `feed.unsubscribe` if present and no other engine uses the key; emit `"disarmed"`).
    3. Fetch `book` and `limits` for all engines concurrently (`asyncio.gather`), each wrapped so a `FeedError` gives `book=None` and is remembered.
    4. For each engine: `step(now, book, limits)`; write every engine event; on `"fired"` call `await self._on_fired(watch, event, limits)`.
    5. Status: emit `"status"` per watch with `state`, `queue_side`, `volume`, `peak`, `pct_of_peak` (from the engine's latest metrics, `None` when unknown), `orders`, `price` (the queue price or `None`), `book_source` (from `feed.last_source` when the feed has it, else `"feed"`), `source_age_s` (`book.ts - book.source_ts` when `source_ts` is known), `max_buy_volume`, `max_sell_volume` (from the limits, `None` when unknown), `dry_run`. Throttle: at most one `"status"` per watch per second of clock time, but always when the state, the book source or the dry-run flag changed since the last one.
    6. Recorder (when given): one line per watch with the same one-second throttle, always on a state change.
    7. `"feed_source"` when a watch's book source changes after its first value.
    8. Feed errors: if any fetch in this cycle raised `FeedError`, emit one `"feed_error"` with `status`, `message` and `delay = backoff.next_delay()`, and set `self.next_delay = delay`; a cycle with no error resets the backoff and sets `self.next_delay = None`.
  - `async _on_fired(watch, event, limits) -> None`: in this task it does nothing (the `"fired"` event is already written). Task 13 adds the trade path.
  - `async run(stop: asyncio.Event) -> None`: emits `"watcher_started"`; loops `cycle()` then `sleep(d)` where `d` is `self.next_delay` if set, else `step_interval_s` when every engine's source is `"stream"`, else `poll_interval_s`; with no engines it sleeps `poll_interval_s`; exits when `stop` is set and emits `"watcher_stopped"`. An unexpected exception inside `cycle()` is caught, emitted once per distinct text as `"watcher_error"`, and the loop continues.
  - The watcher needs the engine's latest metrics. If `WatchEngine` has no public accessor for them, add a read-only property `last_metrics` (a dict, empty before the first evaluation) and one test for it.

- [ ] **Step 1: Write failing tests** (temp dir for the state and events files; a `ScriptedFeed` with `book/limits/healthy`, a `last_source` dict and per-call scripts that may raise `FeedError`; a fake clock advanced by the test between `cycle()` calls; books built with `synthetic.collapse_series` at times inside the session, using `datetime(...).timestamp()` and globals with a session window covering them; helper `events()` returns the parsed lines): `test_armed_watch_creates_engine_and_emits_armed`; `test_synthetic_collapse_alarm_only` (one armed alarm watch, volumes `[1_000_000, 400_000, 350_000]` → exactly one `"fired"`; no `"order_plan"`); `test_unarmed_watch_is_ignored`; `test_disarm_drops_engine_and_new_arm_id_restarts` (after a fire, the same watch with `arm_id + 1` can fire again); `test_state_file_hot_reload_within_one_cycle`; `test_bad_state_file_keeps_previous_state_and_reports_once`; `test_status_throttled_to_one_per_second_but_emitted_on_state_change` (cycles 0.25 s apart); `test_status_carries_source_and_max_volumes`; `test_feed_source_event_on_switch`; `test_feed_error_backs_off_goes_stale_and_recovers` (the feed raises `FeedError("x", 403)` for cycles covering more than `max_poll_age_s` of clock time, then recovers → `"feed_error"` events with growing `delay`, exactly one `"stale"`, exactly one `"recovered"`, no `"fired"`) — Review Focus 2; `test_empty_book_while_armed_never_fires` — Review Focus 1; `test_recorder_called_with_throttle`; `test_books_fetched_concurrently` (two watches whose fake `book` awaits an `asyncio.Event` both start before either finishes); `test_run_stops_on_event_and_survives_cycle_exception`.
- [ ] **Step 2: Run** `.venv/bin/python -m unittest test_queue_watch_watcher -v` — expect ImportError.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run** the test file, then the full suite — PASS.
- [ ] **Step 5: Commit** `feat: queue-watch watcher core with state file, events and alarm path`.

---

### Task 13: Watcher trade path and fill report

**Files:**
- Modify: `queue_watch/watcher.py`
- Create: `test_queue_watch_trade.py`

**Interfaces:**
- Consumes: `executor` (`build_plan`, `OrderBudget`, `execute_plan`), `config.resolved_quantity`, `sizing.effective_max_order`, `tokens.token_valid_for`, `order_core.build_headers`, `order_core.order_url`.
- Produces, inside `Watcher`:
  - An `OrderBudget(resolved_quantity(watch))` is created together with the engine for every armed `sell`/`buy` watch (a quantity error at that point emits `"trade_blocked"` with the message and leaves the watch alarm-only).
  - `_on_fired` for a `sell`/`buy` watch. The trade is **blocked** (emit `"trade_blocked"` with `reason`; the `"fired"` alarm stays) when any of these holds, checked in this order: `event.data["trade_allowed"]` is False (reason = its `block_reason`); `limits` is `None`; the token from `token_reader(watch.account)` is empty or `token_valid_for(token, 60, now)` is False (reason `"token"`); `effective_max_order(watch.max_order, limits.max_sell_volume if sell else limits.max_buy_volume)` raises (reason `"max_order"`); `build_plan` raises (reason = the message); there is no budget. Otherwise: emit `"order_plan"` (`symbol`, `isin`, `side`, `price`, `chunks`, `account`, `dry_run`), run `execute_plan(session, plan, build_headers(token), budget, dry_run=globals.dry_run, gap_s=globals.chunk_gap_s, sleep=self.sleep)`, and emit one `"order_result"` per chunk (`index`, `qty`, `classification`, `status`, `order_id`; never the response body).
  - The limits used are the ones fetched in the same cycle as the fire, so the price follows the freshest band.
  - Fill report: after a live (not dry-run) fire with at least one sent chunk, and only when `rest` is set: `await self.sleep(1.0)`, one `await rest.orders()`, then one `"order_status"` event with `orders`: for each order whose `id` equals a returned `order_id`, or, when no chunk returned an id, whose `symbolIsin`, `side` and `price` equal the plan's, the fields `id`, `quantity`, `executedQuantity`, `orderState`, `orderStateStr`. A `FeedError` or an unexpected shape emits `"order_status"` with `error`. The report never resends and never changes the budget.
  - Token warning: at most once per 120 s per armed `sell`/`buy` watch, when its account's token is empty or does not cover the session end (`token_valid_for(token, session_end_epoch_today - now, now)` False), emit `"token_warning"` with `account`. Also once when `feed.rest_status == 401` (if the feed has that attribute).
  - Keep-warm: while at least one `sell`/`buy` watch is armed and dry-run is off, send `session.head(order_url())` at most once per 20 s; any exception is ignored; nothing is emitted.

- [ ] **Step 1: Write failing tests** (reuse the `ScriptedFeed` and helpers from Task 12 by importing them from `test_queue_watch_watcher`; a fake aiohttp session as in Task 6 that also accepts `head`; `token_reader` returning JWTs built with a `make_jwt`-style helper; a fake `rest` with scripted `orders()`; `sleep` is a fake that records and returns at once; stdout captured): `test_sell_dry_run_plans_tighter_floor_and_chunks` (sell 200,000 of holding 300,000, `max_order` 0, limits with `max_sell_volume` 50,000, exchange floor above the broker floor → one `"order_plan"` with `side == 1`, `price ==` the exchange floor, `chunks == [50_000] * 4`, `dry_run` True; four `"order_result"` with `"dry_run"`; `session.sent == 0`; no `"order_status"`); `test_manual_max_order_clamped_to_broker_max`; `test_live_sell_sends_every_chunk_once` (dry-run off → `sent == 4`, results `"accepted"` with `order_id`); `test_buy_watch_plans_side_0_at_ceiling`; `test_expired_token_blocks_trade_but_alarms` (a 10 s token → `"fired"` present, `"trade_blocked"` with reason `"token"`, `sent == 0`) — Review Focus 3; `test_non_jwt_token_blocks_trade`; `test_unknown_broker_max_blocks_trade_when_manual_zero`; `test_stale_fire_blocks_trade` (`trade_allowed` False); `test_limits_change_before_fire_changes_order_price` — Review Focus 5; `test_unknown_result_is_not_resent_on_later_cycles` (body `{"isSuccessful": False}`; run more cycles → `sent` stays 4); `test_order_status_event_after_live_fire_matches_by_id`; `test_order_status_falls_back_to_isin_side_price`; `test_order_status_error_never_resends`; `test_token_warning_once_per_120_s`; `test_keep_warm_head_only_when_live_trade_watch_armed`; `test_events_never_contain_the_token` (search the whole events file for the token text).
- [ ] **Step 2: Run** `.venv/bin/python -m unittest test_queue_watch_trade -v` — expect failures.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run** `test_queue_watch_trade`, `test_queue_watch_watcher`, then the full suite — PASS.
- [ ] **Step 5: Commit** `feat: queue-watch trade path, fill report and token warnings`.

---

### Task 14: Watcher command line (live, replay, synthetic)

**Files:**
- Modify: `queue_watch/watcher.py`
- Create: `test_queue_watch_cli.py`

**Interfaces:**
- Produces `main(argv: list[str] | None = None) -> int` and `if __name__ == "__main__": sys.exit(main())`. Arguments: `--state PATH` (default `logs/queue-watch-state.json`), `--events PATH` (default `logs/queue-events-<today>.jsonl`), `--env PATH` (default `.env`), `--synthetic`, `--replay-day YYYYMMDD`, `--replay-speed FLOAT` (default 0 = no sleeping), `--price-min X`, `--price-max Y` (replay limits), `--no-stream`, `--no-rest`, `--stream-url URL`. When an option is given twice, the last value wins (argparse default). Importing the module and `--help` must not import Qt or Playwright.
  - **Live mode** (neither `--synthetic` nor `--replay-day`): one `aiohttp.ClientSession(trust_env=False)` for market data and orders. The data account is the lowest `account` among the armed watches in the state file at start (1 if none). Build `LiveFeed`; `BrokerRestFeed(session, lambda n: read_token(n, env), account)` unless `--no-rest`; if the data account's token is valid for 60 s and has a `customer_isin`, a `BrokerStreamFeed` (cookie from `read_ls_cookie`) unless `--no-stream`; a `CompositeFeed` over them; a `Recorder(default_path)`; then `Watcher.run` until SIGINT or SIGTERM sets the stop event. A missing or expired token emits `"token_warning"` and the watcher runs without the stream (trades are then blocked by the Task 13 token check). The stream is started before `run` and stopped after it.
  - **Synthetic mode:** forces `dry_run` True regardless of the state file; treats every watch in the state file as armed; for each watch builds `Limits(1000.0, 1100.0, "A", max_buy_volume=100_000, max_sell_volume=100_000)` and `collapse_series` on the watch's `queue_side` with volumes `[1_000_000] * 3 + [900_000, 400_000, 300_000, 200_000]`, starting 60 s after today's `session_start`, one step per second; feed = `ReplayFeed`; the watcher's clock is `lambda: feed.now`.
  - **Replay mode:** forces dry-run and arms every watch the same way; for each watch `fetch_history(session, ins_code, day)`; limits = `--price-min/--price-max` with state `"A"` when given, else the live `LiveFeed.limits`; clock = `feed.now`.
  - Replay and synthetic loop: `cycle()`, then sleep `(next book ts − current ts) / speed` when `speed > 0`, until every key is exhausted, then one more `cycle()`; return 0. A function `async run_replay(watcher, feed, keys, speed, sleep)` holds this loop so it is testable.
  - The forced arm state and dry-run flag are applied to an in-memory copy; the state file on disk is never rewritten by the watcher.

- [ ] **Step 1: Write failing tests:** `test_help_exits_zero_without_qt` (run `[sys.executable, "-m", "queue_watch.watcher", "--help"]` in a subprocess; return code 0; a second subprocess asserts `"PyQt6" not in sys.modules and "playwright" not in sys.modules` after `import queue_watch.watcher`); `test_synthetic_mode_end_to_end` (temp dir; a state file with one alarm watch and one sell watch (holding 300,000, quantity 200,000, `max_order` 0), both unarmed and `dry_run` False; call `main(["--state", …, "--events", …, "--synthetic"])` → return 0; the events contain `"fired"` for both watches, an `"order_plan"` with `dry_run` True and chunks `[100_000, 100_000]`, two `"order_result"` with `"dry_run"`; the state file is byte-identical afterwards); `test_run_replay_stops_when_exhausted`; `test_replay_speed_sleeps_scaled_gaps` (fake `sleep`).
- [ ] **Step 2: Run** `.venv/bin/python -m unittest test_queue_watch_cli -v` — expect failures.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run** the test file, then the full suite — PASS.
- [ ] **Step 5: Commit** `feat: queue-watch watcher CLI with live, replay and synthetic modes`.

---

### Task 15: Resolver returns `insCode`

**Files:**
- Modify: `gui/panels/orders_panel.py` (`_fetch_tse_ticker`), `test_orders_panel_resolve.py` (add tests; existing tests unchanged)

**Interfaces:**
- Produces: both result dicts of `_fetch_tse_ticker` gain `"insCode": str` — `str(t.index)` on the pytse path, the instrument code found by the search on the fallback path. Callers that ignore the key are unaffected. Cached results from before this change may lack the key: the Queue Watch panel treats a missing `insCode` as "not resolved" and resolves again with `force=True`.

- [ ] **Step 1: Write the failing tests:** `test_fetch_includes_ins_code` (mock `pytse_client.Ticker` with an object whose `index = "778253364357513"` plus the other attributes the function reads; assert `_fetch_tse_ticker("x")["insCode"] == "778253364357513"`) and `test_fallback_includes_ins_code` (same mocking style the file already uses for the fallback path).
- [ ] **Step 2: Run** `.venv/bin/python -m unittest test_orders_panel_resolve -v` — the new tests fail.
- [ ] **Step 3: Implement** the two additions.
- [ ] **Step 4: Run** `.venv/bin/python -m unittest test_orders_panel_resolve test_run_panel -v`, then the full suite — PASS.
- [ ] **Step 5: Commit** `feat: symbol resolver also returns TSETMC insCode`.

---

### Task 16: Launching the watcher from the GUI

**Files:**
- Modify: `gui/paths.py`, `gui/main.py`, `test_runner_command.py` (add cases only)
- Create: `gui/watcher_runner.py`, `test_watcher_runner.py`

**Interfaces:**
- Produces in `gui.paths`: `WATCHER_FLAG = "--run-queue-watcher"`; `watcher_args(argv: list[str]) -> list[str] | None` (the arguments after the flag, `None` when the flag is absent; same shape as `trading_script_args`); `build_watcher_command(frozen: bool, executable: str, extra_args: list[str]) -> tuple[str, list[str]]` (source: `(executable, ["-m", "queue_watch.watcher", *extra_args])`; frozen: `(executable, [WATCHER_FLAG, *extra_args])`).
- `gui.main.main()` checks `watcher_args(sys.argv)` before importing Qt; when not `None` it calls `queue_watch.watcher.main(args)` and exits with its return code (same pattern as the existing `RUN_SCRIPT_FLAG` handling).
- Produces in `gui/watcher_runner.py`:
  - `STATE_PATH = "logs/queue-watch-state.json"`; `events_path_today() -> str`.
  - `write_state(state: dict, path: str = STATE_PATH) -> None`: atomic (temp file in the same directory, then `os.replace`), UTF-8, creates the directory.
  - `WatcherRunner(QObject)`: signals `event = pyqtSignal(dict)`, `log_line = pyqtSignal(str)`, `finished = pyqtSignal(int)`; `start(extra_args: list[str] | None = None, events_path: str | None = None, state_path: str = STATE_PATH) -> None` (no-op when already running; passes `--state <state_path> --events <path>` followed by `extra_args`; remembers the events file's current size as the tail offset); `stop()` (terminate, then kill after 3 s); `is_running() -> bool`. A `QTimer` every 200 ms reads new complete lines with `gui.log_parsing.read_complete_lines`, parses each as JSON (a bad line goes to `log_line`), and emits `event`. Stdout and stderr lines go to `log_line`. A failed start emits `log_line` and `finished(-1)`, like `TradingRunner`. The `QProcess` setup (`PYTHONUNBUFFERED=1`, working directory unchanged) follows `gui/runner.py`. After the process finishes, the tail is read one last time before `finished` is emitted.
  - `EnsureTokenWorker(QThread)`: `EnsureTokenWorker(account: int, min_valid_seconds: int, parent=None)`; signal `finished_with_result = pyqtSignal(int, bool)`; `run()` does `asyncio.run(auth_helper.get_valid_token(account, min_valid_seconds=...))` inside `try/except` and emits `(account, bool(token))`. It mirrors `LoginWorker` in `gui/main_window.py`, which stays untouched.
  - `seconds_until(session_end: str, now: float) -> int`: seconds from `now` to today's `HH:MM:SS` plus 120, never below 300.

- [ ] **Step 1: Write failing tests:** in `test_runner_command.py`: `test_build_watcher_command_source`, `test_build_watcher_command_frozen`, `test_watcher_args_none_without_flag`, `test_watcher_args_returns_tail`; in `test_watcher_runner.py` (offscreen `QApplication` as in `test_run_panel.py`): `test_write_state_is_atomic_and_valid_json` (no temp file left; Persian text intact); `test_tail_emits_complete_events_only` (call the runner's tail method directly on a temp events file: a full line plus a partial one → one `event`; after the line is completed → the second); `test_tail_reports_bad_json_as_log_line`; `test_seconds_until`; `test_ensure_token_worker_reports_ok_and_failure` (patch `auth_helper.get_valid_token` with an async function returning a token, `None`, or raising; call `worker.run()` directly and collect the signal).
- [ ] **Step 2: Run** both files — expect failures.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run** `.venv/bin/python -m unittest test_runner_command test_watcher_runner -v`, then the full suite — PASS.
- [ ] **Step 5: Commit** `feat: GUI launcher, state writer and login worker for the queue watcher`.

---

### Task 17: Queue Watch panel, part A (watch list, editor, validation, preview)

**Files:**
- Create: `gui/panels/queue_watch_panel.py`, `test_queue_watch_panel.py`
- Modify: `gui/theme.qss` (add `QLabel[role="banner-error"]`, `QLabel[role="hint"]`, `QLabel[role="preview"]`, `QPushButton[role="arm-btn"]`; reuse existing roles where they fit)

**Interfaces:**
- Consumes: `config` (dataclasses, validators, `resolved_quantity`, `watch_to_dict`, `watch_from_dict`, `globals_to_dict`, `globals_from_dict`, `MAX_WATCHES`), `sizing`, `gui.tse_pool.SymbolResolveTask` and `POOL`.
- Produces `QueueWatchPanel(QWidget)`:
  - Signals: `state_changed = pyqtSignal(dict)` (the full state-file dict, emitted whenever anything editable changes), plus the three signals Task 18 uses, declared now: `arm_requested = pyqtSignal(str, int)` (watch id, account), `replay_requested = pyqtSignal(dict)`, `ack_requested = pyqtSignal()`.
  - `get_state() -> dict` (`{"globals": …, "watches": […]}`), `set_state(state: dict) -> None` (replaces everything; every watch is loaded with `armed` False and `arm_id` 0; emits `state_changed` once), `watches() -> list[WatchSettings]`, `global_settings() -> GlobalSettings`.
  - `set_broker_limits(isin: str, max_buy: int | None, max_sell: int | None) -> None` (remembered per ISIN; used by validation and the preview; shown next to the max-order field as "broker max: 100,000" or "broker max: unknown").
  - Pure helper `preview_text(w: WatchSettings, broker_max: int | None) -> str`: for an alarm watch `"Alarm only"`; for a valid trade watch e.g. `"200,000 → 4 orders of 50,000 (sell)"` (a remainder shown as `"… + 1 of 30,000"`); otherwise the first validation message.
  - Layout (layout managers only): left, a `QTableWidget` of watches with columns symbol, queue side, action, state, volume, % of peak, source, source age, price, and Add/Remove buttons (Add disabled at `MAX_WATCHES`; Remove disabled for an armed watch). Right, a `QFormLayout` editor for the selected row: symbol field + Resolve button, a read-only line with name/ISIN/insCode, queue side, action, one row per signal with an enable checkbox and a value (`drop_from_peak_pct`, `drop_rate_pct` + window seconds, `floor_shares`, `floor_rials`, `order_count_drop_pct`), combine mode (any/all), confirm polls, min queue, reference size, quantity mode and value, holding, max order with the hint "0 = broker maximum", account, notify-on-form, then the preview label (`role="preview"`). Below the editor, global controls: dry-run checkbox (checked by default), max poll age, step interval, poll interval, chunk gap, session start and end.
  - Resolve: starts a `SymbolResolveTask` on `POOL`; on success fills name, ISIN and `insCode` (a result without `insCode` triggers one more resolve with `force=True`); on failure shows the error in the hint label. Editing the symbol text clears the resolved fields.
  - A new watch gets a unique id (`uuid4().hex[:8]`).

- [ ] **Step 1: Write failing tests** (offscreen; patch `SymbolResolveTask` in the panel module with a fake whose `run()` calls `on_resolved` at once with `{"isin": "IRO1TEST0001", "title": "تست", "insCode": "123"}`, and patch `POOL.start` to call `task.run()`; check the real keys `_fetch_tse_ticker` returns before choosing the fake's keys): `test_dry_run_checked_by_default`; `test_add_watch_appears_in_table_and_state`; `test_watch_cap_disables_add`; `test_remove_watch`; `test_resolve_fills_isin_and_ins_code`; `test_editing_symbol_clears_resolution`; `test_editor_changes_emit_state_changed_with_new_values`; `test_disabled_signal_is_none_in_state`; `test_preview_alarm_and_trade_and_error` (via `preview_text`); `test_auto_max_order_uses_broker_value_in_preview` (`max_order` 0, `set_broker_limits(isin, None, 100_000)`, sell 200,000 → "2 orders of 100,000"); `test_set_state_roundtrip_and_never_arms` (a state with `armed` True loads as not armed); `test_globals_roundtrip`.
- [ ] **Step 2: Run** `.venv/bin/python -m unittest test_queue_watch_panel -v` — expect ImportError.
- [ ] **Step 3: Implement.** Widget construction in `__init__` and small private builders; state assembly and preview text in plain methods with no widget access where possible. If the file grows past about 500 lines, report it as a concern instead of splitting on your own.
- [ ] **Step 4: Run** the test file, then the full suite — PASS.
- [ ] **Step 5: Commit** `feat: Queue Watch panel with watch list, editor and preview`.

---

### Task 18: Queue Watch panel, part B (arming, live events, replay controls)

**Files:**
- Modify: `gui/panels/queue_watch_panel.py`, `test_queue_watch_panel.py`, `gui/theme.qss` (only if a new role is needed for the row alert)

**Interfaces:**
- Adds to `QueueWatchPanel`:
  - Buttons Arm (`role="arm-btn"`), Disarm, Re-arm for the selected watch; a banner label (`role="banner-error"`); an event log (`QPlainTextEdit`, read-only, at most 500 lines); an Acknowledge button (emits `ack_requested`); a "Replay" group with a "Synthetic collapse" button and a day field (`YYYYMMDD`) + speed field + "Replay day" button.
  - **Arm:** enabled only when the selected watch is resolved (ISIN and `insCode` present) and not armed. Clicking it runs `validate_watch(w, broker_max)` and `validate_globals`; any message is shown in a `QMessageBox.warning` and nothing changes. For `sell`/`buy` it then asks `QMessageBox.question` listing symbol, name, ISIN, resolved share count, chunk list, account and `DRY-RUN` or `LIVE`; anything but Yes cancels. `combined_quantity_warnings` for the armed set plus this watch are included in that dialog. On success: `armed = True`, `arm_id += 1`, emit `state_changed`, then `arm_requested(watch_id, account)`. The editor is read-only while its watch is armed.
  - **Disarm:** `armed = False`, emit `state_changed`. **Re-arm** (enabled when the watch's live state is `fired`): same checks and dialog as Arm, with the dialog text asking the user to confirm the holding again.
  - `unarm(watch_id: str) -> None` (used by the window when login fails): sets `armed` False and emits `state_changed`.
  - `handle_event(event: dict) -> None`: `"status"` updates the row's live columns (state, volume, % of peak, source, source age, price) and calls `set_broker_limits` when the event carries maximums; every other kind appends a one-line summary to the log; `"fired"`, `"stale"`, `"trade_blocked"`, `"token_warning"`, `"feed_error"`, `"order_status"` with `error`, and `"order_result"` with `unknown` or `network_error` also mark the row as alerted (a QSS property or item role, cleared by Acknowledge). Events for unknown watch ids are logged and otherwise ignored.
  - `set_watcher_running(running: bool) -> None`: the banner shows "Watcher not running" when any watch is armed and the watcher is down; hidden otherwise.
  - `has_armed_watch() -> bool`, `has_armed_trade_watch() -> bool`.
  - Replay buttons are disabled while any watch is armed; they emit `replay_requested({"kind": "synthetic"})` or `{"kind": "day", "day": "YYYYMMDD", "speed": float}` (a malformed day shows a warning instead).
  - Changing dry-run from checked to unchecked while a trade watch is armed asks for confirmation first.

- [ ] **Step 1: Write failing tests** (patch `QMessageBox.question` to return Yes or No and `QMessageBox.warning` to record its text): `test_arm_disabled_until_symbol_resolved`; `test_arm_alarm_watch_emits_state_with_armed_true_then_arm_requested` (order of the two signals asserted); `test_arm_increments_arm_id`; `test_invalid_watch_does_not_arm_and_warns`; `test_trade_arm_requires_confirmation` (No → not armed; Yes → armed); `test_trade_arm_dialog_mentions_live_or_dry_run`; `test_editor_read_only_while_armed`; `test_disarm_and_unarm`; `test_rearm_only_after_fired`; `test_status_event_updates_live_columns_including_source`; `test_status_event_sets_broker_limits`; `test_fired_event_marks_row_and_logs`; `test_acknowledge_clears_marks_and_emits`; `test_banner_visible_only_when_armed_and_watcher_down`; `test_replay_buttons_disabled_while_armed`; `test_replay_requested_payloads`; `test_event_log_capped_at_500_lines`; `test_unchecking_dry_run_with_armed_trade_watch_asks`.
- [ ] **Step 2: Run** `.venv/bin/python -m unittest test_queue_watch_panel -v` — the new tests fail.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run** the test file, then the full suite — PASS.
- [ ] **Step 5: Commit** `feat: Queue Watch panel arming, live events and replay controls`.

---

### Task 19: Alerts

**Files:**
- Create: `gui/alerts.py`, `test_alerts.py`

**Interfaces:**
- Produces `AlertCenter(QObject)`: `AlertCenter(beep=None, interval_ms: int = 1000, notifier=None, parent=None)` (`beep` defaults to `QApplication.beep`; `notifier` defaults to a function that calls `QSystemTrayIcon.showMessage` on a lazily created tray icon when `QSystemTrayIcon.isSystemTrayAvailable()`, and does nothing otherwise); `raise_alert(title: str, body: str) -> None` (calls `notifier(title, body)` once, beeps once at once unless muted, and starts a repeating `QTimer` that beeps every `interval_ms`; a second alert while active notifies again but keeps one timer); `acknowledge() -> None` (stops the timer); `set_muted(muted: bool) -> None` (the timer keeps running, beeps are skipped); property `active: bool`; signal `active_changed = pyqtSignal(bool)`.

- [ ] **Step 1: Write failing tests** (offscreen; a counting fake `beep`, `interval_ms=10`, a recording `notifier`; let the timer run with `QTest.qWait(60)`): `test_beeps_repeat_until_acknowledged`; `test_mute_suppresses_beep_but_keeps_active`; `test_notifier_called_once_per_alert`; `test_second_alert_keeps_single_timer`; `test_active_changed_emitted`.
- [ ] **Step 2: Run** `.venv/bin/python -m unittest test_alerts -v` — expect ImportError.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run** the test file, then the full suite — PASS.
- [ ] **Step 5: Commit** `feat: repeating alarm with acknowledge and mute`.

---

### Task 20: Main window (tabs, login before start, profiles, close)

**Files:**
- Modify: `gui/main_window.py`, `gui/profiles.py`, `test_profiles.py` (add cases only)
- Create: `test_main_window_queue_watch.py`

**Interfaces:**
- `save_profile(name, orders, timing, dir="profiles", queue_watch: dict | None = None)` writes a `"queue_watch"` key only when given; `load_profile` unchanged (callers use `.get("queue_watch")`).
- `MainWindow`: the central area becomes a `QTabWidget` with tab "Open Race" (the existing three panels, wiring unchanged) and tab "Queue Watch" (`QueueWatchPanel`), above the existing profile row and Save button. The window owns one `WatcherRunner`, one `AlertCenter`, and a Mute button. The runner and worker classes are taken from module-level names (`WatcherRunner`, `EnsureTokenWorker` imported into `gui.main_window`) so tests can patch them.
  - `panel.state_changed` → `write_state(state)` always; if no watch is armed any more and the watcher is running a live run, stop it.
  - `panel.arm_requested(watch_id, account)` → start an `EnsureTokenWorker(account, seconds_until(session_end, now))` (one at a time; a second request waits for the first). On `(account, True)`: write the state and `runner.start()` if it is not running. On `(account, False)`: `QMessageBox.warning`, `panel.unarm(watch_id)`, do not start. The arm is already in the state file while the login runs; that is harmless because the watcher is not started (or, if it is already running for another watch, the Task 13 token check blocks trades until the token is valid).
  - `panel.replay_requested(d)` → only when the watcher is not running: write a copy of the panel state to `logs/queue-watch-replay-state.json`, truncate `logs/queue-replay-events.jsonl`, then `runner.start(extra, events_path="logs/queue-replay-events.jsonl", state_path="logs/queue-watch-replay-state.json")` where `extra` is `["--synthetic"]` or `["--replay-day", day, "--replay-speed", str(speed)]`.
  - `runner.event` → `panel.handle_event`; kinds `fired`, `stale`, `trade_blocked`, `token_warning`, `feed_error`, `order_status` with `error`, and `order_result` with `unknown`/`network_error` call `alert_center.raise_alert(title, body)` with the watch's symbol in the title. `runner.finished` → `panel.set_watcher_running(False)` and an alert when any watch is still armed and the run was a live run. Starting the runner → `panel.set_watcher_running(True)`.
  - `panel.ack_requested` → `alert_center.acknowledge()`; the Mute button → `set_muted`.
  - Profiles: saving stores `strip_runtime(panel.get_state())` under `queue_watch`; loading calls `panel.set_state` when the key exists.
  - `closeEvent`: if `panel.has_armed_trade_watch()`, `QMessageBox.question` (No cancels the close); then stop the runner and any running `EnsureTokenWorker` with the same interruption pattern the window already uses for `LoginWorker`; the existing close behaviour for the Open Race side stays.

- [ ] **Step 1: Write failing tests:** in `test_profiles.py`: `test_save_profile_with_queue_watch_roundtrip`, `test_save_profile_without_key_unchanged`; in `test_main_window_queue_watch.py` (offscreen; `os.chdir` to a temp dir restored in `tearDown`; a temp `.env`; `gui.main_window.WatcherRunner` and `EnsureTokenWorker` patched with fakes that record calls and expose the same signals; `QMessageBox` patched): `test_two_tabs_present`; `test_open_race_panels_still_present`; `test_state_change_writes_state_file`; `test_arming_logs_in_first_then_starts_watcher_once` (two arms → one `start`); `test_failed_login_unarms_and_does_not_start_watcher`; `test_runner_events_reach_panel_and_raise_alert_on_fired`; `test_runner_exit_while_armed_raises_alert`; `test_replay_uses_separate_state_and_events_files`; `test_replay_ignored_while_watcher_running`; `test_profile_save_excludes_arm_state_and_load_restores_watches`; `test_close_with_armed_trade_watch_asks_and_can_cancel`; `test_close_stops_watcher`.
- [ ] **Step 2: Run** `.venv/bin/python -m unittest test_profiles test_main_window_queue_watch -v` — failures.
- [ ] **Step 3: Implement.** Only the container and the new wiring change; do not refactor existing Open Race code.
- [ ] **Step 4: Run** the full suite — PASS.
- [ ] **Step 5: Commit** `feat: Queue Watch tab, login before start, profile persistence, close confirmation`.

---

### Task 21: Packaging, docs, offline verification

**Files:**
- Modify: `build/app.spec` (hiddenimports: `queue_watch.watcher`, `order_core`, and the Lightstreamer import name recorded in Task 10), `README.md` (ADD a "Queue Watch" section; do not rewrite or reorder the existing text, which has uncommitted edits. Cover: tabs, the three data sources and their order, signals, dry-run default, alarm-only first session, the session hours setting, manual holding and per-order maximum, replay and synthetic modes, the `lag` and `finder` tools, what is still unverified)

- [ ] **Step 1: Offline end-to-end:** `.venv/bin/python -m queue_watch.watcher --help`; then in a scratch directory outside the repo write a state file with one alarm watch and one sell watch and run `.venv/bin/python -m queue_watch.watcher --state <file> --events <file> --synthetic`; show the `fired`, `order_plan` and `order_result` lines.
- [ ] **Step 2: GUI smoke:** a scratch script with `QT_QPA_PLATFORM=offscreen` builds `MainWindow`, checks both tabs exist, adds a watch through the panel API, and closes the window; it must exit 0 with no traceback.
- [ ] **Step 3: Real-data replay (read-only, public TSETMC):** `.venv/bin/python -m queue_watch.finder --ins-code 34144395039913458 --day <latest trading day yyyymmdd>` and a watcher replay of the same instrument and day with `--replay-speed 0`; report whether they ran to the end and the `status` event count. A network failure here is reported, not fixed.
- [ ] **Step 4: Full suite:** `.venv/bin/python -m unittest discover -p "test_*.py"` — report the count; all pre-existing tests unchanged.
- [ ] **Step 5: Commit** `docs: Queue Watch usage; packaging hidden imports` (stage only `build/app.spec` and the README hunk for the new section; if the README's other uncommitted edits cannot be separated, commit `build/app.spec` alone and put the README text in the final report instead).
- [ ] **Step 6: Report:** what was built, the test count, the deferred minor findings, and the list of things only a live session can confirm (Tasks 22 and 23).

---

## Live-session tasks (need an open market and the user's login; not for an unattended run)

### Task 22: Broker probe (was Task 0)

**Files:**
- Create: `tools/broker_probe.py`, `fixtures/ls_bestlimit_sample.jsonl`, `fixtures/ls_symbol_sample.jsonl`, `fixtures/rest_marketsheet_sample.json`, `docs/superpowers/specs/2026-11-broker-stream-findings.md`
- Modify (only if the findings require it): `queue_watch/parsers.py` (`_parse_source_ts`), `queue_watch/models.py` (state-code sets), `queue_watch/broker_stream.py` (constants, cookie), `auth_helper.py` (cookie capture), `.env.example`

Read-only. No unit tests for the probe itself; the deliverables are the findings document, the fixtures, and any small follow-up patch with its own tests.

- [ ] **Step 1: `rest` subcommand** `rest --account N --isin ISIN --seconds S`: token via `auth_helper.get_valid_token(account, 900)`; polls `MarketSheet/all` and `sum` once per second from Python with only the bearer token; records status codes and round-trip times; writes one sample body to `fixtures/rest_marketsheet_sample.json`. Answers: do the calls work from Python; any throttling at 1 request/s.
- [ ] **Step 2: `stream` subcommand** `stream --account N --isin ISIN --seconds S --out PATH [--server URL]`: connects with `customer_isin` as the user (never printed), logs every status string, subscribes `bestlimit:<ISIN>` and `symbol:<ISIN>`, appends `{"local_ts", "item", "changed", "full"}` per update. Run 60 s on عیار (`IRTKMOFD0001`) against both server URLs. Answers: (a) connects with the user only, or needs the session cookie; (b) the raw format and timezone of `timestamp` and the median/p95 lag against local time; (c) update rate; (d) whether updates carry only changed fields; (e) the `state-code` values seen; (f) whether `max-valid-*-volume` matches the order form; (g) which server carries `bestlimit`.
- [ ] **Step 3: If the stream needs the cookie:** capture the cookie header for the Lightstreamer host from the persistent browser context into `.env` as `EASYTRADER_LS_COOKIE_<n>` (never logged), pass it through `StreamAuth.cookie`, re-run, and document `EASYTRADER_LS_COOKIE_<n>` in `.env.example`.
- [ ] **Step 4: Fixtures:** up to 200 updates per item, market fields only (strip any value equal to the `customer_isin`).
- [ ] **Step 5: Findings document** with the answers and a "constants to change" list; apply those changes with tests (for example the real `timestamp` format in `_parse_source_ts`, real state codes, the stream server URL); add `test_parse_stream_book_from_fixture` and `test_parse_rest_book_from_fixture`.
- [ ] **Step 6: Commit** `chore: broker probe, fixtures and findings`.

### Task 23: Live read-only check

- [ ] With a valid login and the market open, arm one **alarm-only** watch on عیار (`IRTKMOFD0001`, insCode `34144395039913458`) from the GUI with the session hours widened to cover the fund's trading time. Run 5 minutes. Confirm: `"status"` events arrive; `book_source` and whether it switches; `source_age_s` values; the broker per-order maximum if the stream works (100,000 expected); no `feed_error` storm. Run `python -m queue_watch.lag --recording logs/queue-<date>-<symbol>.jsonl` and report the lag. Do not arm any trade action.
- [ ] First-live-session checklist for the user: alarm-only on real stocks; compare the shown queue volume with the broker app; note every `state_unknown` code; keep dry-run on until one full session has run clean.

---

### Task 24: TSETMC contract fixes (run first)

**Files:**
- Modify: `queue_watch/parsers.py`, `test_queue_watch_models.py`

Verified 2026-11-16 on خزامیا (`2589887561569709`): `priceMin/priceMax` = 2,011 / 2,049 (traded), `staticThreshold` = 1,931 / 2,049 (allowed). History of 2026-11-15: 2,208 rows, 2,167 `refID`s, 2,141 events with one row, 24 seconds with more than one event.

**Interfaces (these replace the Task 2 ones; later tasks use them):**
- `parse_tsetmc_limits(info_payload: dict, closing_payload: dict | None = None) -> Limits`: `price_min/price_max` from `info_payload["instrumentInfo"]["staticThreshold"]["psGelStaMin"/"psGelStaMax"]` (`ValueError` if missing or not positive); `state` from `closing_payload["closingPriceInfo"]["instrumentState"]["cEtaval"].strip()`, `""` when `closing_payload` is `None` or lacks it. Never reads `priceMin/priceMax`.
- `group_history(payload: dict, day: datetime.date) -> list[Book]`: group rows by `refID`, process groups in ascending integer `refID`; keep a state dict of levels 1..5; each row replaces its `number` in the state (a row with zero price or volume on a side clears that side of that level); after each group emit one `Book` built from the whole carried state; `ts` = the group's `hEven` on `day`, plus 0.001 s times the event's index within that second so that several events in one second keep their order and distinct `ts`. Malformed rows (bad `refID`, `hEven` or `number`) are skipped.
- Consequence for Task 8: `LiveFeed.limits(key)` makes two requests (`GetInstrumentInfo` and `GetClosingPriceInfo`) and calls the new parser. Task 9's finder and Task 14's replay take their default limits the same way.
- Consequence for the price-band rule: the exchange band and the broker band are the same band from two sources (the earlier mismatch came from this bug). The "tighter band" rule in Task 6 stays as a harmless safety net.

- [ ] **Step 1: Write failing tests:** `test_limits_use_static_threshold_not_traded_range` (info 1,931 / 2,049, closing `priceMin` 2,011 → `Limits(1931.0, 2049.0, "A")`); `test_limits_state_empty_without_closing_payload`; `test_limits_missing_threshold_raises`; `test_sell_queue_at_allowed_floor_detected` (ask at 1,931, no bid at or above → sell queue; ask at 2,011 → none); `test_history_carries_levels_forward` (event 1 has 5 levels, event 2 changes only `number` 1 → the second book still has 5 levels with level 1 updated); `test_history_orders_events_by_ref_id_within_one_second` (two `refID`s with the same `hEven` → two books, ascending `ts`); `test_history_zero_volume_clears_level`; `test_history_skips_malformed_rows`. Update the existing Task 2 tests that used `priceMin/priceMax` or per-second grouping to the new contract.
- [ ] **Step 2: Run** `.venv/bin/python -m unittest test_queue_watch_models -v` — the new tests fail.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run** the test file, then the full suite — PASS.
- [ ] **Step 5: Commit** `fix: TSETMC allowed-band source and delta history reconstruction`.

---

### Task 25: Open Race resolver fixes (separate from Queue Watch; do after Task 21 or on its own branch)

**Files:**
- Modify: `gui/panels/orders_panel.py`, `test_orders_panel_resolve.py`

- Editing a row's symbol text must at once clear that row's hidden `symbolName`, `symbolIsin` and price limits, and `get_orders()` must not export a stale ISIN while a resolve is pending or after it failed.
- The search fallback in `_fetch_tse_ticker` must accept only a row whose normalized symbol equals `normalize_symbol(sym)`; no match → `None`.
- Replace both `pytse_client.Ticker(...)` calls (its download retries forever on HTTP errors and can freeze the 3-thread pool) with `GET https://cdn.tsetmc.com/api/Instrument/GetInstrumentSearch/{text}` (confirm its response shape first) and `GetInstrumentInfo/{insCode}`, each with a 4 s timeout and no proxy. This also supplies `insCode` (Task 15) and the allowed band.
- Tests for each of the three, with `requests` mocked. Commit `fix: orders panel stale identity, exact search match, bounded resolver`.

## Deferred (explicitly out of this plan)

- Holdings lookup from the broker (candidates: `/assetmodule/api/performance`, `/option-asset/api/Assets/positions-profit-loss`).
- Signals based on whole-queue totals (`MarketSheet/sum`); queue totals in `"status"` events; per-watch session hours from `/symbols/api/TradingTime`.
- Push-based fill tracking on the stream's `order` topic; the market-wide queue scan (`GetMarketWatch`).
- Trade-volume deltas to tell cancellations from executions; tiered exits; phone alerts.
- A stop-when-seated option for the race-to-open bot (`orderState == 6`).

## Self-review notes

- Spec coverage: signals (4), state machine incl. stale / non-trading / unknown (5, 12), actions, price, sizing, splitting, budget, no resend (3, 6, 13), tokens and login before start (7, 13, 16, 20), three data sources and limits (8, 10, 11), fill report (13), alarms (19, 20), safety rules (arm dialog and resolved symbol 18; dry-run default 7/17; poll-age guard 5; latch 5; budget 6; close and crash visibility 20; backoff and cooldown 8/11/12; watch cap 7/17), recording, replay, lag, finder (9, 14), refactor (1), tabs and profiles (20), rollout checklist (21, 23).
- Changes against the spec text, to confirm with the user: the session default starts at 09:00 instead of 08:45; holdings lookup and the broker-info adapter are dropped (manual field only); queue totals in status events are deferred; the fire-time token check needs 60 s of validity (coverage of the whole session is checked at arm time and by the periodic warning); chunks are sent 0.05 s apart instead of all at once.
- Type consistency: `Book`, `Limits`, `WatchKey`, `Queue`, `Side`, `SignalConfig`, `WatchSettings`, `GlobalSettings`, `OrderPlan`, `ChunkResult`, `Event`, `Feed`, `FeedError` are each defined once and used by those names; the state-file schema is defined in Task 7, read in Task 12, written in Tasks 16–20.
