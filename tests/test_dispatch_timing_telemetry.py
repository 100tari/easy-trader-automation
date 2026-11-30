"""Unit tests for opening dispatch timing telemetry (Phase 0)."""
import io
import json
import os
import tempfile
import unittest
from unittest.mock import AsyncMock, patch

from race_to_open.config import RunConfig
from race_to_open.run_records import AttemptRecord, read_run_records
from race_to_open.runner import log_attempt, log_run_meta, run_open_window
from tools.analyze_logs import analyze


class TestTelemetry(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.tmpdir = tempfile.TemporaryDirectory()

    def tearDown(self):
        self.tmpdir.cleanup()

    def test_log_attempt_includes_telemetry_keys(self):
        log_file = os.path.join(self.tmpdir.name, "run-test.jsonl")
        real_open = open
        with patch("race_to_open.runner.datetime") as mock_dt, patch("race_to_open.runner.open", side_effect=lambda f, *args, **kw: real_open(log_file, *args, **kw)):
            mock_dt.now.return_value.strftime.return_value = "test"
            mock_dt.fromtimestamp.return_value.astimezone.return_value.isoformat.return_value = "2026-11-30T08:45:00.000+03:30"
            log_attempt(
                "acc#1-req#1",
                1764479100.0,
                0.05,
                200,
                {"id": "abc"},
                "accepted",
                send_mono_offset_ms=15.4,
                send_server_epoch_ms=1764479100180.0,
            )

        with real_open(log_file, "r", encoding="utf-8") as f:
            entry = json.loads(f.readline())
        self.assertEqual(entry["send_mono_offset_ms"], 15.4)
        self.assertEqual(entry["send_server_epoch_ms"], 1764479100180.0)

    def test_log_run_meta_includes_clock_sample_stats(self):
        log_file = os.path.join(self.tmpdir.name, "run-test.jsonl")
        real_open = open
        cfg = RunConfig()
        with patch("race_to_open.runner.datetime") as mock_dt, patch("race_to_open.runner.open", side_effect=lambda f, *args, **kw: real_open(log_file, *args, **kw)):
            mock_dt.now.return_value.strftime.return_value = "test"
            mock_dt.fromtimestamp.return_value.astimezone.return_value.isoformat.return_value = "2026-11-30T08:45:00.000+03:30"
            log_run_meta(
                1000.0,
                1002.0,
                cfg,
                clock_offset=0.18,
                clock_source="server-time:x",
                clock_rtt=0.08,
                clock_samples=8,
                clock_best_rtt_ms=45.2,
                clock_spread_ms=12.5,
            )

        with real_open(log_file, "r", encoding="utf-8") as f:
            entry = json.loads(f.readline())
        self.assertEqual(entry["clock_samples"], 8)
        self.assertEqual(entry["clock_best_rtt_ms"], 45.2)
        self.assertEqual(entry["clock_spread_ms"], 12.5)

    async def test_run_open_window_computes_telemetry_fields(self):
        logged = []

        def fake_log(*args, **kwargs):
            logged.append((args, kwargs))

        fake_send = AsyncMock(return_value=(200, {"isSuccessful": True, "id": "123"}))
        cfg = RunConfig(order_cap=1)
        now = 1000.0

        perf = [0.0]

        def fake_perf():
            perf[0] += 0.005
            return perf[0]

        with patch("race_to_open.runner.time.time", return_value=now), patch("race_to_open.runner.time.perf_counter", side_effect=fake_perf):
            await run_open_window(
                None,
                now,
                now,
                [{"price": 100, "quantity": 10}],
                [{}],
                config=cfg,
                send_fn=fake_send,
                log_fn=fake_log,
                clock_offset=0.150,
            )

        self.assertEqual(len(logged), 1)
        _, kwargs = logged[0]
        self.assertIn("send_mono_offset_ms", kwargs)
        self.assertIn("send_server_epoch_ms", kwargs)
        self.assertIsInstance(kwargs["send_mono_offset_ms"], float)
        self.assertIsInstance(kwargs["send_server_epoch_ms"], float)

    def test_run_records_and_analyze_logs_telemetry(self):
        log_path = os.path.join(self.tmpdir.name, "run-sample.jsonl")
        with open(log_path, "w", encoding="utf-8") as f:
            f.write(json.dumps({
                "type": "run_meta",
                "target_time": "2026-11-30T08:45:00.000+03:30",
                "clock_offset_ms": 180.0,
            }) + "\n")
            f.write(json.dumps({
                "label": "acc#1-req#1",
                "wall_time": "2026-11-30T08:44:59.835+03:30",
                "rtt_ms": 1180.0,
                "status": 200,
                "classification": "accepted",
                "send_server_epoch_ms": 1764479100015.0,
                "send_mono_offset_ms": 15.0,
                "response": {"isSuccessful": True, "id": "1121"},
            }) + "\n")

        runs, count = read_run_records(log_path)
        self.assertEqual(count, 2)
        self.assertEqual(len(runs), 1)
        att = runs[0].attempts[0]
        self.assertEqual(att.send_server_epoch_ms, 1764479100015.0)
        self.assertEqual(att.send_mono_offset_ms, 15.0)

        out = io.StringIO()
        with patch("sys.stdout", out):
            analyze([log_path])
        output = out.getvalue()
        self.assertIn("First send vs target", output)
        self.assertIn("First accepted response", output)


if __name__ == "__main__":
    unittest.main()
