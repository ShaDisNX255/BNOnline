@echo off
setlocal
cd /d "%~dp0"
py -3 -c "import sys; sys.exit(sys.version_info < (3,11))" >nul 2>&1
if not errorlevel 1 (
  py -3 server.py %*
  goto done
)
python -c "import sys; sys.exit(sys.version_info < (3,11))" >nul 2>&1
if not errorlevel 1 (
  python server.py %*
  goto done
)
echo Install Python 3.11 or newer from https://www.python.org/downloads/windows/
echo Enable the Python launcher or add Python to PATH. Then reopen this file.
:done
pause
