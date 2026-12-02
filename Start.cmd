@echo off
setlocal
cd /d "%~dp0"
set "PYTHONUTF8=1"
set "PYTHONDONTWRITEBYTECODE=1"
python -c "import sys; sys.exit(sys.version_info < (3, 9))" >nul 2>&1
if not errorlevel 1 goto python
py -3 -c "import sys; sys.exit(sys.version_info < (3, 9))" >nul 2>&1
if not errorlevel 1 goto launcher
echo Python 3.9 or newer is required. Install Python and try again.
pause
exit /b 1

:python
python -m issue_radar serve --open
goto finished

:launcher
py -3 -m issue_radar serve --open

:finished
if not errorlevel 1 exit /b 0
echo Check the message above.
pause
exit /b 1
