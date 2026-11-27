import asyncio
from datetime import datetime
import os

from PyQt6.QtCore import Qt, QThread, QTime, pyqtSignal
from PyQt6.QtWidgets import (
    QMainWindow, QWidget, QHBoxLayout, QVBoxLayout, QPushButton,
    QComboBox, QInputDialog, QMessageBox, QTabWidget,
)

from gui.alerts import AlertManager
from gui.config_io import read_env, write_env, load_orders, dump_orders
from gui.i18n import I18nManager, tr, get_language, set_language
from gui.panels.accounts_panel import AccountsPanel
from gui.panels.orders_panel import OrdersPanel
from gui.panels.queue_watch_panel import QueueWatchPanel
from gui.panels.run_panel import RunPanel
from gui.profiles import list_profiles, load_profile, save_profile, delete_profile
from gui.runner import TradingRunner
from gui.validation import validate_orders, validate_timing
from race_to_open.cli import resolve_opening_schedule
from race_to_open.config import RunConfig, order_price_intent, positive_whole
from race_to_open.runner import (
    OpeningStateError, opening_state_path, read_unresolved_opening_run, reconcile_opening_run,
)
from queue_watch.config import (
    GlobalSettings,
    globals_from_dict,
    globals_to_dict,
    watch_from_dict,
    watch_to_dict,
)

ENV_PATH = ".env"


class LoginWorker(QThread):
    finished_with_token = pyqtSignal(int, str)

    def __init__(self, account_idx: int, parent=None):
        super().__init__(parent)
        self.account_idx = account_idx

    def run(self) -> None:
        from broker.auth import get_valid_token
        try:
            token = asyncio.run(get_valid_token(self.account_idx)) or ""
        except Exception:
            token = ""
        self.finished_with_token.emit(self.account_idx, token)


class MainWindow(QMainWindow):
    def __init__(self, env_path: str = ENV_PATH):
        super().__init__()
        self.env_path = env_path
        self.setWindowTitle("EasyTrader Race-to-Open")
        self.resize(1200, 700)

        env = read_env(self.env_path)
        try:
            num_accounts = int(env.get("NUM_ACCOUNTS", "1"))
        except (ValueError, TypeError):
            num_accounts = 1
        orders = load_orders(env)

        central = QWidget()
        self.setCentralWidget(central)
        outer = QVBoxLayout(central)

        # Top Header Bar: Language Switcher
        top_bar = QWidget()
        top_layout = QHBoxLayout(top_bar)
        top_layout.setContentsMargins(0, 0, 0, 4)
        top_layout.addStretch(1)
        self.lang_button = QPushButton("🌐 فارسی" if get_language() == "en" else "🌐 English")
        self.lang_button.setProperty("role", "lang-btn")
        self.lang_button.setCursor(Qt.CursorShape.PointingHandCursor)
        self.lang_button.clicked.connect(self._toggle_language)
        top_layout.addWidget(self.lang_button)
        outer.addWidget(top_bar)

        self.tab_widget = QTabWidget(central)

        # Tab 1: Race-to-Open
        race_tab = QWidget()
        race_layout = QVBoxLayout(race_tab)
        race_layout.setContentsMargins(0, 0, 0, 0)

        panels = QWidget()
        panels_layout = QHBoxLayout(panels)
        panels_layout.setContentsMargins(0, 0, 0, 0)

        self.accounts_panel = AccountsPanel(num_accounts, env)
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
        self.queue_watch_panel = QueueWatchPanel(self)
        self.tab_widget.addTab(self.queue_watch_panel, "Queue Watch")

        self.alert_manager = AlertManager(self)
        self.queue_watch_panel.event_received.connect(self.alert_manager.alarm_on_event)

        outer.addWidget(self.tab_widget, stretch=1)

        self._num_accounts = num_accounts
        self._login_workers: dict[int, LoginWorker] = {}
        self._runner: TradingRunner | None = None

        self.save_button.clicked.connect(self._on_save)
        self.accounts_panel.login_requested.connect(self._on_login_requested)
        self.accounts_panel.add_account_requested.connect(self._on_add_account_requested)
        self.accounts_panel.remove_account_requested.connect(self._on_remove_account_requested)
        self.run_panel.run_requested.connect(self._on_run_clicked)
        self.run_panel.run_now_requested.connect(self._on_run_now_clicked)
        self.run_panel.stop_requested.connect(self._on_stop_clicked)
        self.run_panel.reconcile_requested.connect(self._on_reconcile_clicked)
        self._refresh_opening_state()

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

        current_lang = env.get("APP_LANGUAGE", "en")
        if current_lang in ("fa", "en"):
            self.set_app_language(current_lang)

    def set_app_language(self, lang: str) -> None:
        set_language(lang)
        from PyQt6.QtWidgets import QApplication
        from PyQt6.QtCore import Qt
        app = QApplication.instance()
        if app:
            app.setLayoutDirection(Qt.LayoutDirection.RightToLeft if lang == "fa" else Qt.LayoutDirection.LeftToRight)
        self.retranslate_ui()
        write_env({"APP_LANGUAGE": lang}, self.env_path)

    def _toggle_language(self) -> None:
        new_lang = "fa" if get_language() == "en" else "en"
        self.set_app_language(new_lang)

    def retranslate_ui(self) -> None:
        self.setWindowTitle(tr("EasyTrader Race-to-Open"))
        self.tab_widget.setTabText(0, tr("Race-to-Open"))
        self.tab_widget.setTabText(1, tr("Queue Watch"))
        self.profile_save_button.setText(tr("Save Profile"))
        self.profile_save_as_button.setText(tr("Save As..."))
        self.profile_delete_button.setText(tr("Delete Profile"))
        self.save_button.setText(tr("Save"))
        self.lang_button.setText("🌐 فارسی" if get_language() == "en" else "🌐 English")

        if hasattr(self, "accounts_panel"):
            self.accounts_panel.retranslate_ui()
        if hasattr(self, "orders_panel"):
            self.orders_panel.retranslate_ui()
        if hasattr(self, "run_panel"):
            self.run_panel.retranslate_ui()
        if hasattr(self, "queue_watch_panel"):
            self.queue_watch_panel.retranslate_ui()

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
        new_idx = self._num_accounts + 1
        write_env({"NUM_ACCOUNTS": str(new_idx)}, self.env_path)
        self._num_accounts = new_idx
        self.accounts_panel.add_row(new_idx)
        self._on_login_requested(new_idx)

    def _on_remove_account_requested(self) -> None:
        if self._num_accounts <= 1:
            QMessageBox.information(self, "Remove Account", "At least one account is required.")
            return
        confirm = QMessageBox.question(
            self, "Remove Account",
            f"Remove account #{self._num_accounts} and its saved token?",
        )
        if confirm != QMessageBox.StandardButton.Yes:
            return
        removed_idx = self.accounts_panel.remove_last_row()
        if removed_idx is None:
            return
        self._num_accounts = removed_idx - 1
        write_env({
            "NUM_ACCOUNTS": str(self._num_accounts),
            f"EASYTRADER_BEARER_TOKEN_{removed_idx}": "",
        }, self.env_path)

    def _on_login_requested(self, account_idx: int) -> None:
        if account_idx in self._login_workers and self._login_workers[account_idx].isRunning():
            return
        worker = LoginWorker(account_idx, self)
        worker.finished_with_token.connect(self._on_login_finished)
        self._login_workers[account_idx] = worker
        worker.start()

    def _on_login_finished(self, account_idx: int, token: str) -> None:
        from broker.auth import is_token_valid
        valid = bool(token) and is_token_valid(token)
        detail = "valid" if valid else "login failed"
        self.accounts_panel.set_account_status(account_idx, valid, detail)
        self._login_workers.pop(account_idx, None)

    def _on_run_clicked(self) -> None:
        self._launch_runner()

    def _on_run_now_clicked(self) -> None:
        self._launch_runner(now_mode=True)

    def _on_stop_clicked(self) -> None:
        if self._runner is not None:
            self._runner.stop()

    def _refresh_opening_state(self) -> None:
        try:
            required = read_unresolved_opening_run(opening_state_path()) is not None
        except OSError:
            required = True
        self.run_panel.set_reconciliation_required(required)

    def _on_reconcile_clicked(self) -> None:
        if self._runner is not None and self._runner.is_running():
            return
        state_path = opening_state_path()
        try:
            reviewed = read_unresolved_opening_run(state_path)
            if reviewed is not None and QMessageBox.question(
                self, tr("Reconcile opening run"),
                tr("Have you checked orders and fills in every configured broker account and resolved any duplicates?")
                + "\n\n" + reviewed,
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No, QMessageBox.StandardButton.No,
            ) == QMessageBox.StandardButton.Yes:
                reconcile_opening_run(state_path, reviewed=reviewed)
        except (OpeningStateError, OSError) as exc:
            QMessageBox.warning(self, tr("Reconcile opening run"), str(exc))
        self._refresh_opening_state()

    def _launch_runner(self, *, now_mode: bool = False) -> None:
        if self._runner is not None and self._runner.is_running():
            return  # a second process would double-submit real orders

        try:
            if read_unresolved_opening_run(opening_state_path()) is not None:
                raise OpeningStateError(tr("Reconcile the previous opening run before starting again."))
        except (OpeningStateError, OSError) as exc:
            self._refresh_opening_state()
            QMessageBox.warning(self, tr("Cannot run"), str(exc))
            return

        timing = self.run_panel.get_timing_config()
        orders = self.orders_panel.get_orders()
        errors = validate_timing(timing, now_mode=now_mode) + validate_orders(orders)
        if errors:
            QMessageBox.warning(self, tr("Cannot run"), "\n".join(errors))
            return
        updates = dict(timing, ORDERS_TO_PLACE=dump_orders(orders))
        overrides = dict(updates, NUM_ACCOUNTS=str(self._num_accounts))
        try:
            config = RunConfig.from_env({**read_env(self.env_path), **os.environ, **overrides}, now_mode=now_mode)
            if config.num_accounts < 1:
                raise ValueError(tr("Configure at least one account."))
            if now_mode:
                when = tr("Now, after warm-up")
                extra_args = ["--now"]
            else:
                _, target, _ = resolve_opening_schedule(config)
                when = datetime.fromtimestamp(target).astimezone().isoformat(sep=" ", timespec="milliseconds")
                extra_args = ["--confirmed-target-epoch", repr(target)]
        except (ValueError, OSError, SystemExit) as exc:
            QMessageBox.warning(self, tr("Cannot run"), str(exc))
            return

        overrides.update(
            RAMP_LEAD_SENDS=str(config.ramp_lead_sends), BASE_RATE_PER_SEC=str(config.base_rate_per_sec),
            SEND_END_TIME=config.send_end_time, VOLUME_STEP=str(config.volume_step),
            VOLUME_STEP_RESET=str(config.volume_step_reset),
        )
        accounts = ", ".join(f"#{idx}" for idx in range(1, config.num_accounts + 1))
        lines = [tr("Live broker orders"), f"{tr('When')}: {when}", f"{tr('Configured accounts')}: {accounts}", ""]
        for order in orders:
            side, price = order_price_intent(order)
            price_text = (
                f"{price} {tr('Rials')} ({tr('Fixed')})" if price is not None
                else tr("Daily ceiling" if side == 0 else "Daily floor")
            )
            lines.append(
                f"{order.get('symbol') or order['symbolIsin']} · {tr('Buy' if side == 0 else 'Sell')} · "
                f"{positive_whole(order['quantity'], 'quantity')} × {price_text}"
            )
        if config.volume_step > 0:
            lines.append(tr("Later submissions may use smaller quantities (configured volume stepping)."))
        lines.append("\n" + tr("Stop sending cannot cancel broker orders."))
        if QMessageBox.question(
            self, tr("Confirm live opening run"), "\n".join(lines),
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No, QMessageBox.StandardButton.No,
        ) != QMessageBox.StandardButton.Yes:
            return

        try:
            write_env(updates, self.env_path)
            os.makedirs("logs", exist_ok=True)
        except OSError as exc:
            QMessageBox.warning(self, tr("Cannot run"), str(exc))
            return
        self.run_panel.clear_log()  # avoid stale output from a prior run looking current
        self._runner = TradingRunner(extra_args=extra_args, parent=self, env_overrides=overrides)
        self.run_panel.attach_runner(self._runner)
        self._runner.finished.connect(self._refresh_opening_state)
        self.run_panel.set_running(True)
        self._runner.start()

    def closeEvent(self, event) -> None:
        if self._runner is not None and self._runner.is_running():
            res = QMessageBox.question(
                self,
                tr("Live opening run"),
                tr("Closing stops new submissions. It cannot cancel orders already sent to the broker. Proceed?"),
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                QMessageBox.StandardButton.No,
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

        self._on_stop_clicked()
        for worker in list(self._login_workers.values()):
            if worker.isRunning():
                worker.requestInterruption()
                worker.quit()
                worker.wait(150)
        if hasattr(self, "orders_panel"):
            self.orders_panel.closeEvent(event)
        super().closeEvent(event)
