"""Workspace doctor: is this computer ready to run, test and build Orbital DAQ? One line per check.

Run from the repo folder:
  .venv\\Scripts\\python.exe -m tools.doctor [--json]       (Windows)
  .venv/bin/python -m tools.doctor [--json]                (macOS)
It uses only the standard library, so any Python 3 can run it when the .venv is missing or broken:
  py -3 -m tools.doctor   (Windows)      python3 -m tools.doctor   (macOS)

Each line is PASS, FAIL or INFO, then the check name and what was found. A FAIL line is followed by
one `fix:` line. INFO is never a failure (an optional part that is not set up, or the Teensy not
plugged in). The last line is `DOCTOR: PASS (n checks)` or `DOCTOR: FAIL (k failed)`; the exit code
is 0 or 1. docs/READING_THE_CHECKS.md explains every line.

What it touches: it runs the .venv Python (to read its version, its packages and the serial port
list, and to load the window backend without opening a window: Edge WebView2 through pythonnet on
Windows, WebKit through pyobjc on macOS) and, when the firmware tools are set up, `arduino-cli version`
(Windows and macOS). On macOS it also runs /usr/bin/file on the Teensy loader tool (teensy_post_compile)
to read its CPU architectures and, on Apple silicon when that tool has no arm64 code, /usr/bin/arch to
see whether Rosetta 2 can run it. The data-folder
check creates and deletes one empty temporary file in that folder. Serial ports are listed, never opened. Nothing is installed or changed.
"""
import argparse
import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from tools import setup_firmware_tools as firmware  # noqa: E402
from tools import setup_workspace as setup  # noqa: E402
from tools.lock_requirements import parse_lock  # noqa: E402

WEBVIEW2_URL = 'https://developer.microsoft.com/microsoft-edge/webview2/'
VIDEOS = ('moon.webm', 'mars.webm', 'space.webm', 'earth.webm')
WINDOW_PROBE = ('from webview.platforms import winforms\n'
                'print("RENDERER:" + str(getattr(winforms, "renderer", None)))\n')
# macOS: pywebview's Cocoa backend (WKWebView through pyobjc). Importing it loads AppKit and WebKit and creates
# the application object, but opens no window.
MAC_WINDOW_PROBE = ('from webview.platforms import cocoa\n'
                    'print("RENDERER:" + str(getattr(cocoa, "renderer", None)))\n')
PASS, FAIL, INFO = 'PASS', 'FAIL', 'INFO'


class Check(SimpleNamespace):
    """One result line: name, status (PASS/FAIL/INFO), detail and, for FAIL, a fix."""

    def __init__(self, name, status, detail, fix=None):
        super().__init__(name=name, status=status, detail=detail, fix=fix)


def _version(parts):
    return '.'.join(str(p) for p in parts)


def check_python(root=ROOT, run=subprocess.run):
    """The base Python 3.13 the .venv is built on (from .venv/pyvenv.cfg), or one setup would find."""
    want = _version(setup.PYTHON_VERSION)
    fix = f'install Python {want} (64-bit) from {setup.PYTHON_URL}, then run {setup.SETUP} again'
    cfg = setup.read_pyvenv_cfg(Path(root) / '.venv')
    if cfg.get('home'):
        home = Path(cfg['home'])
        version = cfg.get('version') or cfg.get('version_info', '')
        exe = home / ('python.exe' if os.name == 'nt' else 'python3')
        if not exe.exists():
            return Check('python', FAIL, f'the .venv was built on {home}, which no longer has Python', fix)
        if not version.startswith(want + '.'):
            return Check('python', FAIL, f'the .venv was built on Python {version or "unknown"}, need {want}',
                         f'run {setup.SETUP} --recreate-venv with Python {want} installed')
        return Check('python', PASS, f'Python {version} ({home})')
    cmd, version, exe, others = setup.find_python(run)
    if cmd:
        return Check('python', PASS, f'Python {_version(version)} ({exe}), found with: {" ".join(cmd)}')
    seen = f'; found only {", ".join(others)}' if others else ''
    tried = ' or '.join(' '.join(c) for c in setup.python_candidates())
    return Check('python', FAIL, f'no Python {want} found ({tried}){seen}', fix)


def check_venv(probe, root=ROOT):
    venv = Path(root) / '.venv'
    py = setup.venv_python(venv)
    if not venv.exists():
        return Check('.venv', FAIL, f'{venv} does not exist', f'run {setup.SETUP} (it creates the .venv)')
    if probe is None:
        return Check('.venv', FAIL, f'{py} is missing or does not run', f'run {setup.SETUP} --recreate-venv')
    version = tuple(probe['version'])
    if version[:2] != setup.PYTHON_VERSION:
        return Check('.venv', FAIL, f'Python {_version(version)}, need {_version(setup.PYTHON_VERSION)}',
                     f'run {setup.SETUP} --recreate-venv')
    return Check('.venv', PASS, f'Python {_version(version)} ({py})')


def check_packages(probe, lock=None):
    """One line per pinned package, plus an INFO line for packages the lock does not list."""
    lock = Path(lock or setup.LOCK)
    try:
        pins = parse_lock(lock.read_text(encoding='utf-8'))
    except OSError as error:
        return [Check('packages', FAIL, f'cannot read {lock.name}: {error}', 'restore the file from Git (git checkout)')]
    if probe is None:
        return [Check('packages', FAIL, f'cannot check {len(pins)} pinned packages: the .venv does not run',
                      f'run {setup.SETUP} (fix the .venv line first)')]
    wrong, extras = setup.compare_packages(pins, probe['packages'])
    bad = {setup.normalize(n): have for n, _, have in wrong}
    rows = []
    for name, version in pins:
        key = setup.normalize(name)
        if key not in bad:
            rows.append(Check(f'pkg {name}', PASS, version))
        elif bad[key] is None:
            rows.append(Check(f'pkg {name}', FAIL, f'not installed (lock: {version})', f'run {setup.SETUP}'))
        else:
            rows.append(Check(f'pkg {name}', FAIL, f'{bad[key]} installed, lock says {version}', f'run {setup.SETUP}'))
    if extras:
        rows.append(Check('pkg extras', INFO, 'installed but not in the lock (harmless): ' + ', '.join(extras)))
    return rows


def check_window(probe, root=ROOT, run=subprocess.run, platform=sys.platform):
    """pywebview loads its native backend (no window is opened): on Windows the Windows Forms backend must pick
    Edge WebView2; on macOS the Cocoa backend (WKWebView). Other systems: INFO (the app opens in a browser)."""
    if platform == 'darwin':
        return check_mac_window(probe, root, run)
    if platform != 'win32':
        return Check('window', INFO, f'{platform}: no desktop window here; Launch opens the app in the default browser')
    if probe is None:
        return Check('window', FAIL, 'cannot check: the .venv does not run', 'run Setup.cmd (fix the .venv line first)')
    py = setup.venv_python(Path(root) / '.venv')
    try:
        result = run([str(py), '-I', '-c', WINDOW_PROBE], capture_output=True, text=True, timeout=120, cwd=str(root))
    except (OSError, subprocess.SubprocessError) as error:
        return Check('window', FAIL, f'could not run the window probe: {error}', 'run Setup.cmd')
    renderer = next((ln[len('RENDERER:'):] for ln in (result.stdout or '').splitlines() if ln.startswith('RENDERER:')),
                    None)
    if renderer is None:
        tail = ((result.stderr or '').strip().splitlines() or ['no output'])[-1]
        return Check('window', FAIL, f'pywebview backend did not load: {tail}',
                     'run Setup.cmd (pywebview/pythonnet); Launch DAQ.cmd falls back to an Edge window meanwhile')
    if renderer != 'edgechromium':
        return Check('window', FAIL, f'pywebview would use {renderer!r}: Microsoft Edge WebView2 Runtime not found',
                     f'install the WebView2 Runtime from {WEBVIEW2_URL} (Launch DAQ.cmd uses an Edge window meanwhile)')
    return Check('window', PASS, 'pywebview 6 backend loads (pythonnet + Edge WebView2); no window opened')


def check_mac_window(probe, root=ROOT, run=subprocess.run):
    """macOS: pywebview's Cocoa backend loads and reports WKWebView (pyobjc's AppKit and WebKit). No window."""
    if probe is None:
        return Check('window', FAIL, 'cannot check: the .venv does not run', 'run Setup.command (fix the .venv line first)')
    py = setup.venv_python(Path(root) / '.venv')
    try:
        result = run([str(py), '-I', '-c', MAC_WINDOW_PROBE], capture_output=True, text=True, timeout=120,
                     cwd=str(root))
    except (OSError, subprocess.SubprocessError) as error:
        return Check('window', FAIL, f'could not run the window probe: {error}', 'run Setup.command')
    renderer = next((ln[len('RENDERER:'):] for ln in (result.stdout or '').splitlines() if ln.startswith('RENDERER:')),
                    None)
    if renderer != 'wkwebview':
        tail = ((result.stderr or '').strip().splitlines() or ['no output'])[-1]
        detail = f'pywebview would use {renderer!r}' if renderer else f'pywebview Cocoa backend did not load: {tail}'
        return Check('window', FAIL, detail,
                     'run Setup.command (pywebview/pyobjc); Launch DAQ.command opens the default browser meanwhile')
    return Check('window', PASS, 'pywebview 6 Cocoa backend loads (pyobjc + WebKit WKWebView); no window opened')


def _host(platform):
    """The toolchain host key for `platform`: this machine's own (firmware.HOST) for the same system."""
    other = firmware.host_key(platform)
    same = bool(other and firmware.HOST) and other.split('-')[0] == firmware.HOST.split('-')[0]
    return firmware.HOST if platform == sys.platform or same else other


def check_firmware(tools=None, run=subprocess.run, platform=sys.platform):
    """arduino-cli 1.5.1 and Teensy core 1.62.0 in .tools/arduino, on Windows and macOS. Absent entirely =
    INFO (optional). Where no toolchain is pinned (Linux) both lines are INFO."""
    if not setup.firmware_supported(platform):
        hint = 'Windows and macOS only: compile and flash the Teensy on one of those; everything else works here'
        return [Check('arduino-cli', INFO, hint), Check('teensy core', INFO, hint)]
    host = _host(platform)
    tools = tools or firmware.TOOLS
    paths = firmware.layout(tools, host)
    want_cli, want_core = firmware.CLI_VERSION, firmware.TEENSY_CORE
    name = setup.setup_name(platform)
    fix = f'run {name} --firmware'
    if not paths['exe'].exists():
        hint = f'optional, needed only to compile or flash the Teensy; add with {name} --firmware'
        return [Check('arduino-cli', INFO, f'not set up ({hint})'),
                Check('teensy core', INFO, f'not set up ({hint})')]
    rows = []
    want_sha = firmware.expected_exe_sha256(tools, host)
    if want_sha is None:
        rows.append(Check('arduino-cli', FAIL, f"cannot verify {paths['exe']}: the pinned archive "
                                               f"{paths['archive'].name} is missing or differs from its SHA-256",
                          f'{fix} (it downloads the pinned archive again and compares)'))
    elif firmware.sha256(paths['exe']) != want_sha:
        rows.append(Check('arduino-cli', FAIL, f"{paths['exe']} is not the pinned {want_cli} (hash differs)",
                          f"move {paths['exe']} away, then {fix}"))
    else:
        try:
            result = run([str(paths['exe']), 'version'], capture_output=True, text=True, timeout=60,
                         env=firmware.arduino_env(paths['tools']))
            reported = (result.stdout or '').strip()
        except (OSError, subprocess.SubprocessError) as error:
            reported = f'did not run: {error}'
        if want_cli not in reported:
            rows.append(Check('arduino-cli', FAIL, f'expected {want_cli}, got: {reported or "no output"}', fix))
        elif firmware._read_json(paths['config']) != firmware.settings_for(paths['tools']):
            rows.append(Check('arduino-cli', FAIL, f"{want_cli}, but {paths['config'].name} is missing or points elsewhere",
                              f"delete {paths['config']}, then {fix}"))
        else:
            rows.append(Check('arduino-cli', PASS, f'{want_cli} (hash matches the pin; project-local config)'))
    hardware = paths['data'] / 'packages' / 'teensy' / 'hardware' / 'avr'
    compilers = sorted((paths['data'] / 'packages' / 'teensy' / 'tools' / 'teensy-compile').glob(
        '*/arm/bin/arm-none-eabi-gcc*'))
    if (paths['platform'] / 'platform.txt').is_file() and compilers:
        detail = f'{want_core} with the arm-none-eabi compiler ({compilers[0].parents[2].name})'
        if firmware.is_mac(host):
            ok, arch = firmware.loader_architecture(tools, run, host)
            if not ok:
                rows.append(Check('teensy core', FAIL, f'{detail}; {arch}',
                                  'install Rosetta 2 (softwareupdate --install-rosetta), then run the doctor again'))
                return rows
            detail += f'; {arch}'
        rows.append(Check('teensy core', PASS, detail))
    elif (paths['platform'] / 'platform.txt').is_file():
        rows.append(Check('teensy core', FAIL, f'{want_core} installed but its compiler (teensy-compile) is missing', fix))
    else:
        found = sorted(p.name for p in hardware.glob('*') if p.is_dir()) if hardware.is_dir() else []
        detail = f'{want_core} not installed' + (f' (found {", ".join(found)})' if found else '')
        rows.append(Check('teensy core', FAIL, detail, fix))
    return rows


def check_folder_path(root=ROOT, tools=None, platform=sys.platform):
    """The project folder path must be short enough for the Teensy compiler (Windows path limit)."""
    limit = firmware.MAX_ROOT_CHARS
    length = len(str(root))
    if not setup.firmware_supported(platform) or not firmware.path_limit_applies(_host(platform)):
        return Check('folder path', INFO, f'{length} characters; the length limit only matters for compiling '
                                          'firmware on Windows')
    if firmware.root_path_ok(root):
        return Check('folder path', PASS, f'{length} characters (the Teensy compiler needs {limit} or fewer)')
    where = f'{length} characters ({root}), over the {limit} the Teensy compiler can handle'
    if not firmware.layout(tools or Path(root) / '.tools' / 'arduino')['exe'].exists():
        return Check('folder path', INFO, f'{where}: fine for the app, but firmware cannot be compiled from here')
    return Check('folder path', FAIL, f'{where}: compiling fails with "No such file or directory" for its own headers',
                 'use a shorter folder (56 characters or fewer, for example C:\\dev\\microgravity-drilling-daq): '
                 'either clone the project again there and run Setup.cmd, or move this folder there, delete '
                 '.tools\\arduino\\arduino-cli.yaml in it and run Setup.cmd --recreate-venv --firmware (a .venv '
                 'cannot be moved). Not compiling or flashing on this PC? Deleting .tools\\arduino here makes this '
                 'line INFO')


def data_folder():
    """(folder, source) the app would save runs to (daq_settings.load_settings), else the default."""
    try:
        from daq_settings import load_settings
        settings = load_settings()
        return Path(settings.data_dir), settings.data_dir_source
    except Exception:                          # a broken .env must not stop the doctor
        from tools.app.paths import default_data_dir
        return default_data_dir(), 'default'


def check_data_folder(folder=None, source=None):
    if folder is None:
        folder, source = data_folder()
    folder = Path(folder)
    fix = 'pick another folder in the app (Settings > Change data folder) or set DAQ_DATA_DIR in .env'
    if folder.is_dir():
        try:
            with tempfile.TemporaryFile(dir=folder):
                pass
        except OSError as error:
            return Check('data folder', FAIL, f'{folder} ({source}) is not writable: {error}', fix)
        return Check('data folder', PASS, f'{folder} ({source}) is writable')
    parent = folder.parent
    while not parent.exists() and parent != parent.parent:
        parent = parent.parent
    if parent.is_dir() and os.access(parent, os.W_OK):
        return Check('data folder', PASS, f'{folder} ({source}) will be created on the first run (in {parent})')
    return Check('data folder', FAIL, f'{folder} ({source}) does not exist and {parent} is not writable', fix)


def check_videos(root=ROOT):
    folder = Path(root) / 'web' / 'assets' / 'videos'
    present = [v for v in VIDEOS if (folder / v).is_file()]
    if len(present) == len(VIDEOS):
        return Check('videos', PASS, f'all {len(VIDEOS)} orbital background videos present')
    return Check('videos', INFO, f'{len(present)} of {len(VIDEOS)} background videos (not in Git, too large); '
                                 'the Cinema skin shows the still planet picture instead')


def check_usb(probe):
    """Teensy on USB: listed through pyserial in the .venv, never opened. Never a FAIL."""
    if probe is None or probe.get('ports') is None:
        why = 'the .venv does not run' if probe is None else probe.get('ports_error') or 'pyserial missing'
        return Check('teensy usb', INFO, f'cannot list serial ports ({why})')
    try:
        from tools.bringup.live import classify_port
    except Exception:                          # stay usable even if the bring-up kit cannot be imported
        def classify_port(p):
            return 'teensy-serial' if (p.vid, p.pid) == (0x16C0, 0x0483) else ('teensy-other' if p.vid == 0x16C0 else 'other')
    from tools.serial_ports import drop_tty_twins   # a Mac lists each port once as /dev/cu. (kept) and /dev/tty.
    ports = [SimpleNamespace(**p) for p in drop_tty_twins(probe['ports'])]
    kinds = [(p, classify_port(p)) for p in ports]
    logger = [p for p, k in kinds if k == 'teensy-serial']
    other = [p for p, k in kinds if k == 'teensy-other']
    if len(logger) == 1:
        return Check('teensy usb', PASS, f'Teensy logger on {logger[0].device} (USB 16C0:0483); port not opened')
    if len(logger) > 1:
        return Check('teensy usb', INFO, f'{len(logger)} Teensy logger ports ({", ".join(p.device for p in logger)}); '
                                         'unplug all but one before bring-up')
    if other:
        return Check('teensy usb', INFO, f'a Teensy on {other[0].device} with another USB type (not the logger firmware)')
    seen = f' (ports: {", ".join(p.device for p in ports)})' if ports else ''
    return Check('teensy usb', INFO, 'no Teensy plugged in; fine for setup, needed only for hardware work' + seen)


def run_checks(root=ROOT, run=subprocess.run, platform=sys.platform, tools=None, folder=None, source=None):
    root = Path(root)
    probe = setup.probe_venv(setup.venv_python(root / '.venv'), run)
    checks = [check_python(root, run), check_venv(probe, root)]
    checks += check_packages(probe, setup.lock_for(platform, root))
    checks.append(check_window(probe, root, run, platform))
    checks += check_firmware(tools or root / '.tools' / 'arduino', run, platform)
    checks.append(check_folder_path(root, tools, platform))
    checks.append(check_data_folder(folder, source))
    checks.append(check_videos(root))
    checks.append(check_usb(probe))
    return checks


def summary(checks):
    failed = [c for c in checks if c.status == FAIL]
    return f'DOCTOR: FAIL ({len(failed)} failed)' if failed else f'DOCTOR: PASS ({len(checks)} checks)'


def render(checks):
    lines = []
    for c in checks:
        lines.append(f'{c.status}  {c.name:<30} {c.detail}')
        if c.status == FAIL and c.fix:
            lines.append(f'      fix: {c.fix}')
    lines.append(summary(checks))
    return '\n'.join(lines)


def main(argv=None, run=subprocess.run, say=print):
    parser = argparse.ArgumentParser(prog='python -m tools.doctor', description=__doc__.splitlines()[0])
    parser.add_argument('--json', action='store_true', help='print the results as JSON instead of lines')
    args = parser.parse_args(argv)
    checks = run_checks(run=run)
    failed = sum(c.status == FAIL for c in checks)
    if args.json:
        say(json.dumps({'result': 'FAIL' if failed else 'PASS', 'failed': failed, 'count': len(checks),
                        'summary': summary(checks), 'checks': [vars(c) for c in checks]}, indent=2))
    else:
        say(f'Orbital DAQ doctor ({ROOT})')
        say(render(checks))
    return 1 if failed else 0


if __name__ == '__main__':
    sys.exit(main())
