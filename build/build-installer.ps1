$ErrorActionPreference = "Stop"
$PSNativeCommandUseErrorActionPreference = $true

Set-Location (Join-Path $PSScriptRoot "..")

$exePath = Join-Path "dist" "easytrader-race-to-open.exe"
if (-not (Test-Path $exePath)) {
    & (Join-Path $PSScriptRoot "build.ps1")
}

# Read version from pyproject.toml so installer metadata stays in sync.
$version = "0.1.0"
$pyproject = Get-Content "pyproject.toml" -Raw
if ($pyproject -match '(?m)^version\s*=\s*"([^"]+)"') {
    $version = $Matches[1]
}

# Locate Inno Setup compiler (preinstalled on GitHub Actions windows-latest).
$iscc = Get-Command "iscc.exe" -ErrorAction SilentlyContinue | Select-Object -ExpandProperty Source
if (-not $iscc) {
    $candidates = @(
        "${env:ProgramFiles(x86)}\Inno Setup 6\ISCC.exe",
        "$env:ProgramFiles\Inno Setup 6\ISCC.exe",
        "$env:ProgramFiles\Inno Setup 7\ISCC.exe",
        "${env:LOCALAPPDATA}\Programs\Inno Setup 6\ISCC.exe"
    )
    $iscc = $candidates | Where-Object { $_ -and (Test-Path $_) } | Select-Object -First 1
}

if (-not $iscc) {
    throw "Inno Setup compiler (ISCC.exe) not found. Install Inno Setup 6+ and retry."
}

& $iscc "/DMyAppVersion=$version" (Join-Path $PSScriptRoot "installer.iss")
if ($LASTEXITCODE -ne 0) {
    exit $LASTEXITCODE
}
