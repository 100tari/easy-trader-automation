# Plan 001: Remove hardcoded bearer token and account PII from source

> **Executor instructions**: Follow this plan step by step. Run every
> verification command and confirm the expected result before moving to the
> next step. If anything in the "STOP conditions" section occurs, stop and
> report — do not improvise. When done, update the status row for this plan
> in `plans/README.md`.
>
> **Drift check (run first)**: this repo has no git history yet (`git
> rev-parse HEAD` fails as of this writing — not a git repository). Instead
> of a commit diff, open `4-concurrent-test.py` and confirm line 22 still
> contains a literal `"authorization": "Bearer ..."` string in the `HEADERS`
> dict. If it does not (e.g. someone already externalized it), STOP — the
> finding this plan addresses may already be fixed; report back instead of
> re-doing work.

## Status

- **Priority**: P1
- **Effort**: S
- **Risk**: LOW
- **Depends on**: none
- **Category**: security
- **Planned at**: no VCS yet (working tree as of 2026-07-28); repo is not a git repository

## Why this matters

`4-concurrent-test.py` hardcodes a live OAuth/OIDC bearer JWT in the module-level
`HEADERS` dict (line 22). This token grants real order-placement authority on a
live brokerage account. JWTs are base64-encoded, not encrypted — the payload
segment decodes in plaintext and (in this token) carries account-holder PII
(name, national ID, phone, email) alongside the trading scopes. Anyone who
reads this file — via a backup, a screen share, a paste into a chat/support
ticket, or a future `git add .` — gets both a working trading credential and
PII for the account holder.

This repo is not currently under git version control, which means the token
is *not yet* in any commit history — but the plaintext file itself is already
the exposure surface, and the very first `git init && git add .` would stage
it permanently. Fixing this now, before version control exists, is the
cheapest point in the project's life to do it.

**This plan only covers the code/config fix — token rotation is a separate,
manual, human-only action (see "Manual action required" below); the executor
cannot perform it.**

## Current state

- `4-concurrent-test.py` — single-file script; the only file with a token.
  - Lines 21-34: `HEADERS` dict, literal `authorization: Bearer <token>` on
    line 22, plus static UA/referer/accept headers (lines 23-27) and a block
    of commented-out optional headers (lines 29-33).
  - Line 19: `URL = "https://api-mts.orbis.easytrader.ir/core/api/v2/order"`
  - Line 131: `session.post(URL, json=payload, headers=HEADERS)` — the only
    call site that consumes `HEADERS`.
- `clock_test.py` — separate script, same `URL` constant, but sends no
  `HEADERS` / no token at all. Not affected by this finding; leave it alone.
- No `.gitignore` exists at the repo root today (only `.remember/.gitignore`,
  unrelated).
- No `requirements.txt` / `pyproject.toml` / README exists. Not this plan's
  problem to fix (see plan candidate DX-01 if selected separately) — just
  don't assume a package manager is available.

## Commands you will need

| Purpose | Command | Expected on success |
|---|---|---|
| Syntax check | `python3 -m py_compile 4-concurrent-test.py` | exit 0, no output |
| Confirm token removed from source | `grep -n '"authorization"' 4-concurrent-test.py` | line shows a variable/expression, not a literal `Bearer ey...` string |
| Confirm no bare secret left | `grep -rn "Bearer ey" .` (repo root) | no matches |
| Confirm missing-token behavior | `EASYTRADER_BEARER_TOKEN= python3 -c "import runpy,sys; sys.argv=['x']; runpy.run_path('4-concurrent-test.py', run_name='__not_main__')"` | imports without executing `main()` (guarded by `if __name__ == "__main__"`), so this just checks the module loads; a real missing-token check happens at run time when `main()` executes (Step 3) |

There is no test suite or linter configured in this repo — these are the only
verification gates available.

## Scope

**In scope** (the only files you should modify/create):
- `4-concurrent-test.py` (edit `HEADERS` construction only)
- `.gitignore` (create, repo root)
- `.env.example` (create, repo root)

**Out of scope** (do NOT touch, even though they look related):
- `clock_test.py` — has no token, nothing to fix.
- `URL` duplication between the two scripts — real but unrelated tech-debt,
  not a security issue; leave for a separate plan.
- Anything about the trading logic, pacing, or order payload contents.
- Do not attempt to call the broker's API, revoke endpoints, or log in
  anywhere — see "Manual action required" below.
- Do not run `git init` / `git add` / any git command — this repo is
  intentionally not under version control yet; that's outside this plan.

## Steps

### Step 1: Add `.gitignore` and `.env.example` at repo root

Create `.gitignore` (repo root) with at least:

```
.env
__pycache__/
*.pyc
```

Create `.env.example` (repo root) documenting the one required variable,
without a real value:

```
# Copy to .env (untracked) or export directly in your shell.
# Value = the "authorization" header (including the "Bearer " prefix) from
# a logged-in browser DevTools request to api-mts.orbis.easytrader.ir.
EASYTRADER_BEARER_TOKEN=
```

**Verify**: `test -f .gitignore && test -f .env.example && echo OK` → `OK`

### Step 2: Read the token from the environment instead of hardcoding it

In `4-concurrent-test.py`, replace the hardcoded `"authorization"` entry in
`HEADERS` (currently line 22) so the token is read from an environment
variable at import/run time, and the script fails loudly with a clear
message if it's missing — do not let it silently send an empty/invalid
`authorization` header.

Target shape (adapt to fit the existing dict style, don't restructure the
rest of `HEADERS`):

```python
import os
...

BEARER_TOKEN = os.environ.get("EASYTRADER_BEARER_TOKEN")
if not BEARER_TOKEN:
    raise SystemExit(
        "EASYTRADER_BEARER_TOKEN is not set. Copy .env.example to .env, "
        "fill in the token, and export it (e.g. `export $(cat .env | xargs)`) "
        "before running this script."
    )

HEADERS = {
    "authorization": f"Bearer {BEARER_TOKEN}" if not BEARER_TOKEN.lower().startswith("bearer ") else BEARER_TOKEN,
    "content-type": "application/json",
    ...  # keep all other existing header entries unchanged
}
```

Keep this simple — do not add a `python-dotenv` dependency or a config
module for a two-script repo; reading `os.environ` directly is sufficient
and keeps the change to one file.

**Verify**:
- `grep -n "Bearer ey" 4-concurrent-test.py` → no matches
- `python3 -m py_compile 4-concurrent-test.py` → exit 0
- Running `python3 4-concurrent-test.py` with `EASYTRADER_BEARER_TOKEN`
  unset → exits immediately with the `SystemExit` message above, before any
  network call or the clock-check print

### Step 3: Update the module docstring

Add one line to the docstring at the top of `4-concurrent-test.py` noting
the token now comes from `EASYTRADER_BEARER_TOKEN` (env var) — see
`.env.example` for setup. Keep it to one line; don't rewrite the docstring.

**Verify**: `head -10 4-concurrent-test.py` shows the added line.

## Test plan

No test framework exists in this repo and adding one is out of scope for a
security fix on a two-file script. Verification is the manual/grep checks
above, plus one manual smoke test the executor should perform and report the
output of:

```
EASYTRADER_BEARER_TOKEN=dummy-value python3 -c "
import importlib.util
spec = importlib.util.spec_from_file_location('m', '4-concurrent-test.py')
m = importlib.util.module_from_spec(spec)
spec.loader.exec_module(m)
print(m.HEADERS['authorization'])
"
```
Expected output: `Bearer dummy-value` (proves the env var is wired into
`HEADERS` correctly) — with no real token anywhere in the command or output.

## Done criteria

Machine-checkable. ALL must hold:

- [ ] `grep -rn "Bearer ey" .` (repo root) returns no matches
- [ ] `.gitignore` exists and contains `.env`
- [ ] `.env.example` exists and contains no real token value
- [ ] `python3 -m py_compile 4-concurrent-test.py` exits 0
- [ ] Running the script with `EASYTRADER_BEARER_TOKEN` unset exits with a
      clear error before any network call
- [ ] `clock_test.py` is unmodified (`diff` shows no changes)
- [ ] `plans/README.md` status row for 001 updated

## STOP conditions

Stop and report back (do not improvise) if:

- Line 22 of `4-concurrent-test.py` no longer contains a literal `Bearer`
  token (see drift check above) — the finding may already be fixed.
- Fixing this seems to require touching `clock_test.py` or restructuring
  `HEADERS` beyond the `authorization` entry — it shouldn't; if it does,
  something about the "Current state" section above is wrong.
- You find any other file in the repo containing a literal `Bearer ey...`
  string — report the file/line, do not fix it as part of this plan without
  checking back in (scope may need to expand).

## Manual action required (cannot be automated — human only)

This is **not** an executor step, because it requires a live login to the
brokerage account:

- The token currently hardcoded at `4-concurrent-test.py:22` is a real,
  currently-valid OIDC access token (its own `iat`/`exp` claims show a
  12-hour validity window from issuance). Treat it as compromised the moment
  it sat in a plaintext file: **log out / rotate credentials on the
  `login.emofid.com` / `easytrader.ir` account** (or otherwise force
  invalidation of existing sessions) so this specific token stops working,
  independent of removing it from the file.
- After rotation, obtain a fresh token from the browser and put it only in
  the untracked `.env` (or export it in the shell) — never back in the
  source file.
- Going forward, treat this token like a password: it decodes to PII, and it
  can place real trades on the account.

## Maintenance notes

- If a second script ever needs the token, import it from wherever this
  plan lands it (env var read) rather than re-hardcoding — grep for
  `Bearer ey` in CI or pre-commit if this repo ever gets a CI setup.
- `clock_test.py` shares the same `URL` constant but never needed a token
  (it only does HEAD/GET). If it's later changed to hit an authenticated
  endpoint, it should read `EASYTRADER_BEARER_TOKEN` the same way, not
  duplicate a new hardcoded value.
- This access token type appears short-lived (~12h from `iat` to `exp`).
  Any future automation that runs unattended across that window will need a
  refresh-token flow — out of scope here, flag it if it comes up.
