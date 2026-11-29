"""Persistent Chromium profiles for interactive broker login."""
from contextlib import asynccontextmanager, suppress
from pathlib import Path
import shutil

from broker.registry import DEFAULT_BROKER, get_broker


def profile_path(broker_id: str, account_idx: int, root: Path) -> Path:
    broker = get_broker(broker_id)
    if type(account_idx) is not int or account_idx < 1:
        raise ValueError("Account index must be a positive integer.")
    suffix = str(account_idx) if broker.id == DEFAULT_BROKER else f"{broker.id}_{account_idx}"
    return root / f".playwright_session_{suffix}"


def forget_portal_profile(broker_id: str, account_idx: int, root: Path) -> None:
    """Forget a single newer broker's session after explicit account removal."""
    if broker_id == DEFAULT_BROKER:
        raise ValueError("Mofid uses its legacy session storage.")
    # rmtree refuses a symlink at the profile root instead of following it.
    with suppress(FileNotFoundError):
        shutil.rmtree(profile_path(broker_id, account_idx, root))


@asynccontextmanager
async def open_login_browser(profile: Path):
    # Keep Playwright out of the headless CLI/watcher import path.
    from playwright.async_api import Error, async_playwright

    profile.mkdir(mode=0o700, exist_ok=True)
    async with async_playwright() as playwright:
        context = await playwright.chromium.launch_persistent_context(
            user_data_dir=str(profile),
            headless=False,
            viewport={"width": 1200, "height": 800},
        )
        try:
            yield context
        finally:
            # Closing the window manually may already have closed the context.
            with suppress(Error):
                await context.close()
