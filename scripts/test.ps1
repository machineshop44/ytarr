# Run ytarr's checks: backend tests, frontend type check, and optionally a dependency audit.
#
# Usage (from repo root):
#   powershell -ExecutionPolicy Bypass -File scripts\test.ps1
#   powershell -ExecutionPolicy Bypass -File scripts\test.ps1 -Audit

param([switch]$Audit)

$ErrorActionPreference = "Stop"
$Root = Split-Path -Parent $PSScriptRoot
$Py = "$env:LOCALAPPDATA\Programs\Python\Python312\python.exe"
if (-not (Test-Path $Py)) { $Py = (py -3.12 -c "import sys; print(sys.executable)").Trim() }

Push-Location (Join-Path $Root "backend")
try {
  & $Py -m pytest tests -q -p no:cacheprovider --disable-warnings
  if ($LASTEXITCODE -ne 0) { throw "Backend tests failed" }
} finally { Pop-Location }

Push-Location (Join-Path $Root "frontend")
try {
  npx tsc -p tsconfig.app.json --noEmit
  if ($LASTEXITCODE -ne 0) { throw "Frontend type check failed" }
  if ($Audit) {
    npm audit --omit=dev
    if ($LASTEXITCODE -ne 0) { throw "npm audit reported problems" }
  }
} finally { Pop-Location }

if ($Audit) {
  & $Py -m pip_audit -r (Join-Path $Root "backend\requirements.txt")
  if ($LASTEXITCODE -ne 0) { throw "pip-audit reported problems (install with: py -3.12 -m pip install pip-audit)" }
}

Write-Host "All checks passed."
