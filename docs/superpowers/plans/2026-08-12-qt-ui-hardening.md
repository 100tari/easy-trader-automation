# PyQt6 UI Hardening & Professional Features Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Fix the confirmed crash bug and ISIN/symbol load bug in the PyQt6 UI's TSE symbol resolution, then add profiles, run history, and a visual consistency pass, per `docs/superpowers/specs/2026-08-11-qt-ui-hardening-design.md`.

**Architecture:** Replace the per-row `QThread`-per-lookup pattern with a bounded `QThreadPool` + cooperative cancellation in `gui/panels/orders_panel.py`. Add two new pure-logic modules (`gui/profiles.py`, `gui/log_parsing.py`) with `unittest` coverage, wired into the existing panels. Add one new dialog (`gui/run_history.py`). Visual changes are QSS/spacing only — no structural widget changes.

**Tech Stack:** Python 3.13, PyQt6, `unittest` (matches `test_config_io.py`'s existing pattern — repo-root flat test files, no `tests/` subdirectory).

## Global Constraints

- Do not restructure the app's overall 3-panel architecture — this is hardening + scoped features, not a rewrite (spec: "Goal").
- No pre-launch confirm/review screen — stays explicitly out of scope (spec: "Goal", carried over from the original design's brainstorming decision).
- `profiles/` directory is operational data, not code — gitignored like `.env`/`logs/` (spec: "4. Profiles").
- Accounts/tokens are never part of a profile — `AccountsPanel` keeps reading `NUM_ACCOUNTS`/tokens from `.env` only (spec: "4. Profiles").
- New pure-logic modules (`gui/profiles.py`, `gui/log_parsing.py`) get `unittest` coverage; GUI/dialog/threading changes get manual verification only, per the original design spec's stance that GUI widget tests are low ROI here (spec: "7. Testing").
- The manual verification for the threading fix MUST include: open the app with an order row mid-symbol-resolution and close the window immediately — must not crash (spec: "7. Testing", the confirmed repro).

---

## File Structure

```
gui/
  tse_pool.py             # NEW: bounded QThreadPool + SymbolResolveTask
  panels/
    orders_panel.py         # MODIFIED: use tse_pool instead of SymbolResolverThread; fix ISIN load bug; HTTPS fallback; add set_orders()
    run_panel.py              # MODIFIED: add set_timing_config(); extract label/count logic into log_parsing.py; add History button
  profiles.py                  # NEW: profile JSON read/write/list/delete (no Qt dependency)
  log_parsing.py                 # NEW: shared JSONL parsing (no Qt dependency)
  run_history.py                   # NEW: RunHistoryDialog
  main_window.py                     # MODIFIED: add profile selector row, wire History button
  theme.qss                           # MODIFIED: spacing constants, accent consolidation, primary button, section headers
test_profiles.py                       # NEW
test_log_parsing.py                     # NEW
.gitignore                               # MODIFIED: add profiles/
```

---

### Task 1: Fix crash bug, ISIN load bug, and TSE fallback URL scheme

**Files:**
- Create: `gui/tse_pool.py`
- Modify: `gui/panels/orders_panel.py`

**Interfaces:**
- Produces: `gui.tse_pool.POOL` — module-level `QThreadPool` with `setMaxThreadCount(3)`.
- Produces: `gui.tse_pool.SymbolResolveTask(QRunnable)` — `__init__(self, row_id: int, symbol: str, cancel_event: threading.Event, on_resolved: Callable[[int, str, dict], None], on_failed: Callable[[int, str, str], None])`. Runs `resolve_tse_ticker` internally (imported from `gui.panels.orders_panel`), checking `cancel_event.is_set()` between the `pytse_client` attempt and the HTTP fallback loop; calls `on_resolved`/`on_failed` via `QMetaObject.invokeMethod`-safe signal emission (see Step 3 — uses a small `QObject` signal-emitter wrapper since `QRunnable` itself has no signals).
- Consumes/Modifies: `OrdersPanel._active_resolvers` changes type from `dict[int, SymbolResolverThread]` to `dict[int, threading.Event]`.

This is one task because all three fixes touch the same resolution path in `orders_panel.py` and share one manual verification (opening with the default `.env.example` order and closing immediately must not crash — this exercises the load-bug fix, the threading fix, and confirms no regression from the URL change together).

- [ ] **Step 1: Verify whether the TSE fallback endpoint supports HTTPS**

Run: `curl -sv --max-time 8 "https://old.tsetmc.com/tsev2/data/search.aspx?skey=test" -o /dev/null -w "HTTP_CODE:%{http_code}\n"`

- If this prints `HTTP_CODE:200` (or any 2xx/3xx — a real HTTP response, not a timeout/connection error), the endpoint supports HTTPS: use `https://` in Step 4 below.
- If it times out or fails to connect within 8s, the endpoint does not reliably support HTTPS from this network: keep `http://` in Step 4, and add the comment shown in Step 4 documenting that this was tested and failed, not left as `http://` by default.

- [ ] **Step 2: Create `gui/tse_pool.py`**

```python
import threading
from typing import Callable

from PyQt6.QtCore import QObject, QRunnable, QThreadPool, pyqtSignal

POOL = QThreadPool()
POOL.setMaxThreadCount(3)


class _ResolveSignals(QObject):
    resolved = pyqtSignal(int, str, dict)
    failed = pyqtSignal(int, str, str)


class SymbolResolveTask(QRunnable):
    """Bounded, cooperatively-cancellable TSE symbol resolution task.

    Runs on gui.tse_pool.POOL (max 3 concurrent) instead of a raw QThread
    per lookup. Checks `cancel_event` between the pytse_client attempt and
    the HTTP fallback loop inside resolve_tse_ticker, so a cancelled task
    never starts a second blocking network call -- worst-case blocking
    time per task is bounded to one call (~4s), not two (~8s).
    """

    def __init__(self, row_id: int, symbol: str, cancel_event: threading.Event,
                 on_resolved: Callable[[int, str, dict], None],
                 on_failed: Callable[[int, str, str], None]):
        super().__init__()
        self.row_id = row_id
        self.symbol = symbol
        self.cancel_event = cancel_event
        self.signals = _ResolveSignals()
        self.signals.resolved.connect(on_resolved)
        self.signals.failed.connect(on_failed)

    def run(self) -> None:
        from gui.panels.orders_panel import resolve_tse_ticker_cancellable

        if self.cancel_event.is_set():
            return
        try:
            res = resolve_tse_ticker_cancellable(self.symbol, self.cancel_event)
        except Exception as e:
            if not self.cancel_event.is_set():
                self.signals.failed.emit(self.row_id, self.symbol, str(e))
            return
        if self.cancel_event.is_set():
            return
        if res is not None:
            self.signals.resolved.emit(self.row_id, self.symbol, res)
        else:
            self.signals.failed.emit(self.row_id, self.symbol, "Not in TSE index")
```

- [ ] **Step 3: Split `resolve_tse_ticker` into a cancel-aware version in `gui/panels/orders_panel.py`**

Read the current `resolve_tse_ticker` function (lines 22-99 of `gui/panels/orders_panel.py`). Rename it to `resolve_tse_ticker_cancellable(symbol: str, cancel_event) -> dict | None` and add a cancellation check between the two attempts. Replace the existing function with:

```python
def resolve_tse_ticker_cancellable(symbol: str, cancel_event=None) -> dict | None:
    """
    Robustly resolves ticker metadata (ISIN, title, daily min/max limits)
    using pytse_client with an online TSETMC search fallback for all stocks/funds (including بتیس).

    If cancel_event is set (checked once, between the pytse_client attempt
    and the HTTP fallback loop below), returns None early without starting
    the second blocking network call.
    """
    sym = normalize_symbol(symbol)
    if not sym:
        return None

    # 1. Try pytse_client Ticker directly
    try:
        import pytse_client as tse
        t = tse.Ticker(sym)
        isin = getattr(t, "instrument_id", "") or ""
        title = getattr(t, "title", "") or sym
        sta_min = getattr(t, "sta_min", None)
        sta_max = getattr(t, "sta_max", None)
        yesterday = getattr(t, "yesterday_price", None)
        last_p = getattr(t, "last_price", None)
        if isin or title:
            return {
                "symbol": sym,
                "symbolIsin": isin,
                "symbolName": title,
                "sta_min": float(sta_min) if sta_min is not None and sta_min > 0 else None,
                "sta_max": float(sta_max) if sta_max is not None and sta_max > 0 else None,
                "yesterday_price": float(yesterday) if yesterday is not None else None,
                "last_price": float(last_p) if last_p is not None else None,
            }
    except Exception:
        pass

    if cancel_event is not None and cancel_event.is_set():
        return None

    # 2. Try online TSETMC search fallback for funds, new listings, or alternate spellings
    for q in [sym, sym.replace("ی", "ي").replace("ک", "ك")]:
        try:
            url = f"https://old.tsetmc.com/tsev2/data/search.aspx?skey={q}"
            resp = requests.get(url, headers={"User-Agent": "Mozilla/5.0"}, timeout=4)
            if resp.status_code == 200 and resp.text:
                for item in resp.text.strip().split(";"):
                    if not item:
                        continue
                    tokens = item.split(",")
                    if len(tokens) >= 3:
                        inscode = tokens[2]
                        matched_sym = tokens[0].replace("ي", "ی").replace("ك", "ک").strip()
                        matched_title = tokens[1].replace("ي", "ی").replace("ك", "ک").strip()
                        matched_isin = tokens[3] if len(tokens) > 3 else ""

                        try:
                            import pytse_client as tse
                            t = tse.Ticker("", index=inscode)
                            sta_min = getattr(t, "sta_min", None)
                            sta_max = getattr(t, "sta_max", None)
                            yesterday = getattr(t, "yesterday_price", None)
                            last_p = getattr(t, "last_price", None)
                            isin = getattr(t, "instrument_id", "") or matched_isin
                            title = getattr(t, "title", "") or matched_title
                        except Exception:
                            sta_min = None
                            sta_max = None
                            yesterday = None
                            last_p = None
                            isin = matched_isin
                            title = matched_title

                        return {
                            "symbol": matched_sym or sym,
                            "symbolIsin": isin,
                            "symbolName": title,
                            "sta_min": float(sta_min) if sta_min is not None and sta_min > 0 else None,
                            "sta_max": float(sta_max) if sta_max is not None and sta_max > 0 else None,
                            "yesterday_price": float(yesterday) if yesterday is not None else None,
                            "last_price": float(last_p) if last_p is not None else None,
                        }
        except Exception:
            pass

    return None


def resolve_tse_ticker(symbol: str) -> dict | None:
    """Backward-compatible non-cancellable wrapper, used by CLI-side callers if any."""
    return resolve_tse_ticker_cancellable(symbol, cancel_event=None)
```

Use the `https://` or `http://` URL determined in Step 1 in the `url = f"..."` line above.

- [ ] **Step 4: Replace `SymbolResolverThread` usage with the thread pool**

In `gui/panels/orders_panel.py`, delete the `SymbolResolverThread` class (the block starting `class SymbolResolverThread(QThread):` through its `run` method — currently lines 102-121). Add this import near the top of the file (alongside the existing `from gui.widgets.price_widget import PriceWidget` line):

```python
import threading

from gui.tse_pool import POOL, SymbolResolveTask
```

In `OrdersPanel.__init__`, change:

```python
self._active_resolvers: dict[int, SymbolResolverThread] = {}
```

to:

```python
self._active_resolvers: dict[int, threading.Event] = {}
```

Replace `_trigger_symbol_resolution_for_input`'s body from `if row_id in self._active_resolvers:` through the end (the `worker = SymbolResolverThread(...)` block) with:

```python
        if row_id in self._active_resolvers:
            self._cancel_resolver_for_row(row_id)

        name_w = self.table.cellWidget(row, 1)
        if isinstance(name_w, QLineEdit) and not name_w.text().strip():
            name_w.setPlaceholderText("Resolving TSE...")

        cancel_event = threading.Event()
        self._active_resolvers[row_id] = cancel_event
        task = SymbolResolveTask(
            row_id, symbol, cancel_event,
            on_resolved=self._on_symbol_resolved,
            on_failed=self._on_symbol_failed,
        )
        POOL.start(task)
```

Replace `_cancel_resolver_for_row`'s body with:

```python
    def _cancel_resolver_for_row(self, row_id: int) -> None:
        if row_id in self._active_resolvers:
            self._active_resolvers.pop(row_id).set()
```

In `_on_symbol_resolved` and `_on_symbol_failed`, the existing `self._active_resolvers.pop(row_id, None)` lines stay as-is (popping a `threading.Event` now instead of a `QThread` — no other change needed there since neither method calls thread-specific methods on the popped value).

- [ ] **Step 5: Fix the ISIN-as-symbol load bug in `_add_row`**

In `_add_row`, delete these two lines:

```python
        if not symbol_val and isin_val:
            symbol_val = isin_val
```

This means `sym_input` is constructed with an empty string when only `symbolIsin`/`symbolName` are present (no `symbol` key) — the ISIN and Name QLineEdits still populate from `isin_val`/`name_val` directly a few lines below, unaffected. At the bottom of `_add_row`, the existing:

```python
        # If symbol is present initially, trigger background lookup
        if symbol_val:
            self._trigger_symbol_resolution_for_input(sym_input)
```

now correctly only fires when there's a real typed/stored `symbol`, not an ISIN.

- [ ] **Step 6: Update `closeEvent` to use the bounded pool wait**

In `gui/panels/orders_panel.py`'s `closeEvent`, replace:

```python
    def closeEvent(self, event) -> None:
        for worker in list(self._active_resolvers.values()):
            if worker.isRunning():
                worker.requestInterruption()
                worker.quit()
                worker.wait(150)
        super().closeEvent(event)
```

with:

```python
    def closeEvent(self, event) -> None:
        for cancel_event in list(self._active_resolvers.values()):
            cancel_event.set()
        from gui.tse_pool import POOL
        POOL.waitForDone(msecs=5000)
        super().closeEvent(event)
```

In `gui/main_window.py`'s `closeEvent`, the block that reaches into `self.orders_panel._active_resolvers` and calls `.isRunning()`/`.requestInterruption()`/`.quit()`/`.wait(150)` on each value is no longer valid (those are `threading.Event` objects now, not `QThread`s). Replace that whole `if hasattr(self, "orders_panel")...` block with:

```python
        if hasattr(self, "orders_panel"):
            self.orders_panel.closeEvent(event)
```

(This delegates to the fixed `OrdersPanel.closeEvent` above instead of duplicating the wait logic.)

- [ ] **Step 7: Manual verification — the crash repro must no longer crash**

Run:

```bash
QT_QPA_PLATFORM=offscreen timeout 10 .venv/bin/python -c "
import sys
from PyQt6.QtWidgets import QApplication
from gui.main_window import MainWindow
app = QApplication(sys.argv)
w = MainWindow(env_path='.env.example')
w.show()
print('accounts:', len(w.accounts_panel.rows))
print('orders rows:', w.orders_panel.table.rowCount())
print('SMOKE_OK')
"
echo "EXIT: $?"
```

Expected: prints `accounts: 1`, `orders rows: 1`, `SMOKE_OK`, and `EXIT: 0` — no `QThread: Destroyed while thread is still running`, no core dump. (This confirms the load-bug fix too: since `.env.example`'s order has no `symbol` key, no resolver task is triggered at all on this load, so there's nothing in flight to race against exit — the strongest form of the fix.)

Also manually run `.venv/bin/python -m gui.main`, type a real TSE symbol (e.g. `شستا`) into a new order row's Symbol cell, and close the window within 1-2 seconds (while "Resolving TSE..." is still showing) — must not crash, confirming the pool-cancellation path itself (not just the load-bug path) is safe.

- [ ] **Step 8: Commit**

```bash
git add gui/tse_pool.py gui/panels/orders_panel.py gui/main_window.py
git commit -m "fix: replace uncancellable TSE resolver QThreads with bounded pool

Fixes a confirmed crash (QThread destroyed while running -> core dump)
when the app closes while a symbol lookup is in flight, plus a load bug
that fed an order's ISIN into the resolver as if it were a ticker symbol."
```

---

### Task 2: `gui/profiles.py` — profile persistence

**Files:**
- Create: `gui/profiles.py`
- Test: `test_profiles.py`
- Modify: `.gitignore`

**Interfaces:**
- Consumes: nothing (pure logic, no Qt).
- Produces: `list_profiles(dir: str = "profiles") -> list[str]`, `load_profile(name: str, dir: str = "profiles") -> dict` (returns `{"orders": list, "timing": dict}`, raises `FileNotFoundError` if missing), `save_profile(name: str, orders: list, timing: dict, dir: str = "profiles") -> None`, `delete_profile(name: str, dir: str = "profiles") -> None` (no-op if already missing).

- [ ] **Step 1: Write the failing tests**

Create `test_profiles.py`:

```python
import os
import tempfile
import unittest

from gui.profiles import list_profiles, load_profile, save_profile, delete_profile


class TestProfiles(unittest.TestCase):
    def setUp(self):
        self.tmpdir = tempfile.TemporaryDirectory()
        self.dir = os.path.join(self.tmpdir.name, "profiles")

    def tearDown(self):
        self.tmpdir.cleanup()

    def test_list_profiles_missing_dir_returns_empty_list(self):
        self.assertEqual(list_profiles(self.dir), [])

    def test_save_then_list_then_load_round_trip(self):
        orders = [{"symbolIsin": "X", "price": 100, "quantity": 10, "side": 0}]
        timing = {"RAMP_START_TIME": "08:44:57.500", "ORDER_CAP": "8"}
        save_profile("morning", orders, timing, self.dir)

        self.assertEqual(list_profiles(self.dir), ["morning"])

        loaded = load_profile("morning", self.dir)
        self.assertEqual(loaded, {"orders": orders, "timing": timing})

    def test_list_profiles_sorted(self):
        save_profile("zeta", [], {}, self.dir)
        save_profile("alpha", [], {}, self.dir)
        self.assertEqual(list_profiles(self.dir), ["alpha", "zeta"])

    def test_load_profile_missing_raises_file_not_found(self):
        with self.assertRaises(FileNotFoundError):
            load_profile("nonexistent", self.dir)

    def test_save_profile_overwrites_existing(self):
        save_profile("p", [{"a": 1}], {"x": "1"}, self.dir)
        save_profile("p", [{"a": 2}], {"x": "2"}, self.dir)
        self.assertEqual(load_profile("p", self.dir), {"orders": [{"a": 2}], "timing": {"x": "2"}})

    def test_delete_profile_removes_it(self):
        save_profile("p", [], {}, self.dir)
        delete_profile("p", self.dir)
        self.assertEqual(list_profiles(self.dir), [])

    def test_delete_profile_missing_is_noop(self):
        delete_profile("nonexistent", self.dir)  # must not raise


if __name__ == "__main__":
    unittest.main()
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `.venv/bin/python -m unittest test_profiles.py -v`
Expected: FAIL/ERROR — `ModuleNotFoundError: No module named 'gui.profiles'`.

- [ ] **Step 3: Write minimal implementation**

Create `gui/profiles.py`:

```python
import json
import os


def list_profiles(dir: str = "profiles") -> list:
    if not os.path.isdir(dir):
        return []
    names = [
        f[:-5] for f in os.listdir(dir)
        if f.endswith(".json")
    ]
    return sorted(names)


def load_profile(name: str, dir: str = "profiles") -> dict:
    path = os.path.join(dir, f"{name}.json")
    with open(path, "r") as f:
        return json.load(f)


def save_profile(name: str, orders: list, timing: dict, dir: str = "profiles") -> None:
    os.makedirs(dir, exist_ok=True)
    path = os.path.join(dir, f"{name}.json")
    with open(path, "w") as f:
        json.dump({"orders": orders, "timing": timing}, f, ensure_ascii=False, indent=2)


def delete_profile(name: str, dir: str = "profiles") -> None:
    path = os.path.join(dir, f"{name}.json")
    if os.path.exists(path):
        os.remove(path)
```

- [ ] **Step 4: Run tests to verify they pass**

Run: `.venv/bin/python -m unittest test_profiles.py -v`
Expected: all 7 tests PASS.

- [ ] **Step 5: Add `profiles/` to `.gitignore`**

In `.gitignore`, add a line:

```
profiles/
```

- [ ] **Step 6: Commit**

```bash
git add gui/profiles.py test_profiles.py .gitignore
git commit -m "feat: add profile persistence (save/load/list/delete orders+timing)"
```

---

### Task 3: Wire profile selector into the UI

**Files:**
- Modify: `gui/panels/orders_panel.py` (add `set_orders`)
- Modify: `gui/panels/run_panel.py` (add `set_timing_config`)
- Modify: `gui/main_window.py` (add profile selector row + Save/Save As/Delete + `LAST_PROFILE` persistence)

**Interfaces:**
- Consumes: `gui.profiles.list_profiles/load_profile/save_profile/delete_profile` (Task 2), `gui.config_io.read_env/write_env` (existing).
- Produces: `OrdersPanel.set_orders(orders: list) -> None` — clears the table and repopulates via the existing `_add_row`. `RunPanel.set_timing_config(timing: dict) -> None` — sets each field's text from `timing`, falling back to current `DEFAULTS` for any missing key.

- [ ] **Step 1: Add `OrdersPanel.set_orders`**

In `gui/panels/orders_panel.py`, add this method to `OrdersPanel` (near `get_orders`):

```python
    def set_orders(self, orders: list) -> None:
        for row_id in list(self._active_resolvers.keys()):
            self._cancel_resolver_for_row(row_id)
        self.table.setRowCount(0)
        for order in orders:
            self._add_row(order)
```

- [ ] **Step 2: Add `RunPanel.set_timing_config`**

In `gui/panels/run_panel.py`, add this method to `RunPanel` (near `get_timing_config`):

```python
    def set_timing_config(self, timing: dict) -> None:
        self.ramp_field.setText(timing.get("RAMP_START_TIME", DEFAULTS["RAMP_START_TIME"]))
        self.target_field.setText(timing.get("TARGET_OPEN_TIME", DEFAULTS["TARGET_OPEN_TIME"]))
        self.rate_field.setText(timing.get("SAFE_RATE_PER_SEC", DEFAULTS["SAFE_RATE_PER_SEC"]))
        self.cap_field.setText(timing.get("ORDER_CAP", DEFAULTS["ORDER_CAP"]))
        self.breaker_field.setText(timing.get("MAX_CONSECUTIVE_REAL_FAILURES", DEFAULTS["MAX_CONSECUTIVE_REAL_FAILURES"]))
        try:
            self._order_cap = int(self.cap_field.text())
        except (ValueError, TypeError):
            pass
```

- [ ] **Step 3: Manual verification of the two setters**

```bash
QT_QPA_PLATFORM=offscreen .venv/bin/python -c "
import sys
from PyQt6.QtWidgets import QApplication
from gui.panels.orders_panel import OrdersPanel
from gui.panels.run_panel import RunPanel

app = QApplication(sys.argv)
op = OrdersPanel([])
op.set_orders([{'symbolIsin': 'X', 'symbolName': 'Test', 'price': 100, 'quantity': 10, 'side': 0}])
print('orders rows:', op.table.rowCount())

rp = RunPanel({})
rp.set_timing_config({'ORDER_CAP': '20'})
print('cap field:', rp.cap_field.text())
"
```

Expected: `orders rows: 1`, `cap field: 20`.

- [ ] **Step 4: Add the profile selector to `main_window.py`**

In `gui/main_window.py`, add these imports:

```python
from PyQt6.QtWidgets import QComboBox, QInputDialog, QMessageBox
from gui.profiles import list_profiles, load_profile, save_profile, delete_profile
```

In `MainWindow.__init__`, after the `panels_layout`/`outer.addWidget(panels, stretch=1)` block and before the `self.save_button = QPushButton("Save")` line, insert a new profile row. Replace:

```python
        self.save_button = QPushButton("Save")
        outer.addWidget(self.save_button)
```

with:

```python
        profile_row = QWidget()
        profile_layout = QHBoxLayout(profile_row)
        profile_layout.setContentsMargins(0, 0, 0, 0)
        self.profile_combo = QComboBox()
        self.profile_combo.addItems(list_profiles())
        self.profile_save_button = QPushButton("Save Profile")
        self.profile_save_as_button = QPushButton("Save As...")
        self.profile_delete_button = QPushButton("Delete Profile")
        profile_layout.addWidget(self.profile_combo, stretch=1)
        profile_layout.addWidget(self.profile_save_button)
        profile_layout.addWidget(self.profile_save_as_button)
        profile_layout.addWidget(self.profile_delete_button)
        outer.addWidget(profile_row)

        self.save_button = QPushButton("Save")
        outer.addWidget(self.save_button)
```

Still in `__init__`, after the existing signal-connection block (`self.run_panel.run_requested.connect(self._on_run_clicked)`), add:

```python
        self.profile_combo.currentTextChanged.connect(self._on_profile_selected)
        self.profile_save_button.clicked.connect(self._on_profile_save)
        self.profile_save_as_button.clicked.connect(self._on_profile_save_as)
        self.profile_delete_button.clicked.connect(self._on_profile_delete)

        last_profile = env.get("LAST_PROFILE", "")
        if last_profile and last_profile in list_profiles():
            index = self.profile_combo.findText(last_profile)
            if index >= 0:
                self.profile_combo.setCurrentIndex(index)
                self._on_profile_selected(last_profile)
```

Then add these new methods to `MainWindow` (near `_on_save`):

```python
    def _on_profile_selected(self, name: str) -> None:
        if not name:
            return
        try:
            profile = load_profile(name)
        except FileNotFoundError:
            return
        self.orders_panel.set_orders(profile.get("orders", []))
        self.run_panel.set_timing_config(profile.get("timing", {}))
        write_env({"LAST_PROFILE": name}, self.env_path)

    def _on_profile_save(self) -> None:
        name = self.profile_combo.currentText()
        if not name:
            self._on_profile_save_as()
            return
        save_profile(name, self.orders_panel.get_orders(), self.run_panel.get_timing_config())

    def _on_profile_save_as(self) -> None:
        name, ok = QInputDialog.getText(self, "Save Profile As", "Profile name:")
        name = name.strip()
        if not ok or not name:
            return
        save_profile(name, self.orders_panel.get_orders(), self.run_panel.get_timing_config())
        if self.profile_combo.findText(name) < 0:
            self.profile_combo.addItem(name)
        self.profile_combo.setCurrentText(name)
        write_env({"LAST_PROFILE": name}, self.env_path)

    def _on_profile_delete(self) -> None:
        name = self.profile_combo.currentText()
        if not name:
            return
        confirm = QMessageBox.question(
            self, "Delete Profile", f"Delete profile '{name}'?",
        )
        if confirm != QMessageBox.StandardButton.Yes:
            return
        delete_profile(name)
        index = self.profile_combo.currentIndex()
        if index >= 0:
            self.profile_combo.removeItem(index)
```

- [ ] **Step 5: Manual verification**

Run `.venv/bin/python -m gui.main`. Edit an order, click "Save As...", enter `test-profile`. Verify `profiles/test-profile.json` exists and contains the order. Change the order again, select `test-profile` from the dropdown — the order reverts to the saved version. Click "Delete Profile" — confirm dialog appears, confirming removes it from the dropdown and deletes `profiles/test-profile.json`.

- [ ] **Step 6: Commit**

```bash
git add gui/panels/orders_panel.py gui/panels/run_panel.py gui/main_window.py
git commit -m "feat: add profile selector (save/save as/delete/auto-load last profile)"
```

---

### Task 4: `gui/log_parsing.py` — shared JSONL parsing

**Files:**
- Create: `gui/log_parsing.py`
- Test: `test_log_parsing.py`
- Modify: `gui/panels/run_panel.py` (use the shared parser instead of inline logic)

**Interfaces:**
- Consumes: nothing (pure logic, no Qt) — reads the same JSONL format `4-concurrent-test.py`'s `log_attempt`/`log_run_meta` already write (fields: `label`, `classification` for attempts; `type: "run_meta"`, `ramp_time`, `target_time`, `order_cap`, `num_accounts` for the meta line).
- Produces: `LABEL_RE` (compiled regex, `^acc#(\d+)-`), `classify_line(entry: dict) -> tuple[str, int] | None` — returns `(entry_type, account_idx)` where `entry_type` is `"run_meta"` or `"attempt"`, or `None` if the line doesn't match either shape (e.g. an attempt line whose `label` doesn't match `LABEL_RE`). `parse_jsonl_file(path: str) -> dict` — returns `{"run_meta": dict | None, "accounts": dict[int, dict]}` where each account's dict is `{"sent": int, "accepted": int}`.

- [ ] **Step 1: Write the failing tests**

Create `test_log_parsing.py`:

```python
import json
import os
import tempfile
import unittest

from gui.log_parsing import parse_jsonl_file


class TestParseJsonlFile(unittest.TestCase):
    def setUp(self):
        self.tmpdir = tempfile.TemporaryDirectory()
        self.path = os.path.join(self.tmpdir.name, "run-test.jsonl")

    def tearDown(self):
        self.tmpdir.cleanup()

    def _write_lines(self, entries):
        with open(self.path, "w") as f:
            for entry in entries:
                f.write(json.dumps(entry) + "\n")

    def test_missing_file_returns_empty_result(self):
        result = parse_jsonl_file(os.path.join(self.tmpdir.name, "does-not-exist.jsonl"))
        self.assertEqual(result, {"run_meta": None, "accounts": {}})

    def test_parses_run_meta(self):
        self._write_lines([
            {"type": "run_meta", "ramp_time": "08:44:57", "target_time": "08:45:00", "order_cap": 8, "num_accounts": 2},
        ])
        result = parse_jsonl_file(self.path)
        self.assertEqual(result["run_meta"]["order_cap"], 8)
        self.assertEqual(result["run_meta"]["num_accounts"], 2)

    def test_counts_sent_and_accepted_per_account(self):
        self._write_lines([
            {"label": "acc#1-req#1", "classification": "not_yet_open"},
            {"label": "acc#1-req#2", "classification": "accepted"},
            {"label": "acc#2-req#1", "classification": "real_failure"},
        ])
        result = parse_jsonl_file(self.path)
        self.assertEqual(result["accounts"], {
            1: {"sent": 2, "accepted": 1},
            2: {"sent": 1, "accepted": 0},
        })

    def test_skips_malformed_lines(self):
        with open(self.path, "w") as f:
            f.write("not json\n")
            f.write(json.dumps({"label": "acc#1-req#1", "classification": "accepted"}) + "\n")
        result = parse_jsonl_file(self.path)
        self.assertEqual(result["accounts"], {1: {"sent": 1, "accepted": 1}})

    def test_skips_attempt_lines_with_unmatched_label(self):
        self._write_lines([{"label": "not-a-match", "classification": "accepted"}])
        result = parse_jsonl_file(self.path)
        self.assertEqual(result["accounts"], {})

    def test_file_with_no_run_meta_line(self):
        self._write_lines([{"label": "acc#1-req#1", "classification": "accepted"}])
        result = parse_jsonl_file(self.path)
        self.assertIsNone(result["run_meta"])


if __name__ == "__main__":
    unittest.main()
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `.venv/bin/python -m unittest test_log_parsing.py -v`
Expected: FAIL/ERROR — `ModuleNotFoundError: No module named 'gui.log_parsing'`.

- [ ] **Step 3: Write minimal implementation**

Create `gui/log_parsing.py`:

```python
import json
import os
import re

LABEL_RE = re.compile(r"^acc#(\d+)-")


def classify_line(entry: dict):
    if entry.get("type") == "run_meta":
        return ("run_meta", None)
    label = entry.get("label", "")
    match = LABEL_RE.match(label)
    if not match:
        return None
    return ("attempt", int(match.group(1)))


def parse_jsonl_file(path: str) -> dict:
    result = {"run_meta": None, "accounts": {}}
    if not os.path.exists(path):
        return result

    with open(path, "r") as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            try:
                entry = json.loads(line)
            except json.JSONDecodeError:
                continue

            classification = classify_line(entry)
            if classification is None:
                continue
            entry_type, idx = classification

            if entry_type == "run_meta":
                if result["run_meta"] is None:
                    result["run_meta"] = entry
            else:
                account = result["accounts"].setdefault(idx, {"sent": 0, "accepted": 0})
                account["sent"] += 1
                if entry.get("classification") == "accepted":
                    account["accepted"] += 1

    return result
```

- [ ] **Step 4: Run tests to verify they pass**

Run: `.venv/bin/python -m unittest test_log_parsing.py -v`
Expected: all 6 tests PASS.

- [ ] **Step 5: Refactor `run_panel.py` to use the shared parser**

In `gui/panels/run_panel.py`, replace:

```python
import re
```

with:

```python
from gui.log_parsing import LABEL_RE
```

Delete the now-duplicate `LABEL_RE = re.compile(r"^acc#(\d+)-")` line from `run_panel.py` (it's imported instead).

`_on_attempt` and `_on_run_meta` keep their current bodies unchanged — they already use `LABEL_RE` and per-account dicts matching `log_parsing.py`'s shape (`{"sent": int, "accepted": int}`), so no further logic changes are needed here, only the import source.

- [ ] **Step 6: Run the full test suite to confirm no regression**

Run: `.venv/bin/python -m unittest test_config_io.py test_profiles.py test_log_parsing.py -v`
Expected: all tests across all three files PASS.

- [ ] **Step 7: Commit**

```bash
git add gui/log_parsing.py test_log_parsing.py gui/panels/run_panel.py
git commit -m "refactor: extract shared JSONL log parsing into gui/log_parsing.py"
```

---

### Task 5: `gui/run_history.py` — run history dialog

**Files:**
- Create: `gui/run_history.py`
- Modify: `gui/panels/run_panel.py` (add "History" button)

**Interfaces:**
- Consumes: `gui.log_parsing.parse_jsonl_file` (Task 4).
- Produces: `gui.run_history.RunHistoryDialog(QDialog)` — `__init__(self, logs_dir: str = "logs", parent=None)`, populates itself on construction; no other public methods needed by callers.

- [ ] **Step 1: Create the dialog**

Create `gui/run_history.py`:

```python
import glob
import os

from PyQt6.QtWidgets import (
    QDialog, QVBoxLayout, QTableWidget, QTableWidgetItem, QHeaderView, QLabel,
)

from gui.log_parsing import parse_jsonl_file

COLUMNS = ["Date", "Ramp time", "Target time", "Order cap", "Accounts (sent/accepted)"]


class RunHistoryDialog(QDialog):
    def __init__(self, logs_dir: str = "logs", parent=None):
        super().__init__(parent)
        self.setWindowTitle("Run History")
        self.resize(800, 400)

        layout = QVBoxLayout(self)
        layout.addWidget(QLabel("Past runs (newest first)"))

        self.table = QTableWidget(0, len(COLUMNS))
        self.table.setHorizontalHeaderLabels(COLUMNS)
        self.table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
        self.table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        layout.addWidget(self.table)

        self._load_runs(logs_dir)

    def _load_runs(self, logs_dir: str) -> None:
        paths = sorted(glob.glob(os.path.join(logs_dir, "run-*.jsonl")), reverse=True)
        for path in paths:
            parsed = parse_jsonl_file(path)
            date_str = os.path.basename(path).removeprefix("run-").removesuffix(".jsonl")
            meta = parsed["run_meta"] or {}
            accounts_summary = ", ".join(
                f"#{idx}: {c['sent']}/{c['accepted']}"
                for idx, c in sorted(parsed["accounts"].items())
            )

            row = self.table.rowCount()
            self.table.insertRow(row)
            values = [
                date_str,
                str(meta.get("ramp_time", "")),
                str(meta.get("target_time", "")),
                str(meta.get("order_cap", "")),
                accounts_summary,
            ]
            for col, value in enumerate(values):
                self.table.setItem(row, col, QTableWidgetItem(value))
```

- [ ] **Step 2: Add the History button to `RunPanel`**

In `gui/panels/run_panel.py`, add the import:

```python
from gui.run_history import RunHistoryDialog
```

In `RunPanel.__init__`, after the existing `self.run_button = QPushButton("Run")` / `outer.addWidget(self.run_button)` block, add:

```python
        self.history_button = QPushButton("History")
        self.history_button.clicked.connect(self._on_history_clicked)
        outer.addWidget(self.history_button)
```

Add this method to `RunPanel`:

```python
    def _on_history_clicked(self) -> None:
        dialog = RunHistoryDialog(parent=self)
        dialog.exec()
```

- [ ] **Step 3: Manual verification**

Ensure at least one log file exists (create a synthetic one if needed):

```bash
mkdir -p logs
python3 -c "
import json
with open('logs/run-2026-08-12.jsonl', 'w') as f:
    f.write(json.dumps({'type': 'run_meta', 'ramp_time': '08:44:57', 'target_time': '08:45:00', 'order_cap': 8, 'num_accounts': 1}) + '\n')
    f.write(json.dumps({'label': 'acc#1-req#1', 'classification': 'accepted'}) + '\n')
"
```

Run `.venv/bin/python -m gui.main`, click "History" in the run panel. Expected: a dialog opens listing `2026-08-12` with ramp/target time `08:44:57`/`08:45:00`, order cap `8`, and `#1: 1/1` in the accounts column.

- [ ] **Step 4: Commit**

```bash
git add gui/run_history.py gui/panels/run_panel.py
git commit -m "feat: add run history dialog listing past logs/run-*.jsonl summaries"
```

---

### Task 6: Visual consistency pass

**Files:**
- Modify: `gui/theme.qss`
- Modify: `gui/panels/accounts_panel.py`, `gui/panels/orders_panel.py`, `gui/panels/run_panel.py`, `gui/main_window.py` (margin/spacing constants and section header styling only — no structural changes)

**Interfaces:** none new — this task only changes visual properties of existing widgets.

- [ ] **Step 1: Consolidate the accent color and add primary-button/section-header styles in `gui/theme.qss`**

In `gui/theme.qss`, change the hover border color to match the accent used in `buy_sell_switch.py`'s focus color (`#5a7a68`) — keep `#4a6156` as the single accent value used everywhere else. Replace the `QPushButton:hover` rule:

```css
QPushButton:hover {
    border-color: #4a6156;
}
```

(already using `#4a6156` — no change needed here; this step exists to confirm no other color value has drifted. Run `grep -n "#[0-9a-fA-F]\{6\}" gui/theme.qss gui/widgets/*.py` and verify the only greenish accent values present are `#4a6156` (theme) and `#2f7a4f`/`#5a7a68`/`#496655` (buy/sell switch's distinct buy-green family, which is intentionally a different color meaning — "buy" — not the neutral UI accent, so it is correct for these to differ).

Append to `gui/theme.qss`:

```css
QPushButton[role="primary"] {
    background-color: #4a6156;
    color: #ffffff;
    border: 1px solid #3a4d44;
    font-weight: 600;
}

QPushButton[role="primary"]:hover {
    background-color: #3a4d44;
}

QPushButton[role="primary"]:pressed {
    background-color: #2f3f38;
}

QLabel[role="section-header"] {
    font-size: 11px;
    font-weight: 600;
    letter-spacing: 1px;
    text-transform: uppercase;
    color: #5a5f5a;
    border-bottom: 1px solid #dcdcdc;
    padding-bottom: 4px;
}
```

- [ ] **Step 2: Apply the primary-button role to the Run button**

In `gui/panels/run_panel.py`, after `self.run_button = QPushButton("Run")`, add:

```python
        self.run_button.setProperty("role", "primary")
```

- [ ] **Step 3: Apply the section-header role to panel titles**

In `gui/panels/accounts_panel.py`, change:

```python
        outer.addWidget(QLabel("Accounts"))
```

to:

```python
        header = QLabel("Accounts")
        header.setProperty("role", "section-header")
        outer.addWidget(header)
```

In `gui/panels/orders_panel.py`, the "Target Orders" label already has an inline `setStyleSheet("font-weight: bold; font-size: 14px;")` — replace that line:

```python
        header_title.setStyleSheet("font-weight: bold; font-size: 14px;")
```

with:

```python
        header_title.setProperty("role", "section-header")
```

In `gui/panels/run_panel.py`, change:

```python
        outer.addWidget(QLabel("Run"))
```

to:

```python
        header = QLabel("Run")
        header.setProperty("role", "section-header")
        outer.addWidget(header)
```

(The "Log" label in the same file stays a plain `QLabel` — it's a sub-label within the Run panel, not a top-level section header.)

- [ ] **Step 4: Normalize spacing to an 8px/4px grid**

In `gui/panels/orders_panel.py`, change `outer.setContentsMargins(4, 4, 4, 4)` to `outer.setContentsMargins(8, 8, 8, 8)`.

In `gui/widgets/price_widget.py`, change `layout.setContentsMargins(1, 1, 1, 1)` to `layout.setContentsMargins(2, 2, 2, 2)` and `chips_layout.setSpacing(3)` to `chips_layout.setSpacing(4)` (kept small deliberately — this is a tight in-cell widget, not a section — 4px matches the "tight group" spacing tier from the spec, not the 8px section tier).

In `gui/main_window.py`, the `panels_layout.setContentsMargins(0, 0, 0, 0)` stays at 0 (it's the container splitting the three panels, not content within one) — no change.

- [ ] **Step 5: Manual verification**

Run `.venv/bin/python -m gui.main`. Visually confirm: "Accounts", "Orders" (via "Target Orders"), and "Run" headers now show as small-caps with a bottom rule instead of plain bold text; the Run button is visually distinct (filled dark-green, white text) from other buttons (flat white); spacing looks consistent, not cramped or overly loose, across the three panels.

- [ ] **Step 6: Commit**

```bash
git add gui/theme.qss gui/panels/accounts_panel.py gui/panels/orders_panel.py gui/panels/run_panel.py gui/widgets/price_widget.py
git commit -m "style: consolidate spacing, add primary button and section header styles"
```

---

## Self-Review Notes

- **Spec coverage:** Section 1 (threading fix) → Task 1. Section 2 (load bug) → Task 1, Step 5. Section 3 (TSE fallback URL) → Task 1, Steps 1 & 3. Section 4 (profiles) → Tasks 2-3. Section 5 (run history) → Tasks 4-5. Section 6 (visual polish) → Task 6. Section 7 (testing) → `test_profiles.py` (Task 2), `test_log_parsing.py` (Task 4), and the explicit crash-repro manual verification (Task 1, Step 7).
- **Placeholder scan:** no TBD/TODO; the one deferred decision (HTTPS vs HTTP for the TSE fallback) is resolved by a concrete verification command with both outcomes specified, not left vague.
- **Type consistency:** `OrdersPanel._active_resolvers: dict[int, threading.Event]` (Task 1) is consumed correctly by `set_orders` (Task 3, calls `_cancel_resolver_for_row` per key) and by `closeEvent` (Task 1) — no code path still assumes `QThread` values after Task 1. `RunPanel.get_timing_config()`'s keys (`RAMP_START_TIME`, `TARGET_OPEN_TIME`, `SAFE_RATE_PER_SEC`, `ORDER_CAP`, `MAX_CONSECUTIVE_REAL_FAILURES`) match `set_timing_config`'s expected keys and `gui.profiles.save_profile`'s `timing` parameter usage exactly. `gui.log_parsing.parse_jsonl_file`'s `{"sent": int, "accepted": int}` per-account shape matches what `RunPanel._on_attempt`/`_on_run_meta` already produce/expect (Task 4, Step 5 — no logic changes needed there beyond the import swap) and what `RunHistoryDialog._load_runs` (Task 5) consumes.
