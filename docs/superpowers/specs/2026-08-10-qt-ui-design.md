# PyQt6 Desktop UI — Design Spec

Date: 2026-08-10

## Problem

`4-concurrent-test.py` is fully configured today by hand-editing `.env`:
JSON order arrays, ISO times, rate/cap numbers, account count. This is the
single biggest daily-use pain point for the end-user (a trader running this
before market open) — no validation, easy to typo a price/quantity/time
right before firing real orders, no live visibility once a run starts
beyond raw console output, and per-account login/token status is opaque
(Playwright browser popups with no UI feedback on which accounts still
need login).

## Goal

A minimal PyQt6 desktop app that replaces terminal usage for daily
operation: edit config safely, manage per-account login, launch a run, and
watch it live — without touching the existing trading/auth logic in
`4-concurrent-test.py` / `auth_helper.py`.

Out of scope: reimplementing the race-to-open logic in the GUI process,
order cancellation UI (no cancel endpoint exists yet — see
`handle_overfill()`), multi-user/onboarding flows, automated GUI tests.

## Layout

Single `QMainWindow`, three panels, always visible — no tabs, no wizard.
This is a daily-use precision tool for one operator; everything needed to
decide "does this look right, launch" must be on screen at once, not
behind navigation, especially seconds before market open.

```
+----------------+------------------------------+------------------------+
|  Accounts      |  Orders                       |  Run                    |
|  (left)        |  (center)                     |  (right)                |
+----------------+------------------------------+------------------------+
| ● Acct #1      | Symbol | ISIN | Name | Price  | Ramp: 08:44:57.500      |
|   valid 11:20  |  ...editable rows...          | Target: 08:45:00.000    |
|ه [Log in]      | [+ row] [- row]                | Rate/Cap/Breaker fields |
| ● Acct #2      |                               | [ Run ]                 |
|   needs login  |                               | Countdown / counters    |
|   [Log in]     |                               | per-account accept/fail |
| ...            |                               | Log tail (scroll)       |
+----------------+------------------------------+------------------------+
```

## Architecture

New `gui/` package alongside the existing script. Trading/auth logic is
NOT reimplemented in the GUI process — it's invoked (subprocess / existing
async functions on a worker thread), so a GUI bug can't touch order-firing
code.

```
gui/
  main.py              # QApplication entrypoint
  main_window.py        # 3-panel QMainWindow, wires panels together
  panels/
    accounts_panel.py   # left: account list + status, triggers auth_helper login
    orders_panel.py      # center: QTableWidget for orders, symbol resolve
    run_panel.py          # right: timing config, Run button, live counters, log tail
  config_io.py           # read/write .env safely (preserve unknown keys/comments)
  runner.py               # QThread/subprocess wrapper around 4-concurrent-test.py
theme.qss                 # light, minimal stylesheet
```

MVC-ish split: panels are view + Qt signals only, no business logic.
`config_io.py` and `runner.py` hold all logic and have no Qt dependency
where possible (testable with plain `pytest`).

## Data flow

1. **Load**: `config_io.load()` reads `.env` → populates accounts panel
   (`NUM_ACCOUNTS` rows) and orders panel (`ORDERS_TO_PLACE` JSON → table
   rows).
2. **Edit**: all field edits are in-memory only. **Save** writes back to
   `.env` via `config_io.save()`, rewriting only known keys — same
   preserve-unknown-lines approach `auth_helper.save_token_to_env` already
   uses, so comments/unrelated keys survive.
3. **Login**: per-account "Log in" button runs `auth_helper.get_valid_token(i)`
   on a worker thread (Playwright cannot run on the Qt event-loop thread).
   Status dot flips green on success, red with tooltip reason on
   timeout/failure. One account's failure never blocks others.
4. **Symbol resolve**: orders table's Symbol field resolves via
   `pytse_client` on blur/tab-out (same logic as `resolve_orders()`),
   filling ISIN + Name inline — catches bad symbols before Run, not after.
5. **Run**: Run button first triggers Save, then spawns
   `4-concurrent-test.py` as a subprocess. Stdout streams into the log
   pane; a `QTimer` separately tails `logs/run-<date>.jsonl` (the script's
   existing structured log) to drive the countdown and per-account
   `sent/accepted/cap` counters — the JSONL is the source of truth, not
   parsed stdout text.

## Components

- **Accounts panel**: `Account #N | ● status | valid-until | [Log in]`.
  Status computed via `auth_helper.is_token_valid` / `get_token_expiry` on
  load and refreshed on demand (not polled). Scrollable list, since 3+
  accounts is the common case.
- **Orders panel**: editable `QTableWidget` — Symbol / ISIN (auto) / Name
  (auto) / Price / Qty / Side. Add/remove row buttons. Invalid/empty rows
  block Save with an inline red hint on the row, not a modal popup.
- **Run panel**: Ramp/Target time, Rate/Cap/Failure-breaker fields
  (defaults sourced from `.env.example`), Run button, live countdown once
  armed, per-account counter row fed from the JSONL tail, and a scrollable
  raw log view for console-level detail.

No separate confirm/review screen before launch — the config screen itself
is the review; Run fires directly (per explicit user decision).

## Visual style

Light minimal utility, not a dark trading-terminal or generic AI-form
look: near-white background, one neutral accent (muted slate/forest, not
a blue gradient), system sans font, generous spacing, right-aligned
monospace for numeric fields, red/green reserved exclusively for
accept/fail state. Flat — no card shadows, no gradients, no
rounded-everything. Implemented as a single `theme.qss` following the
`pyqt6-ui-development-rules` skill's QSS theming guidance.

## Error handling

- Malformed `.env` on load → inline warning banner, falls back to
  defaults, does not crash.
- Playwright login timeout/failure → red status dot + tooltip reason,
  other accounts unaffected.
- Subprocess crash mid-run → surfaced prominently in the run panel, not
  buried in the log pane.

## Testing

- `config_io` round-trip: write → read → same values, plain `pytest`
  (no Qt dependency).
- GUI itself: manual smoke test only. `pytest-qt` / automated widget tests
  are skipped as poor ROI for a single-operator internal tool (YAGNI)
  unless requirements change.

## Dependencies

Adds `PyQt6` to the project. No existing dependency manifest exists yet
(noted separately, out of scope for this spec) — `PyQt6` should be added
wherever the project's install instructions in `README.md` are updated.
