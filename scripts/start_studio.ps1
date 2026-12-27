<#
.SYNOPSIS
  Starts Zekrom Studio (FastAPI serving pre-built frontend/dist, supervising ComfyUI on demand).
  Binds strictly to 127.0.0.1 (IPv4) and generates a per-session security token.
#>
param(
  [int]$Port = 8000,
  [switch]$NoComfyAutoStart
)

$ErrorActionPreference = "Stop"
$RepoRoot = (Resolve-Path (Join-Path $PSScriptRoot "..")).Path
$BackendPython = Join-Path $RepoRoot "backend\.venv\Scripts\python.exe"
$DistDir = Join-Path $RepoRoot "frontend\dist"

if (-not (Test-Path $BackendPython)) {
  throw "backend\.venv not found. Run scripts\setup_comfyui.ps1 first."
}
if (-not (Test-Path (Join-Path $DistDir "index.html"))) {
  Write-Warning "frontend\dist not built yet. Building with pnpm..."
  pnpm --dir (Join-Path $RepoRoot "frontend") build
  if ($LASTEXITCODE -ne 0) {
    throw "Frontend build failed (exit $LASTEXITCODE)."
  }
}

# Check port 8000 availability
$Busy = Get-NetTCPConnection -LocalAddress "127.0.0.1" -LocalPort $Port -State Listen -ErrorAction SilentlyContinue
if ($Busy) {
  throw "Port $Port on 127.0.0.1 is already in use (PID $($Busy[0].OwningProcess)). Stop it before launching."
}
$ComfyBusy = Get-NetTCPConnection -LocalAddress "127.0.0.1" -LocalPort 8188 -State Listen -ErrorAction SilentlyContinue
if ($ComfyBusy -and -not $NoComfyAutoStart) {
  Write-Warning "ComfyUI port 8188 is already listening (PID $($ComfyBusy[0].OwningProcess)); Zekrom will reuse it."
}

# Generate per-session token (32 bytes hex)
$Bytes = New-Object byte[] 32
[System.Security.Cryptography.RandomNumberGenerator]::Create().GetBytes($Bytes)
$Token = ([System.BitConverter]::ToString($Bytes) -replace '-', '').ToLower()
$env:ZEKROM_SESSION_TOKEN = $Token
$env:ZEKROM_PORT = "$Port"
$env:ZEKROM_AUTOSTART_COMFY = if ($NoComfyAutoStart) { "0" } else { "1" }
$env:OLLAMA_HOST = "127.0.0.1:11434"

# Soft check Ollama
try {
  $null = Invoke-RestMethod -Uri "http://127.0.0.1:11434/api/tags" -TimeoutSec 2
  Write-Host "[OK] Ollama reachable at http://127.0.0.1:11434" -ForegroundColor Green
} catch {
  Write-Warning "Ollama not responding at 127.0.0.1:11434. Start Ollama before running LLM/VLM steps."
}

Write-Host ""
Write-Host "Starting Zekrom Studio on http://127.0.0.1:$Port" -ForegroundColor Cyan
Write-Host "Session cookie is set automatically when opening http://127.0.0.1:$Port/" -ForegroundColor DarkGray
Write-Host "Press Ctrl+C to stop cleanly (all child ComfyUI/FFmpeg trees are reaped)." -ForegroundColor DarkGray

$Proc = Start-Process -FilePath "$BackendPython" `
  -ArgumentList @("-m", "uvicorn", "app.main:app", "--host", "127.0.0.1", "--port", "$Port", "--workers", "1") `
  -WorkingDirectory (Join-Path $RepoRoot "backend") `
  -NoNewWindow -PassThru

try {
  Wait-Process -Id $Proc.Id
} finally {
  if ($Proc -and -not $Proc.HasExited) {
    Write-Host "Stopping Zekrom process tree (PID $($Proc.Id))..." -ForegroundColor Yellow
    taskkill /PID $Proc.Id /T /F 2>$null | Out-Null
  }
}
