@echo off
rem Builds ets2ap.dll (needs Visual Studio Build Tools with C++).
setlocal
set VSWHERE="%ProgramFiles(x86)%\Microsoft Visual Studio\Installer\vswhere.exe"
for /f "usebackq tokens=*" %%i in (`%VSWHERE% -latest -products * -requires Microsoft.VisualStudio.Component.VC.Tools.x86.x64 -property installationPath`) do set VSDIR=%%i
if not defined VSDIR (
  echo Visual Studio Build Tools with C++ not found.
  exit /b 1
)
call "%VSDIR%\VC\Auxiliary\Build\vcvars64.bat" >nul || exit /b 1
cd /d "%~dp0"
if not exist build mkdir build
cl /nologo /O2 /MT /EHsc /W3 /std:c++17 /utf-8 /I sdk\include plugin.cpp /LD /Fe:build\ets2ap.dll /Fo:build\ /link /DEF:plugin.def || exit /b 1
echo OK: build\ets2ap.dll
