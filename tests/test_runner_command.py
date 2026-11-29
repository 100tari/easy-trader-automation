import datetime as dt
import json
import os
import subprocess
import sys
import unittest
from unittest import mock

from gui.paths import (
    TRADING_MODULE,
    build_command,
    default_queue_events_path,
    default_queue_state_path,
    resource_path,
    trading_script_args,
    user_data_path,
)

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


class TestBuildCommand(unittest.TestCase):
    def test_source_mode_runs_module_with_given_interpreter(self):
        prog, args = build_command(False, "/venv/bin/python", TRADING_MODULE, ["--now"])
        self.assertEqual(prog, "/venv/bin/python")
        self.assertEqual(args, ["-m", "race_to_open", "--now"])

    def test_source_mode_supports_explicit_script_path(self):
        prog, args = build_command(False, "/venv/bin/python", "/repo/custom.py", ["--now"])
        self.assertEqual(prog, "/venv/bin/python")
        self.assertEqual(args, ["/repo/custom.py", "--now"])

    def test_frozen_mode_reinvokes_itself(self):
        prog, args = build_command(True, "/opt/easytrader", TRADING_MODULE, ["--now"])
        self.assertEqual(prog, "/opt/easytrader")
        self.assertEqual(args, ["--run-trading-script", "--now"])

    def test_no_extra_args(self):
        self.assertEqual(build_command(True, "x", "race_to_open", [])[1], ["--run-trading-script"])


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
        self.assertEqual(resource_path("gui/theme.qss"), os.path.join(REPO, "gui/theme.qss"))
        self.assertTrue(os.path.exists(resource_path("gui/theme.qss")))

    def test_user_data_path_uses_cwd_when_frozen_not_meipass(self):
        with (
            mock.patch.object(sys, "frozen", True, create=True),
            mock.patch.object(sys, "_MEIPASS", "/tmp/_MEI12345", create=True),
            mock.patch("os.getcwd", return_value="/user/AppData/Local/EasyTrader"),
        ):
            self.assertEqual(
                user_data_path("logs/queue-watch-state.json"),
                os.path.join("/user/AppData/Local/EasyTrader", "logs/queue-watch-state.json"),
            )
            self.assertEqual(
                default_queue_state_path(),
                os.path.join("/user/AppData/Local/EasyTrader", "logs/queue-watch-state.json"),
            )
            self.assertEqual(
                default_queue_events_path(dt.date(2026, 11, 18)),
                os.path.join("/user/AppData/Local/EasyTrader", "logs/queue-events-2026-11-18.jsonl"),
            )
            self.assertNotIn("_MEI12345", default_queue_state_path())

    def test_user_data_path_uses_repo_root_in_source_mode(self):
        self.assertEqual(
            default_queue_state_path(),
            os.path.join(REPO, "logs/queue-watch-state.json"),
        )


class TestWindowsInstallerConfig(unittest.TestCase):
    def test_inno_setup_script_and_workflow_wiring(self):
        iss_path = os.path.join(REPO, "build", "installer.iss")
        ps1_path = os.path.join(REPO, "build", "build-installer.ps1")
        wf_path = os.path.join(REPO, ".github", "workflows", "build.yml")

        self.assertTrue(os.path.isfile(iss_path), "build/installer.iss missing")
        self.assertTrue(os.path.isfile(ps1_path), "build/build-installer.ps1 missing")

        from pathlib import Path

        iss = Path(iss_path).read_text(encoding="utf-8")
        self.assertIn("OutputBaseFilename=easytrader-race-to-open-setup", iss)
        self.assertIn("PrivilegesRequired=lowest", iss)
        self.assertIn("easytrader-race-to-open.exe", iss)
        self.assertIn(".env.example", iss)
        self.assertIn("onlyifdoesntexist", iss)
        self.assertIn("uninsneveruninstall", iss)
        self.assertIn(r'WorkingDir: "{localappdata}\EasyTrader"', iss)

        ps1 = Path(ps1_path).read_text(encoding="utf-8")
        self.assertIn("installer.iss", ps1)
        self.assertIn("$PSNativeCommandUseErrorActionPreference = $true", ps1)

        build_ps1 = Path(os.path.join(REPO, "build", "build.ps1")).read_text(encoding="utf-8")
        self.assertIn("$PSNativeCommandUseErrorActionPreference = $true", build_ps1)

        pyver_path = os.path.join(REPO, ".python-version")
        self.assertTrue(os.path.isfile(pyver_path), ".python-version missing")
        self.assertEqual(Path(pyver_path).read_text(encoding="utf-8").strip(), "3.13")

        wf = Path(wf_path).read_text(encoding="utf-8")
        self.assertIn("build/build-installer.ps1", wf)
        self.assertIn("dist/easytrader-race-to-open-setup.exe", wf)
        self.assertIn("gh release upload", wf)


class TestRunScriptEntrypoint(unittest.TestCase):
    def test_packaged_entrypoint_dispatches_broker_preview(self):
        env = dict(
            os.environ,
            BROKER="mofid",
            ORDERS_TO_PLACE=json.dumps([{"symbolIsin": "IRO1TEST0001", "price": 100, "quantity": 2}]),
        )
        res = subprocess.run(
            [sys.executable, "-m", "gui.main", "--run-trading-script", "--broker", "bidar", "--preview"],
            cwd=REPO, env=env, capture_output=True, text=True, timeout=30,
        )
        self.assertEqual(res.returncode, 0, res.stderr)
        self.assertIn("Bidar Trader", res.stdout)
        self.assertIn("nothing sent", res.stdout)

    def test_flag_runs_trading_script_cli(self):
        # `gui.main --run-trading-script --help` must execute the real runner's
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
