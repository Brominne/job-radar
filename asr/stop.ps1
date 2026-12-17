$base = "C:\Users\Administrator\qwen3-asr-service"
$pidFile = Join-Path $base "logs\server.pid"

if (Test-Path $pidFile) {
    $oldPid = (Get-Content $pidFile -ErrorAction SilentlyContinue | Select-Object -First 1).Trim()
    if ($oldPid) {
        Stop-Process -Id $oldPid -Force -ErrorAction SilentlyContinue
    }
    Remove-Item $pidFile -Force -ErrorAction SilentlyContinue
}

Get-CimInstance Win32_Process | Where-Object {
    ($_.Name -eq "llama-server.exe" -and $_.CommandLine -like "*Qwen3-ASR*") -or
    ($_.Name -eq "python.exe" -and $_.CommandLine -like "*qwen3-asr-service*server.py*")
} | ForEach-Object {
    Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue
}
Write-Output "Stopped Qwen3-ASR service"
