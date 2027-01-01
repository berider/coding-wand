# The console on a Windows PC: registers its two Scheduled Tasks, the service's and the Bot's, which start at
# logon and run in the background, each as the part's supervisor (`console_desktop.py run service|bot`:
# restarts on exit 75 at once and after a crash in 10 s). The form of deploy\windows\install-task.ps1, the
# Bot's own. Run once, as yourself, after `console_desktop.py setup` (console\DESKTOP.md):
#   powershell -ExecutionPolicy Bypass -File deploy\console-desktop\install-tasks.ps1
#   powershell -ExecutionPolicy Bypass -File deploy\console-desktop\install-tasks.ps1 -Uninstall
# The tasks run only while you are logged on. They have no window: `conhost.exe --headless` gives Python a
# console that is not shown; -Window registers them with pythonw.exe instead, for a Windows whose conhost.exe
# does not know --headless. -Instance DIR: a console elsewhere than %LOCALAPPDATA%\coding-wand-console.
param(
    [string]$Repo = (Split-Path -Parent (Split-Path -Parent $PSScriptRoot)),
    [string]$Instance = "",
    [switch]$Uninstall,
    [switch]$Window
)
$ErrorActionPreference = "Stop"
# UTF-8 for this script's own runs of the program: piped, Python would print in the ANSI code page and fail on
# a profile path with letters outside it (the supervisors give their children PYTHONUTF8 themselves).
$env:PYTHONUTF8 = "1"
$python = Join-Path $Repo ".venv\Scripts\python.exe"
$pythonw = Join-Path $Repo ".venv\Scripts\pythonw.exe"
$program = Join-Path $Repo "deploy\console-desktop\console_desktop.py"
$tasks = [ordered]@{ service = "CodingWandConsoleService"; bot = "CodingWandConsoleBot" }
# A console from before the rename keeps its tasks' names: they are updated or removed under those, never doubled.
$before = [ordered]@{ service = "ZcbConsoleService"; bot = "ZcbConsoleBot" }
function Test-Tasks($names) { [bool]($names | Where-Object { Get-ScheduledTask -TaskName $_ -ErrorAction SilentlyContinue }) }
if (Test-Tasks $before.Values) {
    if (Test-Tasks $tasks.Values) { throw "tasks under both names, ZcbConsole... and CodingWandConsole...: take the ones that are not used away (Unregister-ScheduledTask -TaskName NAME), then run this again; nothing was changed" }
    $tasks = $before
}
$instanceArgs = @()
$instanceText = ""
if ($Instance) {
    $instanceArgs = @("--instance", $Instance)
    $instanceText = "--instance `"$Instance`" "
}

if ($Uninstall) {
    foreach ($name in $tasks.Values) {
        if (Get-ScheduledTask -TaskName $name -ErrorAction SilentlyContinue) {
            Unregister-ScheduledTask -TaskName $name -Confirm:$false
            Write-Host "task $name removed"
        }
    }
    # Ending a task ends its first process only; the supervisors are asked to stop the way `stop` asks.
    if (Test-Path $python) { & $python $program @instanceArgs stop }
    Write-Host "The console's data is left as it was."
    exit 0
}

if (-not (Test-Path $python)) { throw "no virtual environment at $python (in ${Repo}: uv venv .venv; uv pip install -e .)" }
# Exit 1 is "not set up"; 0 and 3 are a console that is there, running or not.
& $python $program @instanceArgs status | Out-Null
if ($LASTEXITCODE -ne 0 -and $LASTEXITCODE -ne 3) { throw "no console set up: run $program setup first (console\DESKTOP.md)" }
# A console started by hand is stopped first: the tasks' supervisors would find it running and end at once.
& $python $program @instanceArgs stop

$trigger = New-ScheduledTaskTrigger -AtLogOn -User $env:USERNAME
$settings = New-ScheduledTaskSettingsSet -ExecutionTimeLimit ([TimeSpan]::Zero) -RestartCount 3 -RestartInterval (New-TimeSpan -Minutes 1) `
    -StartWhenAvailable -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -Priority 4
foreach ($part in $tasks.Keys) {
    $name = $tasks[$part]
    $run = "`"$program`" $instanceText" + "run $part"
    if ($Window) {
        $action = New-ScheduledTaskAction -Execute $pythonw -Argument $run -WorkingDirectory $Repo
    } else {
        $action = New-ScheduledTaskAction -Execute "conhost.exe" -Argument "--headless `"$python`" $run" -WorkingDirectory $Repo
    }
    Register-ScheduledTask -TaskName $name -Action $action -Trigger $trigger -Settings $settings -Force | Out-Null
    Write-Host "task $name registered"
}
Start-ScheduledTask -TaskName $tasks["service"]
Start-Sleep -Seconds 5
Start-ScheduledTask -TaskName $tasks["bot"]
Start-Sleep -Seconds 5
& $python $program @instanceArgs status
Write-Host "Both tasks start at every logon. Stop until the next logon: $python $program ${instanceText}stop"
