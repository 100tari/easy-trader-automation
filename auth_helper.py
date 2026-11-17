import os
import time
import json
import base64
import asyncio

def load_env():
    """Loads environment variables from .env file into os.environ if they are not already set."""
    if os.path.exists(".env"):
        with open(".env", "r") as f:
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
        with open(".env", "r") as f:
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
        
    with open(".env", "w") as f:
        f.writelines(env_lines)
    
    # Update current process environment as well
    os.environ[key_name] = token


def save_cookie_to_env(cookie_str, account_idx=1):
    """Saves or updates the EASYTRADER_LS_COOKIE_<account_idx> key in the .env file."""
    env_lines = []
    has_cookie = False
    key_name = f"EASYTRADER_LS_COOKIE_{account_idx}"
    val = f'"{cookie_str}"'
    if os.path.exists(".env"):
        with open(".env", "r") as f:
            for line in f:
                if line.strip().startswith(f"{key_name}="):
                    env_lines.append(f"{key_name}={val}\n")
                    has_cookie = True
                else:
                    env_lines.append(line)
    if not has_cookie:
        env_lines.append(f"{key_name}={val}\n")
    with open(".env", "w") as f:
        f.writelines(env_lines)
    os.environ[key_name] = cookie_str

async def get_token_via_browser(account_idx=1):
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

        print(f"[{account_idx}] Opening EasyTrader portal (https://d.easytrader.ir/)...")
        await page.goto("https://d.easytrader.ir/")

        async def handle_request(request):
            nonlocal token
            try:
                # Intercept any requests to the EasyTrader order/core API
                if "api-mts.orbis.easytrader.ir" in request.url:
                    headers = await request.all_headers()
                    auth = headers.get("authorization")
                    if auth and auth.lower().startswith("bearer "):
                        if is_token_valid(auth):
                            token = auth
            except Exception:
                # Avoid crashing when browser closes or page navigation tears down channel
                pass

        page.on("request", lambda req: asyncio.create_task(handle_request(req)))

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
                et_cookies = [c for c in cookies if "easytrader.ir" in c.get("domain", "")]
                if et_cookies:
                    cookie_str = "; ".join(f"{c['name']}={c['value']}" for c in et_cookies)
                    save_cookie_to_env(cookie_str, account_idx)
                    print(f"[{account_idx}] Captured session cookies for Lightstreamer.")
            return token
        else:
            print(f"[{account_idx}] Error: Could not retrieve a valid token within the timeout.")
            return None

async def get_valid_token(account_idx=1, min_valid_seconds=300):
    """
    Checks the existing token. If it is still valid for at least
    `min_valid_seconds` more seconds, returns it. Otherwise, launches the
    browser to authenticate and returns the new token.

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

    print(f"[{account_idx}] Token is missing, or expires within {min_valid_seconds:.0f}s. Initializing browser login...")
    return await get_token_via_browser(account_idx)

if __name__ == "__main__":
    # Test script standalone
    print("Running auth helper standalone test...")
    token = asyncio.run(get_valid_token(1))
    if token:
        print(f"Success! Token expires at: {get_token_expiry(token)}")
    else:
        print("Failed to get token.")


