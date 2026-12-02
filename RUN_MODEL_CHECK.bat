@echo off
setlocal
cd /d "%~dp0"
set "PYTHONUTF8=1"
set "PYTHONIOENCODING=utf-8"
chcp 65001 >nul
where py >nul 2>nul
if not errorlevel 1 (
    for %%V in (3.12 3.11 3.13 3.14 3.10) do (
        py -%%V -c "import sys" >nul 2>nul
        if not errorlevel 1 (
            py -%%V bootstrap.py
            goto finished
        )
    )
)
where python >nul 2>nul
if not errorlevel 1 (
    python bootstrap.py
    goto finished
)
echo Python was not found. Please install Python 3.12 and run this file again.
echo https://www.python.org/downloads/windows/
set "MODEL_CHECK_EXIT=1"
goto hold
:finished
set "MODEL_CHECK_EXIT=%ERRORLEVEL%"
if not "%MODEL_CHECK_EXIT%"=="0" echo Check failed. Keep setup_and_check.log or a screenshot of this window.
:hold
echo.
pause
exit /b %MODEL_CHECK_EXIT%
