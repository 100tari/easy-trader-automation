import asyncio
import os
from pathlib import Path
import threading
import unittest
from unittest import mock

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from gui.main_window import LoginWorker


class TestLoginWorker(unittest.TestCase):
    def test_mofid_worker_reports_status_without_emitting_a_bearer(self):
        worker = LoginWorker(2, broker_id="mofid", profile_root=Path("/data"))
        results = []
        worker.finished_with_status.connect(lambda *args: results.append(args))
        with mock.patch("broker.auth.get_valid_token", new=mock.AsyncMock(return_value="Bearer test-secret")):
            worker.run()
        self.assertEqual(results, [("mofid", 2, "signed in")])

    def test_candidate_worker_uses_portal_and_emits_status_only(self):
        worker = LoginWorker(2, broker_id="bidar", profile_root=Path("/data"))
        results = []
        worker.finished_with_status.connect(lambda *args: results.append(args))
        with mock.patch("gui.main_window.login_to_portal", new=mock.AsyncMock(return_value="couldn't verify")) as login, \
                mock.patch("broker.auth.get_valid_token") as mofid:
            worker.run()
        login.assert_awaited_once_with("bidar", 2, Path("/data"))
        mofid.assert_not_called()
        self.assertEqual(results, [("bidar", 2, "couldn't verify")])

    def test_interruption_cancels_the_browser_coroutine_and_reports_status(self):
        # Importing the widget tests in full discovery may already own the app.
        from PyQt6.QtWidgets import QApplication
        app = QApplication.instance() or QApplication([])
        worker = LoginWorker(1, broker_id="alvand", profile_root=Path("/data"))
        started = threading.Event()
        cleaned_up = threading.Event()
        results = []
        worker.finished_with_status.connect(lambda *args: results.append(args))

        async def portal(*_args):
            started.set()
            try:
                await asyncio.Future()
            finally:
                cleaned_up.set()

        with mock.patch("gui.main_window.login_to_portal", new=portal):
            worker.start()
            try:
                self.assertTrue(started.wait(2))
            finally:
                worker.requestInterruption()
                self.assertTrue(worker.wait(3_000))
        app.processEvents()
        self.assertTrue(cleaned_up.is_set())
        self.assertEqual(results, [("alvand", 1, "login cancelled")])
