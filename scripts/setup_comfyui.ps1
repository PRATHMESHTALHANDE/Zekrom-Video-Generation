<#
.SYNOPSIS
  Guided local setup for Zekrom Studio on Windows 11 (RTX 3050 4GB VRAM, CUDA 12.6).
  Creates an isolated ComfyUI install under vendor\ComfyUI with pinned git SHAs
  and PyTorch cu126 (Driver 561.17 compatible — never cu128).
#>
param(
  [switch]$RespectLock,
  [switch]$SkipBackendVenv,
  [switch]$SkipComfyUI
)

$ErrorActionPreference = "Stop"
$RepoRoot = (Resolve-Path (Join-Path $PSScriptRoot "..")).Path
$VendorDir = Join-Path $RepoRoot "vendor"
$ComfyDir = Join-Path $VendorDir "ComfyUI"
$LockPath = Join-Path $PSScriptRoot "versions.lock.json"

Write-Host "=== Zekrom Studio Setup ===" -ForegroundColor Cyan
Write-Host "Repo Root: $RepoRoot"

# 1. Check Windows LongPathsEnabled
$lp = (Get-ItemProperty -Path "HKLM:\SYSTEM\CurrentControlSet\Control\FileSystem" -Name LongPathsEnabled -ErrorAction SilentlyContinue).LongPathsEnabled
if ($lp -ne 1) {
  Write-Warning "Windows LongPathsEnabled is not 1. Enable it if git/pip hits MAX_PATH errors."
} else {
  Write-Host "[OK] Windows LongPathsEnabled = 1" -ForegroundColor Green
}

function Assert-LastExit {
  param([string]$Label)
  if ($LASTEXITCODE -ne 0) {
    throw "$Label failed with exit code $LASTEXITCODE."
  }
}

# 1b. Check Python version (3.11 - 3.13)
$PyVer = (python -c "import sys; print(f'{sys.version_info.major}.{sys.version_info.minor}')").Trim()
Assert-LastExit "Python version check"
if ($PyVer -notin @("3.11", "3.12", "3.13")) {
  throw "Python 3.11, 3.12, or 3.13 is required; detected $PyVer."
}
Write-Host "[OK] Python $PyVer" -ForegroundColor Green

# 2. Backend isolated venv
if (-not $SkipBackendVenv) {
  $BackendDir = Join-Path $RepoRoot "backend"
  $BackendVenv = Join-Path $BackendDir ".venv"
  if (-not (Test-Path "$BackendVenv\Scripts\python.exe")) {
    Write-Host "Creating backend venv at $BackendVenv ..." -ForegroundColor Yellow
    python -m venv "$BackendVenv"
    Assert-LastExit "Creating backend venv"
  }
  Write-Host "Installing backend dependencies..." -ForegroundColor Yellow
  & "$BackendVenv\Scripts\python.exe" -m pip install --upgrade pip
  Assert-LastExit "Backend pip upgrade"
  & "$BackendVenv\Scripts\python.exe" -m pip install -e "${BackendDir}[dev]"
  Assert-LastExit "Backend editable install"
  Write-Host "[OK] Backend venv ready." -ForegroundColor Green
}

# 3. ComfyUI isolated venv & pinned repos
if (-not $SkipComfyUI) {
  if (-not (Test-Path $VendorDir)) { New-Item -ItemType Directory -Path $VendorDir | Out-Null }
  $Lock = Get-Content $LockPath -Raw | ConvertFrom-Json

  if (-not (Test-Path $ComfyDir)) {
    Write-Host "Cloning ComfyUI..." -ForegroundColor Yellow
    git clone "$($Lock.repos.ComfyUI.url)" "$ComfyDir"
    Assert-LastExit "Clone ComfyUI"
  }
  if ($RespectLock -and $Lock.repos.ComfyUI.commit) {
    git -C "$ComfyDir" checkout "$($Lock.repos.ComfyUI.commit)"
    Assert-LastExit "Checkout ComfyUI commit"
  }
  $ComfySha = (git -C "$ComfyDir" rev-parse HEAD).Trim()
  Assert-LastExit "Read ComfyUI SHA"
  $Lock.repos.ComfyUI.commit = $ComfySha

  $ComfyVenv = Join-Path $ComfyDir ".venv"
  if (-not (Test-Path "$ComfyVenv\Scripts\python.exe")) {
    Write-Host "Creating isolated ComfyUI venv..." -ForegroundColor Yellow
    python -m venv "$ComfyVenv"
    Assert-LastExit "Creating ComfyUI venv"
  }

  Write-Host "Installing PyTorch cu126 (Driver 561.17 compatible; avoiding cu128)..." -ForegroundColor Yellow
  & "$ComfyVenv\Scripts\python.exe" -m pip install --upgrade pip
  Assert-LastExit "ComfyUI pip upgrade"
  & "$ComfyVenv\Scripts\python.exe" -m pip install torch torchvision torchaudio --index-url "$($Lock.cuda_wheel_index)"
  Assert-LastExit "Install PyTorch cu126"
  & "$ComfyVenv\Scripts\python.exe" -m pip install -r (Join-Path $ComfyDir "requirements.txt")
  Assert-LastExit "Install ComfyUI requirements"

  foreach ($NodeKey in @("ComfyUI-AnimateDiff-Evolved", "ComfyUI-VideoHelperSuite")) {
    $Entry = $Lock.repos.$NodeKey
    $Target = Join-Path $ComfyDir $Entry.target_dir
    if (-not (Test-Path $Target)) {
      Write-Host "Cloning $NodeKey..." -ForegroundColor Yellow
      git clone "$($Entry.url)" "$Target"
      Assert-LastExit "Clone $NodeKey"
    }
    if ($RespectLock -and $Entry.commit) {
      git -C "$Target" checkout "$($Entry.commit)"
      Assert-LastExit "Checkout $NodeKey commit"
    }
    $NodeSha = (git -C "$Target" rev-parse HEAD).Trim()
    Assert-LastExit "Read $NodeKey SHA"
    $Entry.commit = $NodeSha
    $Req = Join-Path $Target "requirements.txt"
    if (Test-Path $Req) {
      & "$ComfyVenv\Scripts\python.exe" -m pip install -r "$Req"
      Assert-LastExit "Install $NodeKey requirements"
    }
  }

  # Save locked SHAs WITHOUT UTF-8 BOM (PowerShell 5.1 safe)
  $Utf8NoBom = New-Object System.Text.UTF8Encoding($false)
  [System.IO.File]::WriteAllText($LockPath, ($Lock | ConvertTo-Json -Depth 10), $Utf8NoBom)
  Write-Host "[OK] ComfyUI & pinned custom nodes ready. Commit SHAs saved to versions.lock.json." -ForegroundColor Green
}

# 4. Ensure runtime directories
foreach ($d in @("data\uploads","data\outputs","data\projects","data\comfy_in","data\comfy_out","data\comfy_tmp","vendor\ComfyUI\models\animatediff_models")) {
  $Full = Join-Path $RepoRoot $d
  if (-not (Test-Path $Full)) { New-Item -ItemType Directory -Path $Full -Force | Out-Null }
}

Write-Host ""
Write-Host "Next steps:" -ForegroundColor Cyan
Write-Host "  1. Download v1 safetensors models:  powershell -ExecutionPolicy Bypass -File .\scripts\download_models.ps1 -DefaultsOnly"
Write-Host "  2. Pull uncensored Ollama model:    ollama pull huihui_ai/qwen3-abliterated:4b"
Write-Host "  3. Build UI (first time):           pnpm --dir frontend install; pnpm --dir frontend build"
Write-Host "  4. Launch Zekrom Studio:            powershell -ExecutionPolicy Bypass -File .\scripts\start_studio.ps1"
Write-Host ""
Write-Host "Tip: Optionally exclude '$RepoRoot\vendor' and '$RepoRoot\data' in Windows Defender to avoid multi-GB load stalls." -ForegroundColor DarkGray
