import datetime
from PyQt6.QtCore import pyqtSignal
from PyQt6.QtWidgets import QWidget, QVBoxLayout, QHBoxLayout, QLabel, QPushButton, QScrollArea

from broker.auth import is_token_valid, get_token_expiry
from gui.i18n import tr


class AccountRow(QWidget):
    def __init__(self, account_idx: int, token: str, parent=None):
        super().__init__(parent)
        self.account_idx = account_idx
        self._last_token = token

        layout = QHBoxLayout(self)
        layout.setContentsMargins(4, 4, 4, 4)

        self.status_label = QLabel("●")
        self.detail_label = QLabel(f"Account #{account_idx}")
        self.login_button = QPushButton(tr("Log in"))

        layout.addWidget(self.status_label)
        layout.addWidget(self.detail_label, stretch=1)
        layout.addWidget(self.login_button)

        self.set_status(token)

    def set_status(self, token: str) -> None:
        self._last_token = token
        acc_text = tr("Account #{account_idx}").format(account_idx=self.account_idx)
        if token and is_token_valid(token):
            exp = get_token_expiry(token)
            self.status_label.setProperty("role", "status-ok")
            detail = tr("valid")
            if exp:
                detail = f"{tr('valid until')} {datetime.datetime.fromtimestamp(exp).strftime('%H:%M')}"
            self.detail_label.setText(f"{acc_text} — {detail}")
        else:
            self.status_label.setProperty("role", "status-fail")
            self.detail_label.setText(f"{acc_text} — {tr('needs login')}")
        self.status_label.style().unpolish(self.status_label)
        self.status_label.style().polish(self.status_label)

    def retranslate_ui(self) -> None:
        self.login_button.setText(tr("Log in"))
        self.set_status(self._last_token)


class AccountsPanel(QWidget):
    login_requested = pyqtSignal(int)
    add_account_requested = pyqtSignal()
    remove_account_requested = pyqtSignal()

    def __init__(self, num_accounts: int, env: dict, parent=None):
        super().__init__(parent)
        self.rows: dict[int, AccountRow] = {}

        outer = QVBoxLayout(self)
        self.header = QLabel(tr("Accounts"))
        self.header.setProperty("role", "section-header")
        outer.addWidget(self.header)

        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        list_widget = QWidget()
        self.list_layout = QVBoxLayout(list_widget)

        for i in range(1, num_accounts + 1):
            token = env.get(f"EASYTRADER_BEARER_TOKEN_{i}", "")
            self._insert_row(i, token)

        self.list_layout.addStretch(1)
        scroll.setWidget(list_widget)
        outer.addWidget(scroll)

        button_row = QHBoxLayout()
        self.add_account_button = QPushButton(tr("+ Add Account"))
        self.remove_account_button = QPushButton(tr("- Remove Account"))
        self.add_account_button.clicked.connect(self.add_account_requested.emit)
        self.remove_account_button.clicked.connect(self.remove_account_requested.emit)
        button_row.addWidget(self.add_account_button)
        button_row.addWidget(self.remove_account_button)
        outer.addLayout(button_row)

    def retranslate_ui(self) -> None:
        self.header.setText(tr("Accounts"))
        self.add_account_button.setText(tr("+ Add Account"))
        self.remove_account_button.setText(tr("- Remove Account"))
        for row in self.rows.values():
            row.retranslate_ui()

    def _insert_row(self, account_idx: int, token: str = "") -> None:
        row = AccountRow(account_idx, token)
        row.login_button.clicked.connect(lambda _, idx=account_idx: self.login_requested.emit(idx))
        self.rows[account_idx] = row
        # Insert before the trailing stretch (last item once it's been added).
        insert_at = max(self.list_layout.count() - 1, 0)
        self.list_layout.insertWidget(insert_at, row)

    def add_row(self, account_idx: int, token: str = "") -> None:
        self._insert_row(account_idx, token)

    def remove_last_row(self) -> int | None:
        if len(self.rows) <= 1:
            return None
        last_idx = max(self.rows.keys())
        row = self.rows.pop(last_idx)
        self.list_layout.removeWidget(row)
        row.deleteLater()
        return last_idx

    def set_account_status(self, account_idx: int, valid: bool, detail: str) -> None:
        row = self.rows.get(account_idx)
        if row is None:
            return
        role = "status-ok" if valid else "status-fail"
        row.status_label.setProperty("role", role)
        row.status_label.style().unpolish(row.status_label)
        row.status_label.style().polish(row.status_label)
        row.detail_label.setText(f"Account #{account_idx} — {detail}")
