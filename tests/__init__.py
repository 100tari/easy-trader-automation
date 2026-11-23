"""Unit test suite."""
import builtins

_real_open = builtins.open


def cp1252_open(file, mode="r", *args, encoding=None, **kwargs):
    """Simulate a Windows locale default of cp1252 for text opens that do
    not pass an explicit encoding (binary and explicit-encoding opens pass
    through unchanged)."""
    if encoding is None and "b" not in mode:
        encoding = "cp1252"
    return _real_open(file, mode, *args, encoding=encoding, **kwargs)
