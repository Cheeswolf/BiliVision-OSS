#requires -Version 5.1
<#
Show BiliVision runtime status: process, health, auth mode, tunnel and cache.

    powershell -ExecutionPolicy Bypass -File .\scripts\status.ps1
#>
$ErrorActionPreference = 'Continue'
$root = (Resolve-Path (Join-Path $PSScriptRoot '..')).Path
$runtime = Join-Path $root '.runtime'
$pidFile = Join-Path $runtime 'server.pid'
$configFile = Join-Path $runtime 'startup.json'
$tokenFile = Join-Path $root 'secrets\access_token.txt'
$passwordFile = Join-Path $root 'secrets\oauth_password.txt'
$port = if ($env:BILIVISION_PORT) { [int]$env:BILIVISION_PORT } else { 8765 }
$config = if (Test-Path $configFile) { Get-Content $configFile -Raw | ConvertFrom-Json } else { $null }
if ($config -and $config.port) { $port = [int]$config.port }

$running = $false
if (Test-Path $pidFile) {
    $processId = Get-Content $pidFile | Select-Object -First 1
    $process = Get-Process -Id $processId -ErrorAction SilentlyContinue
    if ($process) { $running = $true; $pidText = $processId } else { $pidText = 'stale' }
} else { $pidText = 'none' }

Write-Host "server process : $pidText"
$health = $null
try { $health = Invoke-RestMethod -Uri "http://127.0.0.1:$port/healthz" -TimeoutSec 3 } catch { }
Write-Host "healthz        : $(if ($health) { $health.status } else { 'unreachable' })"

$authMode = if ($config -and $config.authMode) { $config.authMode } else { 'unknown' }
$publicUrl = if ($config -and $config.publicUrl) { $config.publicUrl } else { "http://127.0.0.1:$port" }
Write-Host "auth mode      : $authMode"
Write-Host "public url     : $publicUrl"

if ($authMode -eq 'oauth') {
    Write-Host "oauth metadata : $publicUrl/.well-known/oauth-protected-resource"
    Write-Host "oauth password : $(if (Test-Path $passwordFile) { $passwordFile } else { 'missing' })"
    if ($running -and $health) {
        try {
            $meta = Invoke-RestMethod -Uri "$publicUrl/.well-known/oauth-authorization-server" -TimeoutSec 4
            Write-Host "oauth issuer   : $($meta.issuer)"
            Write-Host "dcr endpoint   : $($meta.registration_endpoint)"
        } catch {
            Write-Host 'oauth metadata : unreachable'
        }
    }
} else {
    $token = if (Test-Path $tokenFile) { (Get-Content $tokenFile -Raw).Trim() } else { '' }
    if ($token) {
        try {
            $headers = @{ Authorization = "Bearer $token"; Accept = 'application/json, text/event-stream' }
            $body = '{"jsonrpc":"2.0","id":1,"method":"initialize","params":{"protocolVersion":"2025-06-18","capabilities":{},"clientInfo":{"name":"status","version":"0"}}}'
            $response = Invoke-WebRequest -Uri "http://127.0.0.1:$port/mcp" -Method Post -Body $body `
                -ContentType 'application/json' -Headers $headers -UseBasicParsing -TimeoutSec 5
            Write-Host "authenticated  : yes (HTTP $($response.StatusCode))"
        } catch {
            Write-Host "authenticated  : FAILED ($($_.Exception.Message))"
        }
    } else {
        Write-Host 'authenticated  : no token file'
    }
}

$urlFile = Join-Path $runtime 'ngrok-url.txt'
if (Test-Path $urlFile) {
    $url = (Get-Content $urlFile -Raw).Trim()
    Write-Host "public mcp url : $url/mcp (OAuth via ChatGPT)"
} else {
    Write-Host 'public mcp url : not started'
}

if ($running) {
    $cacheBytes = 0
    $cacheFiles = 0
    foreach ($folder in @("artifacts\video", "artifacts\audio", "artifacts\transcript")) {
        $path = Join-Path $root $folder
        if (Test-Path $path) {
            $items = Get-ChildItem $path -File -ErrorAction SilentlyContinue
            $cacheFiles += @($items).Count
            $cacheBytes += ($items | Measure-Object Length -Sum).Sum
        }
    }
    Write-Host ("cache          : {0} files / {1:N1} MB" -f $cacheFiles, ($cacheBytes / 1MB))
}
