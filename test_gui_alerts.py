import os
import unittest
from unittest import mock

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PyQt6.QtCore import QCoreApplication
from PyQt6.QtWidgets import QApplication

from gui.alerts import AlertManager

_app = QApplication.instance() or QApplication([])


class TestAlertManager(unittest.TestCase):
    def test_alert_manager_generates_beep_wav_when_no_file(self):
        manager = AlertManager()
        wav_bytes = manager.generate_beep_wav()
        # RIFF header verification
        self.assertTrue(wav_bytes.startswith(b"RIFF"))
        self.assertIn(b"WAVE", wav_bytes[:16])

    def test_alarm_on_event_triggers_sound_and_notify(self):
        manager = AlertManager()
        with mock.patch.object(manager, "play_alarm") as mock_play, \
             mock.patch.object(manager, "notify") as mock_notify:
            ev = {
                "event": "alarm",
                "symbol": "خزامیا",
                "payload": {"reasons": ["drop_from_peak"]},
            }
            manager.alarm_on_event(ev)
            self.assertEqual(mock_play.call_count, 1)
            self.assertEqual(mock_notify.call_count, 1)
            args, _ = mock_notify.call_args
            self.assertIn("خزامیا", args[1])

    def test_alert_manager_respects_mute(self):
        manager = AlertManager()
        manager.muted = True
        with mock.patch("PyQt6.QtWidgets.QApplication.beep") as mock_beep:
            manager.play_alarm()
            mock_beep.assert_not_called()

        with mock.patch.object(manager, "play_alarm") as mock_play, \
             mock.patch.object(manager, "notify") as mock_notify:
            manager.alarm_on_event({"event": "alarm", "symbol": "خزامیا"})
            mock_play.assert_not_called()
            mock_notify.assert_not_called()
