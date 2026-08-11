import asyncio
import os

from PyQt6.QtCore import QThread, pyqtSignal
from PyQt6.QtWidgets import QMainWindow, QWidget, QHBoxLayout, QVBoxLayout, QPushButton

from gui.config_io import read_env, write_env, load_orders, dump_orders
from gui.panels.accounts_panel import AccountsPanel
from gui.panels.orders_panel import OrdersPanel
from gui.panels.run_panel import RunPanel
from gui.runner import TradingRunner

ENV_PATH = ".env"


class LoginWorker(QThread):
    finished_with_token = pyqtSignal(int, str)

    def __init__(self, account_idx: int, parent=None):
        super().__init__(parent)
        self.account_idx = account_idx

    def run(self) -> None:
        from auth_helper import get_valid_token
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

        panels = QWidget()
        panels_layout = QHBoxLayout(panels)
        panels_layout.setContentsMargins(0, 0, 0, 0)

        self.accounts_panel = AccountsPanel(num_accounts, env)
        self.orders_panel = OrdersPanel(orders)
        self.run_panel = RunPanel(env)

        panels_layout.addWidget(self.accounts_panel, stretch=1)
        panels_layout.addWidget(self.orders_panel, stretch=2)
        panels_layout.addWidget(self.run_panel, stretch=1)
        outer.addWidget(panels, stretch=1)

        self.save_button = QPushButton("Save")
        outer.addWidget(self.save_button)

        self._num_accounts = num_accounts
        self._login_workers: dict[int, LoginWorker] = {}
        self._runner: TradingRunner | None = None

        self.save_button.clicked.connect(self._on_save)
        self.accounts_panel.login_requested.connect(self._on_login_requested)
        self.run_panel.run_requested.connect(self._on_run_clicked)

    def _current_env_updates(self) -> dict:
        updates = self.run_panel.get_timing_config()
        updates["ORDERS_TO_PLACE"] = dump_orders(self.orders_panel.get_orders())
        return updates

    def _on_save(self) -> None:
        write_env(self._current_env_updates(), self.env_path)

    def _on_login_requested(self, account_idx: int) -> None:
        if account_idx in self._login_workers and self._login_workers[account_idx].isRunning():
            return
        worker = LoginWorker(account_idx, self)
        worker.finished_with_token.connect(self._on_login_finished)
        self._login_workers[account_idx] = worker
        worker.start()

    def _on_login_finished(self, account_idx: int, token: str) -> None:
        from auth_helper import is_token_valid
        valid = bool(token) and is_token_valid(token)
        detail = "valid" if valid else "login failed"
        self.accounts_panel.set_account_status(account_idx, valid, detail)
        self._login_workers.pop(account_idx, None)

    def _on_run_clicked(self) -> None:
        self._on_save()  # implicit save before launch, no separate confirm screen
        os.makedirs("logs", exist_ok=True)
        self._runner = TradingRunner(parent=self)
        self.run_panel.attach_runner(self._runner)
        self._runner.start()

    def closeEvent(self, event) -> None:
        for worker in list(self._login_workers.values()):
            if worker.isRunning():
                worker.requestInterruption()
                worker.quit()
                worker.wait(150)
        if hasattr(self, "orders_panel") and hasattr(self.orders_panel, "_active_resolvers"):
            for worker in list(self.orders_panel._active_resolvers.values()):
                if worker.isRunning():
                    worker.requestInterruption()
                    worker.quit()
                    worker.wait(150)
        super().closeEvent(event)

