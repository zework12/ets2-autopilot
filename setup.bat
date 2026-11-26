@echo off
rem Creates the Python environment for the autopilot in .venv (once).
chcp 65001 >nul
cd /d "%~dp0"
where python >nul 2>nul || (echo Python not found. Install Python 3.12 from python.org & exit /b 1)
echo Setting up Python environment, this takes a minute...
python -m venv .venv || exit /b 1
".venv\Scripts\python.exe" -m pip install -q --disable-pip-version-check -r requirements.txt || exit /b 1
echo Done.
