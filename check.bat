@echo off
chcp 65001 >nul
cd /d "%~dp0"
set PYTHONUTF8=1
set PYTHONIOENCODING=utf-8
if not exist ".venv\Scripts\python.exe" call setup.bat || exit /b 1
if not exist logs mkdir logs
".venv\Scripts\python.exe" -m tools.check_input --log logs\check_input.txt
pause
