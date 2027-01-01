# Runs Wand's Bot on Windows and starts it again the way systemd does on Linux.
# Exit status 75 means "/restart: start me again with the new code". Any other
# non-zero status is a crash, and the Bot is started again after 10 seconds. Ctrl+C stops the loop.
#   powershell -ExecutionPolicy Bypass -File deploy\windows\run-bot.ps1 [-Repo C:\code\coding-wand] [-EnvFile $env:USERPROFILE\.config\coding-wand\config.env] [-LogFile ...]
# The log goes to %LOCALAPPDATA%\coding-wand\bot.log by default (rotated at 5 MB), so the
# Scheduled Task, which has no window, still leaves something to read.
param(
    [string]$Repo = (Split-Path -Parent (Split-Path -Parent $PSScriptRoot)),
    [string]$EnvFile = "",
    [string]$LogFile = ""
)
function Get-OwnDirectory($parent) {
    $now = Join-Path $parent "coding-wand"
    return $now
}
if (-not $EnvFile) { $EnvFile = Join-Path (Get-OwnDirectory (Join-Path $env:USERPROFILE ".config")) "config.env" }
if (-not $LogFile) { $LogFile = Join-Path (Get-OwnDirectory $env:LOCALAPPDATA) "bot.log" }
$python = Join-Path $Repo ".venv\Scripts\python.exe"
if (-not (Test-Path $python)) { throw "There's no virtual environment at $python. Make it in ${Repo}: uv venv .venv; uv pip install -e ." }
$env:PYTHONPATH = Join-Path $Repo "src"
$env:PYTHONUTF8 = "1"
[Console]::OutputEncoding = [System.Text.Encoding]::UTF8
Set-Location $Repo
# Stopping the Scheduled Task ends only the task's first process, so the Bot watches its launcher and
# winds down when that is gone. The first process is this PowerShell, or the console host without a
# window that started it (install-task.ps1). Ending that one leaves this loop running, so both are
# named here. The Bot's log says which ids it watches ("watching the launcher"). If the task has no
# window and the log names only one id, the lookup below failed, and stopping the task won't stop the Bot.
$watch = @($PID)
try {
    $parent = (Get-CimInstance Win32_Process -Filter "ProcessId=$PID").ParentProcessId
    if ($parent -and (Get-Process -Id $parent -ErrorAction Stop).ProcessName -eq "conhost") { $watch += $parent }
} catch { }
$env:WAND_PARENT_PID = $watch -join ","
$env:ZCB_PARENT_PID = $env:WAND_PARENT_PID   # the old name, for when you go back to a version from before the rename
while ($true) {
    & $python -m coding_wand --env-file $EnvFile --log-file $LogFile listen
    $code = $LASTEXITCODE
    if ($code -eq 75) { Write-Host "Restart requested. Starting the Bot again."; continue }
    if ($code -eq 0) { Write-Host "The Bot exited normally."; break }
    Write-Host "The Bot exited with status $code. Starting it again in 10 seconds."
    Start-Sleep -Seconds 10
}
