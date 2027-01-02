$ErrorActionPreference = "Stop"

$ScriptDir = Split-Path -Parent $MyInvocation.MyCommand.Path
$DesktopDir = Split-Path -Parent $ScriptDir
$DistDir = Join-Path $DesktopDir "sidecar\dist"
$WorkDir = Join-Path $DesktopDir "sidecar\build"
$TargetDir = Join-Path $DesktopDir "src-tauri\resources\sidecar\pinseal-sidecar"

Write-Host "[PinSeal Sidecar] Building with PyInstaller..."
python -m PyInstaller `
  --noconfirm `
  --clean `
  --distpath "$DistDir" `
  --workpath "$WorkDir" `
  (Join-Path $ScriptDir "pinseal_sidecar.spec")

if ($LASTEXITCODE -ne 0) {
  throw "PyInstaller failed with exit code $LASTEXITCODE"
}

$BuiltDir = Join-Path $DistDir "pinseal-sidecar"
if (-not (Test-Path (Join-Path $BuiltDir "pinseal-sidecar.exe"))) {
  throw "Expected sidecar executable missing at $BuiltDir\pinseal-sidecar.exe"
}

# P1-1: Strip direct_url.json metadata (prevents leaking local wheel/file paths).
$RemovedDirectUrls = 0
Get-ChildItem -Path $BuiltDir -Recurse -File -Filter "direct_url.json" -ErrorAction SilentlyContinue | ForEach-Object {
  Remove-Item -Force $_.FullName
  $RemovedDirectUrls++
}
Write-Host "[PinSeal Sidecar] Removed direct_url.json files: $RemovedDirectUrls"

# P1-1: Trim unused OpenCV ffmpeg video DLLs (not used by RapidOCR image processing).
$SavedBytes = 0
Get-ChildItem -Path $BuiltDir -Recurse -File -Filter "opencv_videoio_ffmpeg*.dll" -ErrorAction SilentlyContinue | ForEach-Object {
  $SavedBytes += $_.Length
  Remove-Item -Force $_.FullName
  Write-Host "[PinSeal Sidecar] Trimmed: $($_.Name) ($([math]::Round($_.Length/1MB,2)) MB)"
}

# P1-1: Trim numpy test directories and *_tests*.pyd / test binaries.
Get-ChildItem -Path $BuiltDir -Recurse -Directory -ErrorAction SilentlyContinue | Where-Object {
  $_.FullName -match "\\numpy\\.*\\tests$"
} | Sort-Object { $_.FullName.Length } -Descending | ForEach-Object {
  $dirBytes = (Get-ChildItem -Recurse -File $_.FullName -ErrorAction SilentlyContinue | Measure-Object -Property Length -Sum).Sum
  $SavedBytes += $dirBytes
  Remove-Item -Recurse -Force $_.FullName
}
Get-ChildItem -Path $BuiltDir -Recurse -File -Filter "*_tests*.pyd" -ErrorAction SilentlyContinue | ForEach-Object {
  $SavedBytes += $_.Length
  Remove-Item -Force $_.FullName
  Write-Host "[PinSeal Sidecar] Trimmed test pyd: $($_.Name) ($([math]::Round($_.Length/1KB,1)) KB)"
}
Get-ChildItem -Path $BuiltDir -Recurse -File -Filter "test_*.pyd" -ErrorAction SilentlyContinue | ForEach-Object {
  $SavedBytes += $_.Length
  Remove-Item -Force $_.FullName
}
Write-Host "[PinSeal Sidecar] Total trimmed size: $([math]::Round($SavedBytes/1MB,2)) MB"

Write-Host "[PinSeal Sidecar] Syncing to $TargetDir..."
if (Test-Path $TargetDir) {
  Remove-Item -Recurse -Force $TargetDir
}
New-Item -ItemType Directory -Force -Path (Split-Path -Parent $TargetDir) | Out-Null
Copy-Item -Recurse -Force $BuiltDir $TargetDir

$ExeInfo = Get-Item (Join-Path $TargetDir "pinseal-sidecar.exe")
$TotalMB = [math]::Round(((Get-ChildItem -Recurse -File $TargetDir | Measure-Object -Property Length -Sum).Sum)/1MB, 2)
Write-Host "[PinSeal Sidecar] Ready: $($ExeInfo.FullName) ($($ExeInfo.Length) bytes, dir total $TotalMB MB)"
