@echo off
rem Orbital DAQ: one-time setup for a fresh copy of the project. Double-click it, or run it from a
rem command prompt with options, for example:  Setup.cmd --no-firmware
rem It finds Python 3.13 (the py launcher first, then python on PATH), then runs
rem tools\setup_workspace.py, which creates .venv in this folder, installs requirements-lock.txt into it,
rem optionally sets up the firmware tools in .tools\arduino, and ends with the doctor
rem (python -m tools.doctor: one PASS / FAIL / INFO line per check). Running it again changes nothing.
rem Everything stays inside this folder: no PATH, registry, driver or global Python changes.
rem Options: --firmware / --no-firmware, --recreate-venv, --no-doctor, --yes, --no-pause.
setlocal
cd /d "%~dp0"
set "NOPAUSE="
echo %* | findstr /i /c:"--no-pause" >nul && set "NOPAUSE=1"
set "PY="
py -3.13 -c "import sys" >nul 2>&1 && set "PY=py -3.13"
if defined PY goto :found
python -c "import sys; sys.exit(0 if sys.version_info[:2] == (3, 13) else 1)" >nul 2>&1 && set "PY=python"
if defined PY goto :found
echo.
echo Python 3.13 was not found on this computer.
echo Install it from https://www.python.org/downloads/ (Windows installer, 64-bit, any 3.13.x;
echo the default options are fine, they include the py launcher), then double-click Setup.cmd again.
set "RC=2"
goto :end
:found
%PY% tools\setup_workspace.py %*
set "RC=%errorlevel%"
:end
echo.
if "%RC%"=="0" (echo Setup finished: everything is ready.) else (echo Setup finished with problems: read the FAIL lines and their fix: hints above.)
if not defined NOPAUSE pause
exit /b %RC%
