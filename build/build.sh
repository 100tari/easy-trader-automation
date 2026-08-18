#!/usr/bin/env bash
set -euo pipefail

cd "$(dirname "$0")/.."

uv sync --group build

PLAYWRIGHT_BROWSERS_PATH=0 uv run playwright install chromium

uv run pyinstaller build/app.spec --workpath .pyinstaller-work --distpath dist --noconfirm
