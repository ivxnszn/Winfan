@echo off
setlocal
cd /d "%~dp0"

rem One-click entry point. The PowerShell launcher discovers/repairs the local
rem runtime and starts WinFan as the current standard user. If the read-only
rem hardware backend is unavailable, WinFan labels its local demo data clearly.
powershell.exe -NoProfile -ExecutionPolicy Bypass -File "%~dp0scripts\launch.ps1"
if errorlevel 1 pause
