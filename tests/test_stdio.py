"""Entrypoints must make stdio UTF-8 so no print() can crash on Persian.

The GUI child-env fix (PYTHONUTF8) covers GUI launches, but a direct
`python -m race_to_open` / `python -m queue_watch` run (or any launcher
that pipes output) still gets the Windows ANSI code page on stdio.
Persian prints in config resolution, overfill warnings, and unclassified
responses would raise UnicodeEncodeError mid-run. ensure_utf8_stdio()
reconfigures stdout/stderr to UTF-8 with errors='replace' at every
entrypoint so console encoding can never abort a run.
"""
import io
import os
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest import mock

from stdio import ensure_utf8_stdio

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
# Faithful Windows piped-stdio repro: cp1252 stdio (the reported 'charmap'
# failure) with a UTF-8 filesystem encoding, like Windows' wide-char environ.
# LC_ALL=C alone would also force ascii filesystem encoding on Linux, which
# breaks os.environ writes in a way Windows never does.
HOSTILE_ENV = {"LC_ALL": "C.UTF-8", "PYTHONUTF8": "0", "PYTHONIOENCODING": "cp1252"}


class TestEnsureUtf8Stdio(unittest.TestCase):
    def test_cp1252_stream_becomes_utf8(self):
        out, err = io.BytesIO(), io.BytesIO()
        stdout = io.TextIOWrapper(out, encoding="cp1252", line_buffering=True)
        stderr = io.TextIOWrapper(err, encoding="cp1252", line_buffering=True)
        with mock.patch.object(sys, "stdout", stdout), mock.patch.object(sys, "stderr", stderr):
            ensure_utf8_stdio()
            print("کاوان")
            stdout.flush()
        self.assertEqual(out.getvalue(), "کاوان\n".encode("utf-8"))

    def test_errors_replace_is_set(self):
        stdout = io.TextIOWrapper(io.BytesIO(), encoding="cp1252")
        stderr = io.TextIOWrapper(io.BytesIO(), encoding="cp1252")
        with mock.patch.object(sys, "stdout", stdout), mock.patch.object(sys, "stderr", stderr):
            ensure_utf8_stdio()
            self.assertEqual(stdout.errors, "replace")
            self.assertEqual(stderr.errors, "replace")

    def test_none_streams_are_skipped(self):
        # Frozen windowed (console=False) builds can have None stdio.
        with mock.patch.object(sys, "stdout", None), mock.patch.object(sys, "stderr", None):
            ensure_utf8_stdio()  # must not raise

    def test_streams_without_reconfigure_are_skipped(self):
        with mock.patch.object(sys, "stdout", object()), mock.patch.object(sys, "stderr", object()):
            ensure_utf8_stdio()  # must not raise


class TestEntrypointWiring(unittest.TestCase):
    def test_run_cli_hardens_stdio(self):
        from race_to_open import cli

        with mock.patch.object(cli, "ensure_utf8_stdio") as m, redirect_stdout(io.StringIO()):
            with self.assertRaises(SystemExit):
                cli.run_cli(["--help"])
        m.assert_called_once()

    def test_frozen_trading_entry_hardens_stdio(self):
        from gui import main as gui_main

        with mock.patch.object(gui_main, "ensure_utf8_stdio") as m, \
                mock.patch("race_to_open.cli.run_cli") as run:
            gui_main.run_trading_script([])
        m.assert_called_once()
        run.assert_called_once_with([])

    def test_watcher_cli_hardens_stdio(self):
        from queue_watch import cli as qcli

        with mock.patch.object(qcli, "ensure_utf8_stdio") as m, redirect_stdout(io.StringIO()):
            with self.assertRaises(SystemExit):
                qcli.main(["--help"])
        m.assert_called_once()


class TestDirectCliUtf8EndToEnd(unittest.TestCase):
    def test_persian_startup_line_survives_hostile_locale(self):
        # Reproduces the reported run: pre-resolved Persian symbol details
        # are printed at startup. Without stdio hardening the child's ascii
        # stdout raises UnicodeEncodeError on that line and the run dies
        # before any order is sent.
        with tempfile.TemporaryDirectory() as td:
            Path(td, ".env").write_text(
                'ORDERS_TO_PLACE=[{"symbol":"کاوان","symbolIsin":"IRO1KVAN0001",'
                '"symbolName":"مس کاوان نماد","price":37150,"quantity":1,"side":0}]\n'
                "EASYTRADER_BEARER_TOKEN_1=test-token\n"
                "URL=http://127.0.0.1:1\n",
                encoding="utf-8",
            )
            env = dict(os.environ, **HOSTILE_ENV)
            env["PYTHONPATH"] = REPO
            env["PYTHONUNBUFFERED"] = "1"
            res = subprocess.run(
                [sys.executable, "-m", "race_to_open", "--now"],
                cwd=td, env=env, capture_output=True, timeout=30,
            )
            stdout = res.stdout.decode("utf-8", errors="replace")
            stderr = res.stderr.decode("utf-8", errors="replace")
            self.assertNotIn("UnicodeEncodeError", stderr, stderr)
            self.assertIn("مس کاوان نماد", stdout, stdout + stderr)


if __name__ == "__main__":
    unittest.main()
