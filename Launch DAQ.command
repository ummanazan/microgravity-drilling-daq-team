#!/bin/sh
# Orbital DAQ: the launcher on a Mac (the twin of Launch DAQ.cmd). Double-click it in Finder.
# One process starts the local server and opens the app window (a native macOS window with WebKit
# inside; if that cannot start, the default browser opens the same page). Close the app window and
# everything stops. The Terminal window that opens with it shows the app's log; it can stay in the
# background. The steps live in tools/app/orbital_daq_app.py.
# Recorded runs are saved in ~/OrbitalDAQ/runs unless Settings > Change data folder picked another folder
# (Settings in the app shows the folder).
cd "$(dirname "$0")" || exit 1
PY=".venv/bin/python"
if [ ! -x "$PY" ]; then
  echo "The project .venv is missing. Double-click Setup.command in this folder first, then try again."
  if [ -t 0 ]; then
    printf 'Press Return to close this window. '
    read -r _
  fi
  exit 1
fi
echo "Orbital DAQ is starting (http://127.0.0.1:8767/ unless .env sets another port)."
echo "Close the app window to stop it; this Terminal window then shows [Process completed]."
exec "$PY" tools/app/orbital_daq_app.py
