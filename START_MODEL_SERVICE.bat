@echo off
setlocal
chcp 65001 >nul
set "PYTHONUTF8=1"
set "PYTHONIOENCODING=utf-8"
cd /d "%~dp0"
if not exist ".venv\Scripts\python.exe" (
  echo Please copy all step 4 files into your original awft_model_check folder.
  pause
  exit /b 1
)
".venv\Scripts\python.exe" -u "model_web_service.py" --open-page
set "STEP_EXIT=%ERRORLEVEL%"
echo.
pause
exit /b %STEP_EXIT%
