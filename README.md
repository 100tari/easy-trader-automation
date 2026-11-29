# EasyTrader High-Precision Trading Automation

A high-precision, rate-capped, race-to-open automated order submission tool for Mofid Brokerage's **EasyTrader (ایزی‌تریدر)** platform. The system uses browser automation to automatically handle the multi-factor authentication (MFA/OTP) login gateway for multiple accounts, intercept OIDC bearer tokens, and execute orders concurrently for all users exactly at the market open with sub-millisecond pacing.

---

# Part 1: User Guide

This section describes how to set up, configure, and run the trading script for daily operations.

## System Workflow Overview

When you run the script, the following automatic flow takes place:

```mermaid
sequenceDiagram
    autonumber
    actor User as Trader
    participant Script as race_to_open
    participant Helper as broker/auth.py
    participant Browser as Playwright Chromium
    participant Broker as EasyTrader API

    User->>Script: Run module (python -m race_to_open)
    Script->>Helper: load_env()
    loop For each account i from 1 to NUM_ACCOUNTS
        Script->>Helper: get_valid_token(i)
        Helper->>Helper: Check environment & .env file for EASYTRADER_BEARER_TOKEN_i
        alt Token exists and is valid (not expired JWT)
            Helper-->>Script: Return token i
        else Token missing, expired, or invalid
            Helper->>Browser: Launch Chromium with profile ./.playwright_session_i
            Browser->>Broker: Navigate to d.easytrader.ir
            alt Session i is still active
                Browser->>Broker: Auto-sends API request with Bearer token
            else Session i is expired/logged out
                User->>Browser: Enters credentials & OTP for Account i
                Browser->>Broker: Submits login and loads dashboard
            end
            Browser-->>Helper: Intercepts request headers & extracts Bearer token i
            Helper->>Helper: Saves token i to EASYTRADER_BEARER_TOKEN_i in .env
            Helper->>Browser: Close browser
            Helper-->>Script: Return token i
        end
    end
    Script->>Script: Parse ORDERS_TO_PLACE from .env
    Script->>Script: High-precision sleep until RAMP_START_TIME
    loop Concurrent Burst per interval (SAFE_RATE_PER_SEC)
        note over Script, Broker: Sends batch requests concurrently for ALL active accounts in parallel
        Script->>Broker: POST orders (Account 1 token)
        Script->>Broker: POST orders (Account 2 token)
        Broker-->>Script: Batch Responses
    end
    Script->>Script: Log attempts to logs/run-<date>.jsonl
```

---

## 1. Prerequisites & Setup

The tool is written in Python and uses a virtual environment to manage dependencies securely.

### Step 1: Create Virtual Environment & Install Dependencies
Ensure you have `uv` installed (or use `python3 -m venv` as a fallback). Run the following commands from the project root:
```bash
# Create the virtual environment
uv venv

# Install pinned dependencies
uv sync
```

### Step 2: Install Playwright Browser Binaries
Playwright requires its own local browser binaries to control Chromium. Run:
```bash
# Download and install Chromium browser locally
.venv/bin/playwright install chromium
```

---

## 2. Configuration

All operational configurations are defined completely inside the `.env` file (no hardcoded settings remain in python).

### Environment Secrets & Variables (`.env`)
Create a `.env` file in the root directory by copying the template:
```bash
cp .env.example .env
```
Configure your parameters inside `.env`:

| Parameter | Example Value | Description |
|---|---|---|
| `BROKER` | `mofid` | Broker to select when no `--broker` is given. If omitted, defaults to Mofid (EasyTrader). |
| `URL` | `https://api-mts.orbis.easytrader.ir/core/api/v2/order` | Optional Mofid (EasyTrader) order endpoint override. Ignored for other brokers. |
| `RAMP_START_TIME` | `08:44:57.500` | The exact wall-clock time to begin retry order submissions. |
| `TARGET_OPEN_TIME` | `08:45:00.000` | The server's true market opening time. |
| `SAFE_RATE_PER_SEC` | `30` | Number of concurrent requests to fire per second. |
| `ORDER_CAP` | `8` | Maximum number of orders that must be accepted before stopping. |
| `MAX_CONSECUTIVE_REAL_FAILURES` | `5` | Circuit breaker to abort execution if the API returns repeated real errors. |
| `TAIL_MIN_SECONDS` | `1.0` | Floor for the post-open grace window. |
| `TOKEN_MARGIN_SECONDS` | `120` | A saved token must stay valid until `TARGET_OPEN_TIME` + tail + this margin, otherwise it is replaced via browser login before the run. |
| `TOKEN_REFRESH_LEAD_SECONDS` | `300` | Tokens are re-checked this long before warm-up (time for an interactive re-login if one expired while waiting). The run aborts before sending if a token still can't cover it. |
| `SKIP_MISSED_SLOTS` | `1` | `1`: a send slot the loop missed (event-loop stall) is dropped instead of being made up in a burst above the rate cap. `0` restores the old catch-up behavior. |
| `SEND_END_TIME` | _(empty)_ | Optional hard stop for new sends (`HH:MM:SS[.fff]`, same day as `TARGET_OPEN_TIME`, must be after it). Empty = only the tail window ends the run. |
| `MAX_SENDS` | `0` | Stop scheduling after this many send ticks. `0` = off. |
| `ACCOUNT_STAGGER_MS` | `0` | Delay between accounts inside one tick (account *k* waits *k* × this). `0` = all at the same instant. |
| `VOLUME_STEP` | `0` | Lower the quantity by this much each tick (floor 1, never above the order quantity) so repeated orders differ. **Untested against the broker.** `0` = off. |
| `VOLUME_STEP_RESET` | `0` | Return to full quantity every N ticks. `0` = never. |
| `NUM_ACCOUNTS` | `2` | Number of trading accounts to login and submit orders for. |
| `EASYTRADER_BEARER_TOKEN_1` | `Bearer ey...` | Auth token for Account 1 (automatically populated by helper). |
| `EASYTRADER_BEARER_TOKEN_2` | `Bearer ey...` | Auth token for Account 2 (automatically populated by helper). |
| `ORDERS_TO_PLACE` | `[{"symbol": "وبملت", "quantity": 100000, "side": 0}]` | JSON array of target order details (fully resolved at startup). |

- **`symbol`**: The Persian ticker symbol name (e.g. `"وبملت"` or `"بتیس"`). If specified, the script automatically resolves its standard 12-character ISIN (`symbolIsin`) and full title (`symbolName`) at startup using `pytse-client`.
- **`side`**: `0` or `"buy"` for Buy orders, `1` or `"sell"` for Sell orders.
- **`price`**: Target price in Rials. If omitted, or set to `"max_limit"` / `"min_limit"`, the script automatically fetches and uses the stock's daily price ceiling (for buys) or floor (for sells) from the Tehran Stock Exchange.
- **`quantity`**: Quantity of shares.

*Note: You can still use the legacy explicit format containing `"symbolIsin"` and `"symbolName"` directly if you want to bypass the TSETMC network query at startup.*

---

## 3. Running the Scripts

### Syncing Local Clock (`tools/clock_check.py`)
Before running a live trading session, confirm that your local clock is highly synchronized with the broker's server.
Run:
```bash
.venv/bin/python -m tools.clock_check
```
This utility uses the selected broker's endpoint and estimates your system's clock offset without submitting orders. Pass `--broker <id>` to override `BROKER` for the check. Ideally, your clock offset should be within $\pm$50ms.

### Live Trading Run (`race_to_open`)
Run the race-to-open module 5–10 minutes before the market opens:
```bash
.venv/bin/python -m race_to_open
```

To submit live orders immediately without waiting for `RAMP_START_TIME`, pass `--now`. **This is not a dry run.**
```bash
.venv/bin/python -m race_to_open --now
```

### Broker selection and offline preview

Select a broker from the desktop app's **Broker** dropdown. The selection is saved to `.env`; the CLI can override it for one invocation:

```bash
.venv/bin/python -m race_to_open --broker bmi --preview
```

**Preview orders** in the desktop app shows the request body for the current draft without saving it, logging in, accessing the network, or submitting an order. Supply an explicit ISIN, whole-rial price, and quantity. EasyTrader also needs the symbol name. Candidate previews support day orders only; Bidar only has a buy preview.

| Broker | ID | Available now |
|---|---|---|
| Mofid (EasyTrader) | `mofid` | Browser login, live ordering, offline preview |
| BMI Bourse | `bmi` | Browser login without automatic verification, offline preview |
| Danayan | `danayan` | Browser login with an account check, offline preview |
| Ordibehesht | `ordibehesht` | Browser login without automatic verification, offline preview |
| Alvand | `alvand` | Browser login with an account check, offline preview |
| Bidar Trader | `bidar` | Browser login with an account check, offline buy preview |
| Farabi (Farabixo) | `farabi` | Browser login, **Run Now** for buys and sells across accounts, offline previews |
| Mobin Sarmaye (Online Plus) | `mobin` | Browser login without automatic verification, offline buy and sell previews, public queue alerts |

Farabi supports **Run Now** and a scheduled, rate-limited batch. The app never falls back to Mofid when another broker is selected. An unknown configured broker must be corrected before proceeding.

### Farabi Run Now

Log in to the configured Farabi accounts in the desktop app, add buys or sells with explicit ISINs, whole-rial prices, and quantities, then click **Run Now**. The confirmation shows the accounts, every order, and the total number of submissions. Each draft row is sent once for each configured Farabi account, using its own saved Chromium profile. The CLI equivalent, `python -m race_to_open --broker farabi --now`, submits live orders from the configured draft; use `--preview` to check it without submitting.

This flow is sequential and allows up to 20 total submissions per run. It stops at the first order that is not clearly acknowledged. If the result is unclear or the run is interrupted, check the Farabixo portal before trying again: earlier orders may already have been received. Stopping the app does not cancel those orders.

A transient failure in the read-only account check is retried once before sending. The app never retries a rejected or ambiguous order POST.

Click **Run** to schedule the same batch. Farabi starts submitting at **Target open** (local time), respects the configured rate ceiling, and stops at the tail deadline or **SEND_END_TIME**, whichever comes first. It never cycles through draft rows or sends before the target to win a race. A short tail may end the batch before all accounts are reached.

The run log lists any order ID returned by Farabixo and checks those IDs once after the batch. To check again without submitting anything, run `python -m race_to_open --broker farabi --order-status ID --account 1` from the app's data directory. The lookup uses the specified account's browser profile and reports the broker state and any executed quantity.

To request cancellation of a specific open order, use `python -m race_to_open --broker farabi --cancel-order ID --account 1 --confirm-cancel`. The app reads the order first and submits cancellation only if the ID matches and the order is in a recognized open state. Acknowledgement is not confirmation of cancellation; check the order status afterwards.

### Offline Log Calibration (`tools/analyze_logs.py`)
After a trading session, summarize acceptance offset, RTT distribution, and unclassified responses:
```bash
.venv/bin/python -m tools.analyze_logs
```

#### What happens during execution:
1. **Multi-User Token Check:** The script validates your existing Bearer tokens (`EASYTRADER_BEARER_TOKEN_1`, `EASYTRADER_BEARER_TOKEN_2`, etc.) based on `NUM_ACCOUNTS`.
2. **Sequential Browser Login Prompts:** For any accounts with missing or expired tokens, a headed Chromium browser window pops up using a distinct local user profile (e.g. `./.playwright_session_1`, `./.playwright_session_2`). Log in and enter OTP.
3. **Session Interception:** Once logged in, the script intercepts the token, saves it to `.env` under the correct index, closes the browser, and proceeds to check the next account.
4. **Precision Sleep:** Once all accounts are authenticated, the terminal goes to sleep, waiting precisely for `RAMP_START_TIME`.
5. **High-Speed Batch Burst:** The script schedules and fires requests for **all active accounts in parallel** using `asyncio.gather` on each rate-capped interval.
6. **Per-Account Circuit Breakers:** `ORDER_CAP` and `MAX_CONSECUTIVE_REAL_FAILURES` are tracked independently per account. If Account 1 completes its cap or fails, it is disabled while Account 2 continues running.
7. **Logging:** Detailed JSON logs are written to `logs/run-YYYY-MM-DD.jsonl`.
 
---

## Desktop UI

Instead of editing `.env` and running the script from a terminal, you can use the PyQt6 desktop app:

```bash
.venv/bin/python -m gui.main
```

It reads/writes the same `.env` file the CLI script uses, manages per-account login, and launches/monitors runs.

### Log in to a broker

1. Select the broker, then click **Log in** beside an account. Complete credentials, CAPTCHA, and MFA on the broker's own site in the Chromium window.
2. **Danayan, Alvand, Bidar, and Farabi:** The app closes the window when it sees a verified account response. If needed, open **Portfolio** in Danayan or Farabi, or **Account Info** in Alvand. **BMI, Ordibehesht, and Mobin:** Close the window after reaching your account. The app saves the browser profile but reports **Couldn't verify** because the authenticated response needed to confirm login has not been verified.
3. Click **Log in** again to check or reuse a saved session. A saved profile does not guarantee the broker session is still active.

Each additional broker/account pair uses its own `.playwright_session_<broker>_<account>` folder next to `.env`. New broker sessions stay in Chromium; only account counts (`BROKER_<ID>_NUM_ACCOUNTS`) are saved to `.env`. Do not share browser profile folders. Mofid retains its existing profile names and token settings.

## Running a Prebuilt Executable or Windows Installer

GitHub Actions (`.github/workflows/build.yml`, scripts in `build/`) produces:
- **Windows installer:** `easytrader-race-to-open-setup.exe` (Inno Setup 6 — per-user install by default without admin rights, Start Menu + optional Desktop shortcuts, Add/Remove Programs uninstaller). Build locally on Windows with Inno Setup 6+ via `pwsh build/build-installer.ps1`.
- **Standalone portable executables:** `easytrader-race-to-open` (Linux) and `easytrader-race-to-open.exe` (Windows).

No Python, `uv`, or `playwright install` step is needed — everything is bundled, including the Chromium browser used for login.

A few things to expect:

- **Where `.env`, `logs/`, and `profiles/` live:**
  - **Windows installer:** Stored in `%LOCALAPPDATA%\EasyTrader` (seeded with `.env` from `.env.example` on first install, preserved across upgrades and uninstalls; accessible from Start Menu -> *EasyTrader Race-to-Open Data Folder*).
  - **Portable executable:** Place `.env` next to the executable (copy `.env.example`, fill it in). The app reads and writes `.env`, `logs/`, and `profiles/` relative to its working directory.
- **First launch is slower than normal.** Onefile PyInstaller builds
  re-extract themselves to a temporary directory on every run (this one is
  ~400MB, mostly the bundled Chromium) — a few seconds of delay before the
  window appears is expected, not a hang.
- **Windows will likely warn about an unrecognized publisher** (SmartScreen)
  and Linux may need `chmod +x easytrader-race-to-open` first — the binary
  isn't code-signed. Both are because it's an internal build, not a
  malfunction.

---

## Queue Watch

Queue Watch monitors Tehran Stock Exchange (TSE) buy and sell queues through the authenticated EasyTrader session and TSETMC public data. When a queue collapses (falls sharply from its peak, drops rapidly, or breaks), it fires an audio alarm or executes an automated sell or buy order.

Live Queue Watch trades are available for Mofid and Farabi. Farabi reads its authenticated order book, falls back to TSETMC for alerts, and requires fresh Farabixo limits before trading. After a submission it looks up the broker order ID when available. It does not use Mofid credentials. Other brokers remain alarm-only. Changing brokers disarms trade watches, and a watcher will not arm a trade saved for a different broker.

Stop Farabi Queue Watch before launching a separate Farabi run or order-management command that needs the same saved browser profile.

### Features & Safety Controls
- **Dry-run by default:** `dry_run` is always ON by default. Real orders can only be submitted when explicitly disabled and each watch is confirmed.
- **Alarm vs Trade actions:** Watches can be configured as pure `alarm` (sound and desktop notification) or automated `sell` / `buy`.
- **Three-tier market data feed:**
  1. EasyTrader Lightstreamer push stream (`https://ls.easytrader.ir/`)
  2. EasyTrader REST market sheet (`/ms/api/MarketSheet/all/{isin}`)
  3. Public TSETMC polling fallback (`https://cdn.tsetmc.com/api/BestLimits/{insCode}`)
- **Price limits & Sizing:** Exchange price limits from TSETMC (`psGelStaMin`/`psGelStaMax`) define the queue. Order price takes the tighter of exchange and broker limits. Chunk sizes are clamped to the broker's per-order maximum.
- **Safe arming:** Arming a trade watch requires explicit confirmation dialog showing the resolved share count and limits snapshot. Closing the GUI with armed trade watches prompts before stopping.

### Usage & Offline Modes

#### 1. In Desktop GUI
Open the GUI (`.venv/bin/python -m gui.main`) and navigate to the **Queue Watch** tab. Add watches, set thresholds, and start/stop the watcher daemon.

#### 2. Synthetic Simulation (Offline Learning)
Simulate queue collapses against built-in synthetic fixtures without network calls or login:
```bash
.venv/bin/python -m queue_watch --synthetic --replay-speed 0
```

#### 3. Historical Replay (Back-testing)
Replay a specific day's 1-second order book deltas:
```bash
.venv/bin/python -m queue_watch --replay-day 20261115 --replay-speed 1.0
```

#### 4. Lag Analysis & Collapse Finder
Analyze stream vs local receipt latency and find past queue collapses:
```bash
.venv/bin/python -m queue_watch.lag --recording logs/queue-2026-11-16-SYMBOL.jsonl
.venv/bin/python -m queue_watch.finder --ins-code 2589887561569709 --day 20261115 --side buy
```

### State & Log Files
- **State file:** `logs/queue-watch-state.json` (atomic writes, stores global settings and watch configurations).
- **Event logs:** `logs/queue-events-YYYY-MM-DD.jsonl` (JSONL stream of state changes, fires, status, and order results).
- **Recordings:** `logs/queue-YYYY-MM-DD-SYMBOL.jsonl` (raw order book snapshots with metrics).

---

# Part 2: Developer Guide

This section is dedicated to developers looking to maintain, debug, or extend the codebase.

## Codebase Architecture

```text
broker/         Broker registry, candidate payload mappings, EasyTrader auth/orders, clock sync, TSETMC lookup
race_to_open/   Modular open-window runner (config, scheduling, runner, cli)
queue_watch/    Queue-collapse monitor (feeds, engine, signals, executor, trade, watcher, cli)
gui/            PyQt6 desktop application (panels, widgets, runners, alerts)
tools/          Standalone CLI utilities (clock_check, analyze_logs, broker_probe)
tests/          Unit test suite (unittest)
build/          PyInstaller packaging spec and build scripts
```

```mermaid
graph TD
    subgraph Local Environment
        ENV[".env (Untracked Secrets)"]
        S_1[".playwright_session_1 (Profile 1)"]
        S_2[".playwright_session_2 (Profile 2)"]
        LOGS["logs/run-YYYY-MM-DD.jsonl (Structured Logs)"]
    end

    subgraph Packages
        RTO["race_to_open/ (Open-Window Runner)"]
        QW["queue_watch/ (Queue Watch Daemon)"]
        GUI["gui/ (PyQt6 Desktop App)"]
        BRK["broker/ (Auth, Clock, Orders, TSE)"]
        TLS["tools/ (clock_check, analyze_logs, broker_probe)"]
        TST["tests/ (Unit Tests)"]
    end

    subgraph External
        E_LOGIN["https://login.emofid.com/ (Identity Provider)"]
        E_API["api-mts.orbis.easytrader.ir/core/api/v2/order (Trading API)"]
    end

    BRK -->|Load/Save Tokens| ENV
    BRK -->|Preserve Context 1| S_1
    BRK -->|Preserve Context 2| S_2
    RTO -->|Auth, Clock, Orders| BRK
    QW -->|Orders| BRK
    GUI -->|Launches| RTO
    GUI -->|Launches| QW
    RTO -->|Append Logs| LOGS
    TLS -->|Clock & Log Analysis| BRK
    TST -->|Tests| RTO
```

---

## Broker integrations

[`broker/registry.py`](broker/registry.py) is the source of truth for broker IDs, portal URLs, and order URLs. [`broker/candidate_orders.py`](broker/candidate_orders.py) maps the app's order fields to broker-specific day-order bodies. The original five candidates use [Sarkhati](https://github.com/estakhri/Sarkhati/tree/b63f55b071ed15aa43781964005d40f58ddcd744) as a reference. Sarkhati's Mofid Online integration is **not** this app's EasyTrader integration.

Credential-free reachability checks on 2026-11-29:

| Broker | Order route `HEAD` | Order route `OPTIONS` | Still needed for live orders |
|---|---|---|---|
| BMI Bourse | `405` | `204`, CORS allowed `POST` | Cookie session and accepted/rejected order fixtures |
| Danayan | `404` | `204`, CORS allowed `POST` | Current route, cookie session, and response fixtures |
| Ordibehesht | `405` | `204`, CORS allowed `POST` | Independent cookie/session and response verification |
| Alvand | `440` | `403` | Current session and request-signing contract, plus response fixtures |
| Bidar Trader | `401` | `200`, CORS allowed `POST` among other methods | Bearer/session requirements, response fixtures, and a sell route |

Danayan's public portal returned `200`; Alvand's returned `302`. Those results and the CORS checks do not verify authenticated order submission. No order `POST` was made.

### Farabi (Farabixo Helium)

`farabixo.com` redirects to the [Helium portal](https://farabixo.irfarabi.com/). The endpoints and order fields below come from the portal's [public desktop bundle](https://farabixo.irfarabi.com/assets/index-CvVbF-ko.js) and the identity provider's [OIDC metadata](https://account.irfarabi.com/.well-known/openid-configuration), checked on 2026-11-29.

| Purpose | Endpoint | Evidence |
|---|---|---|
| Browser sign-in | `https://account.irfarabi.com/connect/authorize` | Authorization-code flow handled by the portal |
| Account check | `GET https://gateway.farabixo.com/api/v2/portfolio` | Unauthenticated `401` with a bearer challenge; the portal expects `resultState`, `totalCount`, and `items` |
| Trading system check | `GET https://gateway.farabixo.com/api/v2/order/users/migrated` | Unauthenticated `401`; the portal uses `isMigrated` to choose the `legacy` header |
| Regular buy/sell order | `POST https://gateway.farabixo.com/api/v2/orders` | CORS preflight `204` allows `POST`; the portal uses side `1` for buy, `2` for sell, and validity type `1` for day |
| Order lookup | `GET https://gateway.farabixo.com/api/v2/orders/{orderId}` | Portal route used by `--order-status` |

The portal handles OIDC. Login observes the portfolio response; Run Now uses the bearer inside the same browser profile and does not export it. The trading-system check must succeed before the app submits any order. The gateway preflights allowed the required headers. The response handling uses the public client's `result.orderId`, `result.busyForResponse`, and rule fields and was exercised with offline fixtures. No live account was used and no order `POST` was sent during development.

To add a broker, register its ID and fixed endpoints, then add a pure order mapping and tests in [`tests/test_multi_broker.py`](tests/test_multi_broker.py). For browser login, use [`broker/browser.py`](broker/browser.py) and add an account check in [`broker/portal_login.py`](broker/portal_login.py) only when the official portal issues a known, read-only account request and expects an authenticated response shape. Danayan's asset request and Bidar's account-info request returned `401` in unauthenticated checks; Alvand's customer-info request returned `440`. The success shapes come from the portals' public client code and are tested offline, not yet with authorized broker accounts.

### Mobin Sarmaye (Online Plus)

The [official portal](https://online.mobinsb.ir/) identifies `https://api3.mobinsb.ir` as its API host. The candidate order route `/Web/V1/Order/Post` returns `405` with `Allow: POST` on `HEAD` and `204` to a portal-origin CORS preflight that allows credentials and an authorization header. The public portal exposes authenticated account settings, but a credential-free read redirects to the login page. Neither check confirms the authenticated response shape.

Use `python -m race_to_open --broker mobin --preview` to see the candidate Tadbir day-order payload, based on other Online Plus brokers. No live Mobin order was submitted. **Run**, **Run Now**, status lookup, cancellation, and Queue Watch trading stay disabled until the Mobin-specific contracts can be verified from a broker-provided sandbox, documentation, or sanitized captures from an authorized session.

Before adding live support, verify the account session, each supported side, rate limits, and accepted/rejected order responses through broker documentation or a sandbox. Add a broker-specific session and response classifier rather than reusing EasyTrader credentials or treating HTTP 200 as order acceptance. Keep ambiguous responses from releasing reserved order capacity.

## 1. Authentication Interception Details

The token retrieval is implemented in `broker/auth.py`.

### Persistent Profiles per User
Playwright session profiles are isolated to `./.playwright_session_<account_idx>`. This allows maintaining separate active cookies and local storage tokens for multiple users.

### TargetClosedError Guard
To prevent Playwright crash traces when closing browser pages, request interception calls are wrapped in exception handlers:
```python
async def handle_request(request):
    try:
        # Interception logic...
    except Exception:
        pass # Ignore target context or browser closed errors
```

---

## 2. Paced Parallel Batch Loops

The `run_open_window()` scheduler runs concurrent tasks in batches using `asyncio.gather`. At each interval, it snapshots the list of active account indexes and maps order requests:

```python
tasks = []
current_batch = list(active_accounts)
for idx in current_batch:
    label = f"acc#{idx+1}-req#{sent_count + 1}"
    tasks.append(send_order(session, order_spec, headers_list[idx], label))

results = await asyncio.gather(*tasks)
```

---

## 3. Testing Suite

### Running Unit Tests:
```bash
.venv/bin/python -m unittest discover -p "test_*.py"
```
`broker/auth.py` parses `.env` without overriding values already defined in `os.environ`, allowing tests under `tests/` to run completely offline with mocked sessions and tokens.
