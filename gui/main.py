import os
import sys

from gui.paths import trading_script_args, watcher_script_args


def run_trading_script(extra_args: list[str]) -> None:
    """Execute the race-to-open runner in-process (used by frozen builds)."""
    from race_to_open.cli import run_cli

    # The GUI reads this process's stdout through a pipe: unbuffered so log
    # lines show up as they happen, not when a block buffer fills.
    if sys.stdout is not None:
        sys.stdout.reconfigure(line_buffering=True)
    run_cli(extra_args)


def main():
    script_args = trading_script_args(sys.argv)
    if script_args is not None:
        run_trading_script(script_args)
        return

    watcher_args = watcher_script_args(sys.argv)
    if watcher_args is not None:
        from queue_watch.watcher import main as watcher_main

        sys.exit(watcher_main(watcher_args))
        return

    from PyQt6.QtWidgets import QApplication

    from gui.main_window import MainWindow

    app = QApplication(sys.argv)

    qss_path = os.path.join(os.path.dirname(__file__), "theme.qss")
    if os.path.exists(qss_path):
        with open(qss_path, "r", encoding="utf-8") as f:
            app.setStyleSheet(f.read())

    window = MainWindow()
    window.show()

    sys.exit(app.exec())


if __name__ == "__main__":
    main()
