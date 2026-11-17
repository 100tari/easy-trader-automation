import json
import os
import tempfile
import unittest
from pathlib import Path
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
