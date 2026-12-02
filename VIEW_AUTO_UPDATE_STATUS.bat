@echo off
setlocal
chcp 65001 >nul
set "PYTHONUTF8=1"
set "PYTHONIOENCODING=utf-8"
cd /d "%~dp0"
if exist ".venv\Scripts\python.exe" ".venv\Scripts\python.exe" "auto_update_2026.py" --status
powershell.exe -NoProfile -ExecutionPolicy Bypass -File "%~dp0manage_awft_schedule.ps1" -Mode Status
echo.
pause
