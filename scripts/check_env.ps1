#requires -Version 5.1
<#
Environment check for BiliVision V1.0.

    powershell -ExecutionPolicy Bypass -File .\scripts\check_env.ps1
#>
$ErrorActionPreference = 'Continue'
$root = (Resolve-Path (Join-Path $PSScriptRoot '..')).Path
$results = @()

function Add-Check([string]$Name, [bool]$Ok, [string]$Detail = '') {
    $script:results += [pscustomobject]@{ Check = $Name; Result = $(if ($Ok) { 'PASS' } else { 'FAIL' }); Detail = $Detail }
}

$python = Join-Path $root '.venv\Scripts\python.exe'
if (-not (Test-Path $python)) { $python = Join-Path $root 'experiments\phase0_mcp_probe\.venv\Scripts\python.exe' }
Add-Check 'python-venv' (Test-Path $python) $python

if (Test-Path $python) {
    $version = & $python -c "import sys; print('.'.join(map(str, sys.version_info[:3])))" 2>$null
    $okVersion = $false
    try { $okVersion = ([version]$version -ge [version]'3.11') } catch { }
    Add-Check 'python-version' $okVersion $version

    $imports = & $python -c "import mcp, PIL, yt_dlp, faster_whisper, sherpa_onnx, numpy, uvicorn; print('ok')" 2>&1
    Add-Check 'python-packages' ($imports -eq 'ok') ($imports | Select-Object -First 1)
}

foreach ($tool in 'ffmpeg', 'ffprobe') {
    $command = Get-Command $tool -ErrorAction SilentlyContinue
    Add-Check $tool ([bool]$command) $(if ($command) { $command.Source } else { 'add FFmpeg to PATH' })
}

$sense = Join-Path $root 'artifacts\models\sensevoice\sherpa-onnx-sense-voice-zh-en-ja-ko-yue-2024-07-17\model.int8.onnx'
Add-Check 'sensevoice-model' (Test-Path $sense) 'run install_models.ps1'
$vad = Join-Path $root 'artifacts\models\vad\silero_vad.onnx'
Add-Check 'silero-vad' (Test-Path $vad) 'run install_models.ps1'
$token = Join-Path $root 'secrets\access_token.txt'
$password = Join-Path $root 'secrets\oauth_password.txt'
Add-Check 'auth-credentials' ((Test-Path $token) -or (Test-Path $password)) 'run start.ps1 to create OAuth password / static token'

$port = if ($env:BILIVISION_PORT) { [int]$env:BILIVISION_PORT } else { 8765 }
$listening = Get-NetTCPConnection -LocalPort $port -State Listen -ErrorAction SilentlyContinue
Add-Check "port-$port" (-not $listening) $(if ($listening) { 'already in use / server running' } else { 'free' })

$results | Format-Table -AutoSize
$failed = @($results | Where-Object { $_.Result -eq 'FAIL' })
if ($failed.Count -gt 0) {
    Write-Host "$($failed.Count) check(s) failed." -ForegroundColor Red
    exit 1
}
Write-Host 'All checks passed.' -ForegroundColor Green
