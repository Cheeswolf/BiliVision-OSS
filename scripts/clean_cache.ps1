#requires -Version 5.1
<#
Inspect or clean the media cache.

    powershell -ExecutionPolicy Bypass -File .\scripts\clean_cache.ps1
    powershell -ExecutionPolicy Bypass -File .\scripts\clean_cache.ps1 -Enforce
    powershell -ExecutionPolicy Bypass -File .\scripts\clean_cache.ps1 -Purge
#>
param(
    [switch]$Enforce,
    [switch]$Purge
)

$ErrorActionPreference = 'Stop'
$root = (Resolve-Path (Join-Path $PSScriptRoot '..')).Path
$python = Join-Path $root '.venv\Scripts\python.exe'
if (-not (Test-Path $python)) { $python = Join-Path $root 'experiments\phase0_mcp_probe\.venv\Scripts\python.exe' }
if (-not (Test-Path $python)) { throw 'Python venv not found. Run scripts\install.ps1 first.' }

Push-Location $root
try {
    $arguments = @('-m', 'bili_vision.cache_cli', '--stats')
    if ($Enforce) { $arguments += '--enforce' }
    if ($Purge) { $arguments += '--purge' }
    & $python @arguments
} finally {
    Pop-Location
}
