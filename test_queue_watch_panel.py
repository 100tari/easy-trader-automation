import json
import os
import tempfile
import unittest
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PyQt6.QtCore import QCoreApplication, QTime
from PyQt6.QtWidgets import QApplication

from gui.panels.queue_watch_panel import QueueWatchPanel
from queue_watch.config import GlobalSettings, WatchSettings, globals_to_dict, watch_to_dict

_app = QApplication.instance() or QApplication([])


class TestQueueWatchPanel(unittest.TestCase):
    def test_panel_initial_state_defaults(self):
        panel = QueueWatchPanel(state_path="/tmp/non_existent_state.json")
        self.assertTrue(panel.dry_run_cb.isChecked())
        self.assertEqual(panel.session_start_edit.time(), QTime(9, 0, 0))
        self.assertEqual(panel.session_end_edit.time(), QTime(12, 30, 0))
        self.assertEqual(len(panel.watches), 0)
        self.assertFalse(panel.toggle_btn.isEnabled())

    def test_panel_save_and_reload_state(self):
        with tempfile.TemporaryDirectory() as td:
            state_file = Path(td) / "state.json"
            panel = QueueWatchPanel(state_path=str(state_file))

            # Modify settings
            panel.dry_run_cb.setChecked(False)
            panel.session_start_edit.setTime(QTime(9, 15, 0))
            panel.session_end_edit.setTime(QTime(12, 45, 0))

            # Save state
            panel.save_state()
            self.assertTrue(state_file.is_file())

            # Read back raw JSON to verify atomic write
            data = json.loads(state_file.read_text(encoding="utf-8"))
            self.assertFalse(data["globals"]["dry_run"])
            self.assertEqual(data["globals"]["session_start"], "09:15:00")
            self.assertEqual(data["globals"]["session_end"], "12:45:00")

            # Reset panel and reload
            panel.dry_run_cb.setChecked(True)
            panel.reload_state()
            self.assertFalse(panel.dry_run_cb.isChecked())
            self.assertEqual(panel.session_start_edit.time(), QTime(9, 15, 0))

    def test_panel_start_button_disabled_when_invalid(self):
        panel = QueueWatchPanel(state_path="/tmp/non_existent_state.json")
        # 0 watches -> disabled
        panel._update_start_button_state()
        self.assertFalse(panel.toggle_btn.isEnabled())

        # Valid watch added -> enabled
        w = WatchSettings("w1", "خزامیا", "IRO1ZMYD0001", "123", "زامیاد", queue_side="sell", action="alarm")
        panel.watches.append(w)
        panel._update_start_button_state()
        self.assertTrue(panel.toggle_btn.isEnabled())

    def test_panel_unexpected_crash_shows_banner(self):
        panel = QueueWatchPanel(state_path="/tmp/non_existent_state.json")
        panel.show()
        w_trade = WatchSettings("w1", "خزامیا", "IRO1ZMYD0001", "123", "زامیاد",
                                 queue_side="sell", action="sell", qty_mode="shares",
                                 qty_value=1000, holding=1000, max_order=100, armed=True)
        panel.watches.append(w_trade)

        # Simulate runner finished with non-zero exit code while trade watch armed
        warnings = []
        panel.warning_emitted.connect(warnings.append)

        panel._on_process_finished(exit_code=1)
        self.assertTrue(panel.banner_label.isVisible())
        self.assertIn("unexpectedly", panel.banner_label.text().lower())
        self.assertEqual(len(warnings), 1)
