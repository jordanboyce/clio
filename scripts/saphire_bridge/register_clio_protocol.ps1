<#
.SYNOPSIS
Registers the clio:// custom URI protocol for the current Windows user (no Admin required)
so SAPHIRE 8/9 desktop shortcuts and engineering scripts can deep-link directly into Clio's
Engineering Workbench.

.EXAMPLE
.\register_clio_protocol.ps1 -ClioUrl "http://127.0.0.1:8473"
#>
param(
    [string]$PythonExe = "pythonw.exe",
    [string]$ClioUrl = "http://127.0.0.1:8473"
)

$ErrorActionPreference = "Stop"
$ScriptDir = Split-Path -Parent $MyInvocation.MyCommand.Path
$HandlerPath = Join-Path $ScriptDir "clio_uri_handler.py"

if (-not (Test-Path $HandlerPath)) {
    throw "clio_uri_handler.py not found at $HandlerPath"
}

$BaseKey = "HKCU:\Software\Classes\clio"
New-Item -Path $BaseKey -Force | Out-Null
Set-ItemProperty -Path $BaseKey -Name "(Default)" -Value "URL:Clio Engineering Evidence Workbench"
Set-ItemProperty -Path $BaseKey -Name "URL Protocol" -Value ""

$CmdKey = "$BaseKey\shell\open\command"
New-Item -Path $CmdKey -Force | Out-Null
$Command = "`"$PythonExe`" `"$HandlerPath`" --host `"$ClioUrl`" `"%1`""
Set-ItemProperty -Path $CmdKey -Name "(Default)" -Value $Command

Write-Host "Registered clio:// protocol handler -> $Command"
Write-Host "Test from PowerShell: Start-Process 'clio://pra/DEMO-PWR/event/AFW-MDP-A-FS'"
