import asyncio
import contextlib
import io
import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock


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

    def test_clock_check_uses_selected_broker_without_mofid_override(self):
        from tools import clock_check

        with mock.patch.object(clock_check, "load_env"), \
                mock.patch.dict("os.environ", {"BROKER": "mofid", "URL": "https://mofid.example/order"}, clear=True), \
                mock.patch.object(clock_check, "query_ntp_pools", return_value=(0, 0, "local")), \
                mock.patch.object(clock_check.aiohttp, "ClientSession"), \
                mock.patch.object(clock_check, "sync_clock", new_callable=mock.AsyncMock) as sync:
            asyncio.run(clock_check.main(["--broker", "alvand"]))
        self.assertEqual(sync.await_args.args[1], "https://arzeshafarin.exirbroker.com/api/v1/order")


if __name__ == "__main__":
    unittest.main()
