import json
import os
from datetime import datetime

from PyQt6.QtCore import QObject, QProcess, QTimer, pyqtSignal


class TradingRunner(QObject):
    log_line = pyqtSignal(str)
    attempt_logged = pyqtSignal(dict)
    run_meta_logged = pyqtSignal(dict)
    finished = pyqtSignal(int)

    def __init__(self, python_bin: str = ".venv/bin/python",
                 script_path: str = "4-concurrent-test.py",
                 extra_args: list | None = None, parent=None):
        super().__init__(parent)
        self.python_bin = python_bin
        self.script_path = script_path
        self.extra_args = extra_args or []
        self._process = QProcess(self)
        self._process.readyReadStandardOutput.connect(self._on_stdout)
        self._process.readyReadStandardError.connect(self._on_stderr)
        self._process.finished.connect(self._on_finished)

        self._log_path = None
        self._log_offset = 0
        self._run_meta_seen = False
        self._tail_timer = QTimer(self)
        self._tail_timer.setInterval(200)
        self._tail_timer.timeout.connect(self._tail_log)

    def start(self) -> None:
        self._log_path = f"logs/run-{datetime.now().strftime('%Y-%m-%d')}.jsonl"
        self._log_offset = os.path.getsize(self._log_path) if os.path.exists(self._log_path) else 0
        self._run_meta_seen = False
        self._process.start(self.python_bin, [self.script_path] + self.extra_args)
        self._tail_timer.start()

    def stop(self) -> None:
        if self._process.state() != QProcess.ProcessState.NotRunning:
            self._process.terminate()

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
        if not self._log_path or not os.path.exists(self._log_path):
            return
        with open(self._log_path, "r", encoding="utf-8") as f:
            f.seek(self._log_offset)
            new_data = f.read()
            self._log_offset = f.tell()

        for line in new_data.splitlines():
            line = line.strip()
            if not line:
                continue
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
