#!/bin/sh
# Orbital DAQ: one-time setup on a Mac for a fresh copy of the project. Double-click it in Finder, or run
# it in Terminal from the project folder with options, for example:  ./Setup.command --recreate-venv
# The macOS twin of Setup.cmd. It finds Python 3.13 (python.org's install path first, then python3.13 on
# PATH, Homebrew's paths, then python3 if that is 3.13), then runs tools/setup_workspace.py, which creates
# .venv in this folder, installs requirements-lock-macos.txt into it, optionally sets up the firmware
# tools in .tools/arduino (the macOS builds of arduino-cli 1.5.1 and Teensy core 1.62.0; it asks, like
# Setup.cmd), and ends with the doctor (python -m tools.doctor: one PASS / FAIL / INFO line per check).
# Running it again changes nothing.
# Everything stays inside this folder: no PATH, shell profile, Homebrew, conda or global Python changes.
# Options: --firmware / --no-firmware, --recreate-venv, --no-doctor, --yes, --no-pause.
cd "$(dirname "$0")" || exit 1
NOPAUSE=""
for arg in "$@"; do
  [ "$arg" = "--no-pause" ] && NOPAUSE=1
done
PY=""
for candidate in /Library/Frameworks/Python.framework/Versions/3.13/bin/python3 python3.13 \
                 /opt/homebrew/bin/python3.13 /usr/local/bin/python3.13 python3; do
  if command -v "$candidate" >/dev/null 2>&1 && \
     "$candidate" -c 'import sys; sys.exit(0 if sys.version_info[:2] == (3, 13) else 1)' >/dev/null 2>&1; then
    PY="$candidate"
    break
  fi
done
if [ -z "$PY" ]; then
  echo
  echo "Python 3.13 was not found on this Mac."
  echo "Install it from https://www.python.org/downloads/ (macOS 64-bit universal2 installer, any 3.13.x;"
  echo "the default options are fine), then double-click Setup.command again."
  RC=2
else
  "$PY" tools/setup_workspace.py "$@"
  RC=$?
fi
echo
if [ "$RC" -eq 0 ]; then
  echo "Setup finished: everything is ready."
else
  echo "Setup finished with problems: read the FAIL lines and their fix: hints above."
fi
if [ -z "$NOPAUSE" ] && [ -t 0 ]; then
  printf 'Press Return to close this window. '
  read -r _
fi
exit "$RC"
