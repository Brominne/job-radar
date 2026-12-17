$ErrorActionPreference = "Stop"
$base = "C:\Users\Administrator\qwen3-asr-service"
$py = "C:\Users\Administrator\anaconda3\envs\pytorch\python.exe"
$script = Join-Path $base "server.py"
$pidFile = Join-Path $base "logs\server.pid"

if (Test-Path $pidFile) {
    $oldPid = (Get-Content $pidFile -ErrorAction SilentlyContinue | Select-Object -First 1).Trim()
    if ($oldPid -and (Get-Process -Id $oldPid -ErrorAction SilentlyContinue)) {
        Write-Output "Qwen3-ASR service already running (PID $oldPid)"
        exit 0
    }
}

$startup = New-CimInstance -ClassName Win32_ProcessStartup -ClientOnly -Property @{ ShowWindow = [uint16]0 }
$cmd = "`"$py`" -u `"$script`""
$res = Invoke-CimMethod -ClassName Win32_Process -MethodName Create -Arguments @{
    CommandLine = $cmd
    CurrentDirectory = $base
    ProcessStartupInformation = $startup
}
if ($res.ReturnValue -ne 0) {
    throw "Win32_Process.Create failed with code $($res.ReturnValue)"
}
Set-Content -Path $pidFile -Value $res.ProcessId -Encoding ASCII
Write-Output "Started Qwen3-ASR service detached (PID $($res.ProcessId))"
