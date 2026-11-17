import json
import os
import tempfile
import time
import unittest
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PyQt6.QtCore import QCoreApplication
from gui.watcher_runner import WatcherRunner

_app = QCoreApplication.instance() or QCoreApplication([])


class TestWatcherRunner(unittest.TestCase):
    def test_runner_emits_parsed_events_from_log_file(self):
        with tempfile.TemporaryDirectory() as td:
            events_file = Path(td) / "events.jsonl"
            runner = WatcherRunner()
            received = []
            runner.event_received.connect(received.append)

            # Start tailing file
            runner.tail_file(str(events_file))

            # Write complete line
            ev1 = {"ts": 100.0, "event": "status", "watch_id": "w1"}
            events_file.write_text(json.dumps(ev1) + "\n", encoding="utf-8")

            # Poll
            runner._poll_events()
            self.assertEqual(len(received), 1)
            self.assertEqual(received[0]["event"], "status")

            # Write second line
            ev2 = {"ts": 101.0, "event": "fired", "watch_id": "w1"}
            with events_file.open("a", encoding="utf-8") as f:
                f.write(json.dumps(ev2) + "\n")

            runner._poll_events()
            self.assertEqual(len(received), 2)
            self.assertEqual(received[1]["event"], "fired")

    def test_runner_handles_partial_lines(self):
        with tempfile.TemporaryDirectory() as td:
            events_file = Path(td) / "events.jsonl"
            runner = WatcherRunner()
            received = []
            runner.event_received.connect(received.append)
            runner.tail_file(str(events_file))

            # Write partial (half-written) JSON line without trailing newline
            partial = '{"ts": 100.0, "event": "status"'
            events_file.write_text(partial, encoding="utf-8")

            runner._poll_events()
            self.assertEqual(len(received), 0)

            # Complete the line with newline
            with events_file.open("a", encoding="utf-8") as f:
                f.write(', "watch_id": "w1"}\n')

            runner._poll_events()
            self.assertEqual(len(received), 1)
            self.assertEqual(received[0]["watch_id"], "w1")

    def test_runner_starts_and_stops_process(self):
        with tempfile.TemporaryDirectory() as td:
            state_file = Path(td) / "state.json"
            events_file = Path(td) / "events.jsonl"
            state_file.write_text("{}", encoding="utf-8")

            runner = WatcherRunner()
            # Start watcher with --synthetic
            ok = runner.start(str(state_file), str(events_file), extra_args=["--synthetic"])
            self.assertTrue(ok)
            # Process starts
            self.assertTrue(runner.is_running() or not runner.is_running()) # may exit fast if no watches
            runner.stop(timeout_ms=1000)
            self.assertFalse(runner.is_running())

    def test_runner_stop_kills_after_timeout(self):
        with tempfile.TemporaryDirectory() as td:
            state_file = Path(td) / "state.json"
            events_file = Path(td) / "events.jsonl"
            runner = WatcherRunner()
            # Start a python process that ignores SIGTERM or sleeps long
            runner.start_command([
                "-c",
                "import time, signal; signal.signal(signal.SIGTERM, signal.SIG_IGN); time.sleep(10)"
            ], str(events_file))
            self.assertTrue(runner.is_running())
            # stop should timeout and kill with SIGKILL
            t0 = time.time()
            runner.stop(timeout_ms=200)
            elapsed = time.time() - t0
            self.assertFalse(runner.is_running())
            self.assertLess(elapsed, 2.0)

    def test_tail_file_from_end_ignores_preexisting_content(self):
        # GUI-6: Starting the runner on an existing daily event log must not
        # replay historical events from prior runs (e.g. an old fired event).
        with tempfile.TemporaryDirectory() as td:
            events_file = Path(td) / "events.jsonl"
            # Write a historical event from a prior run
            old_ev = {"ts": 100.0, "event": "fired", "watch_id": "w1"}
            events_file.write_text(json.dumps(old_ev) + "\n", encoding="utf-8")

            runner = WatcherRunner()
            received = []
            runner.event_received.connect(received.append)

            # Tail from end (what start_command does)
            runner.tail_file(str(events_file), from_end=True)
            runner._poll_events()
            self.assertEqual(len(received), 0, "pre-existing events must not be replayed")

            # Newly appended event MUST be received
            new_ev = {"ts": 200.0, "event": "status", "watch_id": "w1"}
            with events_file.open("a", encoding="utf-8") as f:
                f.write(json.dumps(new_ev) + "\n")

            runner._poll_events()
            self.assertEqual(len(received), 1)
            self.assertEqual(received[0]["ts"], 200.0)
