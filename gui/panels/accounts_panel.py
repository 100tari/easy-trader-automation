import datetime
from PyQt6.QtCore import pyqtSignal
from PyQt6.QtWidgets import QWidget, QVBoxLayout, QHBoxLayout, QLabel, QPushButton, QScrollArea

from auth_helper import is_token_valid, get_token_expiry


class AccountRow(QWidget):
    def __init__(self, account_idx: int, token: str, parent=None):
        super().__init__(parent)
        self.account_idx = account_idx

        layout = QHBoxLayout(self)
        layout.setContentsMargins(4, 4, 4, 4)

        self.status_label = QLabel("●")
        self.detail_label = QLabel(f"Account #{account_idx}")
        self.login_button = QPushButton("Log in")

        layout.addWidget(self.status_label)
        layout.addWidget(self.detail_label, stretch=1)
        layout.addWidget(self.login_button)

        self.set_status(token)

    def set_status(self, token: str) -> None:
        if token and is_token_valid(token):
            exp = get_token_expiry(token)
            self.status_label.setProperty("role", "status-ok")
            detail = "valid"
            if exp:
                detail = f"valid until {datetime.datetime.fromtimestamp(exp).strftime('%H:%M')}"
            self.detail_label.setText(f"Account #{self.account_idx} — {detail}")
        else:
            self.status_label.setProperty("role", "status-fail")
            self.detail_label.setText(f"Account #{self.account_idx} — needs login")
        self.status_label.style().unpolish(self.status_label)
        self.status_label.style().polish(self.status_label)


class AccountsPanel(QWidget):
    login_requested = pyqtSignal(int)

    def __init__(self, num_accounts: int, env: dict, parent=None):
        super().__init__(parent)
        self.rows: dict[int, AccountRow] = {}

        outer = QVBoxLayout(self)
        outer.addWidget(QLabel("Accounts"))

        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        list_widget = QWidget()
        list_layout = QVBoxLayout(list_widget)

        for i in range(1, num_accounts + 1):
            token = env.get(f"EASYTRADER_BEARER_TOKEN_{i}", "")
            row = AccountRow(i, token)
            row.login_button.clicked.connect(lambda _, idx=i: self.login_requested.emit(idx))
            self.rows[i] = row
            list_layout.addWidget(row)

        list_layout.addStretch(1)
        scroll.setWidget(list_widget)
        outer.addWidget(scroll)

    def set_account_status(self, account_idx: int, valid: bool, detail: str) -> None:
        row = self.rows.get(account_idx)
        if row is None:
            return
        role = "status-ok" if valid else "status-fail"
        row.status_label.setProperty("role", role)
        row.status_label.style().unpolish(row.status_label)
        row.status_label.style().polish(row.status_label)
        row.detail_label.setText(f"Account #{account_idx} — {detail}")
