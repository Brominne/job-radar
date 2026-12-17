# Installs the AI review sweep loop for this user: a Startup-folder shortcut that runs
# deploy/desktop/review-sweep.py with pythonw (no window) at every logon, and starts it now.
# No admin rights needed. Remove: delete the shortcut and stop the pythonw process
# (its pid is in ~/review-lab/sweep-loop.pid).
$py   = "C:\msys64\ucrt64\bin\pythonw.exe"
$repo = Split-Path -Parent (Split-Path -Parent $PSScriptRoot)
$script = Join-Path $repo "deploy\desktop\review-sweep.py"
$lnk  = Join-Path ([Environment]::GetFolderPath("Startup")) "JobRadar review sweep.lnk"
$sh   = New-Object -ComObject WScript.Shell
$s    = $sh.CreateShortcut($lnk)
$s.TargetPath = $py
$s.Arguments = "`"$script`""
$s.WorkingDirectory = $repo
$s.Description = "Job Radar: AI review sweep every 5 hours"
$s.Save()
Start-Process -FilePath $py -ArgumentList "`"$script`"" -WorkingDirectory $repo
"installed: $lnk"
