import asyncio
from contextlib import suppress
from datetime import datetime
import os
from pathlib import Path

from PyQt6.QtCore import QSignalBlocker, QThread, QTime, QTimer, pyqtSignal
from PyQt6.QtWidgets import (
    QMainWindow, QWidget, QHBoxLayout, QVBoxLayout, QPushButton,
    QComboBox, QInputDialog, QLabel, QMessageBox, QTabWidget,
)

from broker.auth import get_token_expiry, is_token_valid
from broker.browser import forget_portal_profile, profile_path
from broker.portal_login import ACCOUNT_CHECKS, LoginStatus, login_to_portal
from broker.registry import BROKERS, DEFAULT_BROKER, FARABI_BROKER, get_broker
from gui.alerts import AlertManager
from gui.config_io import read_env, write_env, load_orders, dump_orders
from gui.panels.accounts_panel import AccountsPanel
from gui.panels.orders_panel import OrdersPanel
from gui.panels.queue_watch_panel import QueueWatchPanel
from gui.panels.run_panel import RunPanel
from gui.profiles import list_profiles, load_profile, save_profile, delete_profile
from gui.runner import TradingRunner
from gui.validation import validate_orders, validate_timing
from queue_watch.config import (
    GlobalSettings,
    globals_from_dict,
    globals_to_dict,
    watch_from_dict,
    watch_to_dict,
)

ENV_PATH = ".env"


class LoginWorker(QThread):
    finished_with_status = pyqtSignal(str, int, str)

    def __init__(self, account_idx: int, parent=None, *, broker_id: str, profile_root: Path):
        super().__init__(parent)
        self.account_idx = account_idx
        self.broker_id = broker_id
        self.profile_root = profile_root

    async def _login(self) -> LoginStatus:
        if self.broker_id != DEFAULT_BROKER:
            return await login_to_portal(self.broker_id, self.account_idx, self.profile_root)
        from broker.auth import get_valid_token

        token = await get_valid_token(self.account_idx)
        return LoginStatus.SIGNED_IN if is_token_valid(token) else LoginStatus.NEEDS_LOGIN

    async def _login_until_interrupted(self) -> LoginStatus:
        task = asyncio.create_task(self._login())
        try:
            while not task.done():
                if self.isInterruptionRequested():
                    return LoginStatus.CANCELLED
                await asyncio.wait([task], timeout=0.1)
            return task.result()
        finally:
            if not task.done():
                task.cancel()
                with suppress(asyncio.CancelledError):
                    await task

    def run(self) -> None:
        try:
            status = asyncio.run(self._login_until_interrupted())
        except Exception:
            status = LoginStatus.UNVERIFIED
        self.finished_with_status.emit(self.broker_id, self.account_idx, str(status))


class MainWindow(QMainWindow):
    def __init__(self, env_path: str = ENV_PATH):
        super().__init__()
        self.env_path = env_path
        self._profile_root = Path(env_path).absolute().parent
        self.setWindowTitle("EasyTrader Race-to-Open")
        self.resize(1200, 700)

        env = read_env(self.env_path)
        try:
            self._broker = get_broker(env.get("BROKER"))
        except ValueError:
            self._broker = None
        orders = load_orders(env)

        central = QWidget()
        self.setCentralWidget(central)
        outer = QVBoxLayout(central)

        broker_row = QHBoxLayout()
        self.broker_combo = QComboBox()
        self.broker_combo.setPlaceholderText("Select a broker")
        for broker in BROKERS.values():
            self.broker_combo.addItem(broker.name, broker.id)
        self.broker_combo.setCurrentIndex(self._broker_index())
        broker_label = QLabel("&Broker:")
        broker_label.setBuddy(self.broker_combo)
        broker_row.addWidget(broker_label)
        broker_row.addWidget(self.broker_combo)
        self.broker_status = QLabel()
        broker_row.addWidget(self.broker_status, stretch=1)
        outer.addLayout(broker_row)

        self.tab_widget = QTabWidget(central)

        # Tab 1: Race-to-Open
        race_tab = QWidget()
        race_layout = QVBoxLayout(race_tab)
        race_layout.setContentsMargins(0, 0, 0, 0)

        panels = QWidget()
        panels_layout = QHBoxLayout(panels)
        panels_layout.setContentsMargins(0, 0, 0, 0)

        self.accounts_panel = AccountsPanel()
        self.orders_panel = OrdersPanel(orders)
        self.run_panel = RunPanel(env)

        panels_layout.addWidget(self.accounts_panel, stretch=1)
        panels_layout.addWidget(self.orders_panel, stretch=2)
        panels_layout.addWidget(self.run_panel, stretch=1)
        race_layout.addWidget(panels, stretch=1)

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
        race_layout.addWidget(profile_row)

        self.save_button = QPushButton("Save")
        race_layout.addWidget(self.save_button)

        self.tab_widget.addTab(race_tab, "Race-to-Open")

        # Tab 2: Queue Watch
        self.queue_watch_panel = QueueWatchPanel(self, env_path=self.env_path)
        self.tab_widget.addTab(self.queue_watch_panel, "Queue Watch")

        self.alert_manager = AlertManager(self)
        self.queue_watch_panel.event_received.connect(self.alert_manager.alarm_on_event)

        outer.addWidget(self.tab_widget, stretch=1)

        self._num_accounts = 0
        self._login_workers: dict[int, LoginWorker] = {}
        self._portal_statuses: dict[tuple[str, int], LoginStatus] = {}
        self._close_after_login = False
        self._runner: TradingRunner | None = None

        self.save_button.clicked.connect(self._on_save)
        self.accounts_panel.login_requested.connect(self._on_login_requested)
        self.accounts_panel.add_account_requested.connect(self._on_add_account_requested)
        self.accounts_panel.remove_account_requested.connect(self._on_remove_account_requested)
        self.run_panel.run_requested.connect(self._on_run_clicked)
        self.run_panel.run_now_requested.connect(self._on_run_now_clicked)
        self.run_panel.preview_requested.connect(self._on_preview_clicked)
        self.run_panel.stop_requested.connect(self._on_stop_clicked)
        self.broker_combo.currentIndexChanged.connect(self._on_broker_changed)
        self.queue_watch_panel.runner.process_started.connect(self._update_broker_lock)
        self.queue_watch_panel.runner.process_finished.connect(self._update_broker_lock)
        self._apply_broker_selection()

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

    def _broker_index(self) -> int:
        return self.broker_combo.findData(self._broker.id) if self._broker else -1

    def _broker_locked(self) -> bool:
        return (
            bool(self._login_workers)
            or (self._runner is not None and self._runner.is_running())
            or self.queue_watch_panel.runner.is_running()
        )

    def _update_broker_lock(self) -> None:
        locked = self._broker_locked()
        self.broker_combo.setEnabled(not locked)
        self.accounts_panel.setEnabled(not locked)

    def _on_broker_changed(self) -> None:
        broker_id = self.broker_combo.currentData()
        if self._broker_locked() or broker_id is None:
            with QSignalBlocker(self.broker_combo):
                self.broker_combo.setCurrentIndex(self._broker_index())
            return
        try:
            write_env({"BROKER": broker_id}, self.env_path)
        except OSError:
            with QSignalBlocker(self.broker_combo):
                self.broker_combo.setCurrentIndex(self._broker_index())
            QMessageBox.warning(self, "Cannot save broker", "The broker selection could not be saved.")
            return
        self._broker = get_broker(broker_id)
        self._apply_broker_selection()

    def _apply_broker_selection(self) -> None:
        live = self._broker is not None and self._broker.supports_live_orders
        self.accounts_panel.setVisible(self._broker is not None)
        self._reload_account_rows()
        self.run_panel.set_broker_availability(
            live=self._broker is not None and self._broker.supports_scheduled_run,
            run_now=self._broker is not None and self._broker.supports_run_now,
            preview=self._broker is not None,
        )
        self.queue_watch_panel.set_broker(self._broker.id if self._broker else None)
        if self._broker is None:
            self.broker_status.setText("Unknown configured broker. Select a broker to continue.")
        elif live:
            self.broker_status.clear()
        elif self._broker.id not in ACCOUNT_CHECKS:
            self.broker_status.setText("After login, close the portal. Automatic verification and live ordering are unavailable.")
        elif self._broker.id == "alvand":
            self.broker_status.setText("Live ordering disabled. Open Account Info in the portal to confirm login.")
        elif self._broker.id == FARABI_BROKER:
            self.broker_status.setText("Open Portfolio in the portal if login stays pending.")
        elif self._broker.id == "danayan":
            self.broker_status.setText("Live ordering disabled. Open Portfolio in the portal if login stays pending.")
        else:
            self.broker_status.setText("Browser login available. Live ordering is disabled.")

    def _account_count_key(self) -> str:
        if self._broker.id == DEFAULT_BROKER:
            return "NUM_ACCOUNTS"
        return f"BROKER_{self._broker.id.upper()}_NUM_ACCOUNTS"

    def _reload_account_rows(self) -> None:
        if self._broker is None:
            self._num_accounts = 0
            self.accounts_panel.replace_rows([])
            return
        env = read_env(self.env_path)
        try:
            self._num_accounts = max(1, int(env.get(self._account_count_key(), "1")))
        except ValueError:
            self._num_accounts = 1
        broker_id = self._broker.id
        rows = []
        for account_idx in range(1, self._num_accounts + 1):
            if broker_id == DEFAULT_BROKER:
                token = env.get(f"EASYTRADER_BEARER_TOKEN_{account_idx}")
                if not token and account_idx == 1:
                    token = env.get("EASYTRADER_BEARER_TOKEN")
                valid = is_token_valid(token)
                expiry = get_token_expiry(token) if valid else None
                detail = "valid" if valid else "needs login"
                if expiry:
                    detail = f"valid until {datetime.fromtimestamp(expiry):%H:%M}"
                rows.append((valid, detail))
            else:
                result = self._portal_statuses.get((broker_id, account_idx))
                if result is None:
                    saved = profile_path(broker_id, account_idx, self._profile_root).is_dir()
                    result = LoginStatus.CHECK_SESSION if saved else LoginStatus.NEEDS_LOGIN
                rows.append((result is LoginStatus.SIGNED_IN, str(result)))
        self.accounts_panel.replace_rows(rows)

    def _current_env_updates(self) -> dict:
        updates = self.run_panel.get_timing_config()
        updates["ORDERS_TO_PLACE"] = dump_orders(self.orders_panel.get_orders())
        return updates

    def _on_save(self) -> None:
        write_env(self._current_env_updates(), self.env_path)

    def _apply_profile(self, profile: dict) -> None:
        if hasattr(self, "queue_watch_panel") and self.queue_watch_panel.runner.is_running():
            self.queue_watch_panel.runner.stop()

        self.orders_panel.set_orders(profile.get("orders", []))
        self.run_panel.set_timing_config(profile.get("timing", {}))
        qw_data = profile.get("queue_watch")
        if qw_data:
            g = globals_from_dict(qw_data.get("globals", {}))
            self.queue_watch_panel._globals = g
            self.queue_watch_panel.dry_run_cb.setChecked(g.dry_run)
            self.queue_watch_panel.session_start_edit.setTime(QTime.fromString(g.session_start, "HH:mm:ss"))
            self.queue_watch_panel.session_end_edit.setTime(QTime.fromString(g.session_end, "HH:mm:ss"))
            self.queue_watch_panel.watches = [watch_from_dict(w) for w in qw_data.get("watches", [])]
            self.queue_watch_panel.render_table()
        else:
            self.queue_watch_panel._globals = GlobalSettings()
            self.queue_watch_panel.watches = []
            self.queue_watch_panel.render_table()

        if hasattr(self, "queue_watch_panel"):
            self.queue_watch_panel.save_state()

    def _on_profile_selected(self, name: str) -> None:
        if not name:
            return
        try:
            profile = load_profile(name)
        except FileNotFoundError:
            return
        self._apply_profile(profile)
        write_env({"LAST_PROFILE": name}, self.env_path)

    def _current_qw_profile_data(self) -> dict:
        return {
            "globals": globals_to_dict(self.queue_watch_panel.get_globals()),
            "watches": [watch_to_dict(w) for w in self.queue_watch_panel.watches],
        }

    def _on_profile_save(self) -> None:
        name = self.profile_combo.currentText()
        if not name:
            self._on_profile_save_as()
            return
        save_profile(
            name,
            self.orders_panel.get_orders(),
            self.run_panel.get_timing_config(),
            queue_watch=self._current_qw_profile_data(),
        )

    def _on_profile_save_as(self) -> None:
        name, ok = QInputDialog.getText(self, "Save Profile As", "Profile name:")
        name = name.strip()
        if not ok or not name:
            return
        save_profile(
            name,
            self.orders_panel.get_orders(),
            self.run_panel.get_timing_config(),
            queue_watch=self._current_qw_profile_data(),
        )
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

    def _on_add_account_requested(self) -> None:
        if self._broker is None or self._broker_locked():
            return
        new_idx = self._num_accounts + 1
        write_env({self._account_count_key(): str(new_idx)}, self.env_path)
        self._num_accounts = new_idx
        self.accounts_panel.add_row(new_idx)
        self._on_login_requested(new_idx)

    def _on_remove_account_requested(self) -> None:
        if self._broker is None or self._broker_locked():
            return
        if self._num_accounts <= 1:
            QMessageBox.information(self, "Remove Account", "At least one account is required.")
            return
        broker_id = self._broker.id
        saved_artifact = "token" if broker_id == DEFAULT_BROKER else "browser session"
        removed_idx = self._num_accounts
        confirm = QMessageBox.question(
            self, "Remove Account",
            f"Remove {self._broker.name} account #{removed_idx} and its saved {saved_artifact}?",
        )
        if confirm != QMessageBox.StandardButton.Yes:
            return
        updates = {self._account_count_key(): str(removed_idx - 1)}
        try:
            if broker_id == DEFAULT_BROKER:
                updates[f"EASYTRADER_BEARER_TOKEN_{removed_idx}"] = ""
            else:
                forget_portal_profile(broker_id, removed_idx, self._profile_root)
            write_env(updates, self.env_path)
        except OSError:
            QMessageBox.warning(self, "Cannot remove account", "Could not clear the account or save the change.")
            return
        self._portal_statuses.pop((broker_id, removed_idx), None)
        self.accounts_panel.remove_last_row()
        self._num_accounts = removed_idx - 1

    def _on_login_requested(self, account_idx: int) -> None:
        if self._broker is None or self._broker_locked() or account_idx not in self.accounts_panel.rows:
            return
        worker = LoginWorker(
            account_idx, self, broker_id=self._broker.id, profile_root=self._profile_root,
        )
        self.accounts_panel.set_account_status(account_idx, False, "waiting for browser login")
        worker.finished_with_status.connect(self._on_login_finished)
        worker.finished.connect(self._on_login_worker_finished)
        self._login_workers[account_idx] = worker
        self._update_broker_lock()
        worker.start()

    def _on_login_finished(self, broker_id: str, account_idx: int, detail: str) -> None:
        status = LoginStatus(detail)
        if broker_id != DEFAULT_BROKER:
            self._portal_statuses[(broker_id, account_idx)] = status
        if self._broker is not None and self._broker.id == broker_id:
            self.accounts_panel.set_account_status(account_idx, status is LoginStatus.SIGNED_IN, detail)

    def _on_login_worker_finished(self) -> None:
        worker = self.sender()
        self._login_workers.pop(worker.account_idx, None)
        worker.deleteLater()
        self._update_broker_lock()
        if self._close_after_login and not self._login_workers:
            self._close_after_login = False
            QTimer.singleShot(0, self.close)

    def _on_run_clicked(self) -> None:
        if self._broker is not None and self._broker.id == FARABI_BROKER:
            self._confirm_farabi_run(now=False)
            return
        self._launch_runner()  # scheduled run, no separate confirm screen

    def _on_run_now_clicked(self) -> None:
        if self._broker is None or not self._broker.supports_run_now or self._login_workers:
            return
        if self._broker.id == FARABI_BROKER:
            self._confirm_farabi_run(now=True)
            return
        confirm = QMessageBox.question(
            self, "Run Now",
            f"Run Now submits orders to {self._broker.name} immediately. Continue?",
        )
        if confirm != QMessageBox.StandardButton.Yes:
            return
        self._launch_runner(extra_args=["--now"])

    def _confirm_farabi_run(self, *, now: bool) -> None:
        from broker.farabi_submit import prepare_orders

        if self._login_workers:
            return
        orders = self.orders_panel.get_orders()
        num_accounts = self._num_accounts
        timing = None if now else self.run_panel.get_timing_config()
        try:
            payloads = prepare_orders(orders, num_accounts)
            if timing and (errors := validate_timing(timing)):
                raise ValueError("\n".join(errors))
        except ValueError as e:
            QMessageBox.warning(self, "Cannot run Farabi", str(e))
            return
        accounts = "account #1" if num_accounts == 1 else f"accounts #1–#{num_accounts}"
        details = "\n".join(
            f"{'BUY' if p['orderSide'] == 1 else 'SELL'} {p['instrumentIdentification']}: "
            f"{p['quantity']} @ {p['price']} rials" for p in payloads
        )
        action = "Send" if now else f"Schedule at {timing['TARGET_OPEN_TIME']} local time:"
        confirm = QMessageBox.question(
            self, "Run Farabi",
            f"{action} these orders to Farabi {accounts} ({len(payloads) * num_accounts} total)?\n\n"
            f"{details}\n\n"
            "If the result is unclear, check the Farabixo portal before trying again.",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        if confirm != QMessageBox.StandardButton.Yes or self._login_workers:
            return
        self._launch_runner(
            extra_args=["--now"] if now else [],
            farabi_batch=(dump_orders(orders), num_accounts), farabi_timing=timing,
        )

    def _on_preview_clicked(self) -> None:
        self._launch_runner(extra_args=["--preview"])

    def _on_stop_clicked(self) -> None:
        if self._runner is not None:
            self._runner.stop()

    def _launch_runner(
        self, extra_args: list | None = None, *, farabi_batch: tuple[str, int] | None = None,
        farabi_timing: dict[str, str] | None = None,
    ) -> None:
        if self._runner is not None and self._runner.is_running():
            return  # a second process would double-submit real orders
        extra_args = extra_args or []
        preview = "--preview" in extra_args
        if self._broker is None:
            return
        if farabi_batch is not None:
            if self._broker.id == FARABI_BROKER and (extra_args == ["--now"] or farabi_timing is not None):
                orders, accounts = farabi_batch
                options = {"timing": farabi_timing} if farabi_timing is not None else {}
                self._start_runner(extra_args, orders, farabi_accounts=accounts, **options)
            return
        if not preview and not self._broker.supports_live_orders:
            return
        orders = self.orders_panel.get_orders()
        errors = validate_orders(orders)
        if not preview:
            errors += validate_timing(self.run_panel.get_timing_config())
        if errors:
            QMessageBox.warning(self, "Cannot run", "\n".join(errors))
            return
        if not preview:
            self._on_save()  # implicit save before live launch
            os.makedirs("logs", exist_ok=True)
        self._start_runner(extra_args, dump_orders(orders) if preview else None)

    def _start_runner(self, extra_args: list, draft_orders: str | None, **runner_options) -> None:
        self.run_panel.clear_log()  # avoid stale output from a prior run looking current
        self._runner = TradingRunner(
            extra_args=["--broker", self._broker.id, *extra_args], parent=self,
            draft_orders=draft_orders, **runner_options,
        )
        self.run_panel.attach_runner(self._runner)
        self._runner.finished.connect(self._update_broker_lock)
        self.run_panel.set_running(True)
        self._runner.start()
        self._update_broker_lock()

    def closeEvent(self, event) -> None:
        if self._login_workers:
            self._close_after_login = True
            for worker in self._login_workers.values():
                worker.requestInterruption()
            event.ignore()
            return

        if self._runner is not None and self._runner.is_running():
            res = QMessageBox.question(
                self,
                "Trading Runner Running",
                "A trading burst is in progress. Closing the window will kill the running orders. Proceed?",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            )
            if res != QMessageBox.StandardButton.Yes:
                event.ignore()
                return

        has_armed_trade = any(
            w.action in ("sell", "buy") and w.armed
            for w in getattr(self.queue_watch_panel, "watches", [])
        )
        if has_armed_trade:
            res = QMessageBox.question(
                self,
                "Armed Trade Watches",
                "Trade watches are currently armed. Closing the window will stop the watcher and disarm all watches. Proceed?",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            )
            if res != QMessageBox.StandardButton.Yes:
                event.ignore()
                return

        if hasattr(self, "queue_watch_panel") and self.queue_watch_panel.runner.is_running():
            self.queue_watch_panel.runner.stop()

        if hasattr(self, "orders_panel"):
            self.orders_panel.closeEvent(event)
        super().closeEvent(event)
