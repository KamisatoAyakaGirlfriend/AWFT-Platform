@echo off
setlocal
cd /d "%~dp0"
set PYTHONUTF8=1
set PYTHONIOENCODING=utf-8
if not exist ".venv\Scripts\python.exe" (
  echo Please copy this package into the original awft_model_check folder containing .venv.
  pause
  exit /b 1
)
".venv\Scripts\python.exe" -u install_next_plan.py
set "AWFT_PLAN_EXIT=%ERRORLEVEL%"
pause
exit /b %AWFT_PLAN_EXIT%
