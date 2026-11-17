# Queue Watch: trigger-based alarm / sell / buy on buy and sell queues — Design

Status: draft, pending builder check and user approval.
Date: 2026-10-29

## Intent

On the Tehran Stock Exchange a stock can sit at its daily price limit with a
large queue of orders behind it (a *buy queue* at the ceiling, a *sell queue*
at the floor). When the queue drains, the price often leaves the limit within
seconds (occasionally a minute or two) and keeps going. The user holds a stock
with a heavy buy queue, watches it collapse, and by the time they react the
price is far lower. The mirror case happens on sell queues.

The user wants the app to watch a queue and **react within seconds**: first
with an alarm, optionally with an automatic sell (buy queue collapsing) or buy
(sell queue collapsing). The strongest signal in the user's experience is the
**queue volume shrinking**; order count dropping and a few huge orders vanishing
at once also happen but matter less.

## Goals

1. Watch one or more stocks' queues and evaluate user-configured scenarios
   based mainly on queue volume.
2. Alert the user when a scenario fires (alarm-only action).
3. On a scenario firing, optionally send a sell or buy automatically, for a
   quantity the user chose (not necessarily the whole holding), split into
   several orders when it exceeds the broker's per-order maximum.
4. Everything is configured in the existing PyQt6 GUI, saved with profiles.
5. Be verifiable before the market opens (it is closed for two days from
   2026-10-29): the whole pipeline, including alarm and order splitting, must
   run against replayed real data and in a dry-run mode that sends nothing.
6. Be usable at the first live session as an alarm-only tool to check that the
   app behaves as expected, before any live trade action is used.

## Non-goals (v1)

- Choosing stocks automatically; a portfolio-wide autopilot.
- Tiered or trailing exits inside one watch. (Two watches on the same stock
  with different thresholds and quantities achieve tiers; v1 only warns if
  their combined quantity exceeds the entered holding.)
- Phone alerts (Telegram, SMS).
- Prediction or ML.
- Any change to the existing open-race sender's behavior.

## Anti-goals (a failure even if it technically works)

- An order sent from stale or unverified data.
- Sending more shares than the total the user entered, or firing twice for one
  event.
- A live trade the user didn't explicitly arm for that watch.
- Regressions in the open-race script or its tests.

## Data source (verified 2026-10-29, market closed)

- Live book: `GET https://cdn.tsetmc.com/api/BestLimits/{insCode}` returns the
  top 5 levels: `pMeDem/qTitMeDem/zOrdMeDem` (bid price/volume/order count) and
  `pMeOf/qTitMeOf/zOrdMeOf` (ask side). ~0.6 s on a cold connection.
- Daily limits: `GET https://cdn.tsetmc.com/api/ClosingPrice/GetClosingPriceInfo/{insCode}`
  gives `priceMin`, `priceMax`, `pClosing`, `priceYesterday`,
  `instrumentState`. Limits must come from here, never be hardcoded (they vary
  by symbol).
- Past-day history: `GET https://cdn.tsetmc.com/api/BestLimits/{insCode}/{yyyymmdd}`
  returns `bestLimitsHistory`: all five levels per snapshot with `hEven`
  (HHMMSS) timestamps. For 2026-10-28 it returned 20,523 rows / 9,986 distinct
  timestamps with a median gap of 1 s, so a day can be replayed at 1-second
  resolution.
- `insCode` (numeric index) is what these endpoints take. The existing symbol
  resolver returns the ISIN, not the index, so it must also return `insCode`.
- Not verifiable until the market opens: how fresh the live endpoint is under
  trading. The live book response carries **no timestamp**, and its headers
  carry no `Age`, `Cache-Control` or `Last-Modified` (checked 2026-10-29), so
  publisher lag cannot be read from a response. The app instead measures it
  after the fact: a lag-analysis tool compares each recorded poll's book state
  and local time with the first time the same state appears in the history
  endpoint (which has `hEven` timestamps). This must be run after the first
  live session.
- Community wrappers report occasional HTTP 403 from TSETMC; the feed needs
  retry with backoff.
- The EasyTrader (broker) site may expose faster depth, the per-order maximum
  and holdings; endpoints are unknown until its traffic is captured (see
  "Broker information").

## Queue definition

A **buy queue** exists when the best bid price equals `priceMax` with
volume > 0 and there is no ask volume at or below that price. A **sell queue**
is the mirror at `priceMin`. Queue volume V is level 1's volume on the queue
side; queue order count is level 1's order count.

The queue is **broken** when the stock was in a queue and level 1 no longer
satisfies the definition (price left the limit, or V reached 0). Breaking is a
signal in itself and always fires on a single poll.

## Signals (configured per watch)

All evaluate on queue volume V over a rolling history of polls:

- **Drop from peak:** V <= peak x (1 - p%). Peak is the max V seen since the
  queue was observed by this watch. An optional "reference size" seeds the
  peak when the watch is started mid-queue.
- **Drop rate:** the drop from the max V within the last T seconds is >= r%.
- **Absolute floor:** V below N shares, or below N rials of value (V x limit
  price).
- **Order-count drop** (optional, off by default): level-1 order count dropped
  by >= c% from its peak.
- **Queue broken** (always on).

Combination: any-of (default) or all-of across enabled signals. **Confirmation:**
a non-"broken" condition must hold for N consecutive polls (default 2) to
absorb one big order being pulled and re-entered. The user trades off
confirmation against reaction speed.

Known limit: volume also falls when sellers legitimately eat into the queue,
and the book alone cannot distinguish that from cancellations. Thresholds are
the user's only protection; a later version could add trade-volume deltas.

## Watch state machine

`WAITING` (no queue) -> `ARMED_ON_QUEUE` (queue present with V >= minimum
queue size, the "min queue to arm" setting) -> `FIRED` (latched) -> back to
`WAITING` only on a manual re-arm. Separate flag: `STALE` while data is older
than the max data age or the feed is failing. Signals are only evaluated while
the instrument is in continuous trading (exact state codes to be confirmed
from `instrumentState` at the open); the pre-open session is skipped.

## Actions

Per watch the user picks one action: **Alarm** (default), **Sell**, or **Buy**.
The GUI suggests Sell for a buy queue and Buy for a sell queue but does not
enforce it.

- **Price:** the daily limit on the aggressive side (floor for a sell, ceiling
  for a buy), fetched from the limits endpoint. This is a marketable limit
  order; execution happens at book prices.
- **Quantity:** either a share count or a percentage of holding. Until a
  holdings source exists, holding is a manual field. The panel always shows the
  resulting share count.
- **Splitting:** total quantity is split into orders no larger than the stock's
  maximum order size, e.g. "200,000 -> 4 orders of 50,000". The preview is
  visible before arming. Maximum order size is a manual field until the broker
  source is found.
- **Account:** one account per watch (default #1).
- **Sending:** all chunks go out together at the trigger on the existing
  authorized order endpoint, with the existing bounded-in-flight rule (reserve
  before send) so accepted + in-flight can never exceed the total. A chunk
  with an unknown or network-error outcome is **not** resent automatically (it
  could double-fill); it is reported to the user as unknown.
- **Tokens:** the account's token must be valid for the whole armed session;
  check it on arm and periodically, using the existing token-horizon helpers,
  and alarm if it can no longer cover the session.

## Alarms

On any fire, feed problem or order result: a sound, a highlighted row in the
GUI, a desktop notification, and an event-log entry. Each alert states the
watch, which signals fired, V now, peak, percent of peak, drop rate, price, and
time. Guess (not confirmed by the user): the sound repeats until acknowledged,
with a mute button. Alerts are also raised for "feed stale/failing" and
"queue formed" (optional) so alarm-only mode can validate the pipeline.

## Safety rules

1. Alarm is the default action. Sell/Buy requires a per-watch Arm plus a
   confirmation dialog summarizing exactly what will be sent and when.
2. A **dry-run** mode logs the orders it would send and sends nothing. It is
   on by default; live sending is a deliberate switch.
3. No action when the latest successful poll is older than the max poll age
   (default 3 s, measured on the local clock) or on a feed failure; alarm
   instead. This guards against our own polling stalling; publisher lag is a
   separate thing measured after the fact (see Data source).
4. One-shot latch: a fired watch cannot fire again until manually re-armed.
5. Total sent <= entered total (budget enforced before sending).
6. Closing the app, or a crash of the watcher, with armed trade watches must
   be visible to the user (confirmation on close; the GUI shows the watcher
   state), because armed watches do not fire when the process is not running.
7. Polling is shared across watches with backoff on 403/429 and a cap on the
   number of watches (default 10).
8. The resolved symbol (name, insCode) is shown and must be confirmed before
   arming, to avoid acting on the wrong stock.

## Recording, replay and testing

- Every poll is recorded to `logs/queue-<date>-<symbol>.jsonl` (snapshot, data
  age, signal values, state) for tuning and for replay.
- A replay feed plays a past day (from the history endpoint or a recorded
  file) into the same engine at 1x or accelerated speed. Replay forces
  dry-run. This works now and demonstrates alarms and the order-splitting
  preview without a live market.
- Unit tests for signals, the state machine, confirmation and latching,
  sizing/splitting (including remainders and one-order cases), and the
  budget rule; scenario tests on a synthetic collapse and on a real replayed
  day if one with a clear collapse is found; executor tests with a fake
  session like the existing order-cap tests.

## Architecture (my calls; the builder may refine)

- New package `queue_watch/`, pure Python with no Qt: models, feed (live,
  replay, recorded), signals, engine, sizing, executor, broker_info (manual
  values now, API later), config (dataclasses to/from JSON, saved in
  profiles).
- The watcher runs as a **separate process**, consistent with how the open
  race already runs and isolated from GUI hiccups. It is started by the same
  mechanism that already makes the frozen executable re-invoke itself with a
  flag (`gui/paths.py`), writes JSONL events that the GUI tails, and accepts
  arm/disarm/re-arm/acknowledge changes without restarting (mechanism left to
  the builder; changes must take effect within about 1 s).
- The executor reuses the existing order payload, send and response
  classification and token code. These live in `4-concurrent-test.py`
  (hyphenated, run as a script); they need to be shared through an importable
  module without changing open-race behavior or breaking the existing tests,
  which load that file by path.
- GUI: the main window gains tabs, "Open Race" (the existing three panels) and
  "Queue Watch" (new). The Queue Watch panel has a watch table (symbol,
  detected queue side, action, signal settings, quantity, max order size,
  account, Arm), live columns (queue volume, percent of peak, poll age,
  state), an alarm/event log, and global dry-run and Stop controls. Follow the
  project's PyQt6 rules (signals/slots, QSS roles, no blocking work on the UI
  thread, no inline stylesheets).

## Left to the builder

- Sound implementation (preferably no new binary asset or dependency).
- Poll cadence tuning (default about 1 s, minimum 0.5 s) after measuring data
  age live.
- Exact instrument-state codes for "continuous trading".
- Layout details of the panel.

## Open dependency: broker information

Per-order maximum, holdings and a possibly faster depth feed are visible in
the EasyTrader site and probably available from its API. Finding them needs a
read-only capture of the site's network traffic from the user's logged-in
session, which the user has not yet approved. v1 must work with manual fields
for maximum order size and holding; an adapter (`broker_info`) keeps the swap
to API values small.

## Rollout

1. Now (market closed): build everything; test with replay and dry-run.
2. First live session: alarm-only on real stocks, comparing alerts with the
   broker app; record data age and queue behavior.
3. Dry-run with Sell/Buy actions armed on a real queue.
4. Live with a small quantity, then the intended quantity.

## Decisions from the builder check (my calls, to be reviewed)

- **Tokens.** The watcher process reads tokens from `.env` through
  `auth_helper`, like the open-race script, and re-reads them on every check.
  It never opens a browser. On arm and every few minutes it checks that each
  armed account's token covers the rest of the session (the existing
  token-horizon helpers); if not, it raises an alarm and the user logs in from
  the Accounts panel. Tokens are never copied into profiles or event logs.
- **Unknown or non-trading instrument state.** Trade actions fail closed: no
  order is sent. Alarm evaluation still runs and the unknown state code is
  logged and shown, so the first live session can learn the real codes.
  Halted, reopened and call-auction states are treated as non-trading.
- **Budget accounting.** The cap counts shares *ordered* (accepted +
  in-flight + unknown), not filled. An unknown outcome keeps counting against
  the budget and is shown to the user. Any remaining quantity can only be
  sent by a manual re-arm, never automatically.
- **Holding.** The manual holding is a snapshot. A percentage is converted to
  a share count when the watch is armed and that number is shown in the
  confirmation dialog and frozen until re-arm. Holding is not auto-reduced
  after a fire; re-arming asks the user to confirm the holding again.
- **Reaction speed vs. feed.** If live data turns out slower than needed, the
  product is alarm-grade until a faster source (possibly the broker's) is
  integrated; the alarm and replay work are still valuable. The Sell/Buy path
  is built regardless, since it is the user's stated goal, but it ships behind
  dry-run.
- **Process lifetime.** The watcher is a child of the GUI. Closing the GUI
  stops it, with a confirmation when trade watches are armed. If the watcher
  dies while armed, the GUI shows a prominent "watcher not running" banner and
  sounds the alarm. Arm state is not persisted across app restarts; the user
  re-arms.
- **Peak reset.** The peak resets whenever the queue breaks and re-forms. The
  optional reference size only seeds the first queue, and must be a positive
  number.
- **Refactoring the sender.** Moving shared order code into an importable
  module and re-exporting the same names from `4-concurrent-test.py` is
  allowed and expected; copying it is not. The existing tests must pass
  unchanged.
- **Clock in replay.** The engine takes an injectable clock so replay and
  tests run on simulated time. Live timestamps use the local clock; because
  `hEven` has 1-second resolution and local skew is unknown, replay timing is
  accurate to about a second.
- **Replay acceptance.** Signals are accepted against synthetic fixtures plus
  a helper that scans past days for stocks with a clear queue collapse. If it
  finds none, the synthetic fixtures are the acceptance test and the first
  live session is the real one.

## Update 2026-11-14: broker stream (supersedes parts of "Data source" and "Open dependency")

The user confirmed that using the EasyTrader session's data is acceptable, because ordering needs that login anyway. The app already logs in at start (Playwright persistent session, bearer token in `.env`). A read-only look at the logged-in site and its public JavaScript changed these decisions:

- **Primary feed is EasyTrader's own Lightstreamer push stream** (`https://ls.easytrader.ir/`, adapter set `lsadapter-conf`, user = the JWT claim `customer_isin`). Item `bestlimit:<ISIN>` carries the 5-level book plus a publisher `timestamp`; item `symbol:<ISIN>` carries price limits, `state-code` and the per-order volume limits. Public TSETMC polling stays as the fallback and as the source of the exchange price limits. Field names were read from the site's code; a probe task confirms them live (including whether the session cookie is needed).
- **Per-order maximum** comes from the stream (`max-valid-sell-volume` / `max-valid-buy-volume`); the Max-order field becomes "auto from broker" when left at 0, and a manual value is clamped to the broker's. Holdings source is found by the probe; the manual holding field stays as the fallback.
- **Two price bands exist.** The broker order form accepts the static ±10% band (ETF عیار: 601,699 to 735,409); TSETMC's closing-price info gave a tighter band (672,222 to 677,950). Queue detection uses the exchange limits; the order price is the tighter of the two bands. Frozen instruments (`priceMax == priceMin`) are never queues.
- **Reaction speed:** with the stream the lag is measurable live (`timestamp` vs local time), which resolves the earlier "lag unknown until after the session" limitation; TSETMC polling measured about 12 ms round trip and was not throttled at 5 requests per second.
- **Login at start:** arming a watch first ensures a valid token (the existing login flow, in the GUI), then starts the watcher. The watcher itself still never opens a browser.
- Operational notes: TSETMC requests must ignore the environment proxy (the machine's proxy variable points to a dead port); TSETMC stores names with Arabic letters (`عيار`), so search keys need ی→ي and ک→ك.

## Update 2026-11-16: broker REST book and active orders

A read-only look at the logged-in site found plain REST endpoints on the order API host that need only the bearer token. Details and evidence: `docs/superpowers/specs/2026-11-16-broker-rest-findings.md`.

- **Second book source (broker REST):** `GET /ms/api/MarketSheet/all/<ISIN>` returns every price level with volume and order count; `GET /ms/api/MarketSheet/sum/<ISIN>` returns whole-book totals. Feed order becomes: broker stream, then broker REST, then TSETMC. The REST book has no timestamp, so its observation time is the receipt time (same rule as TSETMC polling).
- **Queue size beyond level 1:** the engine still measures the queue as the level-1 volume at the limit price. The whole-queue totals from `sum` are recorded and shown as extra metrics only; signals do not use them in v1.
- **Queue test on the REST book:** a locked queue can still list a few far-side levels far from the limit (خزامیا had three sell levels at 3,300+ against a 2,049 limit). The existing rule (best price equals the limit, no opposite order at or through it) already handles this; "far side empty" must not be used.
- **Allowed price band:** `POST /symbols/api/MarketData/symbol-info-data` gives `highAllowedPrice`/`lowAllowedPrice`. It is a broker-side fallback for the exchange limits when TSETMC is unavailable. Whether it equals the TSETMC band for ETFs is unverified.
- **Fill tracking (was deferred):** `GET /core/api/order` lists the day's orders with `orderState` (`6` on board, `20` executed) and `executedQuantity`. After a fire, the watcher reads it once per fire, about 1 s after the last chunk result, to report what was seated or filled. It never resends based on it.
- **Session hours:** `GET /symbols/api/TradingTime` gives hours per instrument class. Defaults stay 08:45–12:30; using this endpoint to set them per watch is left for after v1.
- Still open: holdings source, rate limits on the REST book, behaviour before the open, and all Lightstreamer probe questions (plan Task 0).


## Update 2026-11-16 (b): plan review decisions

Decisions taken while reviewing the plan; they override the text above where they differ.

- **Session default:** 09:00:00–12:30:00. The 08:45–09:00 pre-open is excluded by default because pre-open books are indicative; the user can widen the window.
- **Holdings:** entered by hand. A broker lookup is deferred.
- **Queue totals:** `MarketSheet/sum` is not read in v1 (neither for signals nor for display).
- **Token at fire time:** the trade needs a token valid for 60 more seconds. Coverage of the whole session is checked when arming (login) and by a periodic warning. A token that is not a decodable JWT never authorizes a trade.
- **Chunk sending:** chunks start 0.05 s apart (configurable) instead of all at once, because the broker's per-second order limit is unknown.
- **Stream observation time:** while the stream connection is healthy, each read of the merged book counts as a fresh observation, so a collapse that stays collapsed is confirmed on the next step.

## Update 2026-11-16 (c): TSETMC data contracts (verified live)

- **Allowed price band source:** `GET /Instrument/GetInstrumentInfo/{insCode}` → `instrumentInfo.staticThreshold.{psGelStaMin, psGelStaMax}`. Do NOT use `ClosingPriceInfo.priceMin/priceMax` (those are intraday traded low/high, not allowed limits). State code comes from `ClosingPriceInfo.instrumentState.cEtaval`.
- **History delta reconstruction:** `/BestLimits/{insCode}/{date}` is an event delta feed keyed by `refID`, not snapshot-per-second. Reconstruct state by sorted integer `refID` with 5-level bid/ask carry-forward. Preserve distinct events within the same second (`hEven`). Zero volume/price updates clear levels.
