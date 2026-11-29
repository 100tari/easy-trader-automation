import json
import os
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PyQt6.QtCore import QCoreApplication
from PyQt6.QtGui import QCloseEvent
from PyQt6.QtWidgets import QApplication, QMessageBox, QTabWidget

from gui.main_window import MainWindow
from gui.panels.queue_watch_panel import QueueWatchPanel
from gui.profiles import load_profile, save_profile
from queue_watch.config import WatchSettings

_app = QApplication.instance() or QApplication([])


class TestMainWindowTabs(unittest.TestCase):
    def setUp(self):
        self.td = tempfile.TemporaryDirectory()
        self.env_path = os.path.join(self.td.name, ".env")
        Path(self.env_path).write_text("NUM_ACCOUNTS=1\n")

    def tearDown(self):
        self.td.cleanup()

    def test_main_window_has_queue_watch_tab(self):
        win = MainWindow(env_path=self.env_path)
        self.assertTrue(hasattr(win, "tab_widget"))
        self.assertIsInstance(win.tab_widget, QTabWidget)
        tab_names = [win.tab_widget.tabText(i) for i in range(win.tab_widget.count())]
        self.assertIn("Queue Watch", tab_names)
        self.assertTrue(hasattr(win, "queue_watch_panel"))
        self.assertIsInstance(win.queue_watch_panel, QueueWatchPanel)

    def test_broker_selection_persists_and_only_enables_previews_for_candidates(self):
        win = MainWindow(env_path=self.env_path)
        self.assertEqual(win.broker_combo.currentData(), "mofid")
        self.assertEqual(
            [win.broker_combo.itemData(i) for i in range(win.broker_combo.count())],
            ["mofid", "bmi", "danayan", "ordibehesht", "alvand", "bidar", "farabi", "mobin"],
        )
        win.broker_combo.setCurrentIndex(win.broker_combo.findData("danayan"))
        self.assertIn("BROKER=danayan", Path(self.env_path).read_text())
        self.assertFalse(win.accounts_panel.isHidden())
        self.assertTrue(win.accounts_panel.rows[1].login_button.isEnabled())
        self.assertFalse(win.run_panel.run_button.isEnabled())
        self.assertFalse(win.run_panel.run_now_button.isEnabled())
        self.assertTrue(win.run_panel.preview_button.isEnabled())
        reopened = MainWindow(env_path=self.env_path)
        self.assertEqual(reopened.broker_combo.currentData(), "danayan")
        win.broker_combo.setCurrentIndex(win.broker_combo.findData("mofid"))
        self.assertFalse(win.accounts_panel.isHidden())
        self.assertTrue(win.run_panel.run_button.isEnabled())

    def test_account_counts_and_cached_statuses_are_broker_specific(self):
        Path(self.env_path).write_text(
            "NUM_ACCOUNTS=2\nBROKER_BIDAR_NUM_ACCOUNTS=3\nEASYTRADER_BEARER_TOKEN_1=test-mofid\n"
        )
        Path(self.td.name, ".playwright_session_bidar_2").mkdir()
        win = MainWindow(env_path=self.env_path)
        self.assertEqual(len(win.accounts_panel.rows), 2)
        self.assertIn("valid", win.accounts_panel.rows[1].detail_label.text())
        win.broker_combo.setCurrentIndex(win.broker_combo.findData("bidar"))
        self.assertEqual(len(win.accounts_panel.rows), 3)
        self.assertIn("needs login", win.accounts_panel.rows[1].detail_label.text())
        self.assertIn("check saved session", win.accounts_panel.rows[2].detail_label.text())

        with mock.patch.object(win, "_on_login_requested") as login:
            win._on_add_account_requested()
        login.assert_called_once_with(4)
        config = Path(self.env_path).read_text()
        self.assertIn("BROKER_BIDAR_NUM_ACCOUNTS=4\n", config)
        self.assertIn("NUM_ACCOUNTS=2\n", config)

    def test_removing_candidate_account_forgets_only_its_profile(self):
        Path(self.env_path).write_text("BROKER=bmi\nBROKER_BMI_NUM_ACCOUNTS=2\n")
        first = Path(self.td.name, ".playwright_session_bmi_1")
        removed = Path(self.td.name, ".playwright_session_bmi_2")
        other = Path(self.td.name, ".playwright_session_ordibehesht_2")
        for profile in (first, removed, other):
            profile.mkdir()
        win = MainWindow(env_path=self.env_path)
        with mock.patch("PyQt6.QtWidgets.QMessageBox.question", return_value=QMessageBox.StandardButton.Yes):
            win._on_remove_account_requested()
        self.assertTrue(first.is_dir())
        self.assertTrue(other.is_dir())
        self.assertFalse(removed.exists())
        self.assertEqual(list(win.accounts_panel.rows), [1])
        self.assertIn("BROKER_BMI_NUM_ACCOUNTS=1\n", Path(self.env_path).read_text())

    def test_login_click_passes_broker_and_account_without_enabling_trading(self):
        Path(self.env_path).write_text("BROKER=danayan\n")
        win = MainWindow(env_path=self.env_path)
        with mock.patch("gui.main_window.LoginWorker") as worker:
            win.accounts_panel.rows[1].login_button.click()
        worker.assert_called_once_with(
            1, win, broker_id="danayan", profile_root=Path(self.td.name),
        )
        worker.return_value.start.assert_called_once()
        self.assertFalse(win.broker_combo.isEnabled())
        self.assertFalse(win.run_panel.run_now_button.isEnabled())

    def test_farabi_enables_immediate_and_scheduled_runs(self):
        Path(self.env_path).write_text("BROKER=farabi\n")
        win = MainWindow(env_path=self.env_path)
        self.assertEqual(win.broker_combo.currentData(), "farabi")
        self.assertEqual(win.broker_combo.currentText(), "Farabi (Farabixo)")
        self.assertTrue(win.accounts_panel.rows[1].login_button.isEnabled())
        self.assertIn("Portfolio", win.broker_status.text())
        self.assertTrue(win.run_panel.preview_button.isEnabled())
        self.assertTrue(win.run_panel.run_button.isEnabled())
        self.assertTrue(win.run_panel.run_now_button.isEnabled())

    def test_farabi_scheduled_run_requires_confirmation(self):
        Path(self.env_path).write_text("BROKER=farabi\n")
        win = MainWindow(env_path=self.env_path)
        orders = [{"symbolIsin": "IRTKMOFD0001", "price": 645139, "quantity": 10}]
        with mock.patch.object(win.orders_panel, "get_orders", return_value=orders), \
                mock.patch("gui.main_window.QMessageBox.question", return_value=QMessageBox.StandardButton.Yes) as confirm, \
                mock.patch("gui.main_window.TradingRunner") as runner:
            win.run_panel.run_button.click()
        self.assertIn("Schedule", confirm.call_args.args[2])
        self.assertEqual(runner.call_args.kwargs["extra_args"], ["--broker", "farabi"])
        self.assertEqual(runner.call_args.kwargs["farabi_accounts"], 1)
        self.assertIn("TARGET_OPEN_TIME", runner.call_args.kwargs["timing"])

    def test_farabi_run_now_confirms_the_exact_order_and_passes_a_snapshot(self):
        original = "BROKER=farabi\n"
        Path(self.env_path).write_text(original)
        win = MainWindow(env_path=self.env_path)
        orders = [{"symbolIsin": "IRTKMOFD0001", "price": 645139, "quantity": 10, "side": "sell"}]
        with mock.patch.object(win.orders_panel, "get_orders", return_value=orders), \
                mock.patch("gui.main_window.QMessageBox.question", return_value=QMessageBox.StandardButton.Yes) as confirm, \
                mock.patch("gui.main_window.TradingRunner") as runner:
            win.run_panel.run_now_button.click()
        for detail in ("account #1", "IRTKMOFD0001", "645139", "10", "SELL"):
            self.assertIn(detail, confirm.call_args.args[2])
        runner.assert_called_once_with(
            extra_args=["--broker", "farabi", "--now"], parent=win, draft_orders=json.dumps(orders),
            farabi_accounts=1,
        )
        runner.return_value.start.assert_called_once()
        self.assertEqual(Path(self.env_path).read_text(), original)

    def test_farabi_confirmation_cannot_fall_back_to_mofid(self):
        Path(self.env_path).write_text("BROKER=farabi\n")
        win = MainWindow(env_path=self.env_path)

        def switch_broker(*_args):
            win.broker_combo.setCurrentIndex(win.broker_combo.findData("mofid"))
            return QMessageBox.StandardButton.Yes

        with mock.patch.object(win.orders_panel, "get_orders", return_value=[
            {"symbolIsin": "IRTKMOFD0001", "price": 645139, "quantity": 10}
        ]), mock.patch("gui.main_window.QMessageBox.question", side_effect=switch_broker), \
                mock.patch("gui.main_window.TradingRunner") as runner, \
                mock.patch("gui.main_window.os.makedirs"):
            win.run_panel.run_now_button.click()
        runner.assert_not_called()

    def test_farabi_confirmation_shows_number_of_accounts_and_total_orders(self):
        Path(self.env_path).write_text("BROKER=farabi\nBROKER_FARABI_NUM_ACCOUNTS=2\n")
        win = MainWindow(env_path=self.env_path)
        with mock.patch.object(win.orders_panel, "get_orders", return_value=[
            {"symbolIsin": "IRTKMOFD0001", "price": 645139, "quantity": 10},
            {"symbolIsin": "IRTKMOFD0002", "price": 730000, "quantity": 20, "side": "sell"},
        ]), mock.patch("gui.main_window.QMessageBox.question", return_value=QMessageBox.StandardButton.No) as confirm, \
                mock.patch("gui.main_window.QMessageBox.warning"), mock.patch("gui.main_window.TradingRunner") as runner:
            win.run_panel.run_now_button.click()
        text = confirm.call_args.args[2]
        self.assertIn("accounts #1–#2", text)
        self.assertIn("4 total", text)
        self.assertIn("IRTKMOFD0002", text)
        runner.assert_not_called()

    def test_unknown_configured_broker_does_not_enable_mofid(self):
        Path(self.env_path).write_text("BROKER=mofidd\n")
        win = MainWindow(env_path=self.env_path)
        self.assertIsNone(win.broker_combo.currentData())
        self.assertFalse(win.run_panel.run_button.isEnabled())
        self.assertFalse(win.run_panel.preview_button.isEnabled())
        self.assertFalse(win.queue_watch_panel.toggle_btn.isEnabled())

    def test_active_run_blocks_switching_brokers(self):
        win = MainWindow(env_path=self.env_path)
        win._runner = SimpleNamespace(is_running=lambda: True)
        win._update_broker_lock()
        self.assertFalse(win.broker_combo.isEnabled())
        win.broker_combo.setCurrentIndex(win.broker_combo.findData("bmi"))
        self.assertEqual(win.broker_combo.currentData(), "mofid")

    def test_preview_passes_the_selected_broker_explicitly(self):
        original = "BROKER=bidar\nORDERS_TO_PLACE=[]\n"
        Path(self.env_path).write_text(original)
        win = MainWindow(env_path=self.env_path)
        orders = [{"symbolIsin": "IRO1TEST0001", "quantity": 2, "price": 74.0}]
        with mock.patch.object(win.orders_panel, "get_orders", return_value=orders), \
                mock.patch("gui.main_window.os.makedirs") as mkdir, \
                mock.patch("gui.main_window.TradingRunner") as runner:
            win.run_panel.preview_button.click()
            runner.assert_called_once_with(
                extra_args=["--broker", "bidar", "--preview"], parent=win,
                draft_orders=json.dumps(orders),
            )
            runner.return_value.start.assert_called_once()
            mkdir.assert_not_called()
        self.assertEqual(Path(self.env_path).read_text(), original)

    def test_switch_to_candidate_disarms_trade_and_keeps_alarms(self):
        win = MainWindow(env_path=self.env_path)
        panel = win.queue_watch_panel
        panel.watches = [
            WatchSettings("trade", "TEST", "ISIN", "123", action="sell", armed=True),
            WatchSettings("alarm", "TEST", "ISIN", "123", action="alarm", armed=True),
        ]
        with mock.patch.object(panel, "save_state") as save:
            win.broker_combo.setCurrentIndex(win.broker_combo.findData("bmi"))
        self.assertFalse(panel.watches[0].armed)
        self.assertTrue(panel.watches[1].armed)
        self.assertFalse(panel.get_arm_checkbox(0).isEnabled())
        self.assertTrue(panel.get_arm_checkbox(1).isEnabled())
        save.assert_called_once()

    def test_profile_roundtrip_includes_queue_watch_and_strips_runtime(self):
        p_dir = os.path.join(self.td.name, "profiles")
        qw_data = {
            "globals": {"dry_run": True},
            "watches": [{
                "id": "w1", "symbol": "خزامیا", "isin": "IRO1ZMYD0001", "ins_code": "123",
                "queue_side": "sell", "action": "sell", "armed": True, "arm_id": 999,
            }],
        }
        save_profile("test_p", orders=[], timing={}, dir=p_dir, queue_watch=qw_data)
        loaded = load_profile("test_p", dir=p_dir)
        self.assertIn("queue_watch", loaded)
        self.assertFalse(loaded["queue_watch"]["watches"][0]["armed"])
        self.assertEqual(loaded["queue_watch"]["watches"][0]["arm_id"], 0)

    def test_profile_without_queue_watch_imports_cleanly(self):
        p_dir = os.path.join(self.td.name, "profiles")
        # Legacy profile without queue_watch
        save_profile("legacy_p", orders=[], timing={}, dir=p_dir)
        loaded = load_profile("legacy_p", dir=p_dir)
        self.assertNotIn("queue_watch", loaded)

        win = MainWindow(env_path=self.env_path)
        # Should not crash and should reset watches
        win._apply_profile(loaded)
        self.assertEqual(len(win.queue_watch_panel.watches), 0)

    def test_close_event_prompts_when_trade_watches_armed(self):
        win = MainWindow(env_path=self.env_path)
        w_trade = WatchSettings("w1", "خزامیا", "IRO1ZMYD0001", "123",
                                action="sell", armed=True)
        win.queue_watch_panel.watches = [w_trade]

        # User clicks Cancel / No
        with mock.patch("PyQt6.QtWidgets.QMessageBox.question", return_value=QMessageBox.StandardButton.No):
            ev = QCloseEvent()
            win.closeEvent(ev)
            self.assertFalse(ev.isAccepted())

        # User clicks Proceed / Yes
        with mock.patch("PyQt6.QtWidgets.QMessageBox.question", return_value=QMessageBox.StandardButton.Yes):
            ev2 = QCloseEvent()
            win.closeEvent(ev2)
            self.assertTrue(ev2.isAccepted())

    def test_close_event_no_prompt_when_only_alarms_armed_or_unarmed(self):
        win = MainWindow(env_path=self.env_path)
        w_alarm = WatchSettings("w1", "خزامیا", "IRO1ZMYD0001", "123",
                                action="alarm", armed=True)
        w_trade_unarmed = WatchSettings("w2", "فولاد", "IRO1FOLD0001", "456",
                                        action="sell", armed=False)
        win.queue_watch_panel.watches = [w_alarm, w_trade_unarmed]

        with mock.patch("PyQt6.QtWidgets.QMessageBox.question") as mock_q:
            ev = QCloseEvent()
            win.closeEvent(ev)
            mock_q.assert_not_called()
            self.assertTrue(ev.isAccepted())

    def test_apply_profile_stops_running_watcher_and_saves_state(self):
        # GUI-13: Switching or applying a profile while the watcher is running
        # must stop the watcher runner and save the newly applied state to disk.
        win = MainWindow(env_path=self.env_path)
        with mock.patch.object(win.queue_watch_panel.runner, "is_running", return_value=True), \
             mock.patch.object(win.queue_watch_panel.runner, "stop") as mock_stop, \
             mock.patch.object(win.queue_watch_panel, "save_state") as mock_save:
            win._apply_profile({})
            mock_stop.assert_called_once()
            mock_save.assert_called_once()
