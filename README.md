# EasyTrader High-Precision Trading Automation

A paced opening-window order submission tool for Mofid Brokerage's **EasyTrader (ایزی‌تریدر)** platform. It prepares authenticated sessions before the configured target and dispatches serially. Client timing does not determine broker eligibility or exchange queue position.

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
            alt EASYTRADER_USERNAME/PASSWORD set for account i
                Helper->>Browser: Launch headless Chromium, fill the login form
                Browser->>Broker: Submit login and load the dashboard
                alt Token covers the run horizon
                    Browser-->>Helper: Intercepts Bearer token i and LS cookies
                else Token too short, CAPTCHA, or login failed
                    Helper->>Helper: Fall back to interactive login
                end
            end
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
            Helper->>Helper: Saves Lightstreamer cookies to EASYTRADER_LS_COOKIE_i
            Helper->>Browser: Close browser
            Helper-->>Script: Return token i
        end
    end
    Script->>Script: Parse ORDERS_TO_PLACE from .env
    Script->>Script: Warm connections, then wait for target
    loop Until cutoff or stop condition
        Script->>Broker: POST one order
        Broker-->>Script: Verdict
        Script->>Script: Respect shared dispatch gap before next order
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
| `URL` | `https://api-mts.orbis.easytrader.ir/core/api/v2/order` | EasyTrader broker order endpoint. |
| `RAMP_START_TIME` | `08:44:57.500` | Preparation reference for token refresh and connection warm-up. Not a pre-target order trigger. |
| `TARGET_OPEN_TIME` | `08:45:00.000` | Earliest configured submission time. Does not guarantee the symbol is eligible. |
| `SAFE_RATE_PER_SEC` | `30` | Default requested tick rate. Cannot override serial submission or the run-wide 350 ms client dispatch floor. |
| `ORDER_CAP` | `8` | Maximum number of orders that must be accepted before stopping. |
| `MAX_CONSECUTIVE_REAL_FAILURES` | `5` | Circuit breaker to abort execution if the API returns repeated real errors. |
| `TAIL_MIN_SECONDS` | `1.0` | Window for starting submissions after the target. In-flight responses may arrive after it. |
| `TOKEN_MARGIN_SECONDS` | `120` | A saved token must stay valid until `TARGET_OPEN_TIME` + tail + this margin, otherwise it is replaced via browser login before the run. |
| `TOKEN_REFRESH_LEAD_SECONDS` | `300` | Tokens are re-checked this long before warm-up (time for an interactive re-login if one expired while waiting). The run aborts before sending if a token still can't cover it. |
| `SKIP_MISSED_SLOTS` | `1` | Skip missed scheduled ticks. Either setting still respects the minimum dispatch gap and cutoff. |
| `SEND_END_TIME` | _(empty)_ | Optional hard stop for new sends (`HH:MM:SS[.fff]`, same day as `TARGET_OPEN_TIME`, must be after it). Empty = only the tail window ends the run. |
| `MAX_SENDS` | `0` | Stop scheduling after this many send ticks. `0` = off. |
| `ACCOUNT_STAGGER_MS` | `0` | Extra lower bound for an account's start within a tick (zero-based index × value). `0` removes this bound, not shared pacing. |
| `CLOCK_SAMPLES` | `8` | Number of broker server-time queries sampled over a warm connection during preparation. |
| `CLOCK_MAX_SPREAD_MS` | `40.0` | Maximum acceptable offset spread (ms) across warm clock samples before falling back to NTP or issuing a warning. |
| `IN_FLIGHT_DRAIN_SECONDS` | `5.0` | Hard deadline for in-flight requests to complete when the cutoff is reached or a stop condition fires. |
| `LEAD_COMPENSATION` | `0` | Latency compensation for the first shot. `1` offsets the first slot by estimated one-way latency (`rtt/2 - LEAD_MARGIN_MS`). Default `0` (disabled). |
| `LEAD_MARGIN_MS` | `10.0` | Safety margin (ms) subtracted from one-way delay to avoid early arrival (broker rejection). |
| `LEAD_MAX_MS` | `60.0` | Upper limit (ms) on lead compensation. |
| `VOLUME_STEP` | `0` | Lower the quantity by this much each tick (floor 1, never above the order quantity) so repeated orders differ. **Untested against the broker.** `0` = off. |
| `VOLUME_STEP_RESET` | `0` | Return to full quantity every N ticks. `0` = never. |
| `NUM_ACCOUNTS` | `2` | Number of trading accounts to login and submit orders for. |
| `EASYTRADER_BEARER_TOKEN_1` | `Bearer ey...` | Auth token for Account 1 (automatically populated by helper). |
| `EASYTRADER_BEARER_TOKEN_2` | `Bearer ey...` | Auth token for Account 2 (automatically populated by helper). |
| `EASYTRADER_USERNAME` | `1234567890` | Username / national code for automated (headless) login. Account 1 also accepts `EASYTRADER_USERNAME_1`. |
| `EASYTRADER_PASSWORD` | `********` | Password for automated (headless) login. |
| `EASYTRADER_USERNAME_2` / `EASYTRADER_PASSWORD_2` | `1234567891` / `********` | Credentials for account 2 — and `_3`, `_4`, … for later accounts. An account uses **only** its own `_N` pair; it never inherits account 1's credentials. |
| `ORDERS_TO_PLACE` | `[{"symbol": "وبملت", "price": "max_limit", "quantity": 100000, "side": 0}]` | JSON array of target orders. Choose a fixed price or explicitly opt in to a daily limit. |

- **`symbol`**: The Persian ticker symbol (e.g. `"وبملت"` or `"بتیس"`). If specified, the script verifies the instrument and daily price band before submitting.
- **`side`**: `0` or `"buy"` for Buy orders, `1` or `"sell"` for Sell orders.
- **`price`**: Required fixed price in Rials, unless you explicitly select `"max_limit"` for a buy or `"min_limit"` for a sell. An out-of-band fixed price stops the run; it is never replaced with another price. The desktop price chips copy the displayed price into the order as a fixed limit.
- **`quantity`**: Quantity of shares.

*With `"symbolIsin"` and `"symbolName"` but no ticker, only fixed prices are supported and there is no TSETMC band check.*

---

## 3. Running the Scripts

### Syncing Local Clock (`tools/clock_check.py`)
Before running a live trading session, confirm that your local clock is highly synchronized with the broker's server.
Run:
```bash
.venv/bin/python -m tools.clock_check
```
This utility loads `URL` from `.env` and estimates your system's clock offset. Ideally, your clock offset should be within $\pm$50ms.

### Live Trading Run (`race_to_open`)
Run the race-to-open module 5–10 minutes before the market opens:
```bash
.venv/bin/python -m race_to_open
```

`--now` submits **live orders** after warm-up. It is not a dry run:
```bash
.venv/bin/python -m race_to_open --now
```

If an opening attempt has an uncertain outcome, the next run is blocked. Check the order history for every affected account at the broker before clearing the block. **Stop sending does not cancel orders already sent.**

```bash
.venv/bin/python -m race_to_open --reconcile
```

### Offline Log Calibration (`tools/analyze_logs.py`)
After a trading session, replay broker verdicts, summarize client timing, print per-run first send delta vs target open time and response arrival, and compare reclassified results against historical labels without printing broker payloads:
```bash
.venv/bin/python -m tools.analyze_logs
```

#### What happens during execution:
1. **Multi-User Token Check:** The script validates your existing Bearer tokens (`EASYTRADER_BEARER_TOKEN_1`, `EASYTRADER_BEARER_TOKEN_2`, etc.) based on `NUM_ACCOUNTS`.
2. **Sequential Browser Login Prompts:** For any accounts with missing or expired tokens, a headed Chromium browser window pops up using a distinct local user profile (e.g. `./.playwright_session_1`, `./.playwright_session_2`). Log in and enter OTP.
3. **Session Interception:** Once logged in, the script intercepts the token, saves it to `.env` under the correct index, closes the browser, and proceeds to check the next account.
4. **Prepare:** Connections warm up with a bounded read-only request. When `AUTO_CLOCK_SYNC` is active, multiple samples of broker server-time are collected over the warm connection to establish a tight offset and RTT error bound.
5. **Dispatch:** Non-blocking monotonic pacing. Starts are at least 350 ms apart across accounts in this process (`MIN_DISPATCH_GAP_SECONDS`). Subsequent slot dispatches are not blocked by slow in-flight responses, while in-flight requests count strictly against `ORDER_CAP`. Optional `LEAD_COMPENSATION=1` offsets the first send by measured one-way latency.
6. **Stop:** Each account has an acceptance cap and failure limit. An interval or hours rejection stops the run. A transport failure or ambiguous verdict stops submissions, drains in-flight work with a hard deadline (`IN_FLIGHT_DRAIN_SECONDS`), and requires checking order status at the broker before running again.
7. **Logging:** Detailed JSON logs with per-attempt send mono offsets and server timestamps are written to `logs/run-YYYY-MM-DD.jsonl`.
 
---

## Desktop UI

Instead of editing `.env` and running the script from a terminal, you can use the PyQt6 desktop app:

```bash
.venv/bin/python -m gui.main
```

It reads/writes the same `.env` file the CLI script uses, manages per-account login, and launches/monitors runs.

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

### Features & Safety Controls
- **Dry-run by default:** New state starts in Dry-run. While the worker runs, its mode is shown and cannot be changed. Stop first, switch modes, then re-arm trade watches with fresh confirmation.
- **Alarm vs Trade actions:** Watches can be configured as pure `alarm` (sound and desktop notification) or automated `sell` / `buy`.
- **Three-tier market data feed:**
  1. EasyTrader Lightstreamer push stream (`https://ls.easytrader.ir/`)
  2. EasyTrader REST market sheet (`/ms/api/MarketSheet/all/{isin}`)
  3. Public TSETMC polling fallback (`https://cdn.tsetmc.com/api/BestLimits/{insCode}`)
- **Price limits & Sizing:** Exchange price limits define the queue. Expired limits cannot trigger a trade, even if order-book updates still arrive. Order price takes the tighter of exchange and broker limits. Chunk sizes are clamped to the broker's per-order maximum.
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
broker/         Shared EasyTrader auth, NTP/HTTP clock sync, order payloads/classifier, TSETMC lookup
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

## 2. Opening-window scheduler

`run_open_window()` maps the target and cutoff onto a monotonic clock. It checks admission immediately before each dispatch, waits for the response, and counts only explicit broker acknowledgements. Use one opening runner at a time; this gap is not coordinated across separate processes or Queue Watch.

---

## 3. Testing Suite

### Running Unit Tests:
```bash
.venv/bin/python -m unittest discover -p "test_*.py"
```
`broker/auth.py` parses `.env` without overriding values already defined in `os.environ`, allowing tests under `tests/` to run completely offline with mocked sessions and tokens.

### Simulated broker

Run the real transport and scheduler against an ephemeral loopback server, without login or `.env`:

```bash
.venv/bin/python -m unittest tests.integration_simulated_broker
```

Start a standalone simulation for manual testing:

```bash
.venv/bin/python -m tools.simulated_broker --port 8008 --session-after 5 --open-after 15
```

From a second terminal, submit a fake order:

```bash
curl --noproxy '*' http://127.0.0.1:8008/core/api/v2/order \
  -H 'Content-Type: application/json' \
  -d '{"order":{"symbolIsin":"SIM","quantity":1,"price":100}}'
```

The simulator binds only to `127.0.0.1`, uses no credentials, and does not forward requests. It models a global 300 ms interval before hours, symbol-state, and price checks; allowed prices are 90–110. Those are simulation choices, not verified OMS rules. `GET /health` and `HEAD` on the order path do not consume an order slot. Use `--min-gap-ms` to change the model, not the production dispatch floor.
