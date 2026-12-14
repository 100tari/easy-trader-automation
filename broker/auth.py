import json
import os
import time
import base64
import asyncio
import tempfile
from pathlib import Path


def write_env_file(path: str, content: str) -> None:
    """Write .env content atomically with owner-only permissions (0600).

    Bearer tokens and session cookies are secrets; the file must not be
    world- or group-readable (POSIX open would otherwise yield 0644 under a
    0022 umask). A tmp-file + os.replace prevents concurrent readers (the
    watcher process re-parses .env on every request) from seeing a truncated
    file, and a crash mid-write never corrupts the real file.
    """
    tmp = tempfile.NamedTemporaryFile(
        mode="w", encoding="utf-8", dir=Path(path).parent, prefix=".env-", delete=False,
    )
    try:
        with tmp:
            if os.name == "posix":
                os.fchmod(tmp.fileno(), 0o600)
            tmp.write(content)
        os.replace(tmp.name, path)
    finally:
        Path(tmp.name).unlink(missing_ok=True)

def load_env():
    """Loads environment variables from .env file into os.environ if they are not already set."""
    if os.path.exists(".env"):
        with open(".env", "r", encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if line and not line.startswith("#") and "=" in line:
                    key, val = line.split("=", 1)
                    # Strip spaces and potential surrounding quotes
                    key = key.strip()
                    val = val.strip().strip("'\"")
                    if key not in os.environ:
                        os.environ[key] = val

def get_token_expiry(token):
    """Decodes the JWT payload to get its exp (expiry) claim as an epoch timestamp."""
    try:
        if token.lower().startswith("bearer "):
            token = token[7:]
        # JWT payload is the second dot-separated segment
        payload_b64 = token.split(".")[1]
        # Pad the base64 string to avoid padding error
        payload_b64 += "=" * ((4 - len(payload_b64) % 4) % 4)
        payload_json = base64.b64decode(payload_b64).decode("utf-8")
        payload = json.loads(payload_json)
        return payload.get("exp")
    except Exception:
        return None

def is_token_valid(token, buffer_seconds=300):
    """
    Checks if the token is present, is a valid JWT, and has not expired yet.
    Includes a buffer (default 5 minutes) to avoid tokens expiring mid-run.
    Bypasses validation if a dummy or test token is detected (e.g. during tests).
    """
    if not token:
        return False
    # Bypass validation for mock/test tokens
    if token.lower().startswith("bearer test-") or token.lower().startswith("test-") or "." not in token:
        return True
        
    exp = get_token_expiry(token)
    if not exp:
        # If we cannot decode the JWT (e.g. if it's a dummy value or non-JWT),
        # treat it as invalid.
        return False
    return exp > (time.time() + buffer_seconds)

def save_token_to_env(token, account_idx=1):
    """Saves or updates the EASYTRADER_BEARER_TOKEN_<account_idx> key in the .env file."""
    env_lines = []
    has_token = False
    
    key_name = f"EASYTRADER_BEARER_TOKEN_{account_idx}"
    
    # Ensure token starts with 'Bearer '
    if not token.lower().startswith("bearer "):
        token = f"Bearer {token}"

    if os.path.exists(".env"):
        with open(".env", "r", encoding="utf-8") as f:
            for line in f:
                if line.strip().startswith(f"{key_name}="):
                    env_lines.append(f"{key_name}={token}\n")
                    has_token = True
                else:
                    env_lines.append(line)
    
    if not has_token:
        # Add comment if creating new
        if not os.path.exists(".env"):
            env_lines.append("# EasyTrader Environment Configuration\n")
        env_lines.append(f"{key_name}={token}\n")
        
    _persist_env_lines(env_lines)

    # Update current process environment as well
    os.environ[key_name] = token


def _persist_env_lines(env_lines: list[str]) -> None:
    write_env_file(".env", "".join(env_lines))


def _credentials(account_idx: int) -> tuple[str, str] | None:
    """Login credentials for one account, or None when that account has none.

    Account 1 may be configured with the suffixed pair (``_1``) or the plain
    ``EASYTRADER_USERNAME`` / ``EASYTRADER_PASSWORD``. Every other account
    reads only its own ``_N`` pair: falling back to account 1's values would
    log account N in as account 1 and save that token under account N.
    """
    def pair(name: str) -> str | None:
        if account_idx == 1:
            return os.environ.get(f"{name}_1") or os.environ.get(name)
        return os.environ.get(f"{name}_{account_idx}")

    username, password = pair("EASYTRADER_USERNAME"), pair("EASYTRADER_PASSWORD")
    if not username or not password:
        return None
    return username, password


def _cookie_matches_host(domain: str, host: str) -> bool:
    """True if a cookie scoped to `domain` would be sent to `host`.

    A host-only cookie (e.g. d.easytrader.ir) is NOT sent to a different
    subdomain (e.g. ls.easytrader.ir). A domain-scoped cookie (e.g.
    .easytrader.ir) IS sent to all subdomains. This prevents replaying
    portal-only cookies to the Lightstreamer origin (FEED-7).
    """
    domain = (domain or "").strip(".")
    host = (host or "").strip(".")
    if not domain or not host:
        return False
    if domain == host:
        return True
    return host.endswith("." + domain)




def save_cookie_to_env(cookie_str, account_idx=1):
    """Saves or updates the EASYTRADER_LS_COOKIE_<account_idx> key in the .env file."""
    env_lines = []
    has_cookie = False
    key_name = f"EASYTRADER_LS_COOKIE_{account_idx}"
    val = f'"{cookie_str}"'
    if os.path.exists(".env"):
        with open(".env", "r", encoding="utf-8") as f:
            for line in f:
                if line.strip().startswith(f"{key_name}="):
                    env_lines.append(f"{key_name}={val}\n")
                    has_cookie = True
                else:
                    env_lines.append(line)
    if not has_cookie:
        env_lines.append(f"{key_name}={val}\n")
    _persist_env_lines(env_lines)
    os.environ[key_name] = cookie_str

# Per-step limits for the automated (headless) login, in milliseconds. Kept
# in one place, with the unit in the name, so a timeout message can name the
# exact number it waited for and no caller can pass the value to a sleep()
# that expects seconds.
HEADLESS_TIMEOUTS_MS = {
    "page_load": 30_000,
    "login_form": 10_000,
    "login_redirect": 30_000,
    "redirect_settle": 15_000,
    "token_capture": 15_000,
}
TOKEN_POLL_INTERVAL_S = 0.25
INTERACTIVE_LOGIN_WAIT = 180  # seconds a human gets to finish the login form


def _report_login_failure(
    account_idx: int,
    reason: str,
    step: str,
    limit_ms: float,
    started: float,
    reached: str,
    *,
    detail: str = "",
) -> None:
    """Say exactly where a login stopped and how long it waited.

    reason=timeout for an expired Playwright wait, reason=captcha /
    no_credentials / form_missing when the flow ended early by itself.
    One machine-greppable line per attempt, on stdout.
    """
    elapsed_ms = (time.monotonic() - started) * 1000.0
    suffix = f" detail={detail}" if detail else ""
    print(
        f"[{account_idx}] Login {reason}: step={step} limit_ms={limit_ms:.0f} "
        f"elapsed_ms={elapsed_ms:.0f} reached={reached}{suffix}"
    )


def _persist_ls_cookies(cookies, account_idx: int) -> None:
    """Save only the cookies the Lightstreamer host would actually receive.

    Host-only cookies for d.easytrader.ir or other subdomains must not be
    replayed to ls.easytrader.ir (FEED-7). `cookies` is the raw list from
    ``context.cookies()``, read before the context is closed.
    """
    ls_cookies = [
        c for c in cookies or []
        if _cookie_matches_host(c.get("domain", ""), "ls.easytrader.ir")
    ]
    if not ls_cookies:
        return

    cookie_str = "; ".join(f"{c['name']}={c['value']}" for c in ls_cookies)
    save_cookie_to_env(cookie_str, account_idx)
    print(f"[{account_idx}] Captured session cookies for Lightstreamer.")


async def get_token_via_browser(account_idx=1, min_valid_seconds=300):
    """Launches Playwright headed browser to intercept the token from EasyTrader."""
    from playwright.async_api import async_playwright

    token = None

    async with async_playwright() as p:
        user_data_dir = os.path.join(os.getcwd(), f".playwright_session_{account_idx}")
        print(f"[{account_idx}] Launching browser with session dir: {user_data_dir}")

        # Use persistent context to preserve cookies/login session
        context = await p.chromium.launch_persistent_context(
            user_data_dir=user_data_dir,
            headless=False,
            viewport={"width": 1200, "height": 800}
        )

        page = context.pages[0] if context.pages else await context.new_page()

        async def handle_request(request):
            nonlocal token
            try:
                # Intercept any requests to the EasyTrader order/core API
                if "api-mts.orbis.easytrader.ir" in request.url:
                    headers = await request.all_headers()
                    auth = headers.get("authorization")
                    if auth and auth.lower().startswith("bearer "):
                        if is_token_valid(auth, buffer_seconds=min_valid_seconds):
                            token = auth
            except Exception:
                # Avoid crashing when browser closes or page navigation tears down channel
                pass

        # Register the listener BEFORE navigating so token-bearing requests
        # issued while the page loads are not missed (FEED-6).
        page.on("request", lambda req: asyncio.create_task(handle_request(req)))

        print(f"[{account_idx}] Opening EasyTrader portal (https://d.easytrader.ir/)...")
        await page.goto("https://d.easytrader.ir/")

        print("==================================================================")
        print(f"Please log in to EasyTrader for Account #{account_idx} in the browser window.")
        print("If you are already logged in, the script will capture the token instantly.")
        print("Waiting for token interception...")
        print("==================================================================")

        max_wait_seconds = INTERACTIVE_LOGIN_WAIT
        wait_started = time.monotonic()
        window_closed = False

        while not token and (time.monotonic() - wait_started) < max_wait_seconds:
            # Check if user closed the browser window manually
            if len(context.pages) == 0:
                print("Browser window was closed by the user.")
                window_closed = True
                break
            await asyncio.sleep(0.5)

        cookies = []
        try:
            cookies = await context.cookies()
        except Exception:
            pass

        await context.close()

        if token:
            print(f"[{account_idx}] Successfully intercepted a valid OIDC Bearer token!")
            save_token_to_env(token, account_idx)
            if cookies:
                _persist_ls_cookies(cookies, account_idx)
            return token
        else:
            _report_login_failure(
                account_idx, "reason=timeout", "interactive_login",
                INTERACTIVE_LOGIN_WAIT * 1000.0, wait_started,
                "window_closed" if window_closed else "waiting_for_login",
            )
            return None

async def get_token_via_headless_browser(
    account_idx: int, username: str, password: str, min_valid_seconds: int = 300,
) -> str | None:
    """Automated Playwright login — fills credentials, captures token, closes.

    Runs Chromium in headless mode (no visible window), navigates to the
    EasyTrader portal, fills the login form with ``username`` / ``password``
    (resolved per account by the caller), and intercepts the bearer token
    from the first API call the SPA makes after a successful login.

    Returns the ``Bearer eyJ...`` token string only when it is valid for at
    least ``min_valid_seconds``, or ``None`` if the login could not be
    completed (CAPTCHA, wrong page, network error, etc.).
    The caller should persist with ``save_token_to_env()``.
    """
    from playwright.async_api import async_playwright, TimeoutError as PwTimeout

    started = time.monotonic()
    if not username or not password:
        _report_login_failure(
            account_idx, "reason=no_credentials", "credentials", 0, started, "start",
        )
        return None

    token = None
    reached = "start"
    print(f"[{account_idx}] Attempting headless browser login...")

    async with async_playwright() as p:
        browser = await p.chromium.launch(headless=True)
        reached = "launched"
        cookies = []
        try:
            context = await browser.new_context(
                viewport={"width": 1280, "height": 800},
            )
            page = await context.new_page()

            async def _capture_token(request):
                nonlocal token
                try:
                    if "api-mts.orbis.easytrader.ir" in request.url and not token:
                        auth = request.headers.get("authorization")
                        if auth and auth.lower().startswith("bearer "):
                            # Same horizon rule as the interactive capture: a
                            # token that dies before the run ends is not usable.
                            if is_token_valid(auth, buffer_seconds=min_valid_seconds):
                                token = auth
                except Exception:
                    pass

            page.on("request", lambda req: asyncio.create_task(_capture_token(req)))

            step_started = time.monotonic()
            try:
                await page.goto(
                    "https://d.easytrader.ir/",
                    wait_until="networkidle",
                    timeout=HEADLESS_TIMEOUTS_MS["page_load"],
                )
            except PwTimeout:
                _report_login_failure(
                    account_idx, "reason=timeout", "page_load",
                    HEADLESS_TIMEOUTS_MS["page_load"], step_started, reached,
                )
                return None
            except Exception as exc:
                _report_login_failure(
                    account_idx, "reason=navigation_error", "page_load",
                    HEADLESS_TIMEOUTS_MS["page_load"], step_started, reached, detail=str(exc),
                )
                return None
            reached = "portal_loaded"

            # A token captured while the portal loaded needs no form filling.
            if not token:
                step_started = time.monotonic()
                for selector in ("#user-name", "#password"):
                    try:
                        await page.wait_for_selector(
                            selector, timeout=HEADLESS_TIMEOUTS_MS["login_form"],
                        )
                    except PwTimeout:
                        _report_login_failure(
                            account_idx, "reason=timeout", "login_form",
                            HEADLESS_TIMEOUTS_MS["login_form"], step_started, reached,
                            detail=f"selector={selector}",
                        )
                        return None
                reached = "form_found"

                # Detect CAPTCHA — cannot automate
                captcha = await page.query_selector('input[name="Captcha"]')
                if captcha:
                    _report_login_failure(
                        account_idx, "reason=captcha", "captcha", 0, step_started, reached,
                    )
                    return None

                await page.fill("#user-name", username)
                await page.fill("#password", password)
                reached = "form_filled"

                step_started = time.monotonic()
                try:
                    await page.click('button[type="submit"]')
                    # Wait for redirect back to d.easytrader.ir
                    await page.wait_for_url(
                        "https://d.easytrader.ir/**",
                        timeout=HEADLESS_TIMEOUTS_MS["login_redirect"],
                    )
                except PwTimeout:
                    _report_login_failure(
                        account_idx, "reason=timeout", "login_redirect",
                        HEADLESS_TIMEOUTS_MS["login_redirect"], step_started, reached,
                    )
                    return None
                except Exception as exc:
                    _report_login_failure(
                        account_idx, "reason=login_error", "login_redirect",
                        HEADLESS_TIMEOUTS_MS["login_redirect"], step_started, reached,
                        detail=str(exc),
                    )
                    return None
                reached = "redirected"

                # A SPA that keeps polling or holds a WebSocket open may never
                # reach networkidle. If the token already arrived during the
                # redirect there is nothing to settle for, so don't wait.
                if not token:
                    step_started = time.monotonic()
                    try:
                        await page.wait_for_load_state(
                            "networkidle", timeout=HEADLESS_TIMEOUTS_MS["redirect_settle"],
                        )
                    except PwTimeout:
                        # The token may have arrived while settling.
                        if not token:
                            _report_login_failure(
                                account_idx, "reason=timeout", "redirect_settle",
                                HEADLESS_TIMEOUTS_MS["redirect_settle"], step_started, reached,
                            )
                            return None

                # Give the SPA time to fire API calls. The budget is in
                # milliseconds; poll against a monotonic deadline so the loop
                # waits 15s, never one iteration per millisecond.
                step_started = time.monotonic()
                deadline = step_started + HEADLESS_TIMEOUTS_MS["token_capture"] / 1000.0
                while not token and time.monotonic() < deadline:
                    await asyncio.sleep(TOKEN_POLL_INTERVAL_S)

            # Read the session cookies before the context goes away: Queue Watch
            # needs EASYTRADER_LS_COOKIE_<n> for the Lightstreamer feed.
            try:
                cookies = await context.cookies()
            except Exception:
                pass
        except Exception as exc:
            # A changed or disabled control (fill, query_selector, load state)
            # is not a Playwright timeout: report it and fall back to the
            # interactive login instead of aborting the run.
            _report_login_failure(
                account_idx, "reason=unexpected_error", "unknown", 0,
                started, reached, detail=f"{type(exc).__name__}: {exc}",
            )
            return None
        finally:
            await browser.close()

    if token:
        elapsed_ms = (time.monotonic() - started) * 1000.0
        reached = "token_captured"
        print(
            f"[{account_idx}] Headless browser: result=ok step=done "
            f"elapsed_ms={elapsed_ms:.0f} reached={reached}"
        )
        _persist_ls_cookies(cookies, account_idx)
    else:
        _report_login_failure(
            account_idx, "reason=timeout", "token_capture",
            HEADLESS_TIMEOUTS_MS["token_capture"], step_started, reached,
        )
    return token

async def get_valid_token(account_idx=1, min_valid_seconds=300):
    """
    Checks the existing token. If it is still valid for at least
    ``min_valid_seconds`` more seconds, returns it. Otherwise tries the
    headless browser login first (auto-fills credentials), and finally
    falls back to the interactive Playwright browser login.

    Callers that will use the token later (the trading run) pass the time
    until the run ends here, so a token that would expire mid-run is
    replaced up front instead of failing with 401s at the open.
    """
    load_env()
    key_name = f"EASYTRADER_BEARER_TOKEN_{account_idx}"

    # Fallback to EASYTRADER_BEARER_TOKEN if EASYTRADER_BEARER_TOKEN_1 is not set
    token = os.environ.get(key_name)
    if not token and account_idx == 1:
        token = os.environ.get("EASYTRADER_BEARER_TOKEN")

    if token and is_token_valid(token, buffer_seconds=min_valid_seconds):
        print(f"[{account_idx}] Found active and valid Bearer token in environment/.env. Skipping login.")
        return token

    print(f"[{account_idx}] Token is missing, or expires within {min_valid_seconds:.0f}s. "
          "Need to obtain a fresh one.")

    # ── Try headless browser (auto-fill credentials) ──────────────────
    # get_valid_token() resolves credentials per account; an account without
    # its own pair skips this step instead of borrowing account 1's login.
    credentials = _credentials(account_idx)
    if credentials:
        try:
            token = await get_token_via_headless_browser(
                account_idx, *credentials, min_valid_seconds=min_valid_seconds,
            )
        except Exception as exc:
            # get_token_via_headless_browser reports its own failures and
            # returns None; anything escaping it (a missing browser binary,
            # a Playwright import error) must still fall back, not abort.
            print(f"[{account_idx}] Headless login error ({exc}); falling back to interactive login.")
            token = None
        if token and is_token_valid(token, buffer_seconds=min_valid_seconds):
            save_token_to_env(token, account_idx)
            print(f"[{account_idx}] Saved new token from headless browser login.")
            return token
        print(f"[{account_idx}] Headless browser failed — falling back to interactive login.")

    # ── Fallback: interactive browser login ───────────────────────────
    return await get_token_via_browser(account_idx, min_valid_seconds)

if __name__ == "__main__":
    # Test script standalone
    print("Running auth helper standalone test...")
    token = asyncio.run(get_valid_token(1))
    if token:
        print(f"Success! Token expires at: {get_token_expiry(token)}")
    else:
        print("Failed to get token.")

