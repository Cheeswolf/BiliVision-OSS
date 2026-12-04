#requires -Version 5.1
<#
Install the local ASR/VAD models (SenseVoice int8, Silero VAD).
Optionally install the faster-whisper fallback.

    powershell -ExecutionPolicy Bypass -File .\scripts\install_models.ps1
    powershell -ExecutionPolicy Bypass -File .\scripts\install_models.ps1 -Whisper
#>
param(
    [switch]$Whisper,
    [switch]$Force
)

$ErrorActionPreference = 'Stop'
$root = (Resolve-Path (Join-Path $PSScriptRoot '..')).Path
$python = Join-Path $root '.venv\Scripts\python.exe'
if (-not (Test-Path $python)) { $python = Join-Path $root 'experiments\phase0_mcp_probe\.venv\Scripts\python.exe' }
if (-not (Test-Path $python)) { throw 'Python venv not found. Run scripts\install.ps1 first.' }

Push-Location $root
try {
    $arguments = @('-m', 'bili_vision.model_setup')
    if ($Whisper) { $arguments += '--whisper' }
    if ($Force) { $arguments += '--force' }
    & $python @arguments
    if ($LASTEXITCODE -ne 0) { throw "model installation failed ($LASTEXITCODE)" }
} finally {
    Pop-Location
}
