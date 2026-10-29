# Queue Watch Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Add a "Queue Watch" feature: watch TSE buy/sell queues and fire an alarm, a sell, or a buy when the queue volume collapses, configured from the GUI and verifiable offline with replay and dry-run.

**Architecture:** A pure-Python `queue_watch/` package (models, feed parsing, signals, engine, sizing, executor, config, tools) plus a shared `order_core.py` extracted from `4-concurrent-test.py`. A separate watcher process (`queue_watch/watcher.py`) polls TSETMC, steps one engine per armed watch, writes JSONL events, and reads its configuration from an atomically written state file. The PyQt6 GUI gains a "Queue Watch" tab that writes the state file and tails the events.

**Tech Stack:** Python 3.13, aiohttp, PyQt6, `unittest` (run with `.venv/bin/python -m unittest discover -p "test_*.py"`; no pytest).

**Spec:** `docs/superpowers/specs/2026-10-29-queue-watch-design.md` (read it first; this plan only records decisions the spec leaves to the implementer).

Work on branch `feat/queue-watch` (create from `main`). All existing tests must keep passing unchanged after every task.

## Global Constraints

- Orders use `side` 0 = buy, 1 = sell. Sell price = `priceMin` (floor), buy price = `priceMax` (ceiling), both read from the limits endpoint, never hardcoded.
- Live book: `GET https://cdn.tsetmc.com/api/BestLimits/{insCode}` → `{"bestLimits":[{"number":1,"pMeDem","qTitMeDem","zOrdMeDem","pMeOf","qTitMeOf","zOrdMeOf",...}]}` (levels 1..5, no timestamp). Limits: `GET https://cdn.tsetmc.com/api/ClosingPrice/GetClosingPriceInfo/{insCode}` → `closingPriceInfo.{priceMin,priceMax,instrumentState.cEtaval}`. History: `GET https://cdn.tsetmc.com/api/BestLimits/{insCode}/{yyyymmdd}` → `bestLimitsHistory[]` with `hEven` (int HHMMSS, e.g. `60125` = 06:01:25) and `number`; rows within one `hEven` are NOT ordered by `number`.
- Buy queue: best bid price == `priceMax`, bid qty > 0, and no ask at or below that price. Sell queue is the mirror at `priceMin`.
- Defaults: confirm N = 2 polls; max poll age = 3 s; poll interval 1.0 s (minimum 0.5 s); watch cap = 10; dry-run ON by default; alarm is the default action; at most 20 chunks per fire (plan decision, constant `MAX_CHUNKS` in `sizing.py`).
- Budget counts shares ordered (accepted + in-flight + unknown), never filled; an unknown or network-error chunk is never resent automatically.
- Tokens are read from `.env` (`EASYTRADER_BEARER_TOKEN_<n>`), re-read on every check, and never written to profiles, state files or event logs. The watcher never opens a browser.
- Arm state (`armed`, `arm_id`) is never persisted in profiles.
- GUI follows the project's PyQt6 rules: signals/slots, no blocking work on the UI thread, QSS `role` properties (no inline stylesheets), layout managers.
- Recordings go to `logs/queue-<yyyy-mm-dd>-<symbol>.jsonl`; watcher events go to `logs/queue-events-<yyyy-mm-dd>.jsonl`; the state file is `logs/queue-watch-state.json`.
- Commit messages follow the repo's `type: summary` style and end with the `Co-Authored-By` trailer given in the session.

## Review Focus

Failure modes the spec implies but a straightforward implementation would miss (each is pinned by a test in the named task):

1. Empty or partial book (no bids, bid price 0, fewer than 5 levels): no queue, no crash. — Task 2
2. TSETMC returning 403/429/garbage mid-session: watch goes stale, backs off, never trades, alarms once, recovers. — Task 9
3. Token expired or rejected at fire time: the fire still alarms, the failed chunks show as unknown/network_error, nothing is resent. — Tasks 6 and 9
4. Nonsense quantities (zero, more than holding, max order 0, thousands of chunks): refused before arming. — Tasks 3 and 7
5. Limits that change between polls (day roll while armed): the order price follows the freshly fetched limit. — Task 9

## File Structure

| File | Responsibility |
|---|---|
| `order_core.py` (new) | Order payload, send, response classification, headers; shared by the race script and the watcher |
| `4-concurrent-test.py` (modify) | Imports the above from `order_core` and re-exports the same names |
| `queue_watch/__init__.py` | Empty |
| `queue_watch/models.py` | `Level`, `Book`, `Limits`, `Side`, `Queue`, `detect_queue`, state-code sets |
| `queue_watch/feed.py` | Payload parsers, `LiveFeed`, `ReplayFeed`, `Backoff`, `FeedError` |
| `queue_watch/sizing.py` | `resolve_quantity`, `split_quantity`, `MAX_CHUNKS` |
| `queue_watch/signals.py` | `SignalConfig`, `SignalResult`, `SignalTracker` |
| `queue_watch/engine.py` | `WatchState`, `Event`, `WatchEngine` |
| `queue_watch/executor.py` | `OrderPlan`, `OrderBudget`, `ChunkResult`, `build_plan`, `execute_plan` |
| `queue_watch/config.py` | `WatchSettings`, `GlobalSettings`, validation, JSON, `strip_runtime` |
| `queue_watch/tokens.py` | `read_token(account_idx, env_path)` |
| `queue_watch/broker_info.py` | `BrokerInfo` protocol, `ManualBrokerInfo` |
| `queue_watch/synthetic.py` | `make_book`, `collapse_series` (tests and demo replay) |
| `queue_watch/recorder.py` | `Recorder` JSONL writer |
| `queue_watch/lag.py`, `queue_watch/finder.py` | Post-session lag analysis and collapse-day finder (CLI tools) |
| `queue_watch/watcher.py` | The watcher process: `Watcher`, `main(argv)` |
| `gui/paths.py`, `gui/main.py` (modify) | Watcher launch flag/command |
| `gui/watcher_runner.py` | `WatcherRunner` (QProcess + state file + events tail) |
| `gui/alerts.py` | `AlertCenter` (repeating beep until acknowledged, tray notification) |
| `gui/panels/queue_watch_panel.py` | The Queue Watch tab |
| `gui/panels/orders_panel.py`, `gui/profiles.py`, `gui/main_window.py`, `gui/theme.qss` (modify) | `insCode` in resolver, profile key, tabs, QSS roles |
| `test_order_core.py`, `test_queue_watch_*.py`, `test_watcher_runner.py`, `test_queue_watch_panel.py` | Tests, one file per task |

---

### Task 1: Extract shared order code into `order_core.py`

**Files:**
- Create: `order_core.py`, `test_order_core.py`
- Modify: `4-concurrent-test.py` (lines ~259-302 `format_create_datetime`, `make_order_payload`, `send_order`; ~335-402 markers and `classify_response`; ~671-679 `build_headers`)

**Interfaces:**
- Produces (all in `order_core`): `ORDER_URL_DEFAULT: str`, `order_url() -> str` (reads env `URL` at call time), `format_create_datetime(epoch: float) -> str`, `make_order_payload(order_spec: dict) -> dict`, `async send_order(session, order_spec: dict, headers: dict, label: str = "", url: str | None = None) -> tuple[int | None, object]`, `ACCEPT_ID_FIELDS`, `NOT_YET_OPEN_MARKERS`, `REAL_FAILURE_MARKERS`, `classify_response(status, data) -> str`, `build_headers(token: str) -> dict`.
- Consumes: nothing.

- [ ] **Step 1: Write the failing test** `test_order_core.py`: `test_script_reexports_same_objects` loads `4-concurrent-test.py` by path exactly as `test_order_cap.py` does and asserts `m.classify_response is order_core.classify_response`, `m.make_order_payload is order_core.make_order_payload`, `m.build_headers is order_core.build_headers`, `m.NOT_YET_OPEN_MARKERS is order_core.NOT_YET_OPEN_MARKERS`; `test_order_url_reads_env_at_call_time` sets `os.environ["URL"]="https://x/o"` and asserts `order_core.order_url() == "https://x/o"` then restores; `test_send_order_posts_to_given_url` uses a fake session (copy the `_FakeResponse/_FakePost` pattern from `test_order_cap.py`, recording the URL passed to `post`) and asserts the recorded URL equals the `url` argument and the return value is `(200, {...body})`.
- [ ] **Step 2: Run** `.venv/bin/python -m unittest test_order_core -v` — expect ImportError.
- [ ] **Step 3: Move** the listed definitions verbatim (comments included) into `order_core.py`; `send_order` uses `url or order_url()`. In `4-concurrent-test.py` replace the moved bodies with `from order_core import (...)` placed after `load_env()`; keep `URL` (still used by `warm_up_connections`); keep `send_order` call sites unchanged.
- [ ] **Step 4: Run** `.venv/bin/python -m unittest discover -p "test_*.py"` — all existing tests plus the new ones pass unchanged.
- [ ] **Step 5: Commit** `refactor: extract order construction/sending/classification into order_core`.

---

### Task 2: Models, payload parsers, queue detection

**Files:**
- Create: `queue_watch/__init__.py`, `queue_watch/models.py`, `queue_watch/feed.py` (parsers only for now), `test_queue_watch_models.py`

**Interfaces:**
- Produces in `models`: `@dataclass(frozen=True) Level(price: float, qty: int, orders: int)`; `Book(ts: float, bids: tuple[Level, ...], asks: tuple[Level, ...])` (best first, empty levels dropped); `Limits(price_min: float, price_max: float, state: str)`; `Side(str, Enum)` with `BUY="buy"`, `SELL="sell"`; `Queue(side: Side, qty: int, orders: int, price: float)`; `detect_queue(book: Book, limits: Limits) -> Queue | None`; `TRADING_STATES = {"A"}`; `NON_TRADING_STATES = {"AG","AS","AR","I","IG","IS","IR"}` (comment: unverified list; only `"A"` was observed, as `cEtaval` `"A "` / title مجاز, on 2026-10-29; confirm others from `cEtavalTitle` at the first live session); `classify_state(state: str) -> str` returning `"trading" | "non_trading" | "unknown"`.
- Produces in `feed`: `parse_book(payload: dict, ts: float) -> Book`, `parse_limits(payload: dict) -> Limits` (state = `closingPriceInfo.instrumentState.cEtaval.strip()`), `group_history(payload: dict, day: datetime.date) -> list[Book]` (groups `bestLimitsHistory` by `hEven`, sorts levels by `number`, `ts` = local epoch of `day` at HH:MM:SS, result sorted by `ts`).

- [ ] **Step 1: Write failing tests**: `test_parse_book_orders_levels_and_drops_empty` (payload with `number` 2 before 1 and a level with `qTitMeDem 0, pMeDem 0` → `book.bids[0].price == 1424.0`, no zero-qty bid levels); `test_parse_book_handles_empty_side_and_missing_levels` (payload `{"bestLimits": []}` and one level with only ask fields → no exception; `bids == ()`); `test_detect_buy_queue` (`Limits(1389, 1444, "A")`, bid 1444×1,000,000 (50 orders), no asks → `Queue(Side.BUY, 1_000_000, 50, 1444.0)`); `test_detect_sell_queue` (ask at 1389, no bids ≥ 1389); `test_no_queue_when_ask_present_at_limit_price` (bid 1444 and ask 1444 → `None`); `test_no_queue_when_book_empty_or_bid_price_zero`; `test_group_history_sorts_and_converts_time` (rows `hEven` 60125 with `number` 2,4,3,1 → one `Book`, `bids`/`asks` ordered by number, `ts == datetime(day, 6,1,25).timestamp()`); `test_classify_state` (`"A"`→trading, `"AG"`→non_trading, `"ZZ"`→unknown).
- [ ] **Step 2: Run** `.venv/bin/python -m unittest test_queue_watch_models -v` — expect ImportError.
- [ ] **Step 3: Implement** the signatures above. `parse_limits` must raise `ValueError` when `priceMin`/`priceMax` are missing or ≤ 0.
- [ ] **Step 4: Run** the test file — PASS.
- [ ] **Step 5: Commit** `feat: queue-watch models, TSETMC payload parsers, queue detection`.

---

### Task 3: Sizing and splitting

**Files:**
- Create: `queue_watch/sizing.py`, `test_queue_watch_sizing.py`

**Interfaces:**
- Produces: `MAX_CHUNKS = 20`; `resolve_quantity(mode: str, value: float, holding: int) -> int` (`mode` `"shares"` → `int(value)`; `"percent"` → `floor(holding * value / 100)`; anything else `ValueError`; result must be ≥ 1 and ≤ `holding`, else `ValueError`); `split_quantity(total: int, max_order: int, max_chunks: int = MAX_CHUNKS) -> list[int]` (full chunks of `max_order`, remainder last; `ValueError` if `total < 1`, `max_order < 1`, or chunk count > `max_chunks`).

- [ ] **Step 1: Write failing tests**: `test_split_exact` (`split_quantity(200_000, 50_000) == [50_000]*4`); `test_split_with_remainder` (`(130_000, 50_000) == [50_000, 50_000, 30_000]`); `test_split_single_order` (`(10, 50_000) == [10]`); `test_split_sum_equals_total` over a loop of totals; `test_split_rejects_bad_inputs` (`0`, `-1`, `max_order=0`, and `split_quantity(1_000_000, 1_000)` raising for 1000 chunks); `test_percent_rounds_down` (`resolve_quantity("percent", 33.3, 1000) == 333`); `test_quantity_rejects_over_holding_and_zero` (`("shares", 1500, 1000)`, `("percent", 0, 1000)`, `("percent", 0.01, 10)` → `ValueError`).
- [ ] **Step 2: Run** `.venv/bin/python -m unittest test_queue_watch_sizing -v` — expect ImportError.
- [ ] **Step 3: Implement** both functions.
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
  - `@dataclass SignalResult`: `breached: bool`, `reasons: list[str]` (names: `"drop_from_peak"`, `"drop_rate"`, `"floor"`, `"order_count_drop"`), `metrics: dict` (keys `volume`, `peak`, `pct_of_peak`, `drop_rate_pct`, `orders`, `peak_orders`).
  - `SignalTracker(cfg: SignalConfig)` with `reset() -> None` (clears peak/history; re-seeds peak from `reference_size`) and `update(queue: Queue, now: float) -> SignalResult` (evaluates one poll; does not apply confirmation, the engine does).

- [ ] **Step 1: Write failing tests** (use `Queue(Side.BUY, qty, orders, 1444.0)`): `test_drop_from_peak` (peak 1,000,000 then 500,000 with threshold 50 → breached, reasons `["drop_from_peak"]`; 600,000 → not breached); `test_drop_rate_uses_window_max` (volumes 1,000,000 at t=0, 700,000 at t=5, 650,000 at t=12 with window 10 s and rate 30 %: at t=5 breached, at t=12 the t=0 sample has left the window so max is 700,000 → drop 7.1 % → not breached); `test_floor_in_shares_and_rials` (qty 40,000 at price 1444 → rials 57,760,000; `floor_rials=60_000_000` breaches); `test_order_count_drop` (peak orders 50 → 20 with 50 % breaches); `test_all_of_requires_every_enabled_signal`; `test_reference_size_seeds_peak` (`reference_size=2_000_000`, first update qty 900,000 → `metrics["pct_of_peak"] == 45.0` and breached with 50 % threshold); `test_reset_clears_peak`; `test_disabled_signals_never_breach` (all thresholds `None` → `breached False`).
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
- Produces in `synthetic`: `make_book(ts: float, bid: tuple[float, int, int] | None = None, ask: tuple[float, int, int] | None = None) -> Book` (one level per side) and `collapse_series(limits: Limits, start_ts: float, volumes: list[int], orders: int = 50, step_s: float = 1.0, side: Side = Side.BUY, end_broken: bool = False) -> list[Book]` (one book per volume at the limit price; if `end_broken`, a final book where the price has left the limit).
- Produces in `engine`:
  - `WatchState(str, Enum)`: `WAITING`, `ARMED_ON_QUEUE`, `FIRED`.
  - `@dataclass Event`: `kind: str`, `ts: float`, `data: dict`. Kinds emitted by the engine: `"queue_formed"` (only when `notify_on_form`), `"fired"`, `"stale"`, `"recovered"`, `"state_unknown"`.
  - `WatchEngine(watch_id: str, queue_side: Side, signals: SignalConfig, max_poll_age_s: float = 3.0, session_start: str = "08:45:00", session_end: str = "12:30:00", notify_on_form: bool = False)`; property `state: WatchState`; `step(now: float, book: Book | None, limits: Limits | None) -> list[Event]` (`book is None` means the poll failed); `rearm() -> None`.
  - A `"fired"` event's `data`: `reasons: list[str]`, `metrics: dict`, `trade_allowed: bool`, `block_reason: str | None` (`"stale"` if `now - book.ts > max_poll_age_s`, `"state:<code>"` for unknown state codes, else `None`).

Behaviour (spec "Watch state machine" and the builder-check decisions): evaluate only inside `[session_start, session_end]` local time (default start mirrors the open-race `TARGET_OPEN_TIME`; the panel exposes both); known non-trading state codes skip evaluation entirely; unknown codes evaluate and emit one `"state_unknown"` per new code but block trades; only a queue on `queue_side` counts (other side = no queue); `WAITING → ARMED_ON_QUEUE` when a queue exists with `qty >= signals.min_queue_shares` (tracker reset on entry); queue gone while `ARMED_ON_QUEUE` fires with reasons `["queue_broken"]` on that single poll; otherwise fire after `confirm_polls` consecutive breached polls (a non-breached poll resets the counter); `FIRED` is latched until `rearm()`, which resets tracker, counter and returns to `WAITING`; poll failures older than `max_poll_age_s` emit one `"stale"`, the next good book emits `"recovered"`.

- [ ] **Step 1: Write failing tests** with `Limits(1389.0, 1444.0, "A")`, a fixed `day` epoch inside the session, `SignalConfig(drop_from_peak_pct=50, confirm_polls=2)`: `test_queue_enters_armed_state`; `test_min_queue_keeps_waiting` (qty 5,000 vs `min_queue_shares=10_000`); `test_volume_collapse_fires_on_second_confirming_poll` (volumes `[1_000_000, 400_000, 350_000]` → no event after the 2nd poll, one `"fired"` after the 3rd with `"drop_from_peak" in data["reasons"]` and `data["trade_allowed"] is True`); `test_single_dip_resets_confirmation` (`[1_000_000, 400_000, 900_000, 400_000]` → no fire); `test_queue_broken_fires_on_first_poll` (`collapse_series(..., [1_000_000, 900_000], end_broken=True)` → `reasons == ["queue_broken"]`); `test_fired_is_latched_until_rearm` (further collapsed books give no second `"fired"`; after `rearm()` a new queue arms and can fire again); `test_rearm_resets_peak` (after rearm a 300,000 queue is the new peak, not a 70 % drop from 1,000,000); `test_stale_book_blocks_trade_but_still_fires` (book `ts = now - 10`, `max_poll_age_s=3` → `block_reason == "stale"`); `test_unknown_state_alarms_but_blocks_trade` (state `"ZZ"` → `"state_unknown"` once and the fire has `block_reason == "state:ZZ"`); `test_known_non_trading_state_is_skipped` (`"AG"` → no events, state unchanged); `test_outside_session_is_skipped`; `test_wrong_side_queue_ignored` (sell queue while watching buy → stays `WAITING`); `test_feed_failure_emits_stale_once_then_recovered`.
- [ ] **Step 2: Run** `.venv/bin/python -m unittest test_queue_watch_engine -v` — expect ImportError.
- [ ] **Step 3: Implement** `synthetic.py` and `engine.py` per the behaviour paragraph.
- [ ] **Step 4: Run** — PASS.
- [ ] **Step 5: Commit** `feat: queue-watch engine state machine and synthetic fixtures`.

---

### Task 6: Executor, budget and order plan

**Files:**
- Create: `queue_watch/executor.py`, `test_queue_watch_executor.py`

**Interfaces:**
- Consumes: `order_core.send_order`, `order_core.classify_response`, `sizing.split_quantity`, `models.Limits`.
- Produces:
  - `@dataclass OrderPlan`: `symbol_isin: str`, `symbol_name: str`, `side: int` (0 buy / 1 sell), `price: float`, `chunks: list[int]`, `account: int`.
  - `build_plan(action: str, limits: Limits, isin: str, name: str, total: int, max_order: int, account: int) -> OrderPlan` (`"sell"` → side 1, price `limits.price_min`; `"buy"` → side 0, price `limits.price_max`; `ValueError` otherwise).
  - `OrderBudget(total: int)` with `reserve(qty: int) -> bool` (False if `committed + qty > total`), `release(qty: int) -> None`, property `committed: int`.
  - `@dataclass ChunkResult`: `qty: int`, `classification: str` (`order_core` classes plus `"dry_run"` and `"budget_blocked"`), `status: int | None`, `data: object`.
  - `async execute_plan(session, plan: OrderPlan, headers: dict, budget: OrderBudget, dry_run: bool, sender=send_order) -> list[ChunkResult]`: reserve each chunk before sending, send all reserved chunks concurrently, release the reservation only for `not_yet_open` and `real_failure`, keep it for `accepted`, `unknown`, `network_error`; dry-run sends nothing and keeps the reservation.

- [ ] **Step 1: Write failing tests** (copy the `_FakeResponse/_FakePost/_FakeSession` pattern from `test_order_cap.py`; make the fake configurable with a response body): `test_build_plan_sell_uses_floor_and_side_1`; `test_build_plan_buy_uses_ceiling_and_side_0`; `test_all_chunks_sent_and_sum_to_total` (4×50,000, budget 200,000 → `session.sent == 4`, `sum(r.qty) == 200_000`); `test_budget_blocks_overrun` (4×50,000 with budget 150,000 → `session.sent == 3`, one result `"budget_blocked"`); `test_unknown_outcome_stays_committed_and_is_not_resent` (broker body `{"isSuccessful": False, "message": "???"}` → every result `"unknown"`, `budget.committed == total`, `session.sent` equals the chunk count); `test_network_error_not_resent` (sender raises/returns `(None, "boom")` → `"network_error"`, sent once per chunk); `test_not_yet_open_releases_reservation`; `test_dry_run_sends_nothing` (`session.sent == 0`, all `"dry_run"`, `budget.committed == total`).
- [ ] **Step 2: Run** `.venv/bin/python -m unittest test_queue_watch_executor -v` — expect ImportError.
- [ ] **Step 3: Implement.** `order_spec` passed to the sender: `{"price", "quantity", "side", "symbolIsin", "symbolName"}`; label `f"qw#{account}-chunk{i}"`.
- [ ] **Step 4: Run** — PASS.
- [ ] **Step 5: Commit** `feat: queue-watch order plan, budget and executor`.

---

### Task 7: Config, validation, tokens, broker info

**Files:**
- Create: `queue_watch/config.py`, `queue_watch/tokens.py`, `queue_watch/broker_info.py`, `test_queue_watch_config.py`

**Interfaces:**
- Consumes: `SignalConfig`, `sizing.resolve_quantity`, `sizing.split_quantity`.
- Produces in `config`:
  - `@dataclass WatchSettings`: `id: str`, `symbol: str`, `ins_code: str`, `isin: str`, `name: str`, `queue_side: str` (`"buy"|"sell"`), `action: str` (`"alarm"|"sell"|"buy"`, default `"alarm"`), `signals: SignalConfig`, `qty_mode: str = "shares"`, `qty_value: float = 0`, `holding: int = 0`, `max_order: int = 0`, `account: int = 1`, `notify_on_form: bool = False`, `armed: bool = False`, `arm_id: int = 0`.
  - `@dataclass GlobalSettings`: `dry_run: bool = True`, `max_poll_age_s: float = 3.0`, `poll_interval_s: float = 1.0`, `session_start: str = "08:45:00"`, `session_end: str = "12:30:00"`.
  - `MAX_WATCHES = 10`; `validate_watch(w: WatchSettings) -> list[str]` (symbol/ins_code present; at least one signal enabled; thresholds in (0, 100]; `confirm_polls >= 1`; `reference_size` positive if set; for `sell`/`buy`: `resolve_quantity` and `split_quantity` succeed, and a sell has `holding >= 1`); `validate_globals(g: GlobalSettings) -> list[str]` (`poll_interval_s >= 0.5`, `max_poll_age_s > 0`, `HH:MM:SS` times with start < end); `validate_all(watches, g) -> list[str]` (adds the watch-count cap); `combined_quantity_warnings(watches) -> list[str]` (same `ins_code` + sell action where summed resolved quantities exceed the largest `holding`); `to_dict/from_dict` helpers `watch_to_dict(w) -> dict`, `watch_from_dict(d: dict) -> WatchSettings`, `globals_to_dict`, `globals_from_dict`; `strip_runtime(state: dict) -> dict` (sets every watch's `armed` False and `arm_id` 0).
- Produces in `tokens`: `read_token(account_idx: int, env_path: str = ".env") -> str` (parses the file fresh, returns `""` when absent, strips quotes and a leading `Bearer `-less raw value as stored).
- Produces in `broker_info`: `class BrokerInfo(Protocol)` with `max_order_size(isin: str) -> int | None` and `holding(isin: str) -> int | None`; `class ManualBrokerInfo` implementing it from a plain dict (the API-backed implementation is deferred, see the end of the plan).

- [ ] **Step 1: Write failing tests**: `test_roundtrip_json` (dict → `WatchSettings` → dict equality, including nested `SignalConfig`); `test_alarm_watch_needs_no_quantity`; `test_trade_watch_rejects_zero_quantity_max_order_and_overholding` (each as a separate case, plus 1000 chunks); `test_requires_at_least_one_signal`; `test_threshold_ranges`; `test_reference_size_must_be_positive`; `test_watch_cap` (11 watches → error mentioning 10); `test_globals_validation` (`poll_interval_s=0.2`, reversed times); `test_combined_quantity_warning_for_two_watches_same_stock`; `test_strip_runtime_clears_arm_state`; `test_read_token_parses_env_file_fresh` (write a temp `.env`, read, rewrite with a new value, read again).
- [ ] **Step 2: Run** `.venv/bin/python -m unittest test_queue_watch_config -v` — expect ImportError.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run** — PASS.
- [ ] **Step 5: Commit** `feat: queue-watch settings, validation, token reader, broker-info adapter`.

---

### Task 8: Recorder, replay feed, lag analysis, collapse finder

**Files:**
- Create: `queue_watch/recorder.py`, `queue_watch/lag.py`, `queue_watch/finder.py`, `test_queue_watch_tools.py`
- Modify: `queue_watch/feed.py` (add `ReplayFeed`, `Backoff`, `FeedError`, `LiveFeed`)

**Interfaces:**
- Produces in `feed`:
  - `class FeedError(Exception)` with `status: int | None`.
  - `Backoff(base: float = 1.0, cap: float = 30.0)` with `next_delay() -> float` (1, 2, 4, … capped) and `reset() -> None`.
  - `LiveFeed(session, clock=time.time)` with `async book(ins_code: str) -> Book` (ts = `clock()` at response receipt) and `async limits(ins_code: str) -> Limits`; raises `FeedError` on non-200 or invalid JSON; sends a browser-like `User-Agent`.
  - `ReplayFeed(series: dict[str, list[Book]], limits: dict[str, Limits])` with `async book(ins_code)` (returns the next book per code, repeating the last one at the end), `async limits(ins_code)`, property `now: float` (ts of the most recent book handed out), `exhausted(ins_code) -> bool`.
- Produces `recorder.Recorder(path_for: Callable[[str], str])` with `record(symbol: str, book: Book, queue: Queue | None, state: str, metrics: dict) -> None` appending `{"ts", "iso", "bids": [[p,q,o],…], "asks": […], "queue": {...}|null, "state", "metrics"}` as one JSON line; creates `logs/` as needed.
- Produces `lag.measure_lag(polls: list[dict], history: list[Book]) -> dict` — `book_key(book)` = tuple of `(price, qty, orders)` for the first two levels per side; consider only polls whose key differs from the previous poll's key; lag = poll `ts` − first history `ts` carrying that key; returns `{"n", "median_s", "p95_s", "max_s", "unmatched"}` (documented as an upper bound including up to one poll interval). CLI: `python -m queue_watch.lag --recording PATH --ins-code CODE --day YYYYMMDD`.
- Produces `finder.find_collapses(books: list[Book], limits: Limits, side: Side, drop_pct: float = 50.0, within_s: float = 120.0) -> list[dict]` (`{"start_ts","end_ts","peak","low"}`); CLI: `python -m queue_watch.finder --ins-code CODE --day YYYYMMDD [--price-min X --price-max Y]` (limits default to the live `GetClosingPriceInfo`, correct only for the latest session).

- [ ] **Step 1: Write failing tests**: `test_backoff_doubles_and_caps` and `reset`; `test_replay_feed_walks_series_then_repeats_last`; `test_replay_now_tracks_last_book_ts`; `test_recorder_appends_one_json_line_per_poll` (temp dir, two records, both parse, UTF-8 symbol such as `"فولاد"` intact); `test_measure_lag_on_synthetic_history` (history changes state at t=100; polls see it at t=102 → `median_s == 2`; a poll whose key never appears in history counts under `unmatched`); `test_find_collapses_detects_and_ignores_slow_decay` (`collapse_series` fast drop 1,000,000 → 300,000 in 10 s is found; a 1 %/s decay over 5 minutes is not).
- [ ] **Step 2: Run** `.venv/bin/python -m unittest test_queue_watch_tools -v` — expect failures/ImportError.
- [ ] **Step 3: Implement.** `LiveFeed` network code is not unit-tested here; keep it thin (parsing lives in `parse_book`/`parse_limits`, tested in Task 2).
- [ ] **Step 4: Run** — PASS. Smoke the CLI help: `.venv/bin/python -m queue_watch.finder --help` exits 0.
- [ ] **Step 5: Commit** `feat: queue-watch recorder, replay feed, lag analysis and collapse finder`.

---

### Task 9: The watcher process

**Files:**
- Create: `queue_watch/watcher.py`, `test_queue_watch_watcher.py`

**Interfaces:**
- Consumes: everything above plus `order_core.build_headers`, `auth_helper.is_token_valid`.
- Produces:
  - `Watcher(state_path: str, events_path: str, feed, session=None, clock=time.time, token_reader=read_token, recorder=None, sleep=asyncio.sleep)`; `async cycle() -> None` (one poll round: reload the state file if its mtime changed; create engines for newly armed watches keyed by `(id, arm_id)` and drop disarmed ones; poll each distinct `ins_code` once; refresh limits every 30 s and on first use; step each engine; record; emit events; on a `"fired"` with action `sell`/`buy` run the trade path); `async run(stop: asyncio.Event) -> None` (loop of `cycle()` then `sleep(poll_interval_s)`, with `Backoff` on `FeedError`, and a token check every 120 s per armed trade watch).
  - Events appended to `events_path` as JSON lines `{"kind", "watch_id", "ts", "data"}`; kinds beyond the engine's: `"watcher_started"`, `"status"` (every cycle per watch: `state`, `queue_side`, `volume`, `peak`, `pct_of_peak`, `poll_age_s`, `price`), `"order_plan"` (symbol, side, price, chunks, dry_run), `"order_result"` (per chunk: `qty`, `classification`), `"trade_blocked"` (reason), `"token_warning"`, `"feed_error"` (status, backoff delay).
  - Trade path: blocked (event `"trade_blocked"`, alarm still raised) when `data["trade_allowed"]` is False, the token for `account` is missing or does not cover `session_end` (`is_token_valid(token, buffer_seconds=session_end_epoch - now)`), or the plan/budget is invalid; otherwise `build_plan` from the freshest limits, `OrderBudget(total)` created at arm time, `execute_plan(..., dry_run=globals.dry_run)`.
  - `main(argv: list[str] | None = None) -> int` with args `--state PATH` (default `logs/queue-watch-state.json`), `--events PATH` (default today's file), `--replay-day YYYYMMDD`, `--replay-speed FLOAT` (0 = no sleeping), `--synthetic` (replay a built-in `collapse_series` for every armed watch instead of the network). Replay and synthetic force dry-run and use `ReplayFeed.now` as the clock. `--help` must work without importing Qt.
  - State file schema: `{"globals": globals_to_dict(...), "watches": [watch_to_dict(...), ...]}`.

- [ ] **Step 1: Write failing tests** (temp dir for state/events; `ScriptedFeed` implementing `book/limits` from lists, clock advanced 1 s per `cycle()`; fake aiohttp session as in Task 6; `events = [json.loads(l) for l in open(events_path)]`): `test_synthetic_collapse_alarm_only` (one armed alarm watch, collapse series → exactly one `"fired"`, no `"order_plan"`); `test_sell_dry_run_plans_floor_price_and_chunks` (sell 200,000 of holding 300,000, max_order 50,000, dry-run → one `"order_plan"` with `side == 1`, `price == limits.price_min`, `chunks == [50_000]*4`; four `"order_result"` with `classification == "dry_run"`; fake session `sent == 0`); `test_live_sell_sends_every_chunk_once` (dry-run off, valid token from `token_reader` = `make_jwt(7200)` from `test_auth_helper`; fake session accepts → `sent == 4`, results `"accepted"`); `test_expired_token_blocks_trade_but_alarms` (`token_reader` returns `make_jwt(10)` → `"fired"` present, `"trade_blocked"` with reason mentioning token, `session.sent == 0`) — Review Focus 3; `test_feed_error_marks_stale_and_blocks_trade` (feed raises `FeedError(403)` for 5 cycles then recovers → one `"feed_error"` per failing cycle with growing delay, one `"stale"`, one `"recovered"`, and no order events) — Review Focus 2; `test_limits_refresh_changes_order_price` (limits change from 1389/1444 to 1400/1456 after the first refresh, then the fire happens → plan price is 1400.0) — Review Focus 5; `test_disarm_drops_engine_and_rearm_with_new_arm_id_restarts` (rewrite the state file with `armed False`, then `armed True, arm_id 2` → latched watch fires again after a new queue); `test_state_file_hot_reload_within_one_cycle`.
- [ ] **Step 2: Run** `.venv/bin/python -m unittest test_queue_watch_watcher -v` — expect ImportError.
- [ ] **Step 3: Implement.** The recorder (if given) writes one line per poll per watch via `Recorder.record`; paths use `logs/queue-<date>-<symbol>.jsonl`. When running live (`main` without replay flags) create a single `aiohttp.ClientSession` and warm the order connection (HEAD to `order_core.order_url()`) the first time a trade watch is armed so the fire path pays no handshake.
- [ ] **Step 4: Run** `.venv/bin/python -m unittest test_queue_watch_watcher -v` — PASS; then `.venv/bin/python -m queue_watch.watcher --help` exits 0.
- [ ] **Step 5: Commit** `feat: queue-watch watcher process with live, replay and synthetic feeds`.

---

### Task 10: Resolver returns `insCode`

**Files:**
- Modify: `gui/panels/orders_panel.py` (`_fetch_tse_ticker`, lines ~62-142), `test_orders_panel_resolve.py`

**Interfaces:**
- Produces: both result dicts of `_fetch_tse_ticker` gain `"insCode": str` — from `t.index` on the pytse path (a `Ticker` exposes `index`), from `inscode` (the search token) on the fallback path.

- [ ] **Step 1: Write failing test** in `test_orders_panel_resolve.py`: `test_fetch_includes_ins_code` mocking `pytse_client.Ticker` to return an object with `index="778253364357513"` (and the other attributes the function reads) and asserting `_fetch_tse_ticker("x")["insCode"] == "778253364357513"`. Existing tests there stay unchanged.
- [ ] **Step 2: Run** `.venv/bin/python -m unittest test_orders_panel_resolve -v` — the new test fails.
- [ ] **Step 3: Implement** the two additions; callers that ignore the key are unaffected (orders saved to `ORDERS_TO_PLACE` still contain only the fields the panel already writes).
- [ ] **Step 4: Run** `.venv/bin/python -m unittest test_orders_panel_resolve test_run_panel -v` — PASS.
- [ ] **Step 5: Commit** `feat: symbol resolver also returns TSETMC insCode`.

---

### Task 11: Launching the watcher from the GUI (paths, runner)

**Files:**
- Modify: `gui/paths.py`, `gui/main.py`
- Create: `gui/watcher_runner.py`, `test_watcher_runner.py`
- Modify: `test_runner_command.py` (add cases; do not change existing ones)

**Interfaces:**
- Produces in `gui.paths`: `WATCHER_FLAG = "--run-queue-watcher"`; `watcher_args(argv: list[str]) -> list[str] | None` (same shape as `trading_script_args`); `build_watcher_command(frozen: bool, executable: str, extra_args: list[str]) -> tuple[str, list[str]]` (source: `(executable, ["-m", "queue_watch.watcher", *extra_args])`; frozen: `(executable, [WATCHER_FLAG, *extra_args])`).
- `gui.main.main()` handles `WATCHER_FLAG` before importing Qt, calling `queue_watch.watcher.main(args)` and exiting with its code.
- Produces `WatcherRunner(QObject)`: signals `event = pyqtSignal(dict)`, `log_line = pyqtSignal(str)`, `finished = pyqtSignal(int)`; `start(extra_args: list[str] | None = None) -> None`; `stop() -> None`; `is_running() -> bool`; `write_state(state: dict) -> None` (writes `STATE_PATH` atomically: temp file in the same directory + `os.replace`); constants `STATE_PATH = "logs/queue-watch-state.json"`, `events_path_today() -> str`. The runner tails the events file with `read_complete_lines` from the end-of-file offset at `start()`, every 200 ms, emitting each parsed JSON line as `event`; a failed start emits `log_line` and `finished(-1)` like `TradingRunner`.

- [ ] **Step 1: Write failing tests**: in `test_runner_command.py` add `test_build_watcher_command_source` and `_frozen` and `test_watcher_args_none_without_flag`; in `test_watcher_runner.py` (offscreen Qt, as `test_run_panel.py`): `test_write_state_is_atomic_and_valid_json` (call twice in a temp cwd; file always parses; no `.tmp` left); `test_tail_emits_complete_events_only` (append a full line and a partial line to the events file, call the tail method, assert one `event` emitted, then complete the partial line and assert the second).
- [ ] **Step 2: Run** both files — expect failures.
- [ ] **Step 3: Implement.** Reuse `QProcess` setup from `gui/runner.py` (set `PYTHONUNBUFFERED=1`); the process working directory stays the app's cwd so relative `logs/` paths match.
- [ ] **Step 4: Run** `.venv/bin/python -m unittest test_runner_command test_watcher_runner -v` — PASS.
- [ ] **Step 5: Commit** `feat: GUI launcher for the queue watcher process`.

---

### Task 12: Queue Watch panel

**Files:**
- Create: `gui/panels/queue_watch_panel.py`, `test_queue_watch_panel.py`
- Modify: `gui/theme.qss` (roles: `QLabel[role="banner-error"]`, `QLabel[role="hint"]`, `QPushButton[role="arm-btn"]`)

**Interfaces:**
- Consumes: `config` dataclasses/validators, `sizing`, `resolve_tse_ticker_cancellable` via `SymbolResolveTask`/`POOL`, `WatcherRunner` signals.
- Produces `QueueWatchPanel(QWidget)`:
  - Signals: `state_changed = pyqtSignal(dict)` (emitted with the full state-file dict whenever anything editable changes, arm/disarm/dry-run included), `replay_requested = pyqtSignal(dict)` (keys `kind` = `"synthetic"|"day"`, `day`, `speed`), `ack_requested = pyqtSignal()`.
  - `get_state() -> dict`, `set_state(state: dict) -> None` (state-file shape; `set_state` never arms), `handle_event(event: dict) -> None` (updates live columns from `"status"`, appends to the event log, highlights the row on `"fired"`/`"stale"`/`"trade_blocked"`/`"token_warning"`/`"feed_error"`), `set_watcher_running(running: bool) -> None` (shows the `banner-error` label "Watcher not running" when any watch is armed and the watcher is down), `has_armed_trade_watch() -> bool`.
  - Layout: left, a `QTableWidget` of watches (symbol, queue side, action, state, volume, % of peak, poll age, price) with Add/Remove (cap 10 via `MAX_WATCHES`); right, a `QFormLayout` editor for the selected watch (symbol + Resolve, shown name/insCode, queue side, action, each signal with an enable checkbox + value, combine mode, confirm polls, min queue, reference size, quantity mode/value, holding, max order, account, notify-on-form) with a live preview label such as "200,000 → 4 orders of 50,000 at 1389 (sell)" or the validation error; below, Arm/Disarm/Re-arm buttons, global controls (dry-run checkbox default checked, max poll age, poll interval, session start/end) and a Stop-watcher button; bottom, the event log and a "Replay…" button group (synthetic collapse, or a past day with speed).
  - Arm flow: Arm validates the watch and the globals; for `sell`/`buy` it opens a confirmation `QMessageBox` listing symbol, name, insCode, resolved share count, chunks, price, account and "DRY-RUN" or "LIVE" and requires Yes; alarm watches arm without a dialog but the resolved symbol must have been resolved (Arm disabled until the symbol is resolved). Arming increments `arm_id`. Re-arm asks the user to confirm the holding again (dialog showing the current holding).

- [ ] **Step 1: Write failing tests** (offscreen; patch `QMessageBox.question`/`exec` to return Yes, patch `SymbolResolveTask` to deliver a fixed resolved dict synchronously): `test_dry_run_checked_by_default`; `test_arm_disabled_until_symbol_resolved`; `test_arm_alarm_watch_emits_state_with_armed_true`; `test_trade_arm_requires_confirmation` (confirmation answered No → no `armed`, `state_changed` not emitted with armed True); `test_preview_shows_chunks_and_validation_error` (qty 200,000/max 50,000 → preview text contains "4 orders"; max order 0 → preview shows the error and Arm disabled); `test_set_state_never_arms`; `test_watch_cap_disables_add`; `test_status_event_updates_live_columns`; `test_fired_event_highlights_row_and_logs`; `test_banner_visible_only_when_armed_and_watcher_down`.
- [ ] **Step 2: Run** `.venv/bin/python -m unittest test_queue_watch_panel -v` — expect ImportError.
- [ ] **Step 3: Implement** the panel; keep widget construction in `__init__`, pure logic (state assembly, preview text) in small testable methods.
- [ ] **Step 4: Run** — PASS.
- [ ] **Step 5: Commit** `feat: Queue Watch GUI panel`.

---

### Task 13: Alerts, close handling

**Files:**
- Create: `gui/alerts.py`, `test_alerts.py`

**Interfaces:**
- Produces `AlertCenter(QObject)`: constructor `AlertCenter(beep=QApplication.beep, interval_ms: int = 1000, notifier=None, parent=None)`; `raise_alert(title: str, body: str) -> None` (starts the repeating beep timer, calls `notifier(title, body)` if given); `acknowledge() -> None` (stops the timer); `set_muted(muted: bool) -> None`; property `active: bool`. The default notifier uses `QSystemTrayIcon.showMessage` when `QSystemTrayIcon.isSystemTrayAvailable()`, otherwise nothing.
- Wiring (done in Task 14): the panel's `handle_event` calls are mirrored by `AlertCenter.raise_alert` for `fired`, `stale`, `trade_blocked`, `token_warning`, `feed_error`, order results with classification `unknown`/`network_error`, and watcher exit while armed; the panel's `ack_requested` calls `acknowledge()`; a Mute button toggles `set_muted`.

- [ ] **Step 1: Write failing tests** with a counting fake `beep` and `interval_ms=10`: `test_beeps_repeat_until_acknowledged` (process events for ~60 ms → several beeps, then `acknowledge()` and no more); `test_mute_suppresses_beep_but_keeps_active`; `test_notifier_called_once_per_alert`.
- [ ] **Step 2: Run** `.venv/bin/python -m unittest test_alerts -v` — expect ImportError.
- [ ] **Step 3: Implement** with a `QTimer`.
- [ ] **Step 4: Run** — PASS.
- [ ] **Step 5: Commit** `feat: repeating alarm with acknowledge/mute`.

---

### Task 14: Main window tabs, profiles, close confirmation

**Files:**
- Modify: `gui/main_window.py`, `gui/profiles.py`
- Modify: `test_profiles.py` (add cases only), create `test_main_window_queue_watch.py`

**Interfaces:**
- `save_profile(name, orders, timing, dir="profiles", queue_watch: dict | None = None)` writes a `"queue_watch"` key only when given; `load_profile` unchanged (callers use `.get("queue_watch")`). Existing profile tests must pass unchanged.
- `MainWindow`: central layout becomes a `QTabWidget` (tab "Open Race" holding the existing three panels; tab "Queue Watch" holding `QueueWatchPanel`) above the existing profile row and Save button. Owns a `WatcherRunner` and an `AlertCenter`. On the panel's `state_changed`: write the state file; start the watcher if any watch is armed and it is not running (otherwise leave it); never auto-stop. `replay_requested` launches the watcher with `--synthetic` or `--replay-day`/`--replay-speed` (state is written with every watch armed in dry-run for the replay only: use a copy of the state, never the live file's arm state). Runner `event` → `panel.handle_event` and alert wiring; runner `finished` → `panel.set_watcher_running(False)` and an alert when any watch was armed. Profiles save/load the panel state through `strip_runtime`. `closeEvent`: if `panel.has_armed_trade_watch()` ask for confirmation (No cancels the close), then stop the watcher.

- [ ] **Step 1: Write failing tests**: `test_save_profile_with_queue_watch_roundtrip` and `test_save_profile_without_key_unchanged` in `test_profiles.py`; in `test_main_window_queue_watch.py` (offscreen, temp cwd, temp `.env`, `WatcherRunner` replaced by a fake recording `start/stop/write_state`): `test_two_tabs_present`; `test_arming_writes_state_and_starts_watcher_once`; `test_profile_save_excludes_arm_state`; `test_close_with_armed_trade_watch_asks_and_can_cancel`; `test_close_stops_watcher`; `test_runner_exit_while_armed_raises_alert`.
- [ ] **Step 2: Run** `.venv/bin/python -m unittest test_profiles test_main_window_queue_watch -v` — failures.
- [ ] **Step 3: Implement.** Keep the existing Open Race signal wiring intact; only the container changes.
- [ ] **Step 4: Run** the full suite: `.venv/bin/python -m unittest discover -p "test_*.py"` — all pass.
- [ ] **Step 5: Commit** `feat: Queue Watch tab, profile persistence, close confirmation`.

---

### Task 15: Packaging, docs, end-to-end verification

**Files:**
- Modify: `build/app.spec` (hiddenimports `queue_watch.watcher`, `order_core`), `README.md` (new "Queue Watch" section: tabs, signals, dry-run, alarm-only first session, replay, lag tool, finder, broker manual fields), `.env.example` only if a new env var was introduced (none planned)

- [ ] **Step 1: Offline end-to-end:** run `.venv/bin/python -m queue_watch.watcher --help`, then launch the GUI with `QT_QPA_PLATFORM=offscreen` in a scratch script that builds `MainWindow`, adds one resolved alarm watch and one sell watch (dry-run), arms both through the panel API, triggers the synthetic replay at speed 0, and asserts the events file contains `"fired"` for both and `"order_result"` entries with `classification == "dry_run"`. Run it and show the output.
- [ ] **Step 2: Real-data replay:** `.venv/bin/python -m queue_watch.watcher --replay-day 20261028 --replay-speed 0` with a state file containing a watch on insCode `778253364357513` (limits from the live endpoint); confirm it runs to the end without exceptions and prints the number of `status` events. Run `.venv/bin/python -m queue_watch.finder --ins-code 778253364357513 --day 20261028` and report whether it finds any collapse.
- [ ] **Step 3: Full suite:** `.venv/bin/python -m unittest discover -p "test_*.py"` — report the count and result; all pre-existing tests unchanged.
- [ ] **Step 4: Build check (optional, large):** only if a build is wanted, `uv sync --group build` then PyInstaller from `build/app.spec` into the scratchpad, and run the built executable with `--run-queue-watcher --help`.
- [ ] **Step 5: Commit** `docs: Queue Watch usage; packaging hidden imports`; then stop and report to the user: what was built, the test count, what could only be verified offline, and the first-live-session checklist (alarm-only on real stocks, compare with the broker app, note unknown `instrumentState` codes from `state_unknown` events, run `queue_watch.lag` on the recording).

---

## Deferred (explicitly out of this plan)

- **Broker API values** (max order size per stock, holdings, possibly faster depth): requires a read-only capture of the logged-in EasyTrader site's network calls. The browser extension was not connected when this plan was written; the capture is still wanted. The swap is one new class implementing `BrokerInfo` and the panel pre-filling `holding`/`max_order` from it (the fields remain editable).
- Trade-volume deltas to tell cancellations from executions; tiered exits; phone alerts.

## Self-review notes

- Spec coverage: signals (Task 4), state machine incl. stale/non-trading/unknown (5), actions/price/sizing/splitting/budget/no-resend (3, 6), tokens (7, 9), alarms (13), safety rules 1–8 (arm dialog and symbol confirmation in 12; dry-run default 12/9; poll-age guard 5; latch 5; budget 6; close/crash visibility 14; backoff and cap 8/7/9), recording/replay/lag/finder (8, 9), architecture and refactor (1, 9, 11), tabs/profiles (14), rollout checklist (15).
- Type consistency: `Book`, `Limits`, `Queue`, `Side`, `SignalConfig`, `WatchSettings`, `OrderPlan`, `Event` are defined once (Tasks 2, 4, 5, 6, 7) and referenced by those names later; the state-file schema is defined in Task 9 and produced by the panel in Task 12 through `watch_to_dict`/`globals_to_dict` from Task 7.
