#requires -Version 5.1
<#
Start an ngrok HTTPS tunnel for BiliVision (probe port only).

    powershell -ExecutionPolicy Bypass -File .\scripts\start_ngrok.ps1

The tunnel URL is written to .runtime\ngrok-url.txt. The MCP server must trust
that hostname, so restart it with:

    powershell -ExecutionPolicy Bypass -File .\scripts\start.ps1 -AllowedHosts "<host>"

ChatGPT must authenticate with the token in secrets\access_token.txt
(Authorization: Bearer or X-API-Key). ngrok alone does not authenticate users.
#>
param(
    [int]$Port = 8765,
    [string]$ConfigPath = ""
)

$ErrorActionPreference = 'Stop'
$root = (Resolve-Path (Join-Path $PSScriptRoot '..')).Path
$ngrok = Join-Path $root '.tools\ngrok\ngrok.exe'
if (-not (Test-Path $ngrok)) { throw "ngrok.exe not found at $ngrok" }

$token = $env:NGROK_AUTHTOKEN
if (-not $token) { $token = [Environment]::GetEnvironmentVariable('NGROK_AUTHTOKEN', 'User') }
if ($token) {
    $env:NGROK_AUTHTOKEN = $token
} elseif (-not ($ConfigPath -and (Test-Path $ConfigPath))) {
    throw 'No ngrok credential. Run scripts\set_ngrok_authtoken.ps1 first.'
}

try {
    $tcp = New-Object System.Net.Sockets.TcpClient
    $tcp.Connect('127.0.0.1', $Port)
    $tcp.Close()
} catch {
    throw "Probe is not listening on 127.0.0.1:$Port. Start the server first."
}

$runtime = Join-Path $root '.runtime'
New-Item -ItemType Directory -Force -Path $runtime | Out-Null
$pidFile = Join-Path $runtime 'ngrok.pid'
$urlFile = Join-Path $runtime 'ngrok-url.txt'
$logFile = Join-Path $runtime 'ngrok.log'
Remove-Item $urlFile -ErrorAction SilentlyContinue

$arguments = @('http', "$Port", '--log=stdout', '--log-format=json')
if ($ConfigPath) { $arguments += @('--config', $ConfigPath) }

$process = Start-Process -FilePath $ngrok -ArgumentList $arguments `
    -RedirectStandardOutput $logFile -RedirectStandardError "$logFile.err" `
    -PassThru -WindowStyle Hidden
Set-Content -Path $pidFile -Value $process.Id -Encoding ascii -NoNewline

$url = $null
for ($i = 0; $i -lt 50; $i++) {
    Start-Sleep -Milliseconds 500
    $text = Get-Content $logFile -Raw -ErrorAction SilentlyContinue
    $match = [regex]::Match($text, 'https://[a-z0-9-]+\.ngrok-free\.[a-z]+')
    if ($match.Success) { $url = $match.Value; break }
    if ($process.HasExited) { break }
}

if (-not $url) {
    Write-Host 'Tunnel did not produce a URL. Recent log:'
    Get-Content $logFile -Tail 15 -ErrorAction SilentlyContinue
    throw 'ngrok tunnel failed to start.'
}

Set-Content -Path $urlFile -Value $url -Encoding ascii -NoNewline
$hostName = ([uri]$url).Host
Write-Host "Tunnel: $url"
Write-Host "MCP URL: $url/mcp"
Write-Host ''
Write-Host 'Restart the server so it trusts this hostname:'
Write-Host "  powershell -ExecutionPolicy Bypass -File .\scripts\start.ps1 -AllowedHosts `"$hostName`""
Write-Host ''
Write-Host 'ChatGPT connector must send the access token (Bearer or X-API-Key).'
Write-Host "Press Ctrl+C or run scripts\stop.ps1 to close the tunnel."

Wait-Process -Id $process.Id
