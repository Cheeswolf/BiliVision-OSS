#requires -Version 5.1
<#
Stop the BiliVision MCP server and, if started by scripts\start_tunnel.ps1,
the ngrok tunnel. Usage:

    powershell -ExecutionPolicy Bypass -File .\scripts\stop.ps1
#>
$ErrorActionPreference = 'Stop'
$root = (Resolve-Path (Join-Path $PSScriptRoot '..')).Path
$runtime = Join-Path $root '.runtime'

foreach ($item in @(
    @{ Name = 'server'; File = Join-Path $runtime 'server.pid' },
    @{ Name = 'ngrok'; File = Join-Path $runtime 'ngrok.pid' }
)) {
    if (-not (Test-Path $item.File)) {
        Write-Host "$($item.Name): not running (no pid file)"
        continue
    }
    $processId = Get-Content $item.File -ErrorAction SilentlyContinue | Select-Object -First 1
    if ($processId -and (Get-Process -Id $processId -ErrorAction SilentlyContinue)) {
        Stop-Process -Id $processId -Force
        Write-Host "$($item.Name): stopped PID $processId"
    } else {
        Write-Host "$($item.Name): stale pid file removed"
    }
    Remove-Item $item.File -ErrorAction SilentlyContinue
}
