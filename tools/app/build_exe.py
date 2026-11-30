"""Build dist/app/OrbitalDAQ.exe: the whole app in one double-clickable file.

Run from the project folder:
    .venv\\Scripts\\python.exe tools\\app\\build_exe.py

What it does: runs PyInstaller (installed in .venv, see tools/app/requirements-app.txt) on
tools/app/orbital_daq_app.py with
  --onefile   one .exe; when started it unpacks itself into a temporary folder (sys._MEIPASS),
              runs from there and deletes that folder on exit;
  --windowed  no console window;
  --icon      tools/app/orbital_daq.ico (drawn by make_icon.py).
PyInstaller follows the Python imports by itself. The non-Python files the server reads are listed
in data_files() below and land in the bundle at the same relative paths, where
tools/app/paths.resource_root() finds them. The large background videos (web/assets/videos/, not in
Git) are left out; the still textures are included.

Output: dist/app/OrbitalDAQ.exe. PyInstaller's working files go to dist/app-build/. Nothing else in
dist/ is touched. Nothing is installed; this only runs the PyInstaller already in .venv.
"""
import os
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
ENTRY = ROOT / 'tools' / 'app' / 'orbital_daq_app.py'
ICON = ROOT / 'tools' / 'app' / 'orbital_daq.ico'
DIST = ROOT / 'dist' / 'app'
WORK = ROOT / 'dist' / 'app-build'
NAME = 'OrbitalDAQ'

# Modules loaded in ways PyInstaller might not see: pywebview picks its Windows backend at run time,
# pyserial is imported only when the user scans or opens a USB port, and the Checks tab reuses the
# bring-up command line through `from . import __main__`, which PyInstaller's import scan skips (the
# first build without these three lacked tools.bringup.__main__, .stages and tools.daqlog.logcheck).
HIDDEN_IMPORTS = [
    'webview.platforms.winforms', 'webview.platforms.edgechromium', 'clr',
    'serial', 'serial.tools.list_ports', 'serial.tools.list_ports_windows', 'serial.win32',
    'tools.bringup.__main__', 'tools.bringup.stages', 'tools.daqlog.logcheck',
]
# Not needed by the app; leaving them out keeps the .exe smaller.
EXCLUDES = ['tkinter', 'webview.platforms.qt', 'webview.platforms.gtk', 'webview.platforms.cef',
            'webview.platforms.cocoa', 'webview.platforms.android']


def data_files():
    """(source file, folder inside the bundle) for every non-Python file the server reads."""
    files = []
    for path in sorted((ROOT / 'web').rglob('*')):
        relative = path.relative_to(ROOT)
        if path.is_file() and 'videos' not in relative.parts:      # web/assets/videos/ stays out
            files.append((path, relative.parent))
    files += [(path, Path('projects')) for path in sorted((ROOT / 'projects').glob('*.json'))]
    files.append((ROOT / 'hardware' / 'teensy41_bench_profile.json', Path('hardware')))  # /api/hardware/teensy41
    files.append((ROOT / 'docs' / 'WIRING_BENCH.md', Path('docs')))                     # Checks tab wiring rows
    files.append((ICON, Path('tools') / 'app'))                                          # window icon
    return files


def pyinstaller_command():
    command = [sys.executable, '-m', 'PyInstaller', str(ENTRY),
               '--name', NAME, '--onefile', '--windowed', '--noconfirm', '--clean',
               '--icon', str(ICON),
               '--paths', str(ROOT),                 # so daq_settings, portable_server, tools.* are found
               '--distpath', str(DIST), '--workpath', str(WORK), '--specpath', str(WORK)]
    for module in HIDDEN_IMPORTS:
        command += ['--hidden-import', module]
    for module in EXCLUDES:
        command += ['--exclude-module', module]
    for source, folder in data_files():
        command += ['--add-data', f'{source}{os.pathsep}{folder.as_posix()}']
    return command


def main():
    if not ICON.is_file():
        print(f'Missing {ICON}. Draw it first: .venv\\Scripts\\python.exe tools\\app\\make_icon.py')
        return 1
    missing = [str(source) for source, _ in data_files() if not source.is_file()]
    if missing:
        print('Missing files: ' + ', '.join(missing))
        return 1
    print(f'Building {NAME}.exe with {sys.executable}')
    started = time.monotonic()
    result = subprocess.run(pyinstaller_command(), cwd=str(ROOT))
    if result.returncode != 0:
        print(f'PyInstaller failed (exit code {result.returncode}).')
        return result.returncode
    exe = DIST / f'{NAME}.exe'
    size_mb = exe.stat().st_size / 1e6
    print(f'Built {exe}  ({size_mb:.1f} MB, {exe.stat().st_size} bytes) in {time.monotonic() - started:.0f} s')
    return 0


if __name__ == '__main__':
    sys.exit(main())
