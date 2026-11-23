"""Where bundled files live and how the GUI launches the trading script.

Source checkout: run the script with the interpreter that runs the GUI.
Frozen (PyInstaller) build: there is no separate interpreter or script on
disk to run, so the executable re-invokes itself with RUN_SCRIPT_FLAG and
gui.main executes the bundled script in-process.
"""

import os
import sys

RUN_SCRIPT_FLAG = "--run-trading-script"
RUN_WATCHER_FLAG = "--run-watcher"
TRADING_MODULE = "race_to_open"


def is_frozen() -> bool:
    return getattr(sys, "frozen", False)


def resource_path(relative: str) -> str:
    base = getattr(sys, "_MEIPASS", None) if is_frozen() else None
    if base is None:
        base = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    return os.path.join(base, relative)


def user_data_path(relative: str) -> str:
    """Writable runtime data path (logs, state).

    Frozen builds resolve relative to the working directory so files persist
    outside PyInstaller's ephemeral _MEIPASS extraction folder (and inside the
    installer's per-user WorkingDir). Source checkouts keep repo-root paths.
    """
    if is_frozen():
        return os.path.join(os.getcwd(), relative)
    return resource_path(relative)


def build_command(frozen: bool, executable: str, target: str,
                  extra_args: list[str]) -> tuple[str, list[str]]:
    if frozen:
        return executable, [RUN_SCRIPT_FLAG, *extra_args]
    if target.endswith(".py") or os.sep in target or "/" in target:
        return executable, [target, *extra_args]
    return executable, ["-m", target, *extra_args]


def child_process_env() -> dict[str, str]:
    """Environment overrides every trading/watcher child process must get.

    PYTHONUTF8 forces UTF-8 for stdio and default file I/O regardless of the
    host code page: the GUI decodes child output as UTF-8, and on Windows a
    piped child otherwise inherits the ANSI code page (cp1252), which cannot
    encode Persian broker text (UnicodeEncodeError mid-run, mojibake logs).
    PYTHONUNBUFFERED keeps log lines live instead of block-buffered.
    """
    return {"PYTHONUNBUFFERED": "1", "PYTHONUTF8": "1"}


def trading_script_args(argv: list[str]) -> list[str] | None:
    """Args to pass to the trading script if argv asks for it, else None."""
    if RUN_SCRIPT_FLAG not in argv:
        return None
    return argv[argv.index(RUN_SCRIPT_FLAG) + 1:]


def watcher_script_args(argv: list[str]) -> list[str] | None:
    """Args to pass to queue_watch.watcher.main if argv asks for it."""
    if RUN_WATCHER_FLAG not in argv:
        return None
    return argv[argv.index(RUN_WATCHER_FLAG) + 1:]


def default_queue_state_path() -> str:
    return user_data_path("logs/queue-watch-state.json")


def default_queue_events_path(day=None) -> str:
    import datetime as dt
    if day is None:
        day = dt.date.today()
    return user_data_path(f"logs/queue-events-{day.isoformat()}.jsonl")
