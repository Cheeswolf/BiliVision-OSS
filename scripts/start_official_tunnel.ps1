#requires -Version 5.1
<#
Starts the official OpenAI Secure MCP Tunnel for the BiliVision probe.

The tunnel id and runtime API key are account-bound and must be supplied by the
operator through the environment; this script never writes them to disk, argv,
logs or Git.

Usage:
  $env:CONTROL_PLANE_TUNNEL_ID = 'tunnel_...'
  $env:CONTROL_PLANE_API_KEY   = 'sk-...'      # runtime key, Tunnels Read + Use
  .\start_official_tunnel.ps1                  # init + doctor + run
  .\start_official_tunnel.ps1 -ValidateOnly    # init + doctor only

Values come from:
  https://platform.openai.com/settings/organization/tunnels
  https://platform.openai.com/settings/organization/api-keys
#>
param(
    [string]$TunnelId = $env:CONTROL_PLANE_TUNNEL_ID,
    [string]$McpUrl = 'http://127.0.0.1:8765/mcp',
    [string]$ProfileName = 'bili-probe',
    [int]$HealthPort = 8080,
    [switch]$ValidateOnly
)

$ErrorActionPreference = 'Stop'
$root = (Resolve-Path (Join-Path $PSScriptRoot '..')).Path
$toolsDir = Join-Path $root '.tools\tunnel-client'
$profileDir = Join-Path $toolsDir 'profiles'

if (-not $env:CONTROL_PLANE_API_KEY) {
    throw "CONTROL_PLANE_API_KEY is not set. Create a runtime API key (Tunnels Read + Use) at https://platform.openai.com/settings/organization/api-keys"
}
if (-not $TunnelId) {
    throw "CONTROL_PLANE_TUNNEL_ID is not set. Create or inspect a tunnel at https://platform.openai.com/settings/organization/tunnels"
}
if ($TunnelId -notmatch '^tunnel_([a-z0-9]{4}_)?[a-z0-9]{32}$') {
    throw "Tunnel id '$TunnelId' does not look like tunnel_<32 chars> (or tunnel_<ns>_<32 chars>)."
}

$client = Get-ChildItem -Path $toolsDir -Recurse -Filter 'tunnel-client.exe' -ErrorAction SilentlyContinue |
    Sort-Object FullName -Descending | Select-Object -First 1
if ($client) {
    $clientPath = $client.FullName
} else {
    $command = Get-Command tunnel-client -ErrorAction SilentlyContinue
    if (-not $command) {
        throw "tunnel-client.exe not found. Download it from https://github.com/openai/tunnel-client/releases/latest and extract under .tools\tunnel-client\."
    }
    $clientPath = $command.Source
}

# The probe must be up before the tunnel starts; a GET returns 406 by design.
try {
    $tcp = New-Object System.Net.Sockets.TcpClient
    $tcp.Connect('127.0.0.1', 8765)
    $tcp.Close()
} catch {
    throw "Probe is not listening on 127.0.0.1:8765. Start it first: .\.venv\Scripts\python.exe probe.py"
}

Write-Host "tunnel-client: $clientPath"
Write-Host "probe target : $McpUrl"
Write-Host "profile      : $ProfileName ($profileDir)"

New-Item -ItemType Directory -Force -Path $profileDir | Out-Null

& $clientPath init --sample sample_mcp_remote_no_auth --profile $ProfileName --profile-dir $profileDir `
    --tunnel-id $TunnelId --mcp-server-url $McpUrl --health-listen-addr "127.0.0.1:$HealthPort" --force
if ($LASTEXITCODE -ne 0) { throw "tunnel-client init failed with exit code $LASTEXITCODE" }

& $clientPath doctor --profile $ProfileName --profile-dir $profileDir --explain
if ($LASTEXITCODE -ne 0) { throw "tunnel-client doctor failed with exit code $LASTEXITCODE" }

Write-Host ''
Write-Host "Doctor passed. Admin UI after startup: http://127.0.0.1:$HealthPort/ui"
Write-Host "Next: keep this process running, then add the ChatGPT custom MCP server"
Write-Host "      Plugins -> Add custom MCP server -> Connection: Tunnel -> select this tunnel."
Write-Host ''

if ($ValidateOnly) {
    Write-Host 'ValidateOnly: stopping before run.'
    return
}

& $clientPath run --profile $ProfileName --profile-dir $profileDir
