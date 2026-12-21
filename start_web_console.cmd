@echo off
powershell.exe -NoProfile -ExecutionPolicy Bypass -File "%~dp0start_web_console.ps1"
if errorlevel 1 pause
