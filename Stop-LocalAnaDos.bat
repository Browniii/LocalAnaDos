@echo off
echo Stopping LocalAnaDos server and proxy...
powershell -NoProfile -Command "Get-CimInstance Win32_Process | Where-Object { ($_.Name -eq 'python.exe' -and $_.CommandLine -like '*server.app*') -or ($_.Name -eq 'mitmdump.exe' -and ($_.CommandLine -like '*LocalAnaDos*' -or $_.CommandLine -like '*18080*')) } | ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }"
echo Done.
pause
