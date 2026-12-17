$ErrorActionPreference = "Stop"
$taskName = "Qwen3ASRService"
$py = "C:\Users\Administrator\anaconda3\envs\pytorch\python.exe"
$script = "C:\Users\Administrator\qwen3-asr-service\server.py"
$workdir = "C:\Users\Administrator\qwen3-asr-service"

$action = New-ScheduledTaskAction -Execute $py -Argument "-u `"$script`"" -WorkingDirectory $workdir
$trigger = New-ScheduledTaskTrigger -AtLogOn -User $env:USERNAME
$settings = New-ScheduledTaskSettingsSet `
    -AllowStartIfOnBatteries `
    -DontStopIfGoingOnBatteries `
    -ExecutionTimeLimit ([TimeSpan]::Zero) `
    -RestartCount 3 `
    -RestartInterval (New-TimeSpan -Minutes 1) `
    -MultipleInstances IgnoreNew

Register-ScheduledTask -TaskName $taskName -Action $action -Trigger $trigger -Settings $settings -Force | Out-Null
Write-Output "Registered scheduled task: $taskName"
