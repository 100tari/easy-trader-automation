$ErrorActionPreference = "Stop"
$PSNativeCommandUseErrorActionPreference = $true

Set-Location (Join-Path $PSScriptRoot "..")

uv sync --group build

$env:PLAYWRIGHT_BROWSERS_PATH = "0"
uv run playwright install chromium

uv run pyinstaller build/app.spec --workpath .pyinstaller-work --distpath dist --noconfirm
