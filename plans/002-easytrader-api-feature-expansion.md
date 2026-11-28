# Plan 002: EasyTrader API Feature Expansion (Order Placement + Queue Watch)

Date: 2026-11-28
Status: IMPLEMENTED 2026-11-28 on branch plan-002-easytrader-features (tasks F1,F2,F3,F4,F5,F6,Q1,Q2,Q3,Q4; 619 tests green). Remaining unknowns parked in [Problems to decide later](#problems-to-decide-later).

**Post-review scope note (code-review, 2026-11-28):** features are library-level + CLI where stated; full review findings addressed where cheap. Still NOT auto-wired (deliberate, not bugs): F5 `check_buying_power` not called in race_to_open (parked D9); F6 `HourlyRateLimiter` not instantiated in send path + backoff not implemented (parked D7); F4 panic-cancel not yet wired into queue-watch executor (parked D6); Q1 `orderplace` not yet driving `queue_watch` collapse (synthetic remains; parked D3/D10); Q2 `get_order_places` not auto-called on order-created/reconnect (parked P8); Q3 `subscribe_order_stream` not yet driving executor (parked D10); Q4 not merged with `BESTLIMIT_ADAPTER`, no GET-all-when-LS-down fallback, no `setCookieHandlingRequired(true)`, `sub.topic` assumes Lightstreamer Subscription accepts attribute (parked P10/P11); Q4 `market_sheet`... `feed.py` unchanged. Real-LS not tested live. F1 calibration in cli (not runner.py name in spec); now passes token.
Source audit: live inspection of `https://d.easytrader.ir` (Angular app, `main-PJ334CJW.js`, `chunk-D2HMhxSj.js`, `chunk-BpeHk-1I.js`, production config in `chunk-D2HMhxSj.js`), OIDC session `oidc.user:https://login.emofid.com:easy_pkce`, scopes `easy2_api mts_api openid profile login_delegation-api`, `mtsPath=https://api-mts.orbis.easytrader.ir/`, `lsUrl=https://ls.easytrader.ir/`, `marketSheetLsUrl=https://ls-marketsheet.easytrader.ir/`, `lsadapter-conf` adapter set, `SLE_ADAPTER`, `BESTLIMIT_ADAPTER`, `MARKETSHEET_ADAPTER`, `RLC_ADAPTER` data adapters.

## Current state (checked 2026-11-28)

- Branch `prototype/chrome-opening-sim`, base commit `0ed6135`.
- 501 tests pass: `.venv/bin/python -m unittest discover -p "test_*.py"`.
- Uncommitted WIP on branch: TAL (trading-at-last) window handling in `broker/orders.py`, `broker/tse.py`, `race_to_open/{cli,config}.py`, `gui/*`, new tests `tests/test_price_widget_tal.py`, `tests/test_tal_resolution.py`. Not part of this plan; leave untouched.
- Existing order engine (`broker/orders.py`): single order POST `POST {order_url}` default `https://api-mts.orbis.easytrader.ir/core/api/v2/order`, payload `{"order": {...}}`, fields `price, quantity, side, validityType, createDateTime, symbolIsin, symbolName, orderModelType=1, orderFrom=34`, optional `validityDate`, wrapper `{"order": ...}`; `send_order()`, `classify_response()`, `order_response_id()`, `build_headers()`. No update/delete/batch.
- Existing clock (`broker/clock.py`): SNTP + HTTP `Date` header offset. No broker-native server-time.
- Existing queue watch stream (`queue_watch/broker_stream.py`): Lightstreamer `ls.easytrader.ir`, `lsadapter-conf`, two subs/ISIN — `bestlimit:{isin}` `BESTLIMIT_ADAPTER` (31 fields, `BOOK_FIELDS`) + `symbol:{isin}` `RLC_ADAPTER` (`SYMBOL_FIELDS` incl. `min-daily-price, max-daily-price, state-code, min-dealable-price, min-valid-buy-volume, max-valid-buy-volume, min-valid-sell-volume, max-valid-sell-volume, last-trade-price, prev-closing-price, trade-date2`). Queue collapse is synthetic in `queue_watch/`, no `SLE_ADAPTER` usage.
- Existing draft-less order sending in `race_to_open/` (multi-account race, token bucket, pacing, spin-sleep). `queue_watch/executor.py` sends bounded orders.

## Verified facts from live EasyTrader (2026-11-28)

### Clock
`GET /easy/api/account/server-time/{clientEpochMs}` → `200 {"diff": 105, "serverTimestamp": 1795736119790}` (ms).

### Order endpoints (`mtsPath + core/api/`, base = `https://api-mts.orbis.easytrader.ir/core/api/`)
- `POST core/api/v2/order` body `{"order": {...}}` create. `orderModelType`: `1=oms, 2=draft, 3=ipo, 4=algorithm, 5=option, 6=offline, 7=etfSubscription`. `orderFrom`: `34=OrbisDesktop` (mobile 33; options 110/111; current app uses 34). Real EasyTrader UI converts `validityType` Month/Week/SharedDueDate → `ValidToDate`. Live min-value error `8006: حداقل سفارش خرید ۵۰۰ هزار تومان است.`; time-window errors `8701/8702`, `8603`; `429` → Persian `محدودیت 1000 سفارش در ساعت` (1000 orders/hour, message says retry after 1h). → matches our `REAL_FAILURE_MARKERS` / `NOT_YET_OPEN_MARKERS` additions in WIP.
- `PUT core/api/v2/order` body `{"modifyOrder": {...}}` update. (Live UI has `updateOrder`.)
- `DELETE core/api/v2/delete-order` body `{"orderId": ..., "orderFrom": 34}` cancel single.
- `POST core/api/order/batchDelete` body = list (see parked question). Cancel selected.
- `POST core/api/order/batchCreate` body `{"draftIds": [...], "removeDraftAfterCreate": true, "orderFrom": 34}`. Single burst. Live app gathers `draftIds` of selected drafts; `removeDraftAfterCreate` both true/false observed; `orderFrom` appended by app. Atomicity unverified (parked).
- `GET core/api/order` → `{"orders": [...], "algoSuffixCharacters": "!@^()-+=%*~<>[]_{}|;:.,"}`.
- `GET core/api/v2/order/today-activities` → filter `hasTodayActivity`.
- `POST core/api/order/batchDelete` distinct from `DELETE easy/api/draft/batch`.
- Splitting: live `createOrderWithSplitting(order, splitAmount, ...)`, `MaxOrdersAfterDivide` const; per-ticket cap = `max-valid-buy-volume` / `max-valid-sell-volume` from stream/symbol (parked exact const).
- Drafts (`mtsPath + easy/api/`, base `https://api-mts.orbis.easytrader.ir/easy/api/draft`): `GET` list, `POST {"draft": ...}`, `PUT {"draft": ...}`, `DELETE draft/{id}`, `DELETE draft/batch {"draftIds": [...]}`. Draft `orderModelType=2`.
- Buying power: `GET easy/api/money` → `{t0,t1,t2, buyPowerT0,buyPowerT1,buyPowerT2, credit, block, avandCredit, marginBlock, hamiBalance, warrantValueCredit, withdrawBlockT2, walletWithdrawBalanceT0}`. Numbers observed integer Rial; unit vs Toman parked. Sample live: `buyPowerT2=5739911426`.
- Trading time: `GET symbols/api/TradingTime`; per-message times in streams.

### Queue / market streams (`lsadapter-conf`; setUser=customerIsin; `setCookieHandlingRequired(true)`; TLCP-2.1.0 patched in our `broker_stream.py`)
1. Queue placement `SLE_ADAPTER`, topic `orderplace`, item `<orderId>`, schema `["isin","volume-ahead","placement"]`, no snapshot (`doNotNeedSnapShot=true`), numbers `Number(...)`. Subscribe for ids filtered `isValidForOrderPlaceCall`, unsubscribe removed ids. → exact queue rank + shares-ahead. Verified field map `tr$2={placement→orderPlace, "volume-ahead"→volumeAhead, isin→isin}`.
   REST twin: `GET ms/api/MarketSheet/order-place?actionType=get|push`, header `order-id: id1,id2` → `{orderPlaces: [...]}` (observed `404 {"detail":"Invalid OrderId! - <customer> - test"}` for bad id; works only with real order ids).
   Skip-OMS variant: `POST ms/api/MarketSheet/order-place?actionType=<t>` body list filtered `hon`, → `o.orderPlaces`; feature `OrderPlaceSkipOms`. Parked.
   Field map (mined): `volume-ahead → volumeAhead`, `placement → placement`, `isin → isin` (`tr$2`).
2. Order events `SLE_ADAPTER`, topic `order`, schema `["timestamp","meta"]`, `meta` JSON `type` prefixed `$`, strip `$`, dispatch `Add=0001, Update=0002, Delete=0003`. Login topic `login` `meta`, concurrent-login check. `orderState` / `easyState` enums in app.
3. Full depth: SECOND Lightstreamer server `marketSheetLsUrl[0]`, `MARKETSHEET_ADAPTER`. Snapshot `GET ms/api/MarketSheet/all/{isin}` → `{buySheets, sellSheets}` (empty when market closed); aggregate `GET ms/api/MarketSheet/sum/{isin}` → `{buyCount,sellCount,buyVolume,sellVolume}`. Streams `marketsheet` schema `["buy-count","sell-count","buy-volume","sell-volume"]` topic `marketsheet`, `marketsheet-details-buy`/`-sell` schema `["meta"]` (no JSON parse), `bestlimit` on main server `BESTLIMIT_ADAPTER`. (Our currently-subscribed `symbol` uses `RLC_ADAPTER`, matches live app.) Offline/non-trading hours return empty sheets; live depth appears during session.
   `orderplace` observed empty outside session (parked).
4. Feature flags `unleash` (`OrderPlaceSkipOms` etc.) — app reads `unleash-edge`; not needed for parity.

## Feature plan (TDD: red → green → refactor; `.venv/bin/python -m unittest discover -p "test_*.py"`; mocks only; one commit per task)

### Goal 1 — Order placement

**F1. Broker-native clock sync** (`broker/clock.py`)
- `query_server_time(session, base_url, timeout) -> ServerTime(offset_seconds, rtt, server_ms, diff_ms)`.
- `GET {base}/easy/api/account/server-time/{client_ms}` with bearer; offset = serverTimestamp/1000 − client_mid; prefer over NTP/HTTP-date; keep existing SNTP/HTTP fallback order.
- Tests: parse `{"diff","serverTimestamp"}`; offset sign; RTT correction; malformed body; auth header; falls back on non-200.
- Wire into `race_to_open/runner.py` burst scheduling: calibrate before `ramp_epoch`; re-calibrate per run; add `clock_source` to run log. Tests: scheduling uses offset; NTP used when server-time fails.

**F2. Atomic batch order placement** (`broker/orders.py` + new `broker/drafts.py`)
- `create_draft(session, order_spec, headers)` → `POST easy/api/draft` `{"draft": ...}` `orderModelType=2`; `update_draft`, `delete_draft`, `batch_delete_drafts`.
- `batch_create_orders(session, draft_ids, headers, remove_draft_after_create=True, order_from=34)` → `POST core/api/order/batchCreate`.
- `race_to_open` fast-path `--batch-create`: stage all account orders as drafts during warmup; fire ONE `batchCreate` at open instead of N `send_order`s; keep existing concurrent path as fallback; classification of per-order results in response (shape parked); rate-shaping budget counts `len(draftIds)` toward 1000/h. GUI unaffected.
- Tests: payload shape; draft round-trip; result mapping; fallback on error; rate accounting; ordering across accounts.

**F3. Order slicing / auto-splitting** (`broker/orders.py` `create_order_with_splitting`)
- `split_quantity(total, per_ticket_cap)`; per-ticket cap from stream `max-valid-buy-volume`/`max-valid-sell-volume` (reuse `queue_watch` limits); `MaxOrdersAfterDivide` guard (value parked); remainder handling; total preserved; ordering; optional stable `algoSuffixCharacters` suffixing (list from `GET core/api/order`, parked whether to apply).
- Tests: totals, cap edges, remainder, cap=None, guard, side-specific caps, symbol limits missing.

**F4. Order lifecycle control** (`broker/orders.py`)
- `update_order(session, modify_order, headers)` `PUT core/api/v2/order` `{"modifyOrder": {...}}`; `cancel_order(session, order_id, order_from, headers)` `DELETE core/api/v2/delete-order`; `batch_cancel(session, payload, headers)` `POST core/api/order/batchCreate`→`order/batchDelete`; `cancel_all_open`; `panic_cancel` helper. Reuse `classify_response`. `orderFrom=34`.
- Tests: payloads; classification; 429; order id extraction; cancel-after-partial-fill preserved semantics.
- Wire emergency cancel into queue-watch executor + GUI orders panel (GUI part optional, separate task).

**F5. Pre-flight buying-power check** (`broker/orders.py` `get_money(session, headers)`)
- `GET easy/api/money`; `check_buying_power(money, orders, side_buy=..., buffer=...)` verifying `buyPowerT0/T1/T2` (parked which T + unit) ≥ Σ(price×qty); min-order-value check (`8006`, `minimum 500k Toman`, parked exact threshold source); abort before burst. `GET easy/api/money` snapshot into run log. Tests: insufficient, exact-fit, multi-account sum, T-selection, unit conversion, missing fields.

**F6. Rate-limit safeguards** (`broker/orders.py` + `race_to_open`)
- parse `429` + Persian message → `RATE_LIMITED` classification (check current `classify_response` doesn't already; add); hourly sliding-window counter per account; hard cap (1000/h, configurable); backoff; surface in logs. Tests: 429 body variants; window sliding; cap enforcement; multi-account independence.

### Goal 2 — Queue watch

**Q1. Native queue-placement stream** (`queue_watch/broker_stream.py`)
- Third sub per ISIN for own order ids, `SLE_ADAPTER` topic `orderplace`, schema `["isin","volume-ahead","placement"]`, no snapshot; `OrderPlace(isin, order_id, volume_ahead, placement)`; merge into `Book`/queue model; freshness per kind (pattern exists); `orderplace` events drive queue collapse instead of synthetic estimate; synthetic remains fallback. Tests: field mapping, number coercion, unsubscribe, fallback, staleness. (Item shape when order id added after subscribe parked.)

**Q2. REST queue-position query** (`queue_watch/` + `broker/orders.py`)
- `get_order_places(session, order_ids, action_type="get", headers)` `GET ms/api/MarketSheet/order-place` header `order-id` CSV → `OrderPlace` list; used right after order creation + on reconnect before stream events; 404 invalid-id → ignore. Tests: CSV header, `actionType`, response mapping, 404 handling.

**Q3. Real-time order event stream** (`queue_watch/broker_stream.py`)
- `SLE_ADAPTER` topic `order`, schema `["timestamp","meta"]`, parse `meta` JSON, strip `$`, `Add=0001/Update=0002/Delete=0003`, dispatch typed events; drive executor state + order-created confirmation; `orderplace` item activation on created order id. Tests: meta parse, `$` strip, Add/Update/Delete, garbage meta, ordering. (Payload fields parked; currently queue-watch already fetches `GET core/api/order`.)

**Q4. Full market depth (MarketSheet)** (`queue_watch/` new `market_sheet.py`, `feed.py`)
- Second `LightstreamerClient` on `marketSheetLsUrl`, `MARKETSHEET_ADAPTER`; `buySheets/sellSheets` model; snapshot `GET ms/api/MarketSheet/all/{isin}` + `ms/api/MarketSheet/sum/{isin}`; streams `marketsheet`, `marketsheet-details-buy`, `-sell`; subscribe/unsubscribe; sorted insert (live app inserts then sorts); merge with `BESTLIMIT_ADAPTER` 5-level (5-level remains default; full depth optional); fallback `GET all` when LS down (already pattern `subscribeOnLsConnectionOrPollData`). Tests: snapshot shape, merge, sort, unsubscribe, empty-closed-market, second-server auth parity.

### Shared
- Reuse `broker_stream._SubListener`, `_ClientStatusListener`, token readers (`queue_watch/tokens.py`), `build_headers`, `classify_response`. No new deps. No Playwright/Qt in `queue_watch` (documented constraint).
- Update `docs/superpowers/specs/2026-11-16-broker-rest-findings.md` with verified endpoints; add README rows.

### Task order (each TDD, one commit)
1. F1 clock · 2. F6 rate-limit classify + counter · 3. F5 money preflight · 4. F4 cancel/update · 5. F2 drafts + batchCreate + race fast-path · 6. F3 splitting · 7. Q3 order events · 8. Q1 orderplace · 9. Q2 order-place REST · 10. Q4 MarketSheet server. Full suite green before each commit; final full run + `docs` update.

## Problems to decide later

Parking lot — recorded, NOT to be resolved in implementation phase. Grouped.

### API semantics needing verification against live trading session (or source maps / stage env)
- **P1. `server-time` fields**: ANSWERED 2026-11-28 — `diff == serverTimestamp - clientSentMs`; `serverTimestamp` epoch ms; offset = `serverTimestamp - (sent + rtt/2)`. Verified live `{"diff":68,"serverTimestamp":...}`. (implemented in broker.clock.query_server_time)
- **P2. Rate-limit window**: is 1000/h per account or per token or global? sliding vs fixed hour? does 429 `Retry-After` exist? what counts (failed orders too)? batch counts N?
- **P3. `money` units**: Rial vs Toman; which `buyPowerT*` applies at open (T0/T1/T2 semantics; note our WIP TAL/trading-at-last uses TAL which uses... check). Min-order-value source (`8006` says 500k Toman; configurable per account? symbol min?). `block`, `marginBlock`, `credit`, `avandCredit`, `hamiBalance` meanings.
- **P4. `batchCreate` semantics**: atomicity; per-order result shape; does `removeDraftAfterCreate=false` keep drafts on failure; `orderFrom` values; does it count N toward 1000/h; `draftIds` order ↔ result order; `orderModelType` required on draft; `hon` field requirement. Live app also has skip-OMS variant `POST ms/api/MarketSheet/order-place` `OrderPlaceSkipOms` — parallel path?
- **P5. `modifyOrder`**: which fields editable mid-queue (price/quantity/validity), does edit preserve queue position or re-queue (server truth), `orderId` field name, `parentId`, `orderFrom`, partially-filled edit semantics, response shape.
- **P6. `delete-order` / `batchDelete`**: body shape for batch (list of ids? list of `{orderId,orderFrom}`?), cancellation of already-filled id, idempotency, response.
- **P7. Order slicing**: `MaxOrdersAfterDivide=1000` verified; `MaxDraftsCount=50` verified; split fn `bt$2` verified (`ceil(total/cap)`, last=remainder); per-ticket cap source side-aware `max-valid-buy-volume`/`max-valid-sell-volume`. STILL PARKED: `algoSuffixCharacters` application (default `!@^()-+=%*~<>[]_{}|;:.,`; live filter `lastChar(orderId) in list` → algo-child orders; exact use in splitting unclear); server limit vs const; `hon`.
- **P8. `orderplace` stream**: `placement` base (0/1) + meaning (rank in own side queue? global?); `volume-ahead` units (shares vs value); `hon` (participating-order count) in REST `order-place` vs stream schema mismatch (stream schema has only 3 fields; REST returns `hon`,`createDateTime`,`price`,`quantity`,`side`,`symbolIsin`,`orderId`,`symbolName`...); behavior pre-open / closed market (observed empty); behavior for non-OMS order ids; `actionType=get|push` difference; `OrderPlaceSkipOms` feature interplay; item id format for subscribe (orderId alone?); when to subscribe (only `isValidForOrderPlaceCall`).
- **P9. `order` event stream**: `meta` field schema (what fields inside, `orderState`,`easyState`,`orderFrom`,`executedQuantity`,`message`,`id`,...); `timestamp` format; `type` values beyond `$Add/$Update/$Delete` (observed `Re$4` 0001/0002/0003 AND separate `ie$3` `oms.*` app events — which are LS vs app-bus); reliability vs REST polling fallback.
- **P10. MarketSheet**: `meta` JSON inside `marketsheet-details-*` exact fields; `buySheets/sellSheets` entry shape (`price,volume,count,...`? observed live app `price` + `Hs.Buy/Sell` + find-by-price + sort); `marketsheet` counts units; snapshot endpoint `all` vs `sum` semantics; second server auth (cookie `IO01a7f96a` + user customerIsin); multiple `marketSheetLsUrl` entries (list; we only read `[0]`); closed-market empties (observed); polling interval fallback (live uses `refreshIntervalForLs`).
- **P11. Lightstreamer transport**: TLCP-2.1.0 patching (we already patch Haxe constants); `setEarlyWSOpenEnabled(false)`, `setRetryDelay(8000)`, `setCookieHandlingRequired(true)`; web-worker mode (we disable); `requestedSnapshot` differences (`doNotNeedSnapShot` for orderplace); `MERGE` mode vs `RAW`/`DISTINCT` for `order`; `login` concurrent-session topic relevance for our multi-account app (we already run several tokens! concurrent-login alert risk!). NOTE: observed app listens `login` + notifies "لاگین همزمان به حساب شوم" (simultaneous login) — multi-account racing in our app may trigger broker session invalidation; needs testing. (P11b)
- **P12. Auth scope**: we use OIDC `easy_pkce` token from EasyTrader session; `easy2_api mts_api ...` scopes sufficient for orderplace/MarketSheet? Order book outside session requires auth; does orderplace require order ownership? Token expiry handling for long queue-watch runs (no refresh token in session storage observed; renewal is OIDC `connect/token`; our `.env` JWT has its own expiry + `EASYTRADER_LS_COOKIE_N` for LS). Parked: reuse live session cookie vs standalone JWT for these endpoints in OUR app.
- **P13. `orderModelType` for drafts/batchCreate**: draft=2 confirmed enum; batchCreate payload drafts must be `orderModelType=2`? observed live app creates drafts via same draft service; parked.
- **P14. `validityType`**: enum values Day=0..., our app only uses Day; batch/draft + TAL window interactions; `validityDate` format (`YYYY-MM-DDTHH:MM:SS` local, no Z — existing code notes). Not blocking F1-F6 but parked.
- **P15. `orderFrom`**: 34 confirmed; batchCreate appends its own `orderFrom`; cancellation body uses `orderFrom` from the order (`IsSupervisorOrder` checks `orderFrom!==System`); our app never uses supervisor; parked confirm 34 for cancel/batch.
- **P16. Concurrent `login`/`same-login`**: `GET easy/api/account/same-login`, LS `login` topic, `uuid` localStorage, `algoSuffixCharacters`, orderFrom suffix `algoSuffixCharacters` hint — implications for OUR multi-account racing (P11b). Should we stagger logins per account or suffix orders? Needs live test.

### Product / scope decisions (ours to decide, not broker facts)
- **D1.** Goal-1 priority order: F1+F6 first (safe), then F5, then F4, then F2 (biggest win), then F3. Confirm.
- **D2.** Batch-create fallback policy: `--batch-create` opt-in vs default once proven; keep N-parallel always-on fallback.
- **D3.** Queue-watch source of truth: make `orderplace` authoritative when streaming; keep synthetic queue collapse as cross-check/fallback; expose which is active in events. Confirm `queue_watch` model changes (Q1) vs purely additive.
- **D4.** Full-depth MarketSheet: optional second stream; memory/CPU cost; default off for `race_to_open`, on for `queue_watch`? Confirm.
- **D5.** Order slicing policy: auto-split silently vs confirm; `MaxOrdersAfterDivide`; interaction with order cap (`order_cap.py`) and TAL/WIP changes on this branch. Confirm.
- **D6.** Emergency cancel/panic: CLI + GUI button; confirmation requirements; safe-by-default. Confirm scope (orders panel + queue-watch executor + race runner).
- **D7.** Rate-limit budget: reserve N slots; per-account; surface budget in GUI; interaction with existing `tests/test_rate_shaping.py` token bucket. Confirm.
- **D8.** Clock source precedence: broker server-time vs NTP vs HTTP-Date vs local; what if they disagree; drift re-calibration interval; use for `createDateTime` AND burst timing AND queue-watch timestamps? Confirm.
- **D9.** `money` preflight: hard abort vs warn; buffer %; which T (pending decision P3); min-value check; multi-account combined vs per-account. Confirm.
- **D10.** `orderplace` fallback semantics in `queue_watch` signals: currently synthetic `volume-ahead`-like computation — unify field names; backward compat of JSONL events (`queue_watch` event schema is a public-ish output; check `recorder.py`/`models.py`)? Confirm schema bump.
- **D11.** Interaction with current uncommitted TAL work on `prototype/chrome-opening-sim` (`is_tal_window`, `orderplace` timing 12:45–13:00, `OrderFrom`...). Queue-watch + batchCreate inside TAL? `orderplace` relevant in TAL phase? Confirm ordering of this plan vs finishing/merging TAL branch.
- **D12.** Credentials: which token for `orderplace`/MarketSheet LS (`EASYTRADER_LS_COOKIE_N`, customerIsin from JWT `customer_isin`); read-only vs trading tokens; avoid leaking (`evidence-hygiene`). Confirm.
- **D13.** Feature flags from `unleash` (`OrderPlaceSkipOms`, ...): honor or ignore for parity. Confirm.
- **D14.** What "two goals" scope means for GUI: implement library + CLI first, GUI panels later? Confirm.
- **D15.** TDD mandate per repo `AGENTS.md` (red→green→refactor, one commit per task, full suite green, no prod code without failing test). Confirm no exceptions.

### Known gaps / risks noticed (not necessarily bugs in our app; parked)
- Live app listens for concurrent-login `login` LS event → our multi-account racing on one Chrome session may trigger it; we use separate tokens per account. (P11b/P16)
- Observed live `orderplace` REST `order-id` header CSV + `Invalid OrderId! - <customerIsin> - test` — leaks customer id in error; don't log raw bodies.
- `algoSuffixCharacters` list + `algoSuffixCharacters` localStorage in app; `algoSuffix...` likely anti-duplicate for split orders; unclear (P7).
- `orderplace` `push` actionType observed (`push` vs `get`); meaning unclear (P8).
- `order` LS topic vs app-internal `oms.*` event names share words; don't conflate (P9).
- `marketsheet-details-*` `meta` uses `doNotNeedJsonParse=true` in app; need manual JSON.parse in Python (P10).
- Persian error strings have ZWNJ (U+200C) variants; classify normalized (existing `NOT_YET_OPEN_MARKERS` has both). Keep normalizing.
- Offline/closed-market returns empty sheets + `not_yet_open`; don't treat as failure.
- `evidence` / stage env `stage-*` URLs exist; production vs stage parity untested.
- Our `queue_watch` stream `SYMBOL_FIELDS` uses `RLC_ADAPTER` `symbol:` items; live app uses `symbol:` + `RLC_ADAPTER`. 5-level `bestlimit:` + `BESTLIMIT_ADAPTER`. MarketSheet is separate server. Confirm `symbol:` item prefix on live session capture.
