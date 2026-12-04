#requires -Version 5.1
<#
Stores the ngrok authtoken without putting it in shell history, chat or Git.

Two modes:

1. Default: per-user environment variable NGROK_AUTHTOKEN (no filesystem write,
   no Windows permission change). This is what start_ngrok.ps1 reads.
2. -UseConfigFile: write ngrok's own YAML at -ConfigPath instead. The default
   path is outside the Git repository, on E:.

Run in your own terminal (hidden input):

    cd E:\DSH_workspace\BiliVision\experiments\phase0_mcp_probe
    powershell -ExecutionPolicy Bypass -File .\set_ngrok_authtoken.ps1

    # fallback if the user environment cannot be written:
    powershell -ExecutionPolicy Bypass -File .\set_ngrok_authtoken.ps1 `
        -UseConfigFile -ConfigPath E:\DSH_workspace\bili-ngrok\ngrok.yml

Remove the environment variable later with:

    [Environment]::SetEnvironmentVariable('NGROK_AUTHTOKEN', $null, 'User')
#>
param(
    [switch]$UseConfigFile,
    [string]$ConfigPath = 'E:\DSH_workspace\bili-ngrok\ngrok.yml'
)

$ErrorActionPreference = 'Stop'

$root = (Resolve-Path (Join-Path $PSScriptRoot '..')).Path
$ngrok = Join-Path $root '.tools\ngrok\ngrok.exe'
if (-not (Test-Path $ngrok)) {
    throw "ngrok.exe not found at $ngrok"
}

$existing = [Environment]::GetEnvironmentVariable('NGROK_AUTHTOKEN', 'User')
if ($existing) {
    Write-Host 'A user-level NGROK_AUTHTOKEN is already set; it will be replaced.'
}

$secure = Read-Host -AsSecureString 'Paste your ngrok authtoken (input is hidden)'
$bstr = [Runtime.InteropServices.Marshal]::SecureStringToBSTR($secure)
try {
    $token = [Runtime.InteropServices.Marshal]::PtrToStringBSTR($bstr)
} finally {
    [Runtime.InteropServices.Marshal]::ZeroFreeBSTR($bstr)
}

if ([string]::IsNullOrWhiteSpace($token)) {
    throw 'No token entered; nothing was written.'
}

try {
    if ($UseConfigFile) {
        $configDir = Split-Path -Parent $ConfigPath
        New-Item -ItemType Directory -Force -Path $configDir | Out-Null
        & $ngrok config add-authtoken $token --config $ConfigPath
        if ($LASTEXITCODE -ne 0) {
            throw "ngrok config add-authtoken failed with exit code $LASTEXITCODE"
        }
        Write-Host ''
        Write-Host "Authtoken written to $ConfigPath"
        & $ngrok config check --config $ConfigPath
    } else {
        [Environment]::SetEnvironmentVariable('NGROK_AUTHTOKEN', $token, 'User')
        $env:NGROK_AUTHTOKEN = $token
        Write-Host ''
        Write-Host 'Authtoken saved as the per-user NGROK_AUTHTOKEN environment variable.'
        Write-Host 'start_ngrok.ps1 will pick it up for its child process.'
        Write-Host "Remove it after the experiment: [Environment]::SetEnvironmentVariable('NGROK_AUTHTOKEN', `$null, 'User')"
    }
} finally {
    Remove-Variable token -ErrorAction SilentlyContinue
}
