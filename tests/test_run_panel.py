import os
import unittest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PyQt6.QtCore import Qt
from PyQt6.QtWidgets import QApplication, QFormLayout

from gui.panels.run_panel import RunPanel

_app = QApplication.instance() or QApplication([])


def _attempt(idx, cls="accepted"):
    return {"label": f"acc#{idx}-req#1", "classification": cls}


class TestRunPanelState(unittest.TestCase):
    def setUp(self):
        self.panel = RunPanel({})

    def test_idle_state_buttons(self):
        self.assertTrue(self.panel.run_button.isEnabled())
        self.assertTrue(self.panel.run_now_button.isEnabled())
        self.assertFalse(self.panel.stop_button.isEnabled())

    def test_set_running_toggles_buttons(self):
        self.panel.set_running(True)
        self.assertFalse(self.panel.run_button.isEnabled())
        self.assertFalse(self.panel.run_now_button.isEnabled())
        self.assertTrue(self.panel.stop_button.isEnabled())
        self.assertEqual(self.panel.stop_button.text(), "Stop sending")
        self.assertEqual(self.panel.stop_button.property("role"), "primary")
        self.assertIn("cannot cancel", self.panel.stop_button.toolTip())
        self.panel.set_running(False)
        self.assertTrue(self.panel.run_button.isEnabled())
        self.assertFalse(self.panel.stop_button.isEnabled())

    def test_stop_button_emits_signal(self):
        hits = []
        self.panel.stop_requested.connect(lambda: hits.append(1))
        self.panel.set_running(True)
        self.panel.stop_button.click()
        self.assertEqual(hits, [1])

    def test_unresolved_state_disables_both_start_actions(self):
        self.panel.set_reconciliation_required(True)
        self.assertFalse(self.panel.run_button.isEnabled())
        self.assertFalse(self.panel.run_now_button.isEnabled())
        self.assertTrue(self.panel.reconcile_button.isEnabled())
        self.panel.set_reconciliation_required(False)
        self.assertTrue(self.panel.run_button.isEnabled())

    def test_time_inputs_keep_full_timestamp_in_ltr(self):
        self.assertEqual(self.panel.form.rowWrapPolicy(), QFormLayout.RowWrapPolicy.WrapLongRows)
        for field in (self.panel.ramp_field, self.panel.target_field):
            self.assertEqual(field.layoutDirection(), Qt.LayoutDirection.LeftToRight)
            self.assertGreater(field.minimumWidth(), field.fontMetrics().horizontalAdvance("08:45:00.000"))

    def test_finished_returns_to_idle(self):
        self.panel.set_running(True)
        self.panel._on_finished(0)
        self.assertTrue(self.panel.run_button.isEnabled())
        self.assertFalse(self.panel.stop_button.isEnabled())

    def test_clear_log_resets_counters(self):
        self.panel._on_attempt(_attempt(1))
        self.panel._on_attempt(_attempt(1, "not_yet_open"))
        self.assertEqual(self.panel._counters[1], {"sent": 2, "accepted": 1})
        self.panel.clear_log()
        self.panel._on_attempt(_attempt(1))
        self.assertEqual(self.panel._counters[1], {"sent": 1, "accepted": 1})
        self.assertIn("1 sent / 1 accepted", self.panel._counter_labels[1].text())


if __name__ == "__main__":
    unittest.main()
