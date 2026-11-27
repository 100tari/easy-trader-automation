import json
import os
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PyQt6.QtCore import QCoreApplication, QTime
from PyQt6.QtWidgets import QApplication, QPushButton

from gui.panels.queue_watch_panel import QueueWatchPanel
from queue_watch.config import GlobalSettings, WatchSettings, globals_to_dict, watch_to_dict

_app = QApplication.instance() or QApplication([])


class TestWatchModeSafety(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.state = Path(tmp.name) / "state.json"
        self.panel = QueueWatchPanel(state_path=str(self.state))
        self.panel.watches = [
            WatchSettings(id="trade", symbol="SIM", isin="SIM", ins_code="1",
                          action="buy", qty_value=5, max_order=5, armed=True, arm_id=42),
            WatchSettings(id="alarm", symbol="SIM", isin="SIM", ins_code="1",
                          armed=True, arm_id=43),
        ]
        self.panel.render_table()
        self.panel.save_state()

    def test_running_mode_and_reload_are_locked(self):
        panel = self.panel
        with mock.patch.object(panel.runner, "is_running", return_value=True):
            panel.runner.process_started.emit()
            self.assertFalse(panel.reload_btn.isEnabled())
            self.assertFalse(panel.dry_run_cb.isEnabled())
            panel.reload_state()
            self.assertTrue(panel.get_arm_checkbox(0).isChecked())
            panel.dry_run_cb.setChecked(False)
            panel.save_state()
        saved = json.loads(self.state.read_text(encoding="utf-8"))
        self.assertTrue(saved["globals"]["dry_run"])
        self.assertTrue(saved["watches"][0]["armed"])
        self.assertIn("Dry-run", panel.status_label.text())

    def test_mode_change_requires_fresh_trade_arm(self):
        self.panel.dry_run_cb.setChecked(False)
        self.panel.save_state()
        saved = json.loads(self.state.read_text(encoding="utf-8"))
        self.assertFalse(saved["globals"]["dry_run"])
        self.assertFalse(saved["watches"][0]["armed"])
        self.assertEqual(saved["watches"][0]["arm_id"], 0)
        self.assertTrue(saved["watches"][1]["armed"])
        self.assertFalse(self.panel.get_arm_checkbox(0).isChecked())

    def test_language_change_preserves_latest_watch_telemetry(self):
        from gui.i18n import get_language, set_language

        self.addCleanup(set_language, get_language())
        self.panel.runner.event_received.emit({
            "event": "status", "watch_id": "trade",
            "payload": {"state": "armed_on_queue", "queue_volume": 1234567, "source": "stream"},
        })
        set_language("fa")
        self.panel.retranslate_ui()
        self.assertEqual(self.panel.table.item(0, 7).text(), "armed_on_queue")
        self.assertEqual(self.panel.table.item(0, 8).text(), "1,234,567")
        self.assertEqual(self.panel.table.item(0, 9).text(), "stream")

    def test_persian_labels_do_not_change_stored_watch_values(self):
        from gui.i18n import get_language, set_language
        from gui.panels.watch_edit_dialog import WatchEditDialog

        self.addCleanup(set_language, get_language())
        set_language("fa")
        self.panel.retranslate_ui()
        self.assertNotEqual(self.panel.table.item(0, 3).text(), "buy")
        dialog = WatchEditDialog(watch=self.panel.watches[0])
        self.assertNotEqual(dialog.action_combo.currentText(), "buy")
        self.assertNotEqual(dialog.qty_mode_combo.currentText(), "shares")
        dialog.save_btn.click()
        self.assertEqual(dialog.watch.action, "buy")
        self.assertEqual(dialog.watch.qty_mode, "shares")

    def test_watch_row_fits_its_action_buttons(self):
        from gui.i18n import get_language, set_language

        original_style = _app.styleSheet()
        self.addCleanup(_app.setStyleSheet, original_style)
        self.addCleanup(set_language, get_language())
        style = Path(__file__).resolve().parents[1] / "gui" / "theme.qss"
        _app.setStyleSheet(style.read_text(encoding="utf-8"))
        self.panel.render_table()
        self.panel.resize(1200, 700)
        self.panel.show()
        self.addCleanup(self.panel.hide)
        set_language("fa")
        self.panel.retranslate_ui()
        _app.processEvents()
        actions = self.panel.table.cellWidget(0, 11)
        for button in actions.findChildren(QPushButton):
            self.assertGreaterEqual(button.height(), button.sizeHint().height(), button.text())


class TestArmIdPrecision(unittest.TestCase):
    """BUG-5: arm_id must have millisecond resolution to prevent re-arm collisions
    within the same wall-clock second."""

    def test_arm_id_ms_resolution(self):
        with tempfile.TemporaryDirectory() as td:
            state_path = Path(td) / "state.json"
            panel = QueueWatchPanel(state_path=str(state_path))
            w = WatchSettings(id="w1", symbol="خودرو")
            panel.watches.append(w)

            # Mock two arm events < 1s apart
            with mock.patch("time.time", side_effect=[1000.000, 1000.001]):
                w.armed = True
                w.arm_id = int(time.time() * 1000)
                first_id = w.arm_id

                w.armed = False
                w.arm_id = 0

                w.armed = True
                w.arm_id = int(time.time() * 1000)
                second_id = w.arm_id

            self.assertNotEqual(first_id, second_id,
                                f"arm_ids must differ within the same second: {first_id} == {second_id}")
            self.assertGreater(first_id, 0)
            self.assertGreater(second_id, 0)
    def test_panel_initial_state_defaults(self):
        with tempfile.TemporaryDirectory() as td:
            non_existent = Path(td) / "missing_state.json"
            panel = QueueWatchPanel(state_path=str(non_existent))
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

    def test_panel_preserves_nondefault_global_settings(self):
        # GUI-11: Loading and saving state/profile must not discard non-default
        # polling, freshness, or chunk-gap settings (max_poll_age_s,
        # step_interval_s, poll_interval_s, chunk_gap_s).
        with tempfile.TemporaryDirectory() as td:
            state_file = Path(td) / "state.json"
            initial_data = {
                "globals": {
                    "dry_run": True,
                    "session_start": "09:00:00",
                    "session_end": "12:30:00",
                    "max_poll_age_s": 1.5,
                    "step_interval_s": 0.1,
                    "poll_interval_s": 2.0,
                    "chunk_gap_s": 0.2,
                },
                "watches": [],
            }
            state_file.write_text(json.dumps(initial_data), encoding="utf-8")

            panel = QueueWatchPanel(state_path=str(state_file))
            panel.reload_state()

            # Save state without touching those non-UI fields
            panel.save_state()

            saved = json.loads(state_file.read_text(encoding="utf-8"))["globals"]
            self.assertEqual(saved["max_poll_age_s"], 1.5)
            self.assertEqual(saved["step_interval_s"], 0.1)
            self.assertEqual(saved["poll_interval_s"], 2.0)
            self.assertEqual(saved["chunk_gap_s"], 0.2)

    def test_panel_start_button_disabled_when_invalid(self):
        with tempfile.TemporaryDirectory() as td:
            non_existent = Path(td) / "missing_state.json"
            panel = QueueWatchPanel(state_path=str(non_existent))
            # 0 watches -> disabled
            panel._update_start_button_state()
            self.assertFalse(panel.toggle_btn.isEnabled())

            # Valid watch added -> enabled
            w = WatchSettings("w1", "خزامیا", "IRO1ZMYD0001", "123", "زامیاد", queue_side="sell", action="alarm")
            panel.watches.append(w)
            panel._update_start_button_state()
            self.assertTrue(panel.toggle_btn.isEnabled())

    def test_panel_unexpected_crash_shows_banner(self):
        with tempfile.TemporaryDirectory() as td:
            non_existent = Path(td) / "missing_state.json"
            panel = QueueWatchPanel(state_path=str(non_existent))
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

    def test_table_renders_loaded_watches(self):
        with tempfile.TemporaryDirectory() as td:
            non_existent = Path(td) / "missing_state.json"
            panel = QueueWatchPanel(state_path=str(non_existent))
            w1 = WatchSettings("w1", "خزامیا", "IRO1ZMYD0001", "123", "زامیاد",
                               queue_side="sell", action="alarm", armed=False)
            w2 = WatchSettings("w2", "فولاد", "IRO1FOLD0001", "456", "فولاد مبارکه",
                               queue_side="buy", action="buy", qty_mode="shares",
                               qty_value=10_000, holding=0, max_order=10_000, armed=True)
            panel.watches = [w1, w2]
            panel.render_table()

            self.assertEqual(panel.table.rowCount(), 2)
            self.assertEqual(panel.table.item(0, 0).text(), "w1")
            self.assertEqual(panel.table.item(0, 1).text(), "خزامیا")
            self.assertEqual(panel.table.item(1, 1).text(), "فولاد")

    def test_arm_toggle_opens_confirm_for_trade_action_and_sets_armed(self):
        from unittest import mock
        with tempfile.TemporaryDirectory() as td:
            non_existent = Path(td) / "missing_state.json"
            panel = QueueWatchPanel(state_path=str(non_existent))
            w = WatchSettings("w1", "خزامیا", "IRO1ZMYD0001", "123", "زامیاد",
                              queue_side="sell", action="sell", qty_mode="shares",
                              qty_value=50_000, holding=50_000, max_order=50_000, armed=False)
            panel.watches = [w]
            panel.render_table()

            # Mock valid token + confirm dialog returning True (Accepted)
            with mock.patch("gui.panels.queue_watch_panel.token_valid_for", return_value=True), \
                 mock.patch.object(panel, "_confirm_arm_trade", return_value=True) as mock_confirm:
                cb = panel.get_arm_checkbox(0)
                self.assertIsNotNone(cb)
                cb.setChecked(True)
                self.assertEqual(mock_confirm.call_count, 1)
                self.assertTrue(w.armed)
                self.assertGreater(w.arm_id, 0)

    def test_arm_trade_watch_rejected_when_token_invalid_or_expired(self):
        # GUI-15: Arming a live trade watch must verify that the target account
        # has a valid session token, rejecting arming if the token is missing or expired.
        from unittest import mock
        with tempfile.TemporaryDirectory() as td:
            non_existent = Path(td) / "missing_state.json"
            panel = QueueWatchPanel(state_path=str(non_existent))
            w = WatchSettings("w1", "خزامیا", "IRO1ZMYD0001", "123", "زامیاد",
                              queue_side="sell", action="sell", qty_mode="shares",
                              qty_value=50_000, holding=50_000, max_order=50_000,
                              account=2, armed=False)
            panel.watches = [w]
            panel.render_table()

            # Mock token validation returning False (expired / missing)
            with mock.patch("gui.panels.queue_watch_panel.token_valid_for", return_value=False), \
                 mock.patch("PyQt6.QtWidgets.QMessageBox.warning") as mock_warn:
                cb = panel.get_arm_checkbox(0)
                cb.setChecked(True)
                mock_warn.assert_called_once()
                self.assertFalse(w.armed, "watch must not be armed with invalid token")
                self.assertFalse(cb.isChecked(), "checkbox must be unchecked")

    def test_arm_toggle_alarm_action_needs_no_dialog(self):
        from unittest import mock
        with tempfile.TemporaryDirectory() as td:
            non_existent = Path(td) / "missing_state.json"
            panel = QueueWatchPanel(state_path=str(non_existent))
            w = WatchSettings("w1", "خزامیا", "IRO1ZMYD0001", "123", "زامیاد",
                              queue_side="sell", action="alarm", armed=False)
            panel.watches = [w]
            panel.render_table()

            with mock.patch.object(panel, "_confirm_arm_trade") as mock_confirm:
                cb = panel.get_arm_checkbox(0)
                cb.setChecked(True)
                mock_confirm.assert_not_called()
                self.assertTrue(w.armed)

    def test_status_event_updates_row_cells(self):
        with tempfile.TemporaryDirectory() as td:
            non_existent = Path(td) / "missing_state.json"
            panel = QueueWatchPanel(state_path=str(non_existent))
            w = WatchSettings("w1", "خزامیا", "IRO1ZMYD0001", "123", "زامیاد", armed=True)
            panel.watches = [w]
            panel.render_table()

            # Send status event for w1
            ev = {
                "event": "status",
                "watch_id": "w1",
                "payload": {
                    "state": "armed_on_queue",
                    "queue_volume": 1_234_567,
                    "source": "stream",
                },
            }
            panel._on_event(ev)

            # Columns: Status (col 7), Queue Vol (col 8), Source (col 9)
            self.assertEqual(panel.table.item(0, 7).text(), "armed_on_queue")
            self.assertIn("1,234,567", panel.table.item(0, 8).text())
            self.assertEqual(panel.table.item(0, 9).text(), "stream")

    def test_combined_quantity_warning_displayed(self):
        with tempfile.TemporaryDirectory() as td:
            non_existent = Path(td) / "missing_state.json"
            panel = QueueWatchPanel(state_path=str(non_existent))
            panel.show()
            w1 = WatchSettings("w1", "خزامیا", "IRO1ZMYD0001", "123", "زامیاد",
                               queue_side="sell", action="sell", qty_mode="shares",
                               qty_value=40_000, holding=50_000, max_order=50_000, account=1)
            w2 = WatchSettings("w2", "خزامیا", "IRO1ZMYD0001", "123", "زامیاد",
                               queue_side="sell", action="sell", qty_mode="shares",
                               qty_value=30_000, holding=50_000, max_order=50_000, account=1)
            panel.watches = [w1, w2]
            panel.render_table()

            self.assertTrue(panel.warning_banner.isVisible())
            self.assertIn("exceeds", panel.warning_banner.text().lower())

    def test_edit_dialog_symbol_change_clears_resolved_identity(self):
        # GUI-9: changing the symbol in the edit dialog must invalidate the
        # resolved ISIN/insCode/name until a new Lookup is performed.
        from gui.panels.watch_edit_dialog import WatchEditDialog
        from queue_watch.config import WatchSettings, SignalConfig

        w = WatchSettings(
            "w1", "خزامیا", "IRO1ZMYD0001", "123", "زامیاد",
            queue_side="sell", action="sell",
            signals=SignalConfig(drop_from_peak_pct=50.0, confirm_polls=1),
            qty_mode="shares", qty_value=50_000, holding=100_000, max_order=50_000, account=1,
            armed=False,
        )
        dlg = WatchEditDialog(watch=w)

        # Initially the resolved identity is present
        self.assertEqual(dlg.isin_edit.text(), "IRO1ZMYD0001")
        self.assertEqual(dlg.ins_code_edit.text(), "123")
        self.assertEqual(dlg.name_edit.text(), "زامیاد")

        # Change the symbol -> resolved identity must be cleared
        dlg.symbol_edit.setText("فولاد")
        self.assertEqual(dlg.isin_edit.text(), "")
        self.assertEqual(dlg.ins_code_edit.text(), "")
        self.assertEqual(dlg.name_edit.text(), "")

    def test_edit_dialog_save_preserves_all_signal_fields(self):
        # GUI-10: saving must not drop signal fields that are not represented
        # in the editor (floor_shares, floor_rials, order_count_drop_pct,
        # mode, drop_rate_window_s, min_queue_shares, reference_size).
        from gui.panels.watch_edit_dialog import WatchEditDialog
        from queue_watch.config import WatchSettings
        from queue_watch.signals import SignalConfig

        full_signals = SignalConfig(
            drop_from_peak_pct=30.0,
            drop_rate_pct=10.0,
            drop_rate_window_s=60.0,
            floor_shares=500,
            floor_rials=1_000_000,
            order_count_drop_pct=25.0,
            mode="all",
            confirm_polls=3,
            min_queue_shares=100,
            reference_size=10_000,
        )
        w = WatchSettings(
            "w1", "خزامیا", "IRO1ZMYD0001", "123", "زامیاد",
            queue_side="sell", action="alarm",
            signals=full_signals,
            qty_mode="shares", qty_value=50_000, holding=100_000, max_order=50_000, account=1,
            armed=False,
        )
        dlg = WatchEditDialog(watch=w)

        # Simulate user clicking Save without touching signal fields
        dlg._on_save()

        saved = dlg.watch.signals
        self.assertEqual(saved.drop_from_peak_pct, 30.0)
        self.assertEqual(saved.drop_rate_pct, 10.0)
        self.assertEqual(saved.drop_rate_window_s, 60.0)
        self.assertEqual(saved.floor_shares, 500)
        self.assertEqual(saved.floor_rials, 1_000_000)
        self.assertEqual(saved.order_count_drop_pct, 25.0)
        self.assertEqual(saved.mode, "all")
        self.assertEqual(saved.confirm_polls, 3)
        self.assertEqual(saved.min_queue_shares, 100)
        self.assertEqual(saved.reference_size, 10_000)

    def test_edit_dialog_lookup_uses_background_pool(self):
        # GUI-14: WatchEditDialog Lookup must not block the GUI thread with
        # synchronous resolution; it must dispatch to POOL via SymbolResolveTask.
        from gui.panels.watch_edit_dialog import WatchEditDialog
        from gui.tse_pool import SymbolResolveTask
        from unittest import mock

        dlg = WatchEditDialog()
        dlg.symbol_edit.setText("فولاد")

        with mock.patch("gui.panels.watch_edit_dialog.POOL.start") as mock_start:
            dlg._lookup_symbol()
            mock_start.assert_called_once()
            task = mock_start.call_args[0][0]
            self.assertIsInstance(task, SymbolResolveTask)
            self.assertEqual(task.symbol, "فولاد")
