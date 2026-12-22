@echo off
setlocal
cd /d "%~dp0"
py -3 -c "import sys,struct; sys.exit(sys.version_info < (3,11) or struct.calcsize('P') != 8)" >nul 2>&1
if not errorlevel 1 (
  py -3 prepare_phase3.py %*
  goto done
)
python -c "import sys,struct; sys.exit(sys.version_info < (3,11) or struct.calcsize('P') != 8)" >nul 2>&1
if not errorlevel 1 (
  python prepare_phase3.py %*
  goto done
)
echo Python 3.11 or newer, 64-bit, is required.
:done
pause
