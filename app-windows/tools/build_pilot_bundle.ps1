<#
.SYNOPSIS
    Build portable Windows x86_64 pilot bundle for Charoite:
    charoite-windows.exe + charoite-win-diag.exe + verified standalone CPython 3.12
    + hash-locked ONNX/PII runtime dependencies + Charoite Python core.

.EXAMPLE
    pwsh -NoProfile -ExecutionPolicy Bypass -File app-windows/tools/build_pilot_bundle.ps1 -OutDir dist-windows
#>
param(
    [string]$OutDir = "dist-windows",
    [string]$PyVersion = "3.12.13",
    [string]$BuildTag = "20260807",
    [switch]$SkipCargoBuild
)

$ErrorActionPreference = "Stop"
Set-StrictMode -Version Latest

$RepoRoot = (Resolve-Path (Join-Path $PSScriptRoot "..\..")).Path
$LockFile = Join-Path $RepoRoot "requirements-runtime-windows.lock"
if (-not (Test-Path $LockFile)) {
    throw "Missing $LockFile — generate via: python scripts/lock_runtime_deps.py windows"
}

$Arch = "x86_64-pc-windows-msvc"
$Asset = "cpython-$PyVersion+$BuildTag-$Arch-install_only_stripped.tar.gz"
$AssetEscaped = [uri]::EscapeDataString($Asset)
$BaseUrl = "https://github.com/astral-sh/python-build-standalone/releases/download/$BuildTag"
$AssetUrl = "$BaseUrl/$AssetEscaped"
$SumsUrl = "$BaseUrl/SHA256SUMS"

$CacheDir = Join-Path $RepoRoot ".cache\python-standalone"
New-Item -ItemType Directory -Force -Path $CacheDir | Out-Null
$ArchivePath = Join-Path $CacheDir $Asset

if (-not (Test-Path $ArchivePath)) {
    Write-Host "Downloading CPython $PyVersion ($Arch)..."
    Write-Host "  $AssetUrl"
    $PartPath = "$ArchivePath.part"
    Invoke-WebRequest -Uri $AssetUrl -OutFile $PartPath
    Move-Item -Force $PartPath $ArchivePath
}

Write-Host "Verifying SHA256 against official SHA256SUMS..."
$SumsResp = Invoke-WebRequest -Uri $SumsUrl
if ($SumsResp.Content -is [byte[]]) {
    $SumsText = [System.Text.Encoding]::UTF8.GetString($SumsResp.Content)
} else {
    $SumsText = [string]$SumsResp.Content
}
$ExpectedHash = $null
foreach ($line in ($SumsText -split "`r?`n")) {
    $parts = $line.Trim() -split "\s+"
    if ($parts.Count -ge 2 -and $parts[1] -eq $Asset) {
        $ExpectedHash = $parts[0].ToLowerInvariant()
        break
    }
}
if (-not $ExpectedHash) {
    Remove-Item -Force -ErrorAction SilentlyContinue $ArchivePath
    throw "Asset $Asset not found in $SumsUrl"
}
$ActualHash = (Get-FileHash -Path $ArchivePath -Algorithm SHA256).Hash.ToLowerInvariant()
if ($ActualHash -ne $ExpectedHash) {
    Remove-Item -Force -ErrorAction SilentlyContinue $ArchivePath
    throw "SHA256 mismatch for $Asset (expected $ExpectedHash, got $ActualHash)"
}
Write-Host "SHA256 verified: $ActualHash"

$TauriDir = Join-Path $RepoRoot "app-windows\src-tauri"
if (-not $SkipCargoBuild) {
    Write-Host "Building release binaries (charoite-windows.exe, charoite-win-diag.exe)..."
    Push-Location $TauriDir
    try {
        & cargo build --release --bins
        if ($LASTEXITCODE -ne 0) {
            throw "cargo build --release --bins failed with exit code $LASTEXITCODE"
        }
    } finally {
        Pop-Location
    }
}

$ReleaseDir = Join-Path $TauriDir "target\release"
$AppExe = Join-Path $ReleaseDir "charoite-windows.exe"
$DiagExe = Join-Path $ReleaseDir "charoite-win-diag.exe"
if (-not (Test-Path $AppExe)) { throw "Missing $AppExe" }
if (-not (Test-Path $DiagExe)) { throw "Missing $DiagExe" }

$OutAbs = if ([System.IO.Path]::IsPathRooted($OutDir)) { $OutDir } else { Join-Path $RepoRoot $OutDir }
$StageRoot = Join-Path $OutAbs "Charoite-Windows-Pilot"
if (Test-Path $StageRoot) {
    Remove-Item -Recurse -Force $StageRoot
}
New-Item -ItemType Directory -Force -Path $StageRoot | Out-Null

Write-Host "Extracting embedded Python into $StageRoot\python..."
& tar -xzf $ArchivePath -C $StageRoot
if ($LASTEXITCODE -ne 0) {
    throw "tar extraction failed with exit code $LASTEXITCODE"
}
$PyExe = Join-Path $StageRoot "python\python.exe"
if (-not (Test-Path $PyExe)) {
    throw "Expected embedded interpreter not found at $PyExe"
}

Write-Host "Installing hash-locked Windows runtime dependencies..."
& $PyExe -m pip install --no-cache-dir --quiet --require-hashes -r $LockFile
if ($LASTEXITCODE -ne 0) {
    throw "pip install --require-hashes failed with exit code $LASTEXITCODE"
}

Write-Host "Staging Charoite Python core..."
$CodeDir = Join-Path $StageRoot "code"
New-Item -ItemType Directory -Force -Path $CodeDir | Out-Null
Copy-Item -Recurse -Force (Join-Path $RepoRoot "src") (Join-Path $CodeDir "src")
Copy-Item -Recurse -Force (Join-Path $RepoRoot "scripts") (Join-Path $CodeDir "scripts")
# Stage only example configs (strict allowlist) so no private files from config/ can leak.
$StagedConfigDir = Join-Path $CodeDir "config"
New-Item -ItemType Directory -Force -Path $StagedConfigDir | Out-Null
Get-ChildItem -Path (Join-Path $RepoRoot "config") -File -Filter "config.example*.yaml" | ForEach-Object {
    Copy-Item -Force $_.FullName (Join-Path $StagedConfigDir $_.Name)
}
Copy-Item -Force (Join-Path $RepoRoot "pyproject.toml") (Join-Path $CodeDir "pyproject.toml")
Copy-Item -Force $LockFile (Join-Path $CodeDir "requirements-runtime-windows.lock")
# Strip any __pycache__ directories from staged code
Get-ChildItem -Path $CodeDir -Recurse -Directory -Filter "__pycache__" | Remove-Item -Recurse -Force

Copy-Item -Force $AppExe (Join-Path $StageRoot "charoite-windows.exe")
Copy-Item -Force $DiagExe (Join-Path $StageRoot "charoite-win-diag.exe")

$ReadmeText = @"
Charoite Windows Pilot (x86_64)
===============================

1. Распакуйте архив в папку без прав администратора, например: C:\Charoite
2. Запустите charoite-windows.exe (пути python\python.exe и code\ подхватятся автоматически).
3. Откройте вкладку «Настройки»:
   - Выберите режим LLM: «Локальная Ollama» (без сети) или «Облачный шлюз OpenAI» (живой чат отправляется на шлюз без маски ПДн).
   - Задайте ваше имя и при необходимости папку графа, нажмите «Сохранить настройки».
   - Нажмите «Проверить окружение» и «Проверить аудио (WASAPI)».
4. Перед первой записью скачайте локальные аудио-модели (GigaAM + диаризация):
   .\python\python.exe .\code\scripts\get_models.py

Диагностика аудио из консоли:
   .\charoite-win-diag.exe devices
"@
[System.IO.File]::WriteAllText((Join-Path $StageRoot "README-PILOT.txt"), $ReadmeText, [System.Text.UTF8Encoding]::new($false))

Write-Host "Running embedded Python smoke test..."
$SmokeCode = "import sys; sys.path.insert(0, sys.argv[1]); import numpy, yaml, requests, sounddevice, soundfile, onnxruntime, onnx_asr, sherpa_onnx, natasha, pymorphy3, audio, charoite_paths, config_loader; print('PILOT PYTHON SMOKE OK:', sys.version.split()[0], 'onnxruntime', onnxruntime.__version__)"
& $PyExe -c $SmokeCode (Join-Path $CodeDir "src")
if ($LASTEXITCODE -ne 0) {
    throw "Embedded Python smoke test failed with exit code $LASTEXITCODE"
}

$ZipPath = Join-Path $OutAbs "Charoite-Windows-Pilot-x86_64.zip"
if (Test-Path $ZipPath) { Remove-Item -Force $ZipPath }
Write-Host "Packing $ZipPath..."
Compress-Archive -Path $StageRoot -DestinationPath $ZipPath -CompressionLevel Optimal

$ZipHash = (Get-FileHash -Path $ZipPath -Algorithm SHA256).Hash.ToLowerInvariant()
$ShaPath = "$ZipPath.sha256"
[System.IO.File]::WriteAllText($ShaPath, "$ZipHash  Charoite-Windows-Pilot-x86_64.zip`n", [System.Text.UTF8Encoding]::new($false))

$SizeMb = [math]::Round((Get-Item $ZipPath).Length / 1MB, 1)
Write-Host "Done: $ZipPath ($SizeMb MB), sha256=$ZipHash"
