@echo off
setlocal
chcp 65001 >nul
cd /d "%~dp0"
powershell.exe -NoProfile -ExecutionPolicy Bypass -File "%~dp0manage_awft_schedule.ps1" -Mode Remove
set "AWFT_AUTO_EXIT=%ERRORLEVEL%"
echo.
pause
exit /b %AWFT_AUTO_EXIT%
