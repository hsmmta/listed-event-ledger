[CmdletBinding(SupportsShouldProcess)]
param([ValidateRange(1, 24)][int]$Hours = 2)
$ErrorActionPreference = 'Stop'
$project = Split-Path -Parent $PSScriptRoot
$python = (Get-Command python -CommandType Application | Select-Object -First 1).Source
$action = New-ScheduledTaskAction -Execute $python -Argument '-X utf8 -m src.ingest.collect' -WorkingDirectory $project
$periodic = New-ScheduledTaskTrigger -Once -At ((Get-Date).AddMinutes(1)) -RepetitionInterval (New-TimeSpan -Hours $Hours)
$settings = New-ScheduledTaskSettingsSet -StartWhenAvailable -MultipleInstances IgnoreNew -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries
$name = 'ListedEventLedger-Collection'
if ($PSCmdlet.ShouldProcess($name, 'Register collection task for current user')) {
    Register-ScheduledTask -TaskName $name -Action $action -Trigger $periodic -Settings $settings -ErrorAction Stop
}
