@echo off
powershell.exe -NoProfile -ExecutionPolicy Bypass -File "%~dp0scripts\open-latest.ps1" -Dashboard
if errorlevel 1 pause
