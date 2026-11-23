"""Console encoding hardening shared by every process entrypoint.

Windows gives piped stdio the ANSI code page (cp1252 on Western installs),
which cannot encode Persian broker text. The GUI decodes child output as
UTF-8, and a print() that raises mid-run can abort a run or mask a broker
verdict. Force UTF-8 with errors="replace" so no console can crash a run;
GUI launches additionally set PYTHONUTF8 (gui.paths.child_process_env).
"""
import sys


def ensure_utf8_stdio() -> None:
    """Reconfigure stdout/stderr to UTF-8, line-buffered, never raising on
    unencodable characters. Safe to call when a stream is None (frozen
    windowed builds) or lacks reconfigure()."""
    for stream in (sys.stdout, sys.stderr):
        if stream is None or not hasattr(stream, "reconfigure"):
            continue
        stream.reconfigure(encoding="utf-8", errors="replace", line_buffering=True)
