import json
import os
import sys
from datetime import datetime

from PyQt6.QtCore import QObject, QProcess, QProcessEnvironment, QTimer, pyqtSignal

from gui.log_parsing import read_complete_lines
from gui.paths import TRADING_MODULE, build_command, child_process_env, is_frozen


class TradingRunner(QObject):
    log_line = pyqtSignal(str)
    attempt_logged = pyqtSignal(dict)
    run_meta_logged = pyqtSignal(dict)
    finished = pyqtSignal(int)

    def __init__(self, python_bin: str | None = None,
                 script_path: str | None = None,
                 extra_args: list | None = None, parent=None, *,
                 draft_orders: str | None = None, farabi_accounts: int | None = None,
                 timing: dict[str, str] | None = None):
        super().__init__(parent)
        # sys.executable is the interpreter running the GUI (the venv's, in a
        # source checkout) or the frozen exe itself; see gui.paths.
        self.python_bin = python_bin or sys.executable
        self.script_path = script_path or TRADING_MODULE
        self.extra_args = extra_args or []
        self._draft_orders = draft_orders
        self._farabi_accounts = farabi_accounts
        self._timing = timing or {}
        self._process = QProcess(self)
        self._process.readyReadStandardOutput.connect(self._on_stdout)
        self._process.readyReadStandardError.connect(self._on_stderr)
        self._process.finished.connect(self._on_finished)
        self._process.errorOccurred.connect(self._on_error)

        self._log_path = None
        self._log_offset = 0
        self._run_meta_seen = False
        self._tail_timer = QTimer(self)
        self._tail_timer.setInterval(200)
        self._tail_timer.timeout.connect(self._tail_log)

    def start(self) -> None:
        self._log_path = None
        self._log_offset = 0
        if "--preview" not in self.extra_args and self._draft_orders is None:
            self._log_path = f"logs/run-{datetime.now().strftime('%Y-%m-%d')}.jsonl"
            if os.path.exists(self._log_path):
                self._log_offset = os.path.getsize(self._log_path)
        self._run_meta_seen = False
        program, args = build_command(is_frozen(), self.python_bin, self.script_path, self.extra_args)
        env = QProcessEnvironment.systemEnvironment()
        for key, value in child_process_env().items():
            env.insert(key, value)
        if self._draft_orders is not None:
            env.insert("ORDERS_TO_PLACE", self._draft_orders)
        if self._farabi_accounts is not None:
            env.insert("BROKER_FARABI_NUM_ACCOUNTS", str(self._farabi_accounts))
        for key, value in self._timing.items():
            env.insert(key, value)
        self._process.setProcessEnvironment(env)
        self._process.start(program, args)
        if self._log_path is not None:
            self._tail_timer.start()

    def is_running(self) -> bool:
        return self._process.state() != QProcess.ProcessState.NotRunning

    def stop(self) -> None:
        if self.is_running():
            self._process.terminate()

    def _on_error(self, error) -> None:
        # finished() is never emitted when the process fails to start, which
        # would leave the panel stuck in its running state.
        if error == QProcess.ProcessError.FailedToStart:
            self._tail_timer.stop()
            self.log_line.emit(f"[runner] failed to start {self.python_bin}")
            self.finished.emit(-1)

    def _on_stdout(self) -> None:
        data = bytes(self._process.readAllStandardOutput()).decode("utf-8", errors="replace")
        for line in data.splitlines():
            if line:
                self.log_line.emit(line)

    def _on_stderr(self) -> None:
        data = bytes(self._process.readAllStandardError()).decode("utf-8", errors="replace")
        for line in data.splitlines():
            if line:
                self.log_line.emit(f"[stderr] {line}")

    def _on_finished(self, exit_code: int, _exit_status) -> None:
        self._tail_timer.stop()
        self._tail_log()  # final drain
        self.finished.emit(exit_code)

    def _tail_log(self) -> None:
        if not self._log_path:
            return
        lines, self._log_offset = read_complete_lines(self._log_path, self._log_offset)

        for line in lines:
            line = line.strip()
            try:
                entry = json.loads(line)
            except json.JSONDecodeError:
                continue
            if entry.get("type") == "run_meta":
                if not self._run_meta_seen:
                    self._run_meta_seen = True
                    self.run_meta_logged.emit(entry)
            else:
                self.attempt_logged.emit(entry)
