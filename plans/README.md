# Implementation Plans and Architecture Status

Updated 2026-11-16.

## Repository Overview
The repository has grown from a 2-script utility into a modular trading automation platform with:
- **Core Order Engine (`order_core.py` & `4-concurrent-test.py`):** Multi-account concurrent race-to-open order sender with token bucket rate shaping, spin-sleep pacing, and response classification.
- **Queue Watch (`queue_watch/`):** Pure-Python package for monitoring TSE buy/sell queues. Supports a three-tier market data feed (Lightstreamer stream, broker REST, TSETMC polling fallback), deterministic queue collapse signals, budget-bounded order execution, historical book replay, and lag analysis.
- **PyQt6 Desktop GUI (`gui/`):** Multi-account authentication management (Playwright browser sessions), order table configuration with async TSETMC symbol resolution, timing profiles, and dedicated Queue Watch management tab.
- **Build & CI (`build/`):** PyInstaller specification bundling Chromium, PyQt6, and runtime dependencies for cross-platform distribution.
- **Testing:** 350+ unit tests across models, engines, feeds, and GUI components (`.venv/bin/python -m unittest discover -p "test_*.py"`).

## Plans & Specs Reference
- `docs/superpowers/plans/2026-10-30-queue-watch.md`: Queue Watch implementation plan.
- `docs/superpowers/specs/2026-10-29-queue-watch-design.md`: Queue Watch design specification.
- `docs/superpowers/specs/2026-11-16-broker-rest-findings.md`: Live broker REST endpoint audit findings.
- `plans/003-opening-dispatch-timing.md`: Opening-window dispatch timing (non-blocking dispatch, robust clock sync, latency-compensated first shot).
