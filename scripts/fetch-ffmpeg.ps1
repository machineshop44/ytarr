# Downloads the pinned portable ffmpeg build into tools/ffmpeg (inside the ytarr folder).
# Does not require a global PATH install.
# The zip is rejected unless its SHA-256 matches the pin in this script
# (same pin as backend/app/services/ytdlp_update.py).

$ErrorActionPreference = "Stop"
$repo = Split-Path -Parent $PSScriptRoot
$dest = Join-Path $repo "tools\ffmpeg"
New-Item -ItemType Directory -Force -Path $dest | Out-Null

# Month-end BtbN build. Daily "latest" URLs rotate and cannot be pinned.
$releaseTag = "autobuild-2026-11-30-12-45"
$asset = "ffmpeg-N-129410-g7deb6639f9-win64-gpl-shared.zip"
$expectedSha256 = "0cad1b18be7c4b2f33bca6f64d2218259a04758fce08b0f7ca590b128176000e"
$zipUrl = "https://github.com/BtbN/FFmpeg-Builds/releases/download/$releaseTag/$asset"

$tmp = Join-Path $env:TEMP ("ytarr-ffmpeg-" + [guid]::NewGuid().ToString("n"))
New-Item -ItemType Directory -Force -Path $tmp | Out-Null
$zip = Join-Path $tmp "ffmpeg.zip"

Write-Host "Downloading pinned ffmpeg $releaseTag…"
Invoke-WebRequest -Uri $zipUrl -OutFile $zip -UseBasicParsing
$actual = (Get-FileHash -LiteralPath $zip -Algorithm SHA256).Hash.ToLowerInvariant()
if ($actual -ne $expectedSha256) {
  Remove-Item -LiteralPath $tmp -Recurse -Force -ErrorAction SilentlyContinue
  throw "ffmpeg download failed SHA-256 verification (got $actual)"
}
Write-Host "Checksum OK. Extracting…"
Expand-Archive -Path $zip -DestinationPath $tmp -Force

$ffmpeg = Get-ChildItem -Path $tmp -Recurse -Filter "ffmpeg.exe" | Select-Object -First 1
if (-not $ffmpeg) { throw "ffmpeg.exe not found in archive" }
$binDir = $ffmpeg.Directory.FullName

$prev = Join-Path $repo "tools\ffmpeg.prev"
if (Test-Path $dest) {
  if (Test-Path $prev) { Remove-Item -LiteralPath $prev -Recurse -Force }
  Rename-Item -LiteralPath $dest -NewName "ffmpeg.prev"
}
New-Item -ItemType Directory -Force -Path $dest | Out-Null

foreach ($name in @("ffmpeg.exe", "ffprobe.exe")) {
  $src = Join-Path $binDir $name
  if (Test-Path $src) {
    Copy-Item -LiteralPath $src -Destination (Join-Path $dest $name) -Force
    Write-Host "Installed $name"
  }
}
Get-ChildItem -LiteralPath $binDir -Filter "*.dll" | ForEach-Object {
  Copy-Item -LiteralPath $_.FullName -Destination (Join-Path $dest $_.Name) -Force
  Write-Host "Installed $($_.Name)"
}

Remove-Item -LiteralPath $tmp -Recurse -Force -ErrorAction SilentlyContinue
Write-Host "Done. ffmpeg is at: $dest"
Write-Host "Previous build kept at: $prev"
Write-Host "Leave Settings ffmpeg path empty, or set: tools/ffmpeg/ffmpeg.exe"
