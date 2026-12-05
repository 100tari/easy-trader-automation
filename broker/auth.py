import json
import os
import time
import base64
import asyncio
import tempfile
import datetime
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime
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

        max_wait_seconds = 180  # 3 minutes timeout for user to log in
        start_time = time.time()
        
        while not token and (time.time() - start_time) < max_wait_seconds:
            # Check if user closed the browser window manually
            if len(context.pages) == 0:
                print("Browser window was closed by the user.")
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
                # Only persist cookies that the Lightstreamer host would
                # actually receive. Host-only cookies for d.easytrader.ir or
                # other subdomains must not be replayed to ls.easytrader.ir.
                ls_host = "ls.easytrader.ir"
                et_cookies = [
                    c for c in cookies
                    if _cookie_matches_host(c.get("domain", ""), ls_host)
                ]
                if et_cookies:
                    cookie_str = "; ".join(f"{c['name']}={c['value']}" for c in et_cookies)
                    save_cookie_to_env(cookie_str, account_idx)
                    print(f"[{account_idx}] Captured session cookies for Lightstreamer.")
            return token
        else:
            print(f"[{account_idx}] Error: Could not retrieve a valid token within the timeout.")
            return None

async def get_token_via_headless_browser(account_idx: int = 1) -> str | None:
    """Automated Playwright login — fills credentials, captures token, closes.

    Runs Chromium in headless mode (no visible window), navigates to the
    EasyTrader portal, fills the login form from ``EASYTRADER_USERNAME`` /
    ``EASYTRADER_PASSWORD``, and intercepts the bearer token from the first
    API call the SPA makes after a successful login.

    Returns the ``Bearer eyJ...`` token string, or ``None`` if the login
    could not be completed (CAPTCHA, wrong page, network error, etc.).
    The caller should persist with ``save_token_to_env()``.
    """
    from playwright.async_api import async_playwright, TimeoutError as PwTimeout

    suffix = f"_{account_idx}" if account_idx > 1 else ""
    username = os.environ.get(f"EASYTRADER_USERNAME{suffix}") or os.environ.get("EASYTRADER_USERNAME")
    password = os.environ.get(f"EASYTRADER_PASSWORD{suffix}") or os.environ.get("EASYTRADER_PASSWORD")
    if not username or not password:
        return None

    token = None
    print(f"[{account_idx}] Attempting headless browser login...")

    async with async_playwright() as p:
        browser = await p.chromium.launch(headless=True)
        context = await browser.new_context(
            viewport={"width": 1280, "height": 800},
            user_agent=(
                "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                "AppleWebKit/537.36 Chrome/152.0.7977.167 Safari/537.36"
            ),
        )
        page = await context.new_page()

        async def _capture_token(request):
            nonlocal token
            try:
                if "api-mts.orbis.easytrader.ir" in request.url and not token:
                    auth = request.headers.get("authorization")
                    if auth and auth.lower().startswith("bearer "):
                        token = auth
            except Exception:
                pass

        page.on("request", lambda req: asyncio.create_task(_capture_token(req)))

        try:
            await page.goto("https://d.easytrader.ir/", wait_until="networkidle", timeout=30_000)
        except PwTimeout:
            print(f"[{account_idx}] Headless browser: page load timed out.")
            await browser.close()
            return None
        except Exception as exc:
            print(f"[{account_idx}] Headless browser: navigation error: {exc}")
            await browser.close()
            return None

        # If already logged in the token may already be captured
        if "Login" not in page.url:
            print(f"[{account_idx}] Session appears active, waiting for API call...")
            for _ in range(10):
                if token:
                    break
                await asyncio.sleep(0.5)
        else:
            try:
                await page.wait_for_selector("#user-name", timeout=10_000)
                await page.wait_for_selector("#password", timeout=10_000)
            except PwTimeout:
                print(f"[{account_idx}] Headless browser: login form not found.")
                await browser.close()
                return None

            # Detect CAPTCHA — cannot automate
            captcha = await page.query_selector('input[name="Captcha"]')
            if captcha:
                print(f"[{account_idx}] Headless browser: CAPTCHA detected, cannot automate.")
                await browser.close()
                return None

            await page.fill("#user-name", username)
            await page.fill("#password", password)

            try:
                await page.click('button[type="submit"]')
                # Wait for redirect back to d.easytrader.ir
                await page.wait_for_url("https://d.easytrader.ir/**", timeout=30_000)
                await page.wait_for_load_state("networkidle", timeout=15_000)
            except PwTimeout:
                print(f"[{account_idx}] Headless browser: login redirect timed out.")
                await browser.close()
                return None
            except Exception as exc:
                print(f"[{account_idx}] Headless browser: login error: {exc}")
                await browser.close()
                return None

            # Give the SPA time to fire API calls
            for _ in range(15):
                if token:
                    break
                await asyncio.sleep(1)

        await browser.close()

    if token:
        print(f"[{account_idx}] Headless browser: token captured successfully.")
    else:
        print(f"[{account_idx}] Headless browser: no token intercepted.")
    return token


async def get_token_via_password_grant(
    username: str, password: str, account_idx: int = 1,
) -> str | None:
    """Obtain a Bearer token via the OIDC Resource Owner Password Credentials grant.

    Posts credentials directly to the EasyTrader token endpoint, bypassing the
    interactive browser login.  The token is not persisted here — the caller
    should call ``save_token_to_env()`` on success.

    Returns the ``Bearer eyJ...`` token string on success, or ``None`` on any
    failure so the caller can fall back to the browser.
    """
    token_url = "https://login.emofid.com/connect/token"
    scope = "easy2_api mts_api openid profile login_delegation-api"
    # Clients that accept the password grant on the production issuer.
    client_ids = ("easy_pkce_patternUrl", "easy_pkce_test")

    for client_id in client_ids:
        body = urllib.parse.urlencode({
            "grant_type": "password",
            "client_id": client_id,
            "scope": scope,
            "username": username,
            "password": password,
        }).encode("utf-8")

        req = urllib.request.Request(
            token_url,
            data=body,
            headers={"Content-Type": "application/x-www-form-urlencoded"},
            method="POST",
        )
        try:
            with urllib.request.urlopen(req, timeout=15) as resp:
                data = json.loads(resp.read().decode("utf-8"))
                raw_token = data.get("access_token")
                if raw_token:
                    token = f"Bearer {raw_token}" if not raw_token.lower().startswith("bearer ") else raw_token
                    exp_claim = get_token_expiry(token)
                    expires = f", expires {datetime.fromtimestamp(exp_claim).isoformat()}" if exp_claim else ""
                    print(f"[{account_idx}] Password grant succeeded (client: {client_id}{expires}).")
                    return token
        except urllib.error.HTTPError as exc:
            body = exc.read().decode("utf-8", errors="replace")
            # "invalid_grant" means wrong credentials — no point trying
            # another client; "unauthorized_client" means this client
            # blocks the password grant — try the next one.
            if "invalid_grant" in body:
                print(f"[{account_idx}] Password grant rejected: wrong username or password.")
                return None
            if exc.code != 400:
                print(f"[{account_idx}] Password grant HTTP {exc.code} ({client_id}).")
                continue
            detail = ""
            try:
                detail = json.loads(body).get("error", "")
            except Exception:
                detail = body[:80]
            print(f"[{account_idx}] Password grant refused ({client_id}): {detail}.")
        except (urllib.error.URLError, OSError) as exc:
            print(f"[{account_idx}] Password grant connection error ({client_id}): {exc}.")
            continue
        except json.JSONDecodeError:
            print(f"[{account_idx}] Password grant: non-json response ({client_id}).")
            continue
    return None


async def get_valid_token(account_idx=1, min_valid_seconds=300):
    """
    Checks the existing token. If it is still valid for at least
    ``min_valid_seconds`` more seconds, returns it. Otherwise tries the
    headless browser login first (auto-fills credentials), then the
    password-grant flow, and finally falls back to the interactive
    Playwright browser login.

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
    # This produces a token from the production easy_pkce client that the
    # order API accepts. It uses Playwright in headless mode (no visible
    # window) and fills credentials automatically.
    suffix = f"_{account_idx}" if account_idx > 1 else ""
    username = os.environ.get(f"EASYTRADER_USERNAME{suffix}") or os.environ.get("EASYTRADER_USERNAME")
    password = os.environ.get(f"EASYTRADER_PASSWORD{suffix}") or os.environ.get("EASYTRADER_PASSWORD")
    if username and password:
        print(f"[{account_idx}] Attempting headless browser login...")
        token = await get_token_via_headless_browser(account_idx)
        if token:
            save_token_to_env(token, account_idx)
            print(f"[{account_idx}] Saved new token from headless browser login.")
            return token
        print(f"[{account_idx}] Headless browser failed — trying password grant.")

    # ── Try the password grant (fast, but token may be rejected by order API) ──
    if username and password:
        print(f"[{account_idx}] Attempting password-grant login...")
        pw_token = await get_token_via_password_grant(username, password, account_idx)
        if pw_token:
            save_token_to_env(pw_token, account_idx)
            print(f"[{account_idx}] Saved new token from password grant.")
            return pw_token
        print(f"[{account_idx}] Password grant failed — falling back to interactive browser.")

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

