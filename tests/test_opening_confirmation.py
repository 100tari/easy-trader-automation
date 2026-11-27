import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PyQt6.QtWidgets import QApplication, QMessageBox

from gui.i18n import set_language
from gui.main_window import MainWindow
from gui.runner import TradingRunner


_app = QApplication.instance() or QApplication([])


class TestOpeningConfirmation(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.state = Path(temp.name) / "opening-unresolved.json"
        env = Path(temp.name) / ".env"
        env.write_text("NUM_ACCOUNTS=2\nAPP_LANGUAGE=en\n")
        self.enterContext(patch("gui.main_window.opening_state_path", return_value=self.state, create=True))
        self.win = MainWindow(str(env))
        self.addCleanup(set_language, "en")
        self.orders = [
            {"symbol": "ABC", "side": 0, "price": 150, "quantity": 25},
            {"symbol": "DEF", "side": 1, "price_mode": "daily_limit", "quantity": 12},
        ]
        self.enterContext(patch.object(self.win.orders_panel, "get_orders", return_value=self.orders))

    def test_now_confirms_live_intent_before_launch_ignoring_invalid_times(self):
        self.win.run_panel.ramp_field.setText("bad")
        self.win.run_panel.target_field.setText("bad")
        with (
            patch("gui.main_window.QMessageBox.warning") as warn,
            patch("gui.main_window.QMessageBox.question", return_value=QMessageBox.StandardButton.Yes) as confirm,
            patch("gui.main_window.TradingRunner") as run,
        ):
            self.win._on_run_now_clicked()
        warn.assert_not_called()
        text = confirm.call_args.args[2]
        for detail in ("Live", "Now", "ABC", "Buy", "150", "25", "DEF", "Sell", "floor", "12", "#1, #2"):
            self.assertIn(detail, text)
        run.return_value.start.assert_called_once()
        self.assertIn("--now", run.call_args.kwargs["extra_args"])
        self.assertEqual(json.loads(run.call_args.kwargs["env_overrides"]["ORDERS_TO_PLACE"]), self.orders)
        self.assertEqual(run.call_args.kwargs["env_overrides"]["NUM_ACCOUNTS"], "2")

    def test_scheduled_confirmation_has_dated_local_target_and_no_default_yes(self):
        with (
            patch("gui.main_window.QMessageBox.warning"),
            patch("gui.main_window.QMessageBox.question", return_value=QMessageBox.StandardButton.No) as confirm,
            patch("gui.main_window.TradingRunner") as run,
        ):
            self.win._on_run_clicked()
        self.assertRegex(confirm.call_args.args[2], r"\d{4}-\d{2}-\d{2} 08:45:00")
        self.assertEqual(confirm.call_args.args[4], QMessageBox.StandardButton.No)
        run.assert_not_called()

    def test_reconcile_requires_explicit_broker_review(self):
        self.state.write_text('{"run_id": "test", "configured_accounts": [1, 2]}')
        with (
            patch("gui.main_window.QMessageBox.warning") as warn,
            patch("gui.main_window.QMessageBox.question", side_effect=[
                QMessageBox.StandardButton.No, QMessageBox.StandardButton.Yes,
            ]) as confirm,
            patch("gui.main_window.TradingRunner") as runner,
        ):
            self.win._on_run_clicked()
            warn.assert_called_once()
            runner.assert_not_called()
            self.win.run_panel.reconcile_button.click()
            self.assertTrue(self.state.exists())
            self.win.run_panel.reconcile_button.click()
        self.assertFalse(self.state.exists())
        self.assertIn("broker", confirm.call_args.args[2])

    def test_stop_really_ends_child_instead_of_relying_on_window_close_message(self):
        runner = TradingRunner()
        with patch.object(runner, "is_running", return_value=True), patch.object(runner, "_process") as process:
            runner.stop()
        process.kill.assert_called_once()
