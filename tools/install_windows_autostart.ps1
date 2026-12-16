<#
.SYNOPSIS
Registers or removes a Windows Task Scheduler job so ForexAI_Assistant starts silently at user logon.
Runs in the signed-in user session (required for MetaTrader 5 IPC) at $0 cost.
#>
param(
    [switch]$Uninstall
)

$TaskName = "ForexAI_Assistant"
$Root = Split-Path -Parent $PSScriptRoot
$PythonW = Join-Path $Root ".venv\Scripts\pythonw.exe"
$MainPy = Join-Path $Root "main.py"

if ($Uninstall) {
    Unregister-ScheduledTask -TaskName $TaskName -Confirm:$false -ErrorAction SilentlyContinue
    Write-Host "Removed scheduled task '$TaskName'."
    exit 0
}

if (-not (Test-Path $PythonW)) {
    throw "Missing $PythonW. Run setup_windows.bat (or py -m venv .venv) first."
}

$Action = New-ScheduledTaskAction -Execute $PythonW -Argument "`"$MainPy`"" -WorkingDirectory $Root
$Trigger = New-ScheduledTaskTrigger -AtLogOn -User $env:USERNAME
$Trigger.Delay = "PT30S"
$Principal = New-ScheduledTaskPrincipal -UserId $env:USERNAME -LogonType Interactive -RunLevel Limited
$Settings = New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -StartWhenAvailable

Register-ScheduledTask -TaskName $TaskName -Action $Action -Trigger $Trigger -Principal $Principal -Settings $Settings -Force | Out-Null
Write-Host "Installed '$TaskName' to start silently at Windows logon (with 30s delay for MT5)."
Write-Host "To run it immediately: Start-ScheduledTask -TaskName '$TaskName'"
Write-Host "To remove it: powershell -ExecutionPolicy Bypass -File `"$PSCommandPath`" -Uninstall"
