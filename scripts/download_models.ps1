<#
.SYNOPSIS
  Opt-in resumable downloader for Zekrom Studio models listed in scripts/models_manifest.json.
  Uses curl.exe -C - for resume, checks free disk space, and records/verifies SHA-256.
#>
param(
  [switch]$DefaultsOnly,
  [switch]$All,
  [string[]]$Ids = @(),
  [switch]$VerifyHash
)

$ErrorActionPreference = "Stop"
$RepoRoot = (Resolve-Path (Join-Path $PSScriptRoot "..")).Path
$ComfyDir = Join-Path $RepoRoot "vendor\ComfyUI"
$ManifestPath = Join-Path $PSScriptRoot "models_manifest.json"
$Manifest = Get-Content $ManifestPath -Raw | ConvertFrom-Json

# Read optional HF_TOKEN from .env (or environment) without ever printing its value
$HfToken = $env:HF_TOKEN
$EnvFile = Join-Path $RepoRoot ".env"
if (-not $HfToken -and (Test-Path $EnvFile)) {
  foreach ($line in Get-Content $EnvFile) {
    if ($line -match '^\s*HF_TOKEN\s*=\s*(.*)\s*$') {
      $val = $Matches[1].Trim()
      if (($val.StartsWith('"') -and $val.EndsWith('"')) -or ($val.StartsWith("'") -and $val.EndsWith("'"))) {
        $val = $val.Substring(1, $val.Length - 2)
      }
      if ($val) { $HfToken = $val }
      break
    }
  }
}
if ($HfToken) {
  Write-Host "[OK] HF_TOKEN loaded from environment/.env (value hidden)." -ForegroundColor Green
}

if (-not (Test-Path $ComfyDir)) {
  throw "vendor\ComfyUI not found. Run scripts\setup_comfyui.ps1 first."
}

$Selected = @()
if ($Ids.Count -gt 0) {
  $Selected = $Manifest.models | Where-Object { $Ids -contains $_.id }
} elseif ($All) {
  $Selected = $Manifest.models
} elseif ($DefaultsOnly) {
  $Selected = $Manifest.models | Where-Object { $_.tier -eq "v1-default" }
} else {
  Write-Host "Available models in scripts\models_manifest.json:" -ForegroundColor Cyan
  foreach ($m in $Manifest.models) {
    Write-Host ("  [{0}] {1} ({2} GB, {3}) -> {4}" -f $m.id, $m.display_name, $m.approx_size_gb, $m.tier, $m.target_subdir)
  }
  Write-Host ""
  Write-Host "Run with -DefaultsOnly (Anime SD1.5 + AnimateDiff v3, ~3.8 GB), -All, or -Ids id1,id2" -ForegroundColor Yellow
  exit 0
}

if ($Selected.Count -eq 0) {
  Write-Host "No matching models selected." -ForegroundColor Yellow
  exit 0
}

$NeedGB = ($Selected | Measure-Object -Property approx_size_gb -Sum).Sum
$Drive = [System.IO.DriveInfo]::new((Split-Path $RepoRoot -Qualifier))
$FreeGB = [math]::Round($Drive.AvailableFreeSpace / 1GB, 1)
Write-Host ("Selected {0} model(s), ~{1:N2} GB needed, {2:N1} GB free on {3}" -f $Selected.Count, $NeedGB, $FreeGB, $Drive.Name) -ForegroundColor Cyan
if ($FreeGB -lt ($NeedGB + 5)) {
  throw "Insufficient free disk space (need at least ~5 GB headroom)."
}

$Updated = $false
foreach ($m in $Selected) {
  if ($m.format -ne "safetensors") {
    throw "Refusing non-safetensors model '$($m.id)' ($($m.format)). Only safetensors allowed by default."
  }
  $DestDir = Join-Path $ComfyDir ($m.target_subdir -replace '/', '\')
  if (-not (Test-Path $DestDir)) { New-Item -ItemType Directory -Path $DestDir -Force | Out-Null }
  $DestFile = Join-Path $DestDir $m.filename
  $PartFile = "$DestFile.part"

  if (Test-Path $DestFile) {
    Write-Host "[SKIP] Already exists: $DestFile" -ForegroundColor Green
  } else {
    Write-Host "[DOWNLOAD] $($m.display_name) (~$($m.approx_size_gb) GB) ..." -ForegroundColor Yellow
    $CurlCfg = $null
    try {
      $CurlArgs = @("-L", "--fail", "-C", "-", "--retry", "3", "--retry-delay", "5")
      if ($HfToken -and $m.url -match '^https://([a-z0-9-]+\.)?huggingface\.co/') {
        $CurlCfg = [System.IO.Path]::GetTempFileName()
        $EscToken = $HfToken -replace '\\', '\\' -replace '"', '\"'
        $Utf8NoBomCfg = New-Object System.Text.UTF8Encoding($false)
        [System.IO.File]::WriteAllText($CurlCfg, "header = `"Authorization: Bearer $EscToken`"`n", $Utf8NoBomCfg)
        $CurlArgs += @("-K", $CurlCfg)
      }
      $CurlArgs += @("-o", $PartFile, $m.url)
      & curl.exe @CurlArgs
      if ($LASTEXITCODE -ne 0) {
        throw "Download failed for $($m.id) (exit $LASTEXITCODE)."
      }
    } finally {
      if ($CurlCfg -and (Test-Path $CurlCfg)) {
        Remove-Item -Path $CurlCfg -Force -ErrorAction SilentlyContinue
      }
    }
    Move-Item -Path "$PartFile" -Destination "$DestFile" -Force
  }

  $Hash = (Get-FileHash -Path $DestFile -Algorithm SHA256).Hash.ToLower()
  if ($m.sha256) {
    if ($Hash -ne $m.sha256.ToLower()) {
      throw "SHA-256 mismatch for $($m.id)! Expected $($m.sha256), got $Hash"
    }
    Write-Host "[VERIFIED] SHA-256 matches for $($m.id)" -ForegroundColor Green
  } elseif (-not $VerifyHash) {
    $m.sha256 = $Hash
    $Updated = $true
    Write-Host "[PINNED] Recorded SHA-256 for $($m.id): $Hash" -ForegroundColor DarkGreen
  } else {
    Write-Warning "No baseline SHA-256 recorded yet for $($m.id)."
  }
}

if ($Updated) {
  $Utf8NoBom = New-Object System.Text.UTF8Encoding($false)
  [System.IO.File]::WriteAllText($ManifestPath, ($Manifest | ConvertTo-Json -Depth 10), $Utf8NoBom)
}
Write-Host "Done." -ForegroundColor Green
