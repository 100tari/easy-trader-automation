# PyInstaller spec file -- run via `pyinstaller build/app.spec`, not bare
# CLI flags, so the Playwright-browser-directory discovery and data-file
# wiring below are versioned instead of lost on the next invocation.
import os

repo_root = os.path.abspath(os.path.join(os.path.dirname(os.path.abspath(SPEC)), ".."))


def _find_playwright_browsers_dir():
    """Locates the Chromium browser PyInstaller must bundle.

    Verified during planning: PLAYWRIGHT_BROWSERS_PATH=0 installs browsers
    into <playwright package dir>/driver/package/.local-browsers -- this
    must run successfully (see build/build.sh or build/build.ps1) before
    this spec file is invoked. If this raises SystemExit, the fix is
    re-running that install step, not editing this file.
    """
    import playwright

    browsers_dir = os.path.join(
        os.path.dirname(playwright.__file__), "driver", "package", ".local-browsers"
    )
    if not os.path.isdir(browsers_dir):
        raise SystemExit(
            f"Playwright browsers directory not found at {browsers_dir!r}. "
            "Run `PLAYWRIGHT_BROWSERS_PATH=0 playwright install chromium` "
            "before building -- see build/build.sh / build/build.ps1."
        )
    return browsers_dir


browsers_dir = _find_playwright_browsers_dir()

datas = [
    (os.path.join(repo_root, "gui", "theme.qss"), "gui"),
    # Executed in-process via `<exe> --run-trading-script` (see gui/paths.py):
    # a onefile build has no separate Python interpreter to run it with.
    (os.path.join(repo_root, "4-concurrent-test.py"), "."),
    (browsers_dir, os.path.join("playwright", "driver", "package", ".local-browsers")),
]

a = Analysis(
    [os.path.join(repo_root, "gui", "main.py")],
    pathex=[repo_root],
    binaries=[],
    datas=datas,
    # Imported only by 4-concurrent-test.py, which is loaded at runtime via
    # runpy, so PyInstaller's static analysis can't see these.
    hiddenimports=[
        "aiohttp",
        "pytse_client",
        "broker",
        "broker.auth",
        "broker.clock",
        "broker.orders",
        "broker.tse",
        "queue_watch",
        "queue_watch.models",
        "queue_watch.parsers",
        "queue_watch.sizing",
        "queue_watch.signals",
        "queue_watch.engine",
        "queue_watch.executor",
        "queue_watch.config",
        "queue_watch.tokens",
        "queue_watch.feed",
        "queue_watch.recorder",
        "queue_watch.lag",
        "queue_watch.finder",
        "queue_watch.broker_stream",
        "queue_watch.composite",
        "queue_watch.synthetic",
        "queue_watch.watcher",
        "lightstreamer.client",
        "PyQt6.QtMultimedia",
    ],
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=[],
    noarchive=False,
)
pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    a.binaries,
    a.datas,
    [],
    name="easytrader-race-to-open",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    upx_exclude=[],
    runtime_tmpdir=None,
    console=False,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
)
