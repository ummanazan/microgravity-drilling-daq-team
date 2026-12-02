"""One-command setup for a fresh clone. Setup.cmd (Windows) or Setup.command (macOS) runs this, then the doctor.

Steps, each one skipped when it is already done (a second run changes nothing and says so):
  1. check this is Python 3.13 (the version the locks and the tests are made for);
  2. create .venv in the repo folder if it is missing (python -m venv, which brings pip with it);
  3. install the lock for this system into .venv with pip --require-hashes (every package pinned and
     hash-checked; nothing goes to pip's per-user cache: --no-cache-dir): requirements-lock.txt on
     Windows, requirements-lock-macos.txt on macOS;
  4. optionally set up the firmware toolchain (tools/setup_firmware_tools.py: arduino-cli 1.5.1 and
     Teensy core 1.62.0 in .tools/arduino, about 100 MB to download, about 1 GB on disk), on Windows
     and on macOS (the pinned builds for each); on Linux this step is skipped;
  5. run the doctor (python -m tools.doctor) and exit with its result.

Everything it creates is inside the repo folder (.venv, .tools); temporary files of pip and
arduino-cli go to .venv/setup-tmp and .tools/arduino/tmp. It never changes PATH, the registry,
global Python, drivers or user settings, never opens a serial port and never flashes.

Usage: python tools/setup_workspace.py [--firmware | --no-firmware] [--firmware-cache-only]
                                       [--recreate-venv] [--no-doctor] [--yes]
Without --firmware/--no-firmware it asks (default yes); with --yes, or when nobody can answer
(no console), it sets the firmware tools up. Standard library only.
"""
import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from tools import setup_firmware_tools as firmware  # noqa: E402
from tools.lock_requirements import parse_lock  # noqa: E402

VENV = ROOT / '.venv'
LOCKS = {'win32': 'requirements-lock.txt', 'darwin': 'requirements-lock-macos.txt'}
PYTHON_VERSION = (3, 13)
PYTHON_URL = 'https://www.python.org/downloads/'
# Where python.org's macOS installer puts Python 3.13. On a Mac, `python3` on PATH is often another version
# (Apple's 3.9 in /usr/bin, or a conda base environment), so setup asks for 3.13 by its full path first.
MAC_FRAMEWORK_PYTHON = '/Library/Frameworks/Python.framework/Versions/3.13/bin/python3'


def lock_for(platform=sys.platform, root=ROOT):
    """The lock file this system installs: requirements-lock-macos.txt on macOS, requirements-lock.txt
    everywhere else (Windows, and Linux for the server-only tests)."""
    return Path(root) / LOCKS.get(platform, LOCKS['win32'])


def setup_name(platform=sys.platform):
    """What the user double-clicks to run setup on this system (used in every 'run ...' hint)."""
    return 'Setup.cmd' if platform == 'win32' else 'Setup.command'


LOCK = lock_for()
SETUP = setup_name()
PIP_FLAGS = ['--no-cache-dir', '--disable-pip-version-check', '--no-input', '--require-hashes']
# Run inside the .venv Python by probe_venv(): its version and installed packages (and serial ports, which
# pyserial lists without opening any).
PROBE = r'''
import json, sys
from importlib import metadata
out = {"version": list(sys.version_info[:3]), "executable": sys.executable, "prefix": sys.prefix,
       "packages": {}, "ports": None, "ports_error": None}
for dist in metadata.distributions():
    name = dist.metadata["Name"]
    if name:
        out["packages"][name] = dist.version
try:
    from serial.tools import list_ports
    out["ports"] = [{"device": p.device, "vid": p.vid, "pid": p.pid, "description": p.description or ""}
                    for p in list_ports.comports()]
except Exception as error:
    out["ports_error"] = type(error).__name__ + ": " + str(error)
print("PROBE:" + json.dumps(out))
'''


class SetupStop(RuntimeError):
    """Setup cannot continue; the message tells the user what to do."""


def normalize(name):
    """Package names compare like pip compares them: case, '-', '_' and '.' do not matter."""
    return re.sub(r'[-_.]+', '-', name).lower()


def venv_python(venv=VENV):
    return Path(venv) / 'Scripts' / 'python.exe' if os.name == 'nt' else Path(venv) / 'bin' / 'python'


def python_candidates(platform=sys.platform):
    """Commands that may start Python 3.13, in the order setup tries them.
    Windows: the py launcher (py -3.13), then `python` on PATH.
    macOS: python.org's install path, `python3.13` on PATH, Homebrew's two install paths, then `python3`."""
    want = f'{PYTHON_VERSION[0]}.{PYTHON_VERSION[1]}'
    if platform == 'win32':
        return [['py', f'-{want}'], ['python']]
    if platform == 'darwin':
        return [[MAC_FRAMEWORK_PYTHON], [f'python{want}'], [f'/opt/homebrew/bin/python{want}'],
                [f'/usr/local/bin/python{want}'], ['python3']]
    return [[f'python{want}'], ['python3'], ['python']]


def find_python(run=subprocess.run, platform=sys.platform):
    """First Python 3.13 found among python_candidates(platform).
    Returns (command, version, executable, others) where others lists other versions seen; command is
    None when no 3.13 was found."""
    code = 'import json, sys; print(json.dumps([list(sys.version_info[:3]), sys.executable]))'
    others = []
    for cmd in python_candidates(platform):
        try:
            result = run(cmd + ['-c', code], capture_output=True, text=True, timeout=60)
        except (OSError, subprocess.SubprocessError):
            continue
        if result.returncode:
            continue
        try:
            version, executable = json.loads(result.stdout.strip().splitlines()[-1])
        except (ValueError, IndexError):
            continue
        if tuple(version[:2]) == PYTHON_VERSION:
            return cmd, tuple(version), executable, others
        seen = f"{'.'.join(map(str, version))} ({executable})"
        if seen not in others:
            others.append(seen)
    return None, None, None, others


def read_pyvenv_cfg(venv=VENV):
    """key -> value from .venv/pyvenv.cfg ({} when missing)."""
    values = {}
    try:
        text = (Path(venv) / 'pyvenv.cfg').read_text(encoding='utf-8')
    except OSError:
        return values
    for line in text.splitlines():
        key, sep, value = line.partition('=')
        if sep:
            values[key.strip()] = value.strip()
    return values


def probe_venv(python, run=subprocess.run, timeout=120):
    """Run PROBE in the .venv Python. Returns its dict, or None when that Python does not run."""
    if not Path(python).is_file():
        return None
    try:
        result = run([str(python), '-I', '-c', PROBE], capture_output=True, text=True, timeout=timeout)
    except (OSError, subprocess.SubprocessError):
        return None
    for line in (result.stdout or '').splitlines():
        if line.startswith('PROBE:'):
            try:
                return json.loads(line[len('PROBE:'):])
            except ValueError:
                return None
    return None


def compare_packages(pins, installed):
    """(missing_or_wrong, extras): pins not installed at exactly the pinned version, and installed
    packages the lock does not list (pip itself is not counted as extra)."""
    have = {normalize(n): v for n, v in installed.items()}
    wanted = {normalize(n) for n, _ in pins}
    wrong = [(n, v, have.get(normalize(n))) for n, v in pins if have.get(normalize(n)) != v]
    extras = sorted(n for n in installed if normalize(n) not in wanted and normalize(n) != 'pip')
    return wrong, extras


def lock_block(text, name):
    """The lines of one package (name==version plus its --hash continuation lines) from the lock text."""
    lines, keep = [], False
    for line in text.splitlines():
        if line and not line[0].isspace():
            keep = normalize(line.split('==', 1)[0]) == normalize(name) and '==' in line
        if keep:
            lines.append(line)
    return '\n'.join(lines) + '\n'


def child_env(tmp):
    """Environment for pip: temporary files inside the repo, no user site-packages."""
    Path(tmp).mkdir(parents=True, exist_ok=True)
    env = dict(os.environ)
    env.update({'TEMP': str(tmp), 'TMP': str(tmp), 'TMPDIR': str(tmp), 'PYTHONNOUSERSITE': '1',
                'PIP_DISABLE_PIP_VERSION_CHECK': '1'})
    return env


def base_python():
    """The real interpreter behind this one (so a .venv is never created from inside another .venv)."""
    return getattr(sys, '_base_executable', None) or sys.executable


def ensure_venv(venv=VENV, recreate=False, run=subprocess.run, say=print, python=None):
    """Create .venv when missing. Returns (changed, probe)."""
    venv = Path(venv)
    py = venv_python(venv)
    changed = False
    if recreate and venv.exists():
        if venv.name != '.venv':
            raise SetupStop(f'refusing to delete {venv}: not the project .venv')
        say(f'.venv: deleting {venv} (--recreate-venv)')
        shutil.rmtree(venv)
    if not py.is_file():
        if venv.exists():
            raise SetupStop(f'{venv} exists but has no {py.name}: it is incomplete. '
                            f'Run {SETUP} --recreate-venv (it deletes and rebuilds only that folder).')
        say(f'.venv: creating {venv} with Python {sys.version.split()[0]}')
        result = run([python or base_python(), '-m', 'venv', str(venv)], text=True)
        if result.returncode or not py.is_file():
            raise SetupStop(f'python -m venv failed (exit {result.returncode})')
        changed = True
    probe = probe_venv(py, run)
    if probe is None:
        raise SetupStop(f'{py} does not run. Run {SETUP} --recreate-venv to rebuild the .venv folder.')
    if tuple(probe['version'][:2]) != PYTHON_VERSION:
        raise SetupStop(f".venv uses Python {'.'.join(map(str, probe['version']))}, not "
                        f"{PYTHON_VERSION[0]}.{PYTHON_VERSION[1]}. Run {SETUP} --recreate-venv.")
    if not changed:
        say(f".venv: already in place (Python {'.'.join(map(str, probe['version']))})")
    return changed, probe


def ensure_packages(probe, venv=VENV, lock=LOCK, run=subprocess.run, say=print):
    """Install the lock when anything is missing or at another version. Returns (changed, probe)."""
    py = venv_python(venv)
    text = Path(lock).read_text(encoding='utf-8')
    pins = parse_lock(text)
    wrong, extras = compare_packages(pins, probe['packages'])
    if extras:
        say(f"packages: not in the lock, left alone: {', '.join(extras)}")
    if not wrong:
        say(f'packages: all {len(pins)} match {Path(lock).name}; nothing to install')
        return False, probe
    say(f'packages: installing {len(wrong)} of {len(pins)} from {Path(lock).name}: '
        + ', '.join(f'{n}=={v}' for n, v, _ in wrong))
    tmp = Path(venv) / 'setup-tmp'
    env = child_env(tmp)
    try:
        # setuptools first (hash-checked), so the one package published only as source (proxy_tools)
        # builds with the pinned setuptools instead of pip fetching an unpinned one (--no-build-isolation).
        setuptools = next(((n, v) for n, v in pins if normalize(n) == 'setuptools'), None)
        if setuptools and normalize('setuptools') in {normalize(n) for n, _, _ in wrong}:
            first = tmp / 'setuptools-lock.txt'
            first.write_text(lock_block(text, 'setuptools'), encoding='utf-8')
            step = run([str(py), '-m', 'pip', 'install', *PIP_FLAGS, '--no-deps', '-r', str(first)], env=env, text=True)
            if step.returncode:
                raise SetupStop(f'pip could not install setuptools (exit {step.returncode}); see the pip output above')
        step = run([str(py), '-m', 'pip', 'install', *PIP_FLAGS, '--no-build-isolation', '-r', str(lock)],
                   env=env, text=True)
        if step.returncode:
            raise SetupStop(f'pip install failed (exit {step.returncode}); see the pip output above. '
                            f'Check the internet connection and run {SETUP} again.')
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    probe = probe_venv(py, run)
    if probe is None:
        raise SetupStop(f'the .venv Python stopped running after pip install. Run {SETUP} --recreate-venv.')
    still, _ = compare_packages(pins, probe['packages'])
    if still:
        raise SetupStop('after pip install these still differ from the lock: '
                        + ', '.join(f'{n} (want {v}, have {h})' for n, v, h in still))
    say(f'packages: all {len(pins)} now match {Path(lock).name}')
    return True, probe


FIRMWARE_ELSEWHERE = ('Firmware tools: INFO: not set up on {system}: arduino-cli 1.5.1 and Teensy core 1.62.0 are '
                      'pinned for Windows and macOS only, so compile and flash the Teensy on one of those. '
                      'Everything else (checks, live view, review, session downloads, calibration tools) works here.')


def firmware_supported(platform=sys.platform):
    """The pinned firmware toolchain (tools/setup_firmware_tools.py) has Windows and macOS builds."""
    return platform in ('win32', 'darwin')


def too_long_for_firmware(platform=sys.platform, root=ROOT):
    """The Windows compiler's folder-length limit (macOS has none that matters here)."""
    return platform == 'win32' and not firmware.root_path_ok(root)


def want_firmware(args, stdin=None, ask=input, say=print, platform=sys.platform):
    """True/False from --firmware/--no-firmware; otherwise yes with --yes or without a console, else ask.
    Always False (with one INFO line) where no toolchain is pinned (Linux)."""
    if not firmware_supported(platform):
        say(FIRMWARE_ELSEWHERE.format(system=platform))
        return False
    if args.firmware is not None:
        return args.firmware
    if firmware.status()['ready']:
        return True          # already set up: the step only confirms it, nothing is downloaded
    name = setup_name(platform)
    if too_long_for_firmware(platform):
        say(f'Firmware tools: skipped: this folder path is {len(str(ROOT))} characters, longer than the '
            f'{firmware.MAX_ROOT_CHARS} the Teensy compiler can handle. The app works from here; to compile or flash, '
            f'clone the project into a shorter folder and run {name} --firmware there (or move this folder there '
            f'and run {name} --recreate-venv --firmware: a .venv cannot be moved).')
        return False
    stdin = sys.stdin if stdin is None else stdin
    if args.yes or stdin is None or not stdin.isatty():
        return True
    folder = '.tools\\arduino' if platform == 'win32' else '.tools/arduino'
    say('Firmware tools (arduino-cli 1.5.1 and Teensy core 1.62.0) are needed only to compile or flash the')
    say(f'Teensy logger. They download about 100 MB and take about 1 GB in {folder}. You can add them later')
    say(f'with {name} --firmware.')
    answer = ask('Set them up now? [Y/n] ').strip().lower()
    return answer in ('', 'y', 'yes')


def run_doctor(venv=VENV, run=subprocess.run):
    py = venv_python(venv)
    return run([str(py), '-m', 'tools.doctor'], cwd=str(ROOT), text=True).returncode


def main(argv=None, run=subprocess.run, say=print, ask=input, stdin=None, firmware_setup=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    group = parser.add_mutually_exclusive_group()
    group.add_argument('--firmware', dest='firmware', action='store_true', default=None,
                       help='also set up arduino-cli 1.5.1 and Teensy core 1.62.0 (about 100 MB download)')
    group.add_argument('--no-firmware', dest='firmware', action='store_false', help='skip the firmware tools')
    parser.add_argument('--firmware-cache-only', action='store_true',
                        help='firmware tools only from archives already in .tools/arduino (no large downloads)')
    parser.add_argument('--recreate-venv', action='store_true', help='delete the project .venv and build it again')
    parser.add_argument('--no-doctor', action='store_true', help='do not run the doctor at the end')
    parser.add_argument('--yes', action='store_true', help='do not ask; take the defaults')
    parser.add_argument('--no-pause', action='store_true',
                        help='(used by Setup.cmd and Setup.command: do not wait for a key at the end)')
    args = parser.parse_args(argv)
    started = time.monotonic()
    say(f'Orbital DAQ setup in {ROOT}')
    if sys.version_info[:2] != PYTHON_VERSION:
        say(f'Setup: STOPPED: this is Python {sys.version.split()[0]}; Orbital DAQ needs Python '
            f'{PYTHON_VERSION[0]}.{PYTHON_VERSION[1]}. Install it from {PYTHON_URL} and run {SETUP} again.')
        return 2
    changes = []
    failed = []
    status = 0
    try:
        changed, probe = ensure_venv(recreate=args.recreate_venv, run=run, say=say)
        if changed:
            changes.append('.venv created')
        changed, probe = ensure_packages(probe, run=run, say=say)
        if changed:
            changes.append('packages installed')
    except SetupStop as error:
        say(f'Setup: STOPPED: {error}')
        return 1
    if want_firmware(args, stdin=stdin, ask=ask, say=say):
        try:
            if (firmware_setup or firmware.setup)(cache_only=args.firmware_cache_only, say=say):
                changes.append('firmware tools set up')
        except (firmware.SetupError, OSError, subprocess.SubprocessError) as error:
            # One FAIL line with its fix: line, like the doctor, so "read the FAIL lines" at the end finds it.
            say(f'Firmware tools: FAIL: {error}')
            say(f'      fix: {firmware.fix_hint(error, SETUP)}')
            failed.append('firmware tools')
            status = 1
    elif firmware_supported() and (args.firmware is False or not too_long_for_firmware()):
        # (a too-long folder, and a system without the toolchain, already got their own explanation)
        say(f'Firmware tools: skipped (run {SETUP} --firmware to add them later)')
    elapsed = time.monotonic() - started
    if failed:
        done = 'changed: ' + ', '.join(changes) if changes else 'nothing else changed'
        say(f"Setup: FAIL: {', '.join(failed)} not set up (read the FAIL line and its fix: above); {done} "
            f'({elapsed:.0f} s)')
    else:
        say(f"Setup: {'changed: ' + ', '.join(changes) if changes else 'nothing changed (already set up)'} "
            f'({elapsed:.0f} s)')
    if args.no_doctor:
        return status
    say('')
    return max(status, run_doctor(run=run))


if __name__ == '__main__':
    if hasattr(sys.stdout, 'reconfigure'):
        sys.stdout.reconfigure(line_buffering=True)   # keep our lines in order with pip's and the doctor's
    sys.exit(main())
