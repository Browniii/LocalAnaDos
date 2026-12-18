@echo off
title LocalAnaDos - join a friend's server
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0Join-LocalAnaDos.ps1" %*
