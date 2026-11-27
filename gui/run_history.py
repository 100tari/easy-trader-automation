import glob
import os

from PyQt6.QtWidgets import (
    QDialog, QVBoxLayout, QTableWidget, QTableWidgetItem, QHeaderView, QLabel,
)

from gui.log_parsing import parse_jsonl_file

COLUMNS = ["Date", "Ramp time", "Target time", "Order cap", "Accounts (sent/accepted/unverified)"]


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
        self.table.horizontalHeader().setSectionResizeMode(len(COLUMNS) - 1, QHeaderView.ResizeMode.ResizeToContents)
        self.table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        layout.addWidget(self.table)

        self._load_runs(logs_dir)

    def _load_runs(self, logs_dir: str) -> None:
        paths = sorted(glob.glob(os.path.join(logs_dir, "run-*.jsonl")), reverse=True)
        for path in paths:
            date_str = os.path.basename(path).removeprefix("run-").removesuffix(".jsonl")
            for parsed in reversed(parse_jsonl_file(path)):
                meta = parsed["run_meta"] or {}
                accounts_summary = ", ".join(
                    f"#{idx}: {c['sent']}/{c['accepted']}/{c['unverified']}"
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
