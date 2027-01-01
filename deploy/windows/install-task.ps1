# Registers run-bot.ps1 as a Scheduled Task that starts at logon and keeps running in the
# background (what the systemd unit does on Linux). Run it once, as the user who installed
# the CLIs:  powershell -ExecutionPolicy Bypass -File deploy\windows\install-task.ps1
# The task runs only while that user is logged on. It runs on battery too, at normal priority.
# The task has no window: `conhost.exe --headless` gives PowerShell a console that isn't shown.
# With `-WindowStyle Hidden` alone, a terminal window can stay on the screen. That window is the Bot, and
# closing it ends the Bot. -Window registers the task that way all the same, for a Windows whose
# conhost.exe doesn't know --headless.
# For a second Bot of the same user, name its config.env with -EnvFile and give its task a name with
# -TaskName (required: under the first one's name it would replace that task). -LogFile says where its log
# goes. The default is <TaskName>.log beside the first one's, because two Bots must not share one log.
param(
    [string]$Repo = (Split-Path -Parent (Split-Path -Parent $PSScriptRoot)),
    [string]$TaskName = "CodingWand",
    [string]$EnvFile = "",
    [string]$LogFile = "",
    [switch]$Window
)
$paths = $ExecutionContext.SessionState.Path
# The log's directory (as in run-bot.ps1).
$logs = Join-Path $env:LOCALAPPDATA "coding-wand"
if ($EnvFile) {
    if (-not $PSBoundParameters.ContainsKey("TaskName")) { throw "-EnvFile is for a second Bot. Give its task a name too: -TaskName NAME" }
    if (-not (Test-Path -LiteralPath $EnvFile -PathType Leaf)) { throw "There's no file $EnvFile" }
    # Full paths: the task starts in another directory.
    $EnvFile = $paths.GetUnresolvedProviderPathFromPSPath($EnvFile)
    if (-not $LogFile) { $LogFile = Join-Path $logs "$TaskName.log" }
}
if ($LogFile) { $LogFile = $paths.GetUnresolvedProviderPathFromPSPath($LogFile) }
$script = Join-Path $Repo "deploy\windows\run-bot.ps1"
$run = "-NoProfile -ExecutionPolicy Bypass -File `"$script`" -Repo `"$Repo`""
if ($EnvFile) { $run += " -EnvFile `"$EnvFile`"" }
if ($LogFile) { $run += " -LogFile `"$LogFile`"" }
if ($Window) {
    $action = New-ScheduledTaskAction -Execute "powershell.exe" -Argument "-WindowStyle Hidden $run"
} else {
    $action = New-ScheduledTaskAction -Execute "conhost.exe" -Argument "--headless powershell.exe $run"
}
$trigger = New-ScheduledTaskTrigger -AtLogOn -User $env:USERNAME
$settings = New-ScheduledTaskSettingsSet -ExecutionTimeLimit ([TimeSpan]::Zero) -RestartCount 3 -RestartInterval (New-TimeSpan -Minutes 1) `
    -StartWhenAvailable -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -Priority 4
Register-ScheduledTask -TaskName $TaskName -Action $action -Trigger $trigger -Settings $settings -Force | Out-Null
Start-ScheduledTask -TaskName $TaskName
if (-not $LogFile) { $LogFile = Join-Path $logs "bot.log" }
Write-Host "The task $TaskName is registered and started. Its log: $LogFile"
