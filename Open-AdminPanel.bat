@echo off
rem Opens the GM panel signed in as the host (uses data\host_key.txt, which only this PC has).
set "KEY="
if exist "%~dp0data\host_key.txt" set /p KEY=<"%~dp0data\host_key.txt"
if defined KEY (start "" "http://127.0.0.1:10035/admin?key=%KEY%") else (start "" "http://127.0.0.1:10035/admin")
