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
        self.assertEqual(result, [])

    def test_parses_run_meta(self):
        self._write_lines([
            {"type": "run_meta", "ramp_time": "08:44:57", "target_time": "08:45:00", "order_cap": 8, "num_accounts": 2},
        ])
        [result] = parse_jsonl_file(self.path)
        self.assertEqual(result["run_meta"]["order_cap"], 8)
        self.assertEqual(result["run_meta"]["num_accounts"], 2)

    def test_counts_replayed_accepts_and_unverified_per_account(self):
        self._write_lines([
            {"label": "req#1", "classification": "accepted", "status": 200,
             "response": {"id": "fake-order"}},
            {"label": "acc#1-req#2", "classification": "unknown", "status": 200,
             "response": {"isSuccessful": True, "id": "fake-acknowledged-order"}},
            {"label": "acc#1-req#3", "classification": "accepted"},
            {"label": "acc#2-req#1", "classification": "accepted", "status": 200,
             "response": {"isSuccessful": False, "omsError": [{"code": 13021}]}},
            {"label": "acc#2-req#2", "classification": "accepted", "status": 200},
            {"label": "acc#2-req#3", "classification": "accepted", "status": 200, "response": None},
        ])
        [result] = parse_jsonl_file(self.path)
        self.assertEqual(result["accounts"], {
            1: {"sent": 3, "accepted": 1, "unverified": 1},
            2: {"sent": 3, "accepted": 0, "unverified": 2},
        })

    def test_skips_malformed_lines(self):
        with open(self.path, "wb") as f:
            f.write(b'not json\n["not an object"]\n\xff\n')
            f.write(b'{"label":"acc#1-req#1","classification":"accepted"}\n')
            f.write(b'{"label":')
        [result] = parse_jsonl_file(self.path)
        self.assertEqual(result["accounts"], {1: {"sent": 1, "accepted": 0, "unverified": 1}})

    def test_skips_attempt_lines_with_unmatched_label(self):
        self._write_lines([
            {"type": "run_meta"},
            {"label": "not-a-match", "classification": "accepted"},
        ])
        [result] = parse_jsonl_file(self.path)
        self.assertEqual(result["accounts"], {})

    def test_one_row_per_run_newest_first_with_legacy_attempts_separate(self):
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from PyQt6.QtWidgets import QApplication
        from gui.run_history import RunHistoryDialog

        app = QApplication.instance() or QApplication([])
        self._write_lines([
            {"label": "req#1", "classification": "accepted"},
            {"type": "run_meta", "target_time": "08:45:00"},
            {"label": "acc#1-req#1", "status": 200,
             "response": {"isSuccessful": True, "id": "fake-order"}},
            {"type": "run_meta", "target_time": "08:46:00"},
        ])
        dialog = RunHistoryDialog(self.tmpdir.name)
        table = dialog.table
        self.assertEqual(table.rowCount(), 3)
        self.assertEqual([table.item(row, 2).text() for row in range(3)], ["08:46:00", "08:45:00", ""])
        self.assertEqual([table.item(row, 4).text() for row in range(3)], ["", "#1: 1/1/0", "#1: 1/0/1"])
        dialog.close()

    def test_persian_entries_read_under_cp1252_locale_default(self):
        # Run logs are written UTF-8 (ensure_ascii=False). Reading them with
        # the Windows locale default (cp1252) crashed on Persian responses.
        entry = {
            "label": "acc#1-req#1",
            "classification": "accepted",
            "status": 200,
            "response": {"isSuccessful": True, "id": "fake-order", "message": "سفارش ثبت شد"},
        }
        with open(self.path, "w", encoding="utf-8") as f:
            f.write(json.dumps(entry, ensure_ascii=False) + "\n")
        with mock.patch("builtins.open", side_effect=cp1252_open):
            [result] = parse_jsonl_file(self.path)
        self.assertEqual(result["accounts"], {1: {"sent": 1, "accepted": 1, "unverified": 0}})


if __name__ == "__main__":
    unittest.main()
