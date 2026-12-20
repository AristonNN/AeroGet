@echo off
setlocal
cd /d "%~dp0"
python -B -X utf8 "%~dp0Start-Integrated-Preview.py" %*
if errorlevel 1 (
  echo AeroGet preview did not start.
  pause
  exit /b 1
)
