"""Child processes must speak UTF-8 regardless of the host code page.

Windows regression: the GUI decodes child stdout/stderr as UTF-8, but a
child launched without PYTHONUTF8 inherits the ANSI code page (cp1252) for
piped stdio. Persian broker text then raised UnicodeEncodeError in the
child (masking broker verdicts) and em-dashes arrived as mojibake.

The hostile-locale environment below reproduces the same failure class on
any OS: C locale + coercion disabled + UTF-8 mode off -> ascii stdio.
"""
import os
import sys
import tempfile
import time
import unittest
from contextlib import contextmanager
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PyQt6.QtWidgets import QApplication

from gui.paths import child_process_env
from gui.runner import TradingRunner
from gui.watcher_runner import WatcherRunner

# QApplication (not QCoreApplication): this module imports alphabetically
# before the widget test modules, and whichever module creates the app first
# must make it widget-capable for them.
_app = QApplication.instance() or QApplication([])

HOSTILE_ENV = {"LC_ALL": "C", "PYTHONCOERCECLOCALE": "0", "PYTHONUTF8": "0"}


@contextmanager
def _hostile_locale():
    saved = {k: os.environ.get(k) for k in HOSTILE_ENV}
    os.environ.update(HOSTILE_ENV)
    try:
        yield
    finally:
        for k, v in saved.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v


def _pump_until(predicate, timeout=15.0):
    deadline = time.time() + timeout
    while not predicate() and time.time() < deadline:
        _app.processEvents()
        time.sleep(0.005)


class TestChildProcessEnv(unittest.TestCase):
    def test_forces_utf8_mode(self):
        self.assertEqual(child_process_env().get("PYTHONUTF8"), "1")

    def test_keeps_output_unbuffered(self):
        self.assertEqual(child_process_env().get("PYTHONUNBUFFERED"), "1")


class TestTradingRunnerUtf8(unittest.TestCase):
    def test_farabi_child_uses_confirmed_account_count_not_inherited_value(self):
        with tempfile.TemporaryDirectory() as td:
            script = Path(td, "child.py")
            script.write_text('import os\nprint(os.environ["BROKER_FARABI_NUM_ACCOUNTS"])\n')
            runner = TradingRunner(script_path=str(script), farabi_accounts=2)
            lines, done = [], []
            runner.log_line.connect(lines.append)
            runner.finished.connect(done.append)
            from unittest import mock
            with mock.patch.dict(os.environ, {"BROKER_FARABI_NUM_ACCOUNTS": "9"}):
                runner.start()
                _pump_until(lambda: bool(done))
            self.assertEqual(done, [0])
            self.assertEqual(lines, ["2"])

    def test_preview_passes_draft_orders_without_tailing_trade_logs(self):
        with tempfile.TemporaryDirectory() as td:
            script = Path(td, "child.py")
            script.write_text('import os\nprint(os.environ.get("ORDERS_TO_PLACE"))\n')
            runner = TradingRunner(
                script_path=str(script), extra_args=["--preview"], draft_orders='[{"price": 2474}]',
            )
            lines, done = [], []
            runner.log_line.connect(lines.append)
            runner.finished.connect(done.append)
            runner.start()
            _pump_until(lambda: bool(done))
            runner.stop()
        self.assertEqual(done, [0])
        self.assertIn('[{"price": 2474}]', lines)
        self.assertIsNone(runner._log_path)

    def test_persian_stdout_reaches_gui_intact(self):
        with tempfile.TemporaryDirectory() as td:
            script = Path(td) / "child.py"
            script.write_text(
                'import sys\nprint(sys.stdout.encoding)\nprint("کاوان")\n',
                encoding="utf-8",
            )
            runner = TradingRunner(python_bin=sys.executable, script_path=str(script))
            lines, done = [], []
            runner.log_line.connect(lines.append)
            runner.finished.connect(done.append)
            with _hostile_locale():
                runner.start()
                _pump_until(lambda: bool(done))
            runner.stop()
            self.assertTrue(done, "child process did not finish")
            self.assertIn("utf-8", lines, f"child stdio not UTF-8: {lines}")
            self.assertIn("کاوان", lines, f"Persian line lost or garbled: {lines}")


class TestWatcherRunnerUtf8(unittest.TestCase):
    def test_persian_stderr_reaches_gui_intact(self):
        with tempfile.TemporaryDirectory() as td:
            script = Path(td) / "child.py"
            script.write_text(
                'import sys\nsys.stderr.write("کاوان\\n")\n',
                encoding="utf-8",
            )
            events = Path(td) / "events.jsonl"
            runner = WatcherRunner()
            errors, done = [], []
            runner.error.connect(errors.append)
            runner.process_finished.connect(done.append)
            with _hostile_locale():
                ok = runner.start_command([str(script)], str(events))
                self.assertTrue(ok)
                _pump_until(lambda: bool(done))
            runner.stop()
            self.assertTrue(done, "child process did not finish")
            self.assertTrue(
                any("کاوان" in e for e in errors),
                f"Persian stderr lost or garbled: {errors}",
            )


if __name__ == "__main__":
    unittest.main()
