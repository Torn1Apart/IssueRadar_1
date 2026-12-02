@echo off
setlocal
cd /d "%~dp0"
set "PYTHONUTF8=1"
set "PYTHONDONTWRITEBYTECODE=1"
python -c "import sys; sys.exit(sys.version_info < (3, 9))" >nul 2>&1
if not errorlevel 1 goto python
py -3 -c "import sys; sys.exit(sys.version_info < (3, 9))" >nul 2>&1
if not errorlevel 1 goto launcher
echo Python 3.9 or newer is required.
exit /b 1

:python
python -m unittest discover -s tests -v
exit /b %errorlevel%

:launcher
py -3 -m unittest discover -s tests -v
exit /b %errorlevel%
