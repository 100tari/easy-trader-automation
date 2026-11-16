# Broker REST findings (EasyTrader), 2026-11-16

Read-only look at the logged-in `d.easytrader.ir` session on Mon 2026-11-16,
13:31–13:35 local. Stocks were past their 12:30 close; the ETF عیار was open.
No order was placed, changed or cancelled. All endpoints are on
`https://api-mts.orbis.easytrader.ir` and take the same `authorization: Bearer`
header the order endpoint uses (no cookie was needed from the page context;
not yet re-tested from Python outside the browser).

This does NOT replace plan Task 0 (the Lightstreamer probe). The stream
questions (a)–(f) are still open.

## Endpoints confirmed

### Order book, full depth
`GET /ms/api/MarketSheet/all/<ISIN>` →
`{"isin", "buySheets": [...], "sellSheets": [...]}`; each level is
`{"price", "amount", "volume", "marketMaker"}` where `amount` is the number of
orders at that price. Levels are best-first. It returns every level, not five
(عیار: 2,835 bid levels, 1,586 ask levels; about 2 KB for a queued stock).
No timestamp in the body.

### Queue totals
`GET /ms/api/MarketSheet/sum/<ISIN>` →
`{"buyVolume", "buyCount", "sellVolume", "sellCount"}` (whole-book totals).

### Active orders
`GET /core/api/order` → `{"orders": [...], "algoSuffixCharacters"}`. Per order:
`id`, `hon`, `parentId`, `referenceId`, `symbolIsin`, `symbolName`,
`createDateTime`, `validityType`, `validityDate`, `price`, `quantity`,
`executedQuantity`, `side`, `orderState`, `orderStateStr`, `trades`,
`orderFrom`.
State codes seen: `6` = `OnBoard` (resting in the book, 0 executed),
`20` = `OrderExecuted` (fully filled, `trades` has 1 entry). Codes for
rejected, cancelled, partially filled and "sent, not yet on board" were not
seen.

### Other
- `POST /symbols/api/MarketData/symbol-info-data` body `{"isin": "<ISIN>"}` →
  `highAllowedPrice`, `lowAllowedPrice` (the day's allowed band),
  `lastTradedPrice`, `closingPrice`, `feeOfPreviousDaysClosingPrice`,
  `totalNumberOfSharesTraded`, and more. No state code in this response.
- `GET /symbols/api/TradingTime` → 16 instrument classes, each with `days`,
  `tradingTimeType`, `startPreTradingTime`, `endPreTradingTime`,
  `startTradingTime`, `endTradingTime`, `startTalTime`, `endTalTime`
  (stocks: pre-open 08:45–09:00, trading 09:00–12:30).
- `GET /easy/api/account/server-time/<client epoch ms>` exists (shape not read).
- Seen but not read: `GET /easy/api/money` (buying power),
  `/assetmodule/api/performance` and
  `/option-asset/api/Assets/positions-profit-loss` (holdings candidates),
  `/algo/api/order/active`, `POST /symbols/api/marketdata/v2` (body shape not
  captured; `{"isins": [...]}` returns 400).
- The page opens two Lightstreamer sessions: `ls.easytrader.ir` and
  `ls-marketsheet.easytrader.ir` (the second one is new information; the plan
  only names the first).

## Observations

| Symbol | ISIN | `sum` buy (volume / orders) | `sum` sell (volume / orders) |
|---|---|---|---|
| خزامیا | `IRO1ZMYD0001` | 112,113,414 / 308 | 0 / 0 |
| تپسی | `IRO3TASZ0001` | 20,565,890 / 130 | 0 / 0 |
| فاراک | `IRO1MARK0001` | 0 / 0 | 146,666,715 / 1,055 |
| عیار (open) | `IRTKMOFD0001` | 9,786,762 / 11,155 | 7,701,595 / 2,916 |

- خزامیا level 1 (`2049`, 168 orders, 89,194,977) and the total matched the
  broker's own panel at the same moment.
- Locked queue: `sum` reports 0 on the far side, but `all` still lists a few
  far-side levels (خزامیا: 3 sell levels from 3,300 up, far above the 2,049
  limit; فاراک: 5 buy levels below the limit). So "far side empty" must not be
  the queue test on `all`; use best price == limit, or the `sum` far side == 0.
  Why `sum` excludes those levels is unknown (probably out-of-band orders).
- Freshness: two reads of عیار 3 s apart differed (level-1 volume and counts
  moved). One `sum` + one `all` took 75–118 ms in sequence from the browser.

## Not checked
- Rate limits and throttling on `/ms/api/MarketSheet/*`.
- Behaviour before 08:45 and during the 08:45–09:00 pre-open.
- Whether the same calls work from Python with only the bearer token.
- How stale the REST book is relative to the Lightstreamer stream.

## What this changes
- Queue Watch: a second book source that needs only the ISIN and the token,
  with depth beyond 5 levels and whole-queue order counts. See the plan's
  "Update 2026-11-16" amendments (Global Constraints, Tasks 8–10).
- Race-to-open bot: the "stop once the order is seated" idea from the
  CheetahPlus comparison is now buildable: poll `GET /core/api/order` and look
  for the sent order with `orderState == 6`.
