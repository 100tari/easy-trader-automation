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

    def test_clock_check_module_importable(self):
        from tools import clock_check

        self.assertTrue(callable(clock_check.sync_clock))
        self.assertTrue(callable(clock_check.main))


if __name__ == "__main__":
    unittest.main()
