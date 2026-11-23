import json
import os
import tempfile
import unittest
from unittest import mock

from gui.log_parsing import parse_jsonl_file
from tests import cp1252_open


class TestParseJsonlFile(unittest.TestCase):
    def setUp(self):
        self.tmpdir = tempfile.TemporaryDirectory()
        self.path = os.path.join(self.tmpdir.name, "run-test.jsonl")

    def tearDown(self):
        self.tmpdir.cleanup()

    def _write_lines(self, entries):
        with open(self.path, "w") as f:
            for entry in entries:
                f.write(json.dumps(entry) + "\n")

    def test_missing_file_returns_empty_result(self):
        result = parse_jsonl_file(os.path.join(self.tmpdir.name, "does-not-exist.jsonl"))
        self.assertEqual(result, {"run_meta": None, "accounts": {}})

    def test_parses_run_meta(self):
        self._write_lines([
            {"type": "run_meta", "ramp_time": "08:44:57", "target_time": "08:45:00", "order_cap": 8, "num_accounts": 2},
        ])
        result = parse_jsonl_file(self.path)
        self.assertEqual(result["run_meta"]["order_cap"], 8)
        self.assertEqual(result["run_meta"]["num_accounts"], 2)

    def test_counts_sent_and_accepted_per_account(self):
        self._write_lines([
            {"label": "acc#1-req#1", "classification": "not_yet_open"},
            {"label": "acc#1-req#2", "classification": "accepted"},
            {"label": "acc#2-req#1", "classification": "real_failure"},
        ])
        result = parse_jsonl_file(self.path)
        self.assertEqual(result["accounts"], {
            1: {"sent": 2, "accepted": 1},
            2: {"sent": 1, "accepted": 0},
        })

    def test_skips_malformed_lines(self):
        with open(self.path, "w") as f:
            f.write("not json\n")
            f.write(json.dumps({"label": "acc#1-req#1", "classification": "accepted"}) + "\n")
        result = parse_jsonl_file(self.path)
        self.assertEqual(result["accounts"], {1: {"sent": 1, "accepted": 1}})

    def test_skips_attempt_lines_with_unmatched_label(self):
        self._write_lines([{"label": "not-a-match", "classification": "accepted"}])
        result = parse_jsonl_file(self.path)
        self.assertEqual(result["accounts"], {})

    def test_file_with_no_run_meta_line(self):
        self._write_lines([{"label": "acc#1-req#1", "classification": "accepted"}])
        result = parse_jsonl_file(self.path)
        self.assertIsNone(result["run_meta"])

    def test_persian_entries_read_under_cp1252_locale_default(self):
        # Run logs are written UTF-8 (ensure_ascii=False). Reading them with
        # the Windows locale default (cp1252) crashed on Persian responses.
        entry = {
            "label": "acc#1-req#1",
            "classification": "accepted",
            "response": {"message": "سفارش ثبت شد"},
        }
        with open(self.path, "w", encoding="utf-8") as f:
            f.write(json.dumps(entry, ensure_ascii=False) + "\n")
        with mock.patch("builtins.open", side_effect=cp1252_open):
            result = parse_jsonl_file(self.path)
        self.assertEqual(result["accounts"], {1: {"sent": 1, "accepted": 1}})


if __name__ == "__main__":
    unittest.main()
