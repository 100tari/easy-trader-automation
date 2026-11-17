import contextlib
import io
import json
import tempfile
import unittest
from pathlib import Path


class TestToolsPackage(unittest.TestCase):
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
