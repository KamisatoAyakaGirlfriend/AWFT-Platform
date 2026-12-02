@echo off
setlocal
chcp 65001 >nul
set "PYTHONUTF8=1"
set "PYTHONIOENCODING=utf-8"
cd /d "%~dp0"
if not exist ".venv\Scripts\python.exe" (
  echo Please copy ALL package files into the original awft_model_check folder.
  pause
  exit /b 1
)
".venv\Scripts\python.exe" -u "auto_update_2026.py" --retry-import --install-schedule
set "AWFT_AUTO_EXIT=%ERRORLEVEL%"
echo.
pause
exit /b %AWFT_AUTO_EXIT%
