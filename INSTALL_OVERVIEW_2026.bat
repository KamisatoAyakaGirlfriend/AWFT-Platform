@echo off
setlocal
chcp 65001 >nul
set "PYTHONUTF8=1"
set "PYTHONIOENCODING=utf-8"
cd /d "%~dp0"
if not exist ".venv\Scripts\python.exe" (
  echo Please copy all files into the original awft_model_check folder.
  pause
  exit /b 1
)
".venv\Scripts\python.exe" -u "install_overview_2026.py" %*
set "AWFT_EXIT_CODE=%ERRORLEVEL%"
echo.
pause
exit /b %AWFT_EXIT_CODE%
