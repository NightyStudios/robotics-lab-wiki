#Requires -Version 5.1
$ErrorActionPreference = 'Stop'
[Console]::OutputEncoding = New-Object System.Text.UTF8Encoding($false)
try {
    Import-Module (Join-Path $PSScriptRoot 'Launcher.psm1') -Force
    Invoke-So101Launcher -ProjectRoot (Split-Path -Parent $PSScriptRoot) -Arguments $args
} catch {
    Write-Host ("Ошибка: " + $_.Exception.Message) -ForegroundColor Yellow
    exit 1
}
