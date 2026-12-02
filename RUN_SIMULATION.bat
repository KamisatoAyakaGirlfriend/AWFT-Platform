@echo off
setlocal
chcp 65001 >nul
set "PYTHONUTF8=1"
set "PYTHONIOENCODING=utf-8"
cd /d "%~dp0"
if not exist ".venv\Scripts\python.exe" (
  echo Please copy these files into your original awft_model_check folder.
  echo Run RUN_MODEL_CHECK.bat first if the environment is missing.
  pause
  exit /b 1
)
".venv\Scripts\python.exe" -u "simulate_bootstrap.py" %* --open-report
set "STEP_EXIT=%ERRORLEVEL%"
echo.
pause
exit /b %STEP_EXIT%
