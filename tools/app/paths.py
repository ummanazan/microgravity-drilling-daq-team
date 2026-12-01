"""Where Orbital DAQ finds its files. Every other module asks this one, so the answers are in one place.

There are two kinds of files:

1. Read-only files that ship with the app: the web pages (web/), the experiment definitions
   (projects/), the Teensy bench profile (hardware/) and the wiring document (docs/WIRING_BENCH.md).
   resource_root() is the folder that holds them:
     - run from the repo (python portable_server.py, Launch DAQ.cmd): the repo folder;
     - run as OrbitalDAQ.exe: PyInstaller unpacks the bundle into a temporary folder named in
       sys._MEIPASS and deletes it when the app exits. Nothing may be written there.

2. Writable files:
     - recorded runs: by default a per-user folder that OneDrive does not sync (default_data_dir()):
         Windows        C:\\Users\\<name>\\OrbitalDAQ\\runs   (%USERPROFILE%\\OrbitalDAQ\\runs)
         macOS, Linux   ~/OrbitalDAQ/runs
       Which folder is really used is decided in daq_settings.py, in this order:
         1. DAQ_DATA_DIR in the environment or in a .env file,
         2. the folder picked with Settings > Change data folder (saved in machine_settings_file()),
         3. the default above;
     - this computer's app settings (the saved data folder choice): machine_settings_file(), a small
       JSON file that stays on this machine;
     - app internals the user never needs to open (log file, the window's browser storage):
       %LOCALAPPDATA%\\OrbitalDAQ, on a Mac ~/Library/Application Support/OrbitalDAQ (app_internal_dir()).

Standard library only.
"""
import os
import sys
from pathlib import Path

APP_FOLDER_NAME = 'OrbitalDAQ'
REPO_ROOT = Path(__file__).resolve().parents[2]


def is_frozen():
    """True when running inside the PyInstaller-built OrbitalDAQ.exe."""
    return bool(getattr(sys, 'frozen', False)) and hasattr(sys, '_MEIPASS')


def resource_root():
    """Folder holding the read-only files that ship with the app (see the module notes)."""
    if is_frozen():
        return Path(sys._MEIPASS)
    return REPO_ROOT


def settings_root():
    """Folder where an optional .env settings file is read from: the repo folder, or for the .exe the
    folder that contains OrbitalDAQ.exe (never the temporary bundle folder)."""
    if is_frozen():
        return Path(sys.executable).resolve().parent
    return REPO_ROOT


def user_data_root():
    """~/OrbitalDAQ (on Windows C:\\Users\\<name>\\OrbitalDAQ): the folder the user opens to find their
    data. It sits directly in the home folder, not in Documents, because Documents is often moved into
    OneDrive and synced while a recording is being written."""
    return Path.home() / APP_FOLDER_NAME


def default_data_dir():
    """Default folder for recorded runs: ~/OrbitalDAQ/runs (C:\\Users\\<name>\\OrbitalDAQ\\runs)."""
    return user_data_root() / 'runs'


def app_internal_dir():
    """%LOCALAPPDATA%\\OrbitalDAQ: log file and the app window's browser storage. On a Mac
    ~/Library/Application Support/OrbitalDAQ, the standard place for app internals there, so they stay out of
    the ~/OrbitalDAQ data folder the user opens."""
    if sys.platform == 'darwin':
        return Path.home() / 'Library' / 'Application Support' / APP_FOLDER_NAME
    return Path(os.environ.get('LOCALAPPDATA') or Path.home()) / APP_FOLDER_NAME


def machine_settings_dir():
    """Folder for this computer's Orbital DAQ settings (not synced, not inside the data folder):
         Windows  %LOCALAPPDATA%\\OrbitalDAQ
         macOS    ~/Library/Application Support/OrbitalDAQ
         Linux    $XDG_CONFIG_HOME/OrbitalDAQ, normally ~/.config/OrbitalDAQ"""
    if sys.platform == 'win32':
        return app_internal_dir()
    if sys.platform == 'darwin':
        return Path.home() / 'Library' / 'Application Support' / APP_FOLDER_NAME
    return Path(os.environ.get('XDG_CONFIG_HOME') or Path.home() / '.config') / APP_FOLDER_NAME


def machine_settings_file():
    """settings.json in machine_settings_dir(); it remembers the folder chosen with Change data folder."""
    return machine_settings_dir() / 'settings.json'
