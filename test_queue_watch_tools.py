import datetime as dt
import json
import tempfile
import unittest
from pathlib import Path

from queue_watch.finder import find_collapses
from queue_watch.lag import measure_lag, stream_lag
from queue_watch.models import Book, Level, Limits, Queue, Side
from queue_watch.recorder import Recorder, default_path


class TestRecorder(unittest.TestCase):
    def test_default_path_format(self):
        day = dt.date(2026, 11, 16)
        p = default_path("خزامیا", day)
        self.assertEqual(p, "logs/queue-2026-11-16-خزامیا.jsonl")

    def test_recorder_appends_one_json_line_per_poll(self):
        with tempfile.TemporaryDirectory() as td:
            log_file = Path(td) / "test_rec.jsonl"
            rec = Recorder(lambda s: str(log_file))

            b1 = Book(100.0, (Level(2000.0, 1000, 5),), (Level(2010.0, 500, 2),), source_ts=99.5)
            q1 = Queue(Side.BUY, 1000, 5, 2000.0)
            rec.record("فولاد", b1, q1, "ARMED", {"drop": 10.0}, "stream")

            b2 = Book(101.0, (), (), source_ts=None)
            rec.record("فولاد", b2, None, "WAITING", {}, "tsetmc")

            lines = log_file.read_text(encoding="utf-8").strip().splitlines()
            self.assertEqual(len(lines), 2)

            r1 = json.loads(lines[0])
            self.assertEqual(r1["ts"], 100.0)
            self.assertEqual(r1["source_ts"], 99.5)
            self.assertEqual(r1["source"], "stream")
            self.assertEqual(r1["bids"], [[2000.0, 1000, 5]])
            self.assertEqual(r1["queue"], {"side": "buy", "qty": 1000, "orders": 5, "price": 2000.0})
            self.assertEqual(r1["state"], "ARMED")
            self.assertEqual(r1["metrics"], {"drop": 10.0})

            r2 = json.loads(lines[1])
            self.assertIsNone(r2["queue"])
            self.assertIsNone(r2["source_ts"])
            self.assertEqual(r2["source"], "tsetmc")


class TestLag(unittest.TestCase):
    def test_measure_lag_empty(self):
        res = measure_lag([], [])
        self.assertEqual(res["n"], 0)
        self.assertIsNone(res["median_s"])
        self.assertEqual(res["unmatched"], 0)

    def test_measure_lag_on_synthetic_history(self):
        # History has state at t=100
        hist_book = Book(100.0, (Level(1000.0, 50, 1),), (Level(1010.0, 20, 1),))
        # Polls see state at t=102
        poll_matched = {
            "ts": 102.0,
            "bids": [[1000.0, 50, 1]],
            "asks": [[1010.0, 20, 1]],
        }
        poll_duplicate = {
            "ts": 103.0,
            "bids": [[1000.0, 50, 1]],
            "asks": [[1010.0, 20, 1]],
        }
        poll_unmatched = {
            "ts": 104.0,
            "bids": [[999.0, 10, 1]],
            "asks": [[1010.0, 20, 1]],
        }
        res = measure_lag([poll_matched, poll_duplicate, poll_unmatched], [hist_book])
        self.assertEqual(res["n"], 1)
        self.assertEqual(res["median_s"], 2.0)
        self.assertEqual(res["unmatched"], 1)

    def test_stream_lag_median(self):
        res_empty = stream_lag([])
        self.assertEqual(res_empty["n"], 0)
        self.assertIsNone(res_empty["median_s"])

        rows = [
            {"ts": 10.5, "source_ts": 10.0},
            {"ts": 20.3, "source_ts": 20.0},
            {"ts": 30.7, "source_ts": 30.0},
            {"ts": 40.0, "source_ts": None},  # skipped
        ]
        res = stream_lag(rows)
        self.assertEqual(res["n"], 3)
        self.assertAlmostEqual(res["median_s"], 0.5, places=5)
        self.assertAlmostEqual(res["max_s"], 0.7, places=5)


class TestFinder(unittest.TestCase):
    LIM = Limits(1000.0, 1100.0, "A")

    def test_find_collapses_detects_fast_drop(self):
        # Buy queue at 1100.0
        # t=10: 1,000,000; t=20: 300,000 -> 70% drop within 10s
        b1 = Book(10.0, (Level(1100.0, 1_000_000, 100),), ())
        b2 = Book(20.0, (Level(1100.0, 300_000, 30),), ())
        collapses = find_collapses([b1, b2], self.LIM, "buy", drop_pct=50.0, within_s=120.0)
        self.assertEqual(len(collapses), 1)
        c = collapses[0]
        self.assertEqual(c["start_ts"], 10.0)
        self.assertEqual(c["end_ts"], 20.0)
        self.assertEqual(c["peak"], 1_000_000)
        self.assertEqual(c["low"], 300_000)

    def test_find_collapses_ignores_slow_decay(self):
        # 1% per second decay over 300 seconds, with window 30s
        books = []
        vol = 1_000_000
        for s in range(300):
            books.append(Book(float(s), (Level(1100.0, int(vol), 10),), ()))
            vol *= 0.99
        collapses = find_collapses(books, self.LIM, "buy", drop_pct=50.0, within_s=30.0)
        self.assertEqual(len(collapses), 0)

    def test_find_collapses_sell_side(self):
        # Sell queue at 1000.0
        b1 = Book(10.0, (), (Level(1000.0, 500_000, 50),))
        b2 = Book(15.0, (), (Level(1000.0, 100_000, 10),))
        collapses = find_collapses([b1, b2], self.LIM, "sell", drop_pct=50.0, within_s=60.0)
        self.assertEqual(len(collapses), 1)
        self.assertEqual(collapses[0]["peak"], 500_000)
        self.assertEqual(collapses[0]["low"], 100_000)
