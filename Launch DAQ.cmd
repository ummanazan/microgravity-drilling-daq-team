@echo off
rem Orbital DAQ: the one launcher from the project folder. It does the same as OrbitalDAQ.exe:
rem one process starts the local server and opens the app window (no console, no browser).
rem Close the window and everything stops. The steps live in tools\app\orbital_daq_app.py.
rem Recorded runs are saved in %USERPROFILE%\OrbitalDAQ\runs unless Settings > Change data folder
rem picked another folder (Settings in the app shows the folder).
cd /d "%~dp0"
set "PYW=.venv\Scripts\pythonw.exe"
rem Without the project .venv the app may still open (Edge window instead of the desktop window),
rem but USB devices need its pyserial and the desktop window needs its pywebview (Setup.cmd makes it).
if not exist "%PYW%" set "PYW=pythonw"
start "" "%PYW%" tools\app\orbital_daq_app.py
if errorlevel 1 (
  echo Could not start Python. Double-click Setup.cmd in this folder first, then try again.
  pause
)
