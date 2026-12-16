# Bootstrap Edge Node runtime (uv + Python >= 3.11) and schedule sync/update tasks on Windows.
param(
    [string]$EdgeRoot = (Split-Path -Parent $PSScriptRoot)
)

$ErrorActionPreference = "Stop"

if (-not (Get-Command uv -ErrorAction SilentlyContinue)) {
    Write-Host "Installing uv..."
    irm https://astral.sh/uv/install.ps1 | iex
}

uv python install 3.11

$env:PYTHONPATH = $EdgeRoot
uv run --python 3.11 --no-project --offline python -c "from tools.common.env import cache_python_executable; print(cache_python_executable())"

$EdgeCmd = Join-Path $EdgeRoot "bin\edge.cmd"
$SyncAction = New-ScheduledTaskAction -Execute "cmd.exe" -Argument "/c `"$EdgeCmd`" node sync"
$SyncTrigger = New-ScheduledTaskTrigger -Once -At (Get-Date).AddMinutes(1) -RepetitionInterval (New-TimeSpan -Minutes 15)
Register-ScheduledTask -TaskName "EdgeNodeSync" -Action $SyncAction -Trigger $SyncTrigger -Force | Out-Null

$UpdateAction = New-ScheduledTaskAction -Execute "cmd.exe" -Argument "/c `"$EdgeCmd`" node update"
$UpdateTrigger = New-ScheduledTaskTrigger -Daily -At 09:00
Register-ScheduledTask -TaskName "EdgeNodeUpdate" -Action $UpdateAction -Trigger $UpdateTrigger -Force | Out-Null

Write-Host "Edge node setup complete (uv + Python 3.11 + ScheduledTasks)."
