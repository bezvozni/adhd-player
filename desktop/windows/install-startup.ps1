[CmdletBinding()]
param(
    [string]$Python = (Get-Command python.exe -CommandType Application -ErrorAction Stop).Source
)

$ErrorActionPreference = 'Stop'
$taskName = 'ADHD Player'
$legacyTaskNames = @('Music That Works')
$identity = [System.Security.Principal.WindowsIdentity]::GetCurrent()
$pythonPath = (Resolve-Path -LiteralPath $Python).Path
$pythonw = Join-Path (Split-Path -Parent $pythonPath) 'pythonw.exe'
if (!(Test-Path -LiteralPath $pythonw -PathType Leaf)) {
    throw "pythonw.exe is missing next to $pythonPath"
}
$root = (Resolve-Path -LiteralPath (Join-Path $PSScriptRoot '..\..')).Path   # the player checkout
$player = Join-Path $root 'music.py'
$arguments = '-X utf8 -B "' + $player + '" ensure-worker'
$existing = Get-ScheduledTask -TaskName $taskName -TaskPath '\' -ErrorAction SilentlyContinue
if ($existing -and (@($existing.Actions).Count -ne 1 -or $existing.Actions.Arguments -ne $arguments)) {
    throw "An unrelated scheduled task already uses the name $taskName"
}

$action = New-ScheduledTaskAction -Execute $pythonw -Argument $arguments -WorkingDirectory $root
$logon = New-ScheduledTaskTrigger -AtLogOn -User $identity.User.Value
$recovery = New-ScheduledTaskTrigger -Once -At (Get-Date).AddMinutes(1) -RepetitionInterval (New-TimeSpan -Minutes 1)
$principal = New-ScheduledTaskPrincipal -UserId $identity.User.Value -LogonType Interactive -RunLevel Limited
$settings = New-ScheduledTaskSettingsSet -StartWhenAvailable -MultipleInstances IgnoreNew -Priority 5 `
    -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -ExecutionTimeLimit ([TimeSpan]::Zero)
$definition = @{
    TaskName = $taskName
    TaskPath = '\'
    Action = $action
    Trigger = @($logon, $recovery)
    Principal = $principal
    Settings = $settings
}
if ($existing) {
    Set-ScheduledTask @definition
} else {
    Register-ScheduledTask @definition -Description "Keep the $taskName (Music That Works) local server available."
}
foreach ($oldName in $legacyTaskNames) {
    if ($oldName -eq $taskName) { continue }
    $oldTask = Get-ScheduledTask -TaskName $oldName -TaskPath '\' -ErrorAction SilentlyContinue
    if ($oldTask -and @($oldTask.Actions).Count -eq 1 -and $oldTask.Actions.Arguments -eq $arguments) {
        Unregister-ScheduledTask -TaskName $oldName -TaskPath '\' -Confirm:$false
    }
}
