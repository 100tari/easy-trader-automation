import os
import subprocess
import sys
import unittest

from gui.paths import build_command, resource_path, trading_script_args

REPO = os.path.dirname(os.path.abspath(__file__))


class TestBuildCommand(unittest.TestCase):
    def test_source_mode_runs_script_with_given_interpreter(self):
        prog, args = build_command(False, "/venv/bin/python", "/repo/4-concurrent-test.py", ["--now"])
        self.assertEqual(prog, "/venv/bin/python")
        self.assertEqual(args, ["/repo/4-concurrent-test.py", "--now"])

    def test_frozen_mode_reinvokes_itself(self):
        prog, args = build_command(True, "/opt/easytrader", "/tmp/_MEI/4-concurrent-test.py", ["--now"])
        self.assertEqual(prog, "/opt/easytrader")
        self.assertEqual(args, ["--run-trading-script", "--now"])

    def test_no_extra_args(self):
        self.assertEqual(build_command(True, "x", "s.py", [])[1], ["--run-trading-script"])


class TestTradingScriptArgs(unittest.TestCase):
    def test_flag_absent(self):
        self.assertIsNone(trading_script_args(["prog"]))
        self.assertIsNone(trading_script_args(["prog", "--now"]))

    def test_flag_present_returns_rest(self):
        self.assertEqual(trading_script_args(["prog", "--run-trading-script"]), [])
        self.assertEqual(
            trading_script_args(["prog", "--run-trading-script", "--now"]), ["--now"]
        )


class TestResourcePath(unittest.TestCase):
    def test_source_mode_points_at_repo_root(self):
        self.assertEqual(resource_path("4-concurrent-test.py"), os.path.join(REPO, "4-concurrent-test.py"))
        self.assertTrue(os.path.exists(resource_path("4-concurrent-test.py")))


class TestRunScriptEntrypoint(unittest.TestCase):
    def test_flag_runs_trading_script_cli(self):
        # `gui.main --run-trading-script --help` must execute the real script's
        # argparse (what the frozen exe does), not open the GUI.
        env = dict(os.environ, QT_QPA_PLATFORM="offscreen")
        res = subprocess.run(
            [sys.executable, "-m", "gui.main", "--run-trading-script", "--help"],
            cwd=REPO, env=env, capture_output=True, text=True, timeout=60,
        )
        self.assertEqual(res.returncode, 0, res.stderr)
        self.assertIn("EasyTrader High-Precision Trading Automation", res.stdout)
        self.assertIn("--now", res.stdout)


if __name__ == "__main__":
    unittest.main()
