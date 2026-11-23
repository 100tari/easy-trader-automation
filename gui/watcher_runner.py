"""Subprocess runner for queue_watch.watcher with event log tailing."""
import json
import os
import sys
from pathlib import Path

from PyQt6.QtCore import QObject, QProcess, QProcessEnvironment, QTimer, pyqtSignal

from gui.log_parsing import read_complete_lines
from gui.paths import RUN_WATCHER_FLAG, child_process_env, is_frozen
from queue_watch.watcher import STOP_MARKER


class WatcherRunner(QObject):
    """Manages the background watcher daemon process and tails its JSONL events."""

    event_received = pyqtSignal(dict)
    process_started = pyqtSignal()
    process_finished = pyqtSignal(int)
    error = pyqtSignal(str)

    def __init__(self, parent: QObject | None = None):
        super().__init__(parent)
        self._process: QProcess | None = None
        self._events_path: str | None = None
        self._offset: int = 0

        self._poll_timer = QTimer(self)
        self._poll_timer.setInterval(100)
        self._poll_timer.timeout.connect(self._poll_events)

    def tail_file(self, events_path: str, from_end: bool = False) -> None:
        """Point file tailing at events_path.

        If from_end is True and the file already exists, start offset at EOF
        so historical events from earlier runs are not replayed (GUI-6).
        """
        self._events_path = events_path
        if from_end and os.path.isfile(events_path):
            try:
                self._offset = os.path.getsize(events_path)
            except OSError:
                self._offset = 0
        else:
            self._offset = 0

    def start_command(self, args: list[str], events_path: str) -> bool:
        """Launch Python executable with args and tail events_path."""
        if self.is_running():
            self.stop()

        self.tail_file(events_path, from_end=True)

        self._process = QProcess(self)
        self._process.started.connect(self.process_started)
        self._process.finished.connect(self._on_finished)
        self._process.readyReadStandardError.connect(self._on_stderr)

        env = QProcessEnvironment.systemEnvironment()
        for key, value in child_process_env().items():
            env.insert(key, value)
        self._process.setProcessEnvironment(env)

        self._process.start(sys.executable, args)
        started = self._process.waitForStarted(1000)
        if started:
            self._poll_timer.start()
        return started

    def start(
        self,
        state_path: str,
        events_path: str,
        extra_args: list[str] | None = None,
    ) -> bool:
        """Start watcher process with state and events paths.

        From a frozen (PyInstaller) build there is no separate interpreter or
        importable ``queue_watch.watcher`` module on disk, so the executable
        re-invokes itself with ``--run-watcher`` and gui.main runs the watcher
        in-process in the child process.
        """
        if is_frozen():
            args = [RUN_WATCHER_FLAG, "--state", state_path, "--events", events_path]
        else:
            args = [
                "-m",
                "queue_watch",
                "--state",
                state_path,
                "--events",
                events_path,
            ]
        if extra_args:
            args.extend(extra_args)
        return self.start_command(args, events_path)

    def stop(self, timeout_ms: int = 3000) -> None:
        """Terminate process cleanly, killing if timeout expires."""
        self._poll_timer.stop()

        if self._process is not None and self._process.state() != QProcess.ProcessState.NotRunning:
            # Create the stop marker so the child can exit gracefully and
            # drain in-flight trade tasks (BUG-1, Windows-only degrades to
            # kill/timeout if the marker is checked between cycles).
            try:
                Path(STOP_MARKER).touch()
            except OSError:
                pass
            self._process.terminate()
            if not self._process.waitForFinished(timeout_ms):
                self._process.kill()
                self._process.waitForFinished(1000)
            try:
                Path(STOP_MARKER).unlink(missing_ok=True)
            except OSError:
                pass

        # Final drain of remaining complete lines
        self._poll_events()

    def is_running(self) -> bool:
        return (
            self._process is not None
            and self._process.state() == QProcess.ProcessState.Running
        )

    def _on_finished(self, exit_code: int, exit_status: QProcess.ExitStatus) -> None:
        self._poll_timer.stop()
        self._poll_events()
        self.process_finished.emit(exit_code)

    def _on_stderr(self) -> None:
        if self._process is not None:
            data = self._process.readAllStandardError().data().decode("utf-8", errors="replace")
            if data.strip():
                self.error.emit(data.strip())

    def _poll_events(self) -> None:
        if not self._events_path:
            return
        lines, self._offset = read_complete_lines(self._events_path, self._offset)
        for line in lines:
            line = line.strip()
            if not line:
                continue
            try:
                data = json.loads(line)
                self.event_received.emit(data)
            except Exception:
                pass
