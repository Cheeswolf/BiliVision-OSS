#requires -Version 5.1
<#
Start the BiliVision MCP server in the background.

    powershell -ExecutionPolicy Bypass -File .\scripts\start.ps1
    powershell -ExecutionPolicy Bypass -File .\scripts\start.ps1 -AllowedHosts "mcp.example.com" -PublicUrl "https://mcp.example.com"

Authentication defaults to OAuth 2.1 (ChatGPT's supported flow). The login
password is generated in secrets\oauth_password.txt on first run. Static-token
mode (-StaticToken) is for local scripts only; ChatGPT cannot send custom API
keys.

If the server is already running with a different AllowedHosts/PublicUrl/auth
mode, it is restarted automatically; -Force always restarts.
#>
param(
    [int]$Port = 8765,
    [string]$AllowedHosts = "",
    [string]$PublicUrl = "",
    [string]$Python = "",
    [switch]$StaticToken,
    [switch]$AllowAnonymous,
    [switch]$Force
)

$ErrorActionPreference = 'Stop'
$root = (Resolve-Path (Join-Path $PSScriptRoot '..')).Path
$runtime = Join-Path $root '.runtime'
$secretDir = Join-Path $root 'secrets'
$tokenFile = Join-Path $secretDir 'access_token.txt'
$passwordFile = Join-Path $secretDir 'oauth_password.txt'
$pidFile = Join-Path $runtime 'server.pid'
$configFile = Join-Path $runtime 'startup.json'
$logFile = Join-Path $runtime 'server.log'
$errFile = Join-Path $runtime 'server.err.log'

New-Item -ItemType Directory -Force -Path $runtime, $secretDir | Out-Null

if (-not $Python) {
    foreach ($candidate in @(
        (Join-Path $root '.venv\Scripts\python.exe'),
        (Join-Path $root 'experiments\phase0_mcp_probe\.venv\Scripts\python.exe')
    )) {
        if (Test-Path $candidate) { $Python = $candidate; break }
    }
}
if (-not $Python -or -not (Test-Path $Python)) {
    throw 'Python venv not found. Run scripts\install.ps1 first.'
}

$authMode = if ($AllowAnonymous) { 'anonymous' } elseif ($StaticToken) { 'static' } else { 'oauth' }
if (-not $PublicUrl) {
    $PublicUrl = if ($AllowedHosts) { "https://$($AllowedHosts.Split(',')[0].Trim())" } else { "http://127.0.0.1:$Port" }
}
$PublicUrl = $PublicUrl.TrimEnd('/')

$desired = [ordered]@{
    port         = $Port
    allowedHosts = $AllowedHosts
    publicUrl    = $PublicUrl
    authMode     = $authMode
}
$desiredJson = ($desired | ConvertTo-Json -Compress)

# Reload if a running instance has a different configuration.
if (Test-Path $pidFile) {
    $existing = Get-Content $pidFile -ErrorAction SilentlyContinue | Select-Object -First 1
    $existingProcess = if ($existing) { Get-Process -Id $existing -ErrorAction SilentlyContinue } else { $null }
    if ($existingProcess) {
        $currentJson = if (Test-Path $configFile) { (Get-Content $configFile -Raw).Trim() } else { '' }
        if (-not $Force -and $currentJson -eq $desiredJson) {
            Write-Host "BiliVision already running with the same configuration (PID $existing)."
            & (Join-Path $PSScriptRoot 'status.ps1')
            return
        }
        Write-Host "Restarting BiliVision: configuration changed (PID $existing)."
        Stop-Process -Id $existing -Force
        Start-Sleep -Milliseconds 500
    }
    Remove-Item $pidFile -ErrorAction SilentlyContinue
}

if (-not $AllowAnonymous -and -not (Test-Path $passwordFile)) {
    $bytes = New-Object byte[] 24
    [System.Security.Cryptography.RandomNumberGenerator]::Create().GetBytes($bytes)
    $password = [Convert]::ToBase64String($bytes).Replace('+', '-').Replace('/', '_').TrimEnd('=')
    Set-Content -Path $passwordFile -Value $password -Encoding ascii -NoNewline
    Write-Host "Created OAuth login password: $passwordFile"
}
if (-not (Test-Path $tokenFile)) {
    $bytes = New-Object byte[] 32
    [System.Security.Cryptography.RandomNumberGenerator]::Create().GetBytes($bytes)
    $token = [Convert]::ToBase64String($bytes).Replace('+', '-').Replace('/', '_').TrimEnd('=')
    Set-Content -Path $tokenFile -Value $token -Encoding ascii -NoNewline
}

$env:BILIVISION_PORT = "$Port"
$env:BILIVISION_ALLOWED_HOSTS = $AllowedHosts
$env:BILIVISION_PUBLIC_URL = $PublicUrl
Remove-Item Env:\BILIVISION_OAUTH_PASSWORD -ErrorAction SilentlyContinue
Remove-Item Env:\BILIVISION_ACCESS_TOKEN -ErrorAction SilentlyContinue
Remove-Item Env:\BILIVISION_ALLOW_ANONYMOUS -ErrorAction SilentlyContinue

switch ($authMode) {
    'anonymous' { $env:BILIVISION_ALLOW_ANONYMOUS = '1' }
    'static' { $env:BILIVISION_ACCESS_TOKEN = (Get-Content $tokenFile -Raw).Trim() }
    default { $env:BILIVISION_OAUTH_PASSWORD = (Get-Content $passwordFile -Raw).Trim() }
}

$process = Start-Process -FilePath $Python -ArgumentList @('-m', 'bili_vision.server') `
    -WorkingDirectory $root -RedirectStandardOutput $logFile -RedirectStandardError $errFile `
    -PassThru -WindowStyle Hidden
Set-Content -Path $pidFile -Value $process.Id -Encoding ascii -NoNewline
Set-Content -Path $configFile -Value $desiredJson -Encoding ascii -NoNewline

$ok = $false
for ($i = 0; $i -lt 40; $i++) {
    Start-Sleep -Milliseconds 500
    try {
        $health = Invoke-RestMethod -Uri "http://127.0.0.1:$Port/healthz" -TimeoutSec 2
        if ($health.status -eq 'ok') { $ok = $true; break }
    } catch { }
}

if (-not $ok) {
    Write-Host 'Server did not become healthy. Recent errors:'
    Get-Content $errFile -Tail 25 -ErrorAction SilentlyContinue
    throw "Startup failed (PID $($process.Id))."
}

Write-Host "BiliVision started (PID $($process.Id)) with $authMode auth on http://127.0.0.1:$Port/mcp"
switch ($authMode) {
    'oauth' {
        Write-Host "OAuth issuer      : $PublicUrl"
        Write-Host "OAuth login page  : $PublicUrl/oauth/login"
        Write-Host "Login password    : $passwordFile"
    }
    'static' {
        Write-Host "Static token file : $tokenFile (local scripts only)"
    }
    'anonymous' {
        Write-Host 'WARNING: anonymous mode must stay on loopback only.'
    }
}

$tunnelFile = Join-Path $runtime 'ngrok-url.txt'
if (Test-Path $tunnelFile) {
    $tunnelHost = ([uri](Get-Content $tunnelFile -Raw).Trim()).Host
    if ($AllowedHosts -notlike "*$tunnelHost*") {
        Write-Host ''
        Write-Host "WARNING: tunnel host $tunnelHost is not in AllowedHosts." -ForegroundColor Yellow
        Write-Host "Restart with: .\scripts\start.ps1 -AllowedHosts \"$tunnelHost\" -PublicUrl \"https://$tunnelHost\""
    }
}
Write-Host "Logs: $logFile"
