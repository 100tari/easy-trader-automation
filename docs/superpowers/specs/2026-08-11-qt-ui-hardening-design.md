# PyQt6 UI Hardening & Professional Features — Design Spec

Date: 2026-08-11

## Problem

The first PyQt6 UI pass (`docs/superpowers/specs/2026-08-10-qt-ui-design.md`)
shipped working core panels, but review of the as-built code (which grew
beyond the original plan, particularly `gui/panels/orders_panel.py`) found
a real crash bug and identified gaps against "professional" daily-use
quality:

- **Crash bug (confirmed, reproduced):** `SymbolResolverThread` instances
  do blocking network I/O (`requests.get`) and cannot be reliably
  cancelled. `closeEvent()`/app exit gives each thread 150ms via
  `requestInterruption()+quit()+wait(150)`, but the blocking call inside
  never checks the interruption flag, so a thread can still be running
  when Qt destroys it — `QThread: Destroyed while thread is still
  running` — verified to segfault/core-dump the process.
- **Load bug (confirmed):** an order loaded with `symbolIsin`/`symbolName`
  but no `symbol` key gets its ISIN copied into the Symbol field and fed
  into the resolver as if it were a ticker, both displaying wrong data and
  triggering the crash-prone path above on ordinary startup (this is
  exactly what `.env.example`'s default order does).
- **Reliability gap:** the TSE fallback lookup hits a legacy HTTP (not
  HTTPS) endpoint with no timeout override and no way to disable it,
  risking multi-second UI-adjacent stalls on flaky networks — the exact
  condition likely right before market open.
- **Feature gaps for daily professional use:** no way to save/switch
  between different days' order sets (currently one live `.env`), no
  in-app way to review past runs' outcomes (requires `analyze_logs.py`/
  grepping `logs/*.jsonl` from a terminal), and the visual styling is a
  first draft rather than a deliberate pass.

## Goal

Harden the existing PyQt6 app (fix the crash and load bug) and add three
scoped features — profiles, run history, and a real visual pass — without
restructuring the app's overall architecture, which is otherwise sound.

Out of scope (explicitly deferred, YAGNI): full MVVM/central-state
rewrite, headless core/CLI-GUI code sharing, per-profile account
selection, full `analyze_logs.py` calibration-number integration in the
UI, a pre-launch confirm/review screen (still explicitly rejected per the
original design's brainstorming).

## 1. Threading fix

**File:** `gui/tse_pool.py` (new), `gui/panels/orders_panel.py` (modified)

Replace the current per-row `SymbolResolverThread(QThread)` with a bounded
worker pool:

- `gui/tse_pool.py` exposes a module-level `POOL = QThreadPool()` with
  `POOL.setMaxThreadCount(3)` — caps concurrent TSE lookups regardless of
  how many rows are being edited at once.
- `SymbolResolveTask(QRunnable)` wraps the existing `resolve_tse_ticker()`
  call. It's constructed with a `threading.Event` cancel flag. Between the
  two attempts inside `resolve_tse_ticker` (the `pytse_client.Ticker` call,
  then the TSETMC HTTP fallback loop), the task checks
  `cancel_event.is_set()` and returns early if set. This bounds the
  worst-case blocking time per task to *one* blocking network call
  (≤4s), not two (≤8s) as today, and — combined with the pool cap — bounds
  total in-flight blocking work to 3 concurrent ≤4s calls at any moment.
- `OrdersPanel` keeps a `dict[row_id, threading.Event]` of cancel flags
  instead of `dict[row_id, QThread]`. Cancelling a row (row removed,
  symbol edited again, panel closing) sets its `Event`; the task checks it
  next time it looks, and if already mid-network-call, finishes that one
  call (≤4s) and then exits instead of proceeding to the fallback.
- Shutdown (`MainWindow.closeEvent`): set every pending cancel `Event`,
  then call `QThreadPool.globalInstance().waitForDone(msecs=5000)` — a
  real bounded wait for pool tasks to finish or hit their own cancel
  check, replacing the current unsafe 150ms-per-thread pattern. If tasks
  are still running after 5s (pathological — network fully hung), the
  wait simply returns and the process exits; Qt's `QRunnable` tasks (unlike
  the current raw `QThread`) don't have the same "destroyed while running"
  failure mode because the pool, not a Python-held `QThread` object, owns
  their lifetime.

Consumes: existing `resolve_tse_ticker()` (from `gui/panels/orders_panel.py`,
unchanged). Produces: `gui.tse_pool.POOL`, `gui.tse_pool.SymbolResolveTask`.

## 2. Load bug fix

**File:** `gui/panels/orders_panel.py`

In `_add_row`, remove the `if not symbol_val and isin_val: symbol_val =
isin_val` fallback that feeds the ISIN into the Symbol field. Instead: if
there's no `symbol` key, leave the Symbol field blank (the ISIN and Name
fields still populate from `symbolIsin`/`symbolName` directly, so no
information is lost) and do NOT trigger a resolver task on load in that
case — resolution only ever runs from a user-typed/changed Symbol field.

## 3. TSE fallback hardening

**File:** `gui/panels/orders_panel.py`

Change `resolve_tse_ticker`'s hardcoded `http://old.tsetmc.com/...` URL to
`https://` if the endpoint accepts TLS (verify at implementation time by
curling it; if it genuinely only serves plain HTTP, keep HTTP with an
inline comment stating that was verified, not assumed). No new
configurability is added for the endpoint/timeout — this is a hardening
fix, not a new feature, and no requirement for runtime endpoint overrides
has been raised.

## 4. Profiles

**Files:** `gui/profiles.py` (new), `gui/main_window.py` (modified —
adds a profile selector above the orders panel)

A profile is a JSON file at `profiles/<name>.json`:

```json
{
  "orders": [ ... same shape as OrdersPanel.get_orders() output ... ],
  "timing": { ... same shape as RunPanel.get_timing_config() output ... }
}
```

`gui/profiles.py`:
- `list_profiles(dir="profiles") -> list[str]` — profile names (filenames
  without `.json`), sorted.
- `load_profile(name, dir="profiles") -> dict` — reads and parses one
  profile file; raises `FileNotFoundError` if missing (caller's problem —
  the combo box only ever offers names from `list_profiles`).
- `save_profile(name, orders, timing, dir="profiles") -> None` — writes
  `{"orders": orders, "timing": timing}`, creating the directory if
  needed.
- `delete_profile(name, dir="profiles") -> None` — removes the file;
  no-op if already missing.

`profiles/` is added to `.gitignore` (order data is operational, not
code, same treatment as `.env`/`logs/`).

`MainWindow` gets a `QComboBox` (profile selector) + "Save", "Save As",
"Delete" buttons in a new row above the orders panel. Selecting a profile
calls `orders_panel` / `run_panel` setters (new: `OrdersPanel.set_orders(orders:
list) -> None`, `RunPanel.set_timing_config(timing: dict) -> None` — both
just clear-and-repopulate using the existing row/field-population code
already in `__init__`, refactored into these reusable methods) to load its
contents. "Save" writes to the currently-selected profile name; "Save As"
prompts for a new name (`QInputDialog.getText`). The last-loaded profile
name is written to `.env` as `LAST_PROFILE` on selection, and read back on
startup to auto-load it (falls back to whatever `ORDERS_TO_PLACE`/timing
are already in `.env` if `LAST_PROFILE` is unset or its file is missing —
matches today's behavior for a fresh install).

Accounts are explicitly NOT part of a profile — `AccountsPanel` continues
to read `NUM_ACCOUNTS`/tokens from `.env` only, unaffected by profile
switching.

## 5. Run history

**Files:** `gui/log_parsing.py` (new — extracted shared logic),
`gui/run_history.py` (new — `RunHistoryDialog`), `gui/panels/run_panel.py`
(modified — adds a "History" button), `gui/panels/run_panel.py`'s existing
inline label-parsing regex and per-account counting logic move into
`gui/log_parsing.py` so both the live run panel and the history dialog use
one implementation.

`gui/log_parsing.py`:
- `LABEL_RE` (moved from `run_panel.py`, unchanged).
- `parse_jsonl_file(path: str) -> dict` — reads one `logs/run-*.jsonl`
  file, returns `{"run_meta": dict | None, "accounts": {idx:
  {"sent": int, "accepted": int}}}` by replaying every line through the
  same classification/label logic `RunPanel._on_attempt`/`_on_run_meta`
  already use (those methods are refactored to call this parser's
  line-level helper instead of duplicating the regex/counting inline).

`gui/run_history.py`: `RunHistoryDialog(QDialog)` — on open, globs
`logs/run-*.jsonl` sorted newest-first, calls `parse_jsonl_file` on each,
and lists them in a read-only table (Date | Ramp time | Target time |
per-account sent/accepted | Order cap). No live polling, no filtering/
search in this pass — opened on demand from a "History" button added to
`RunPanel`.

## 6. Visual polish

**File:** `gui/theme.qss` (modified), minor layout constant changes in
each panel file (margins/spacing only, no structural changes)

- Introduce one spacing constant used consistently: 8px between form rows
  and section blocks, 4px within a tight group (e.g. a button row) —
  replacing today's ad-hoc `setContentsMargins(4, 4, 4, 4)` /
  `(1, 1, 1, 1)` / no-margin mix across files.
- Add a single accent color variable (used already informally as
  `#4a6156`/`#5a7a68` in `theme.qss`/`buy_sell_switch.py` — consolidate to
  one value, e.g. `#4a6156`) applied to: focused input borders (already
  present), the profile selector's border, and a new primary-button style
  (`QPushButton[role="primary"]`) applied to the Run button so it reads as
  the primary action instead of looking identical to "Add Order" or
  "Save".
- Section headers ("Accounts", "Orders", "Run") restyled from plain
  `QLabel` to a small-caps, letter-spaced label with a 1px bottom border
  (QSS: `font-size: 11px; font-weight: 600; letter-spacing: 1px;
  text-transform: uppercase; border-bottom: 1px solid #dcdcdc; padding-bottom:
  4px;` applied via a `role="section-header"` property) — a standard
  "product" detail distinguishing panel sections from arbitrary body text.

No new visual *concepts* are introduced (no new color meanings, no
iconography system) — this is a consistency and weight pass on what
already exists, per the original design's "light minimal utility, not
generic AI-form" direction.

## 7. Testing

- `gui/profiles.py`: `test_profiles.py` — `unittest`, no Qt dependency,
  same tempdir pattern as `test_config_io.py`. Covers: list/save/load/
  delete round trip, missing-profile-directory handling, overwrite on
  Save.
- `gui/log_parsing.py`: `test_log_parsing.py` — `unittest`, feeds
  synthetic JSONL content (temp file) through `parse_jsonl_file`, asserts
  correct per-account counts and `run_meta` extraction, including a file
  with no `run_meta` line (older logs) and malformed lines (must be
  skipped, not raise).
- Threading fix, profile UI, history dialog, visual changes: manual
  verification (matches the original spec's stance that GUI widget tests
  are low ROI for a single-operator internal tool). The manual
  verification steps explicitly include: **open the app with an order row
  mid-symbol-resolution and close the window immediately — must not
  crash** (the confirmed repro for the bug this spec fixes), plus save/
  load/delete a profile, and open run history with at least one existing
  `logs/run-*.jsonl` file present.
