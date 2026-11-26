@echo off
rem Starts the autopilot. The console goes minimized so it never covers the game
rem or steals its focus (a game without focus ignores the autopilot).
if not "%AP_MIN%"=="1" (
    set "AP_MIN=1"
    start "ETS2 Autopilot" /min cmd /c ""%~f0" %*"
    exit /b
)
chcp 65001 >nul
cd /d "%~dp0"
set PYTHONUTF8=1
set PYTHONIOENCODING=utf-8
if not exist ".venv\Scripts\python.exe" call setup.bat || exit /b 1
".venv\Scripts\python.exe" -m autopilot %*
if errorlevel 1 pause
