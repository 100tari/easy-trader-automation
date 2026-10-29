import threading
from typing import Callable

from PyQt6.QtCore import QObject, QRunnable, QThreadPool, pyqtSignal

# QThreadPool.globalInstance(), not a module-level QThreadPool(): this
# module gets imported (transitively, via gui.main_window) before
# QApplication is constructed in gui/main.py. A QThreadPool() built at
# that point loses its C++ backing object once the app starts running --
# POOL.start(task) then raises "wrapped C/C++ object of type QThreadPool
# has been deleted". globalInstance() is lazily created by Qt itself and
# stays valid regardless of import order.
POOL = QThreadPool.globalInstance()
POOL.setMaxThreadCount(3)


class _ResolveSignals(QObject):
    resolved = pyqtSignal(int, str, dict)
    failed = pyqtSignal(int, str, str)


class SymbolResolveTask(QRunnable):
    """Bounded, cooperatively-cancellable TSE symbol resolution task.

    Runs on gui.tse_pool.POOL (max 3 concurrent) instead of a raw QThread
    per lookup. Checks `cancel_event` between the pytse_client attempt and
    the HTTP fallback loop inside resolve_tse_ticker, so a cancelled task
    never starts a second blocking network call -- worst-case blocking
    time per task is bounded to one call (~4s), not two (~8s).
    """

    def __init__(self, row_id: int, symbol: str, cancel_event: threading.Event,
                 on_resolved: Callable[[int, str, dict], None],
                 on_failed: Callable[[int, str, str], None],
                 force: bool = False):
        super().__init__()
        self.force = force
        self.row_id = row_id
        self.symbol = symbol
        self.cancel_event = cancel_event
        self.signals = _ResolveSignals()
        self.signals.resolved.connect(on_resolved)
        self.signals.failed.connect(on_failed)

    def run(self) -> None:
        from gui.panels.orders_panel import resolve_tse_ticker_cancellable

        if self.cancel_event.is_set():
            return
        try:
            res = resolve_tse_ticker_cancellable(self.symbol, self.cancel_event, force=self.force)
        except Exception as e:
            if not self.cancel_event.is_set():
                try:
                    self.signals.failed.emit(self.row_id, self.symbol, str(e))
                except RuntimeError:
                    pass
            return
        if self.cancel_event.is_set():
            return
        try:
            if res is not None:
                self.signals.resolved.emit(self.row_id, self.symbol, res)
            else:
                self.signals.failed.emit(self.row_id, self.symbol, "Not in TSE index")
        except RuntimeError:
            pass
