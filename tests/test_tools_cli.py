import contextlib
import io
import json
import tempfile
import unittest
from pathlib import Path


class TestToolsPackage(unittest.TestCase):
    def test_replay_reclassifies_historical_rejections_and_hides_payloads(self):
        from tools import analyze_logs

        def attempt(code, historical="real_failure"):
            return {
                "label": "acc#1-req#1", "wall_time": "2026-11-25T08:44:59.000",
                "rtt_ms": 25.0, "status": 200, "classification": historical,
                "response": {"isSuccessful": False, "id": "REDACT-ME",
                             "omsError": [{"code": code}]},
            }

        rows = [
            {"type": "run_meta", "target_time": "2026-11-25T08:45:00",
             "ramp_time": "2026-11-25T08:44:57"},
            *[attempt(7003, "accepted") for _ in range(2)],
            *[attempt(13021, "accepted") for _ in range(6)],
            {"type": "run_meta", "target_time": "2026-11-25T08:45:00",
             "ramp_time": "2026-11-25T08:44:57"},
            *[attempt(13021) for _ in range(87)],
            *[attempt(11000, "not_yet_open") for _ in range(10)],
            attempt(8701, "unknown"),
            attempt(99999, "unknown"),
        ]
        with tempfile.TemporaryDirectory() as td:
            log = Path(td) / "replay.jsonl"
            log.write_text("".join(json.dumps(row) + "\n" for row in rows), encoding="utf-8")
            output = io.StringIO()
            with contextlib.redirect_stdout(output):
                analyze_logs.analyze([str(log)])

        report = output.getvalue()
        self.assertIn("No accepted attempts", report)
        self.assertRegex(report, r"(?m)^  13021: 93$")
        self.assertRegex(report, r"(?m)^  7003: 2$")
        self.assertRegex(report, r"(?m)^  11000: 10$")
        self.assertRegex(report, r"(?m)^  8701: 1$")
        self.assertIn("accepted -> order_interval: 6", report)
        self.assertNotIn("REDACT-ME", report)

    def test_analyze_logs_module_and_summary(self):
        from tools import analyze_logs

        self.assertEqual(analyze_logs.account_from_label("acc#2-req#5"), 2)
        self.assertEqual(analyze_logs.account_from_label("req#1"), 1)

        with tempfile.TemporaryDirectory() as td:
            log_file = Path(td) / "run-2026-11-18.jsonl"
            log_file.write_text(
                json.dumps({
                    "type": "run_meta",
                    "ramp_time": "2026-11-18T08:44:57.500",
                    "target_time": "2026-11-18T08:45:00.000",
                }) + "\n" + json.dumps({
                    "label": "acc#1-req#1",
                    "wall_time": "2026-11-18T08:45:00.100",
                    "rtt_ms": 25.0,
                    "status": 200,
                    "classification": "accepted",
                    "response": {"isSuccessful": True, "id": "1"},
                }) + "\n",
                encoding="utf-8",
            )
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                analyze_logs.analyze([str(log_file)])
            out = buf.getvalue()
            self.assertIn("1 run(s) identified", out)
            self.assertIn("+100.0 ms", out)

    def test_analyze_logs_opening_timing_handles_out_of_order_completion(self):
        """Review: In non-blocking dispatch, log lines may complete out of order.

        Earliest send is determined by send_mono_offset_ms / send_server_epoch_ms,
        not the first row in the run attempts list.
        """
        from tools import analyze_logs

        with tempfile.TemporaryDirectory() as td:
            log_file = Path(td) / "run-2026-11-30.jsonl"
            log_file.write_text(
                json.dumps({
                    "type": "run_meta",
                    "ramp_time": "2026-11-30T08:44:57.000",
                    "target_time": "2026-11-30T08:45:00.000+03:30",
                    "clock_offset_ms": 100.0,
                    "lead_ms": 20.0,
                }) + "\n"
                # Row 1 in file: completed fast (rtt=50ms), but sent second at offset 400ms
                + json.dumps({
                    "label": "acc#1-req#2",
                    "wall_time": "2026-11-30T08:45:00.450",
                    "send_mono_offset_ms": 400.0,
                    "send_server_epoch_ms": 1796015700500.0,
                    "rtt_ms": 50.0,
                    "status": 200,
                    "classification": "accepted",
                    "response": {"isSuccessful": True, "id": "2"},
                }) + "\n"
                # Row 2 in file: completed slow (rtt=1200ms), but sent first at offset 0ms
                + json.dumps({
                    "label": "acc#1-req#1",
                    "wall_time": "2026-11-30T08:45:01.200",
                    "send_mono_offset_ms": 0.0,
                    "send_server_epoch_ms": 1796015700100.0,
                    "rtt_ms": 1200.0,
                    "status": 200,
                    "classification": "accepted",
                    "response": {"isSuccessful": True, "id": "1"},
                }) + "\n",
                encoding="utf-8",
            )
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                analyze_logs.analyze([str(log_file)])
            out = buf.getvalue()
            # First send was req#1 at server epoch 1764481500100.0
            # Target server is target_epoch + offset(100) + lead(20)
            self.assertIn("First send vs target: -20.0 ms", out)

    def test_replay_keeps_file_boundaries_and_skips_damaged_evidence(self):
        from tools import analyze_logs

        with tempfile.TemporaryDirectory() as td:
            first = Path(td) / "run-first.jsonl"
            second = Path(td) / "run-second.jsonl"
            first.write_text(json.dumps({
                "type": "run_meta", "target_time": "2026-11-18T08:45:00",
            }) + "\n", encoding="utf-8")
            second.write_text("\n".join(map(json.dumps, [
                {"label": "req#1", "status": 200, "wall_time": "2026-11-18T08:45:00.100",
                 "response": {"isSuccessful": True, "id": "fake-first"}},
                {"type": "run_meta", "target_time": "bad time"},
                {"label": "req#1", "status": "invalid", "classification": "accepted",
                 "response": {"id": "REDACT-ME"}, "rtt_ms": "invalid"},
                {"label": "req#2", "status": 200, "classification": "accepted"},
                {"label": "req#3", "status": 429},
                {"label": "req#4", "classification": "accepted"},
                ["not a record"],
            ])) + "\n{broken\n", encoding="utf-8")
            output = io.StringIO()
            with contextlib.redirect_stdout(output):
                analyze_logs.analyze([str(first), str(second), str(second.with_name("missing"))])

        report = output.getvalue()
        self.assertIn("Parsed 7 log lines across 3 file(s), 3 run(s) identified.", report)
        self.assertIn("No accepted attempts with a known run_meta target", report)
        self.assertRegex(report, r"(?m)^  accepted: 1$")
        self.assertRegex(report, r"(?m)^  order_interval: 1$")
        self.assertRegex(report, r"(?m)^  unverified: 3$")
        self.assertIn("accepted -> unverified: 3", report)
        self.assertIn("skipping unparseable line", report)
        self.assertIn("could not read", report)
        self.assertNotIn("REDACT-ME", report)

    def test_clock_check_module_importable(self):
        from tools import clock_check

        self.assertTrue(callable(clock_check.sync_clock))
        self.assertTrue(callable(clock_check.main))


if __name__ == "__main__":
    unittest.main()
