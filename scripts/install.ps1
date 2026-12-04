#requires -Version 5.1
<#
Create/update the Python environment for BiliVision.

    powershell -ExecutionPolicy Bypass -File .\scripts\install.ps1
#>
param(
    [string]$Python = ""
)

$ErrorActionPreference = 'Stop'
$root = (Resolve-Path (Join-Path $PSScriptRoot '..')).Path
$venv = Join-Path $root '.venv'
$venvPython = Join-Path $venv 'Scripts\python.exe'

if (-not (Test-Path $venvPython)) {
    if (-not $Python) {
        $py = Get-Command py -ErrorAction SilentlyContinue
        if ($py) {
            & py -3.14 -m venv $venv
        } else {
            $sys = Get-Command python -ErrorAction SilentlyContinue
            if (-not $sys) { throw 'Python 3.11+ not found. Install it and add it to PATH.' }
            & $sys.Source -m venv $venv
        }
    } else {
        & $Python -m venv $venv
    }
}

if (-not (Test-Path $venvPython)) { throw "venv creation failed: $venvPython" }

& $venvPython -m pip install --upgrade pip --disable-pip-version-check
$requirements = Join-Path $root 'requirements.lock.txt'
if (-not (Test-Path $requirements)) { $requirements = Join-Path $root 'requirements.txt' }
& $venvPython -m pip install -r $requirements --disable-pip-version-check
if ($LASTEXITCODE -ne 0) { throw 'dependency installation failed' }

Write-Host ''
Write-Host "Python environment ready: $venvPython"
Write-Host 'Next:'
Write-Host '  powershell -ExecutionPolicy Bypass -File .\scripts\install_models.ps1'
Write-Host '  powershell -ExecutionPolicy Bypass -File .\scripts\check_env.ps1'
