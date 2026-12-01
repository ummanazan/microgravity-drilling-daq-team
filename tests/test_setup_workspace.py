"""Setup for a fresh clone: tools/setup_workspace.py (Setup.cmd), tools/setup_firmware_tools.py (pinned
arduino-cli and Teensy core) and tools/lock_requirements.py (the hashed lock). Every subprocess, download and
.venv is faked; nothing is installed or downloaded, and the real .venv and .tools are never touched."""
import hashlib
import importlib.util
import json
import shutil
import subprocess
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from tools import lock_requirements as lockreq  # noqa: E402
from tools import setup_firmware_tools as firmware  # noqa: E402
from tools import setup_workspace as setup  # noqa: E402

LOCK_TEXT = (ROOT / 'requirements-lock.txt').read_text(encoding='utf-8')
PINS = lockreq.parse_lock(LOCK_TEXT)
# The lock setup installs on the machine running the tests (requirements-lock-macos.txt on a Mac).
HERE_PINS = lockreq.parse_lock(setup.LOCK.read_text(encoding='utf-8'))


def done(stdout='', stderr='', code=0):
    return SimpleNamespace(returncode=code, stdout=stdout, stderr=stderr)


class FakeVenv:
    """A fake .venv: `python -m venv` creates Scripts/python.exe, the probe reports `installed`, and
    `pip install -r FILE` installs the pins listed in FILE."""

    def __init__(self, folder, installed=None, version=(3, 13, 9), pip_code=0):
        self.venv = Path(folder) / '.venv'
        self.installed = dict(installed or {})
        self.version = version
        self.pip_code = pip_code
        self.calls = []

    def __call__(self, cmd, **kw):
        cmd = [str(c) for c in cmd]
        self.calls.append(cmd)
        if cmd[1:3] == ['-m', 'venv']:
            py = setup.venv_python(Path(cmd[3]))
            py.parent.mkdir(parents=True)
            py.write_text('')
            return done()
        if '-c' in cmd and setup.PROBE in cmd:
            data = {'version': list(self.version), 'executable': cmd[0], 'prefix': str(self.venv),
                    'packages': self.installed, 'ports': [], 'ports_error': None}
            return done('PROBE:' + json.dumps(data) + '\n')
        if cmd[1:4] == ['-m', 'pip', 'install']:
            if self.pip_code:
                return done(code=self.pip_code)
            self.assert_flags(cmd)
            text = Path(cmd[cmd.index('-r') + 1]).read_text(encoding='utf-8')
            self.installed.update(dict(lockreq.parse_lock(text)))
            return done()
        raise AssertionError(f'unexpected command {cmd}')

    @staticmethod
    def assert_flags(cmd):
        for flag in ('--require-hashes', '--no-cache-dir', '--disable-pip-version-check'):
            assert flag in cmd, (flag, cmd)

    def pip_calls(self):
        return [c for c in self.calls if c[1:4] == ['-m', 'pip', 'install']]


class LockTests(unittest.TestCase):
    def test_lock_pins_every_package_with_hashes(self):
        names = {setup.normalize(n) for n, _ in PINS}
        self.assertTrue({'pyserial', 'pywebview', 'pythonnet', 'clr-loader', 'pyinstaller', 'setuptools'} <= names)
        self.assertNotIn('pytest', names)            # the tests use unittest
        for name, version in PINS:
            self.assertIn('--hash=sha256:', setup.lock_block(LOCK_TEXT, name), name)
        self.assertEqual(dict(PINS)['pyserial'], '3.5')

    def test_top_level_requirement_files_agree_with_the_lock(self):
        pins = dict((setup.normalize(n), v) for n, v in PINS)
        for path in (ROOT / 'requirements.txt', ROOT / 'tools' / 'app' / 'requirements-app.txt'):
            for name, version in lockreq.parse_lock(path.read_text(encoding='utf-8')):
                self.assertEqual(pins.get(setup.normalize(name)), version, f'{path.name}: {name}')

    def test_windows_file_filter(self):
        self.assertTrue(lockreq.windows_file('cffi-2.1.1-cp313-cp313-win_amd64.whl'))
        self.assertTrue(lockreq.windows_file('pythonnet-3.2.1-cp311.cp312.cp313.cp314.cp315-none-any.whl'))
        self.assertTrue(lockreq.windows_file('proxy_tools-0.1.0.tar.gz'))
        self.assertFalse(lockreq.windows_file('cffi-2.1.1-cp313-cp313-manylinux_2_17_x86_64.whl'))
        self.assertFalse(lockreq.windows_file('cffi-2.1.1-cp312-cp312-win_amd64.whl'))

    def test_macos_lock_pins_the_window_bridge_and_no_windows_packages(self):
        text = (ROOT / 'requirements-lock-macos.txt').read_text(encoding='utf-8')
        pins = lockreq.parse_lock(text)
        names = {setup.normalize(n) for n, _ in pins}
        self.assertTrue({'pyserial', 'pywebview', 'pyobjc-core', 'pyobjc-framework-cocoa', 'pyobjc-framework-webkit',
                         'bottle', 'proxy-tools', 'typing-extensions', 'setuptools'} <= names)
        self.assertFalse(names & {'pythonnet', 'clr-loader', 'pywin32-ctypes', 'pyinstaller', 'pefile', 'pytest'})
        for name, _ in pins:
            self.assertIn('--hash=sha256:', setup.lock_block(text, name), name)
        windows = dict((setup.normalize(n), v) for n, v in PINS)
        for name, version in pins:                   # shared packages use the same version on both systems
            if setup.normalize(name) in windows:
                self.assertEqual(windows[setup.normalize(name)], version, name)
        self.assertNotIn(b'\r\n', (ROOT / 'requirements-lock-macos.txt').read_bytes())

    def test_macos_file_filter(self):
        self.assertTrue(lockreq.macos_file('pyobjc_core-13.1-cp313-cp313-macosx_10_13_universal2.whl'))
        self.assertTrue(lockreq.macos_file('cffi-2.1.1-cp313-cp313-macosx_11_0_arm64.whl'))
        self.assertTrue(lockreq.macos_file('pyobjc_framework_uniformtypeidentifiers-13.1-py2.py3-none-any.whl'))
        self.assertTrue(lockreq.macos_file('proxy_tools-0.1.0.tar.gz'))
        self.assertFalse(lockreq.macos_file('cffi-2.1.1-cp313-cp313-win_amd64.whl'))
        self.assertFalse(lockreq.macos_file('pyobjc_core-13.1-cp312-cp312-macosx_10_13_universal2.whl'))
        self.assertFalse(lockreq.macos_file('cffi-2.1.1-cp313-cp313-manylinux_2_17_x86_64.whl'))

    def test_platform_option_picks_the_macos_lock_and_its_wheels(self):
        def fetch(url):
            name = url.split('/')[4]
            return json.dumps({'urls': [{'filename': f'{name}-1.0-py3-none-any.whl', 'digests': {'sha256': 'b' * 64}},
                                        {'filename': f'{name}-1.0-cp313-cp313-macosx_11_0_arm64.whl',
                                         'digests': {'sha256': 'c' * 64}},
                                        {'filename': f'{name}-1.0-cp313-cp313-win_amd64.whl',
                                         'digests': {'sha256': 'd' * 64}}]}).encode()
        self.assertEqual(lockreq.LOCKS['macos'].name, 'requirements-lock-macos.txt')
        self.assertEqual(lockreq.LOCK.name, 'requirements-lock.txt')        # the default stays the Windows lock
        with tempfile.TemporaryDirectory() as folder:
            lock = Path(folder) / 'lock.txt'
            lock.write_text('# mac\n\nfoo==1.0\n')
            self.assertEqual(lockreq.main(['--platform', 'macos'], fetch, lock, lambda *a: None), 0)
            text = lock.read_text()
            self.assertIn('c' * 64, text)
            self.assertNotIn('d' * 64, text)
            self.assertNotIn(b'\r\n', lock.read_bytes())                    # LF on every system

    def test_rewrite_and_check(self):
        def fetch(url):
            name = url.split('/')[4]
            return json.dumps({'urls': [{'filename': f'{name}-1.0-py3-none-any.whl', 'digests': {'sha256': 'b' * 64}},
                                        {'filename': f'{name}-1.0-cp313-cp313-macosx_11_0_arm64.whl',
                                         'digests': {'sha256': 'c' * 64}}]}).encode()
        with tempfile.TemporaryDirectory() as folder:
            lock = Path(folder) / 'lock.txt'
            lock.write_text('# header\n\nfoo==1.0\nbar_baz==2.0 \\\n    --hash=sha256:' + 'a' * 64 + '\n')
            out = []
            self.assertEqual(lockreq.main(['--check'], fetch, lock, out.append), 1)
            self.assertEqual(lockreq.main([], fetch, lock, out.append), 0)
            text = lock.read_text()
            self.assertTrue(text.startswith('# header\n'))
            self.assertEqual(text.count('b' * 64), 2)
            self.assertNotIn('c' * 64, text)          # macOS wheel left out
            self.assertEqual(lockreq.parse_lock(text), [('foo', '1.0'), ('bar_baz', '2.0')])
            self.assertEqual(lockreq.main(['--check'], fetch, lock, out.append), 0)


class FindPythonTests(unittest.TestCase):
    def test_prefers_py_launcher_and_reports_other_versions(self):
        def run(cmd, **kw):
            if cmd[0] == 'py':
                return done(json.dumps([[3, 13, 9], 'C:/Python313/python.exe']))
            raise AssertionError('python should not be asked when py -3.13 works')
        cmd, version, exe, others = setup.find_python(run, 'win32')
        self.assertEqual((cmd, version), (['py', '-3.13'], (3, 13, 9)))

        def run_old(cmd, **kw):
            if cmd[0] == 'py':
                raise FileNotFoundError
            return done(json.dumps([[3, 11, 5], 'C:/old/python.exe']))
        cmd, version, exe, others = setup.find_python(run_old, 'win32')
        self.assertIsNone(cmd)
        self.assertEqual(others, ['3.11.5 (C:/old/python.exe)'])

    def test_store_alias_counts_as_missing(self):
        cmd, *_ = setup.find_python(lambda c, **k: done('', 'Python was not found', 9009), 'win32')
        self.assertIsNone(cmd)

    def test_mac_asks_for_the_python_org_install_before_conda_or_apple_python3(self):
        tried = []

        def run(cmd, **kw):
            tried.append(cmd[0])
            if cmd[0] == setup.MAC_FRAMEWORK_PYTHON:
                raise FileNotFoundError                     # not installed from python.org
            if cmd[0] == 'python3.13':
                return done('', 'command not found', 127)
            if cmd[0] == 'python3':
                return done(json.dumps([[3, 10, 14], '/opt/conda/bin/python3']))   # a conda base env
            if cmd[0] == '/usr/local/bin/python3.13':
                return done(json.dumps([[3, 13, 9], '/usr/local/bin/python3.13']))
            return done('', 'no', 1)
        cmd, version, exe, others = setup.find_python(run, 'darwin')
        self.assertEqual(cmd, ['/usr/local/bin/python3.13'])
        self.assertEqual(tried[0], '/Library/Frameworks/Python.framework/Versions/3.13/bin/python3')
        self.assertNotIn('python3', tried)                  # found before the generic python3
        cmd, version, exe, others = setup.find_python(
            lambda c, **k: done(json.dumps([[3, 10, 14], '/opt/conda/bin/python3'])) if c[0] == 'python3'
            else done('', 'no', 1), 'darwin')
        self.assertIsNone(cmd)
        self.assertEqual(others, ['3.10.14 (/opt/conda/bin/python3)'])
        self.assertEqual(setup.python_candidates('win32'), [['py', '-3.13'], ['python']])


class PlatformChoiceTests(unittest.TestCase):
    def test_each_system_installs_its_own_lock(self):
        self.assertEqual(setup.lock_for('win32').name, 'requirements-lock.txt')
        self.assertEqual(setup.lock_for('darwin').name, 'requirements-lock-macos.txt')
        self.assertEqual(setup.lock_for('linux').name, 'requirements-lock.txt')   # server-only tests on Linux
        self.assertTrue(setup.lock_for('darwin').is_file())
        self.assertEqual(setup.LOCK, setup.lock_for(sys.platform))
        self.assertEqual(setup.setup_name('win32'), 'Setup.cmd')
        self.assertEqual(setup.setup_name('darwin'), 'Setup.command')

    def test_pip_installs_this_systems_lock(self):
        with tempfile.TemporaryDirectory() as folder:
            fake = FakeVenv(folder)
            _, probe = setup.ensure_venv(fake.venv, run=fake, say=lambda *a: None, python='py313')
            mac_lock = setup.lock_for('darwin')
            log = []
            changed, probe = setup.ensure_packages(probe, fake.venv, lock=mac_lock, run=fake, say=log.append)
            self.assertTrue(changed)
            last = fake.pip_calls()[-1]
            self.assertEqual(last[last.index('-r') + 1], str(mac_lock))
            self.assertIn('requirements-lock-macos.txt', log[-1])
            self.assertIn('pyobjc-framework-WebKit', probe['packages'])

    def test_mac_skips_the_windows_firmware_toolchain_with_one_info_line(self):
        log = []
        for flag in (None, True):
            log.clear()
            self.assertFalse(setup.want_firmware(SimpleNamespace(firmware=flag, yes=True), None, ask=None,
                                                 say=log.append, platform='darwin'))
            self.assertEqual(len(log), 1)
            self.assertTrue(log[0].startswith('Firmware tools: INFO: not set up on macOS'), log)
            self.assertIn('Windows', log[0])
        self.assertTrue(setup.firmware_supported('win32'))
        self.assertFalse(setup.firmware_supported('darwin'))

    def test_setup_command_finds_python_313_and_forwards_arguments(self):
        text = (ROOT / 'Setup.command').read_text(encoding='utf-8')
        self.assertTrue(text.startswith('#!/bin/sh\n'))
        self.assertIn(setup.MAC_FRAMEWORK_PYTHON, text)
        self.assertIn('python3.13', text)
        self.assertIn('"$PY" tools/setup_workspace.py "$@"', text)
        self.assertIn('https://www.python.org/downloads/', text)
        self.assertIn('sys.version_info[:2] == (3, 13)', text)
        launch = (ROOT / 'Launch DAQ.command').read_text(encoding='utf-8')
        self.assertTrue(launch.startswith('#!/bin/sh\n'))
        self.assertIn('exec "$PY" tools/app/orbital_daq_app.py', launch)
        self.assertIn('Setup.command', launch)
        for name in ('Setup.command', 'Launch DAQ.command'):
            self.assertNotIn(b'\r', (ROOT / name).read_bytes(), name)        # a CR breaks /bin/sh

    @unittest.skipUnless((ROOT / '.git').exists() and shutil.which('git'), 'needs the Git checkout and git')
    def test_mac_launchers_are_executable_in_git(self):
        out = subprocess.run(['git', 'ls-files', '-s', 'Setup.command', 'Launch DAQ.command'], cwd=str(ROOT),
                             capture_output=True, text=True, timeout=60).stdout
        modes = sorted(line.split()[0] for line in out.splitlines())
        self.assertEqual(modes, ['100755', '100755'], out)


class VenvAndPackageTests(unittest.TestCase):
    def quiet(self):
        return []

    def test_fresh_setup_then_second_run_changes_nothing(self):
        with tempfile.TemporaryDirectory() as folder:
            fake = FakeVenv(folder)
            log = []
            changed, probe = setup.ensure_venv(fake.venv, run=fake, say=log.append, python='py313')
            self.assertTrue(changed)
            self.assertEqual(fake.calls[0], ['py313', '-m', 'venv', str(fake.venv)])
            changed, probe = setup.ensure_packages(probe, fake.venv, run=fake, say=log.append)
            self.assertTrue(changed)
            pip = fake.pip_calls()
            self.assertEqual(len(pip), 2)
            self.assertIn('--no-deps', pip[0])                       # pinned setuptools first
            self.assertIn('--no-build-isolation', pip[1])            # then the full lock, no unpinned build deps
            self.assertEqual(pip[1][pip[1].index('-r') + 1], str(setup.LOCK))
            self.assertFalse((fake.venv / 'setup-tmp').exists())     # pip's temporary folder is cleaned up
            fake.calls.clear()
            log.clear()
            changed1, probe = setup.ensure_venv(fake.venv, run=fake, say=log.append)
            changed2, probe = setup.ensure_packages(probe, fake.venv, run=fake, say=log.append)
            self.assertEqual((changed1, changed2), (False, False))
            self.assertEqual(fake.pip_calls(), [])
            self.assertIn('nothing to install', log[-1])

    def test_one_wrong_package_reinstalls_from_the_lock_without_setuptools_pass(self):
        with tempfile.TemporaryDirectory() as folder:
            installed = dict(HERE_PINS)
            installed['pyserial'] = '3.4'
            fake = FakeVenv(folder, installed)
            setup.venv_python(fake.venv).parent.mkdir(parents=True)
            setup.venv_python(fake.venv).write_text('')
            _, probe = setup.ensure_venv(fake.venv, run=fake, say=self.quiet().append)
            changed, probe = setup.ensure_packages(probe, fake.venv, run=fake, say=self.quiet().append)
            self.assertTrue(changed)
            self.assertEqual(len(fake.pip_calls()), 1)
            self.assertEqual(probe['packages']['pyserial'], '3.5')

    def test_failures_stop_with_a_fix(self):
        with tempfile.TemporaryDirectory() as folder:
            fake = FakeVenv(folder, version=(3, 12, 1))
            with self.assertRaisesRegex(setup.SetupStop, 'recreate-venv'):
                setup.ensure_venv(fake.venv, run=fake, say=self.quiet().append, python='py')
        with tempfile.TemporaryDirectory() as folder:
            (Path(folder) / '.venv').mkdir()                       # folder without python.exe
            with self.assertRaisesRegex(setup.SetupStop, 'incomplete'):
                setup.ensure_venv(Path(folder) / '.venv', run=FakeVenv(folder), say=self.quiet().append)
        with tempfile.TemporaryDirectory() as folder:
            fake = FakeVenv(folder, pip_code=1)
            _, probe = setup.ensure_venv(fake.venv, run=fake, say=self.quiet().append, python='py')
            with self.assertRaisesRegex(setup.SetupStop, 'pip'):
                setup.ensure_packages(probe, fake.venv, run=fake, say=self.quiet().append)

    def test_recreate_only_deletes_a_folder_named_venv(self):
        with tempfile.TemporaryDirectory() as folder:
            other = Path(folder) / 'important'
            other.mkdir()
            with self.assertRaisesRegex(setup.SetupStop, 'refusing'):
                setup.ensure_venv(other, recreate=True, run=FakeVenv(folder), say=self.quiet().append)
            self.assertTrue(other.exists())
            fake = FakeVenv(folder)
            setup.ensure_venv(fake.venv, run=fake, say=self.quiet().append, python='py')
            (fake.venv / 'marker').write_text('x')
            changed, _ = setup.ensure_venv(fake.venv, recreate=True, run=fake, say=self.quiet().append, python='py')
            self.assertTrue(changed)
            self.assertFalse((fake.venv / 'marker').exists())

    def test_compare_packages(self):
        wrong, extras = setup.compare_packages([('typing_extensions', '4.16.0'), ('pyserial', '3.5')],
                                               {'Typing-Extensions': '4.16.0', 'pip': '25.2', 'pytest': '9'})
        self.assertEqual(wrong, [('pyserial', '3.5', None)])
        self.assertEqual(extras, ['pytest'])


class FirmwareChoiceAndMainTests(unittest.TestCase):
    def args(self, **kw):
        return SimpleNamespace(**{'firmware': None, 'yes': False, **kw})

    def test_want_firmware(self):
        tty = SimpleNamespace(isatty=lambda: True)
        pipe = SimpleNamespace(isatty=lambda: False)
        with mock.patch.object(firmware, 'status', return_value={'ready': False}),                 mock.patch.object(firmware, 'root_path_ok', return_value=True):
            win = {'say': lambda *a: None, 'platform': 'win32'}
            self.assertFalse(setup.want_firmware(self.args(firmware=False), tty, ask=None, **win))
            self.assertTrue(setup.want_firmware(self.args(firmware=True), tty, ask=None, **win))
            self.assertTrue(setup.want_firmware(self.args(yes=True), tty, ask=None, **win))
            self.assertTrue(setup.want_firmware(self.args(), pipe, ask=None, **win))
            self.assertFalse(setup.want_firmware(self.args(), tty, ask=lambda q: 'n', **win))
            self.assertTrue(setup.want_firmware(self.args(), tty, ask=lambda q: '', **win))

    def run_main(self, argv, changed_venv=False, changed_pkgs=False, firmware_changed=False, doctor_code=0):
        log = []
        probe = {'version': [3, 13, 9], 'packages': dict(HERE_PINS)}
        firmware_setup = mock.Mock(return_value=firmware_changed)
        with mock.patch.object(setup, 'firmware_supported', return_value=True), \
                mock.patch.object(setup, 'ensure_venv', return_value=(changed_venv, probe)), \
                mock.patch.object(setup, 'ensure_packages', return_value=(changed_pkgs, probe)), \
                mock.patch.object(setup, 'run_doctor', return_value=doctor_code) as doctor, \
                mock.patch.object(firmware, 'status', return_value={'ready': False}):
            code = setup.main(argv, run=None, say=log.append, ask=lambda q: 'y',
                              stdin=SimpleNamespace(isatty=lambda: False), firmware_setup=firmware_setup)
        return code, log, firmware_setup, doctor

    def test_second_run_says_nothing_changed_and_runs_the_doctor(self):
        code, log, fw, doctor = self.run_main(['--firmware', '--firmware-cache-only'])
        self.assertEqual(code, 0)
        self.assertTrue(any('nothing changed' in line for line in log), log)
        fw.assert_called_once()
        self.assertTrue(fw.call_args.kwargs['cache_only'])
        doctor.assert_called_once()

    def test_changes_are_listed_and_doctor_result_is_the_exit_code(self):
        code, log, fw, doctor = self.run_main(['--no-firmware'], True, True, doctor_code=1)
        self.assertEqual(code, 1)
        fw.assert_not_called()
        self.assertTrue(any('.venv created, packages installed' in line for line in log), log)
        code, log, fw, doctor = self.run_main(['--no-firmware', '--no-doctor'])
        doctor.assert_not_called()
        self.assertEqual(code, 0)

    def test_firmware_failure_is_reported_but_doctor_still_runs(self):
        log = []
        probe = {'version': [3, 13, 9], 'packages': dict(HERE_PINS)}
        with mock.patch.object(setup, 'firmware_supported', return_value=True), \
                mock.patch.object(setup, 'ensure_venv', return_value=(False, probe)), \
                mock.patch.object(setup, 'ensure_packages', return_value=(False, probe)), \
                mock.patch.object(setup, 'run_doctor', return_value=0) as doctor:
            code = setup.main(['--firmware'], say=log.append,
                              firmware_setup=mock.Mock(side_effect=firmware.SetupError('cache missing')))
        self.assertEqual(code, 1)
        doctor.assert_called_once()
        self.assertTrue(any('STOPPED: cache missing' in line for line in log))

    def test_wrong_python_stops_with_the_download_link(self):
        log = []
        with mock.patch.object(setup, 'PYTHON_VERSION', (2, 7)):
            self.assertEqual(setup.main(['--no-firmware'], say=log.append), 2)
        self.assertIn('python.org', log[-1])

    def test_setup_cmd_finds_python_313_and_forwards_arguments(self):
        text = (ROOT / 'Setup.cmd').read_text(encoding='utf-8')
        self.assertIn('py -3.13', text)
        self.assertIn('tools\\setup_workspace.py %*', text)
        self.assertIn('https://www.python.org/downloads/', text)
        self.assertIn(b'\r\n', (ROOT / 'Setup.cmd').read_bytes())


class FirmwareToolTests(unittest.TestCase):
    def cli_zip(self, folder, payload=b'cli-bytes'):
        tools = Path(folder) / 'arduino'
        tools.mkdir()
        archive = tools / firmware.CLI_ASSET
        with zipfile.ZipFile(archive, 'w') as bundle:
            bundle.writestr('arduino-cli.exe', payload)
        return tools, hashlib.sha256(archive.read_bytes()).hexdigest(), hashlib.sha256(payload).hexdigest()

    def test_pinned_versions_match_the_firmware_build_record(self):
        record = json.loads((ROOT / 'docs' / 'firmware-logger-build.json').read_text(encoding='utf-8'))
        self.assertEqual(record['arduino_cli'], firmware.CLI_TAG)
        self.assertEqual(record['teensy_core'], firmware.TEENSY_CORE)

    def test_no_machine_specific_paths_in_the_toolchain_scripts(self):
        for name in ('setup_firmware_tools.py', 'compile_teensy_logger.py', 'compile_teensy_probe.py',
                     'flash_teensy_logger.py', 'setup_workspace.py', 'doctor.py', 'verify_and_package.py',
                     'freeze_release.py', 'inspect_source_bundle.py'):
            path = ROOT / 'tools' / name
            if not path.is_file():   # the release-maintenance scripts are optional in a trimmed checkout
                continue
            text = path.read_text(encoding='utf-8')
            # No path into this checkout's parent folder or into a real user profile (C:\Users\<you> is fine):
            # every path is built from ROOT or looked up at run time.
            for parent in {str(ROOT.parent), ROOT.parent.as_posix()}:
                self.assertNotIn(parent, text, name)
            self.assertNotRegex(text, r'[A-Za-z]:[\\/]+Users[\\/]+(?!<)', name)
            self.assertNotRegex(text, r'/(?:home|Users)/[A-Za-z]', name)

    def test_cli_from_a_cached_zip_without_network_and_no_silent_replacement(self):
        with tempfile.TemporaryDirectory() as folder:
            tools, zip_sha, exe_sha = self.cli_zip(folder)
            fetch = mock.Mock(side_effect=AssertionError('no download expected'))
            with mock.patch.object(firmware, 'CLI_ARCHIVE_SHA256', zip_sha), \
                    mock.patch.object(firmware, 'CLI_EXE_SHA256', exe_sha):
                self.assertTrue(firmware.ensure_cli(tools, fetch, say=lambda *a: None))
                self.assertFalse(firmware.ensure_cli(tools, fetch, say=lambda *a: None))
                firmware.layout(tools)['exe'].write_bytes(b'other')
                with self.assertRaisesRegex(firmware.SetupError, 'no silent replacement'):
                    firmware.ensure_cli(tools, fetch, say=lambda *a: None)

    def test_cli_zip_with_wrong_hash_is_refused(self):
        with tempfile.TemporaryDirectory() as folder:
            tools, _, _ = self.cli_zip(folder)
            with self.assertRaisesRegex(firmware.SetupError, 'refusing'):
                firmware.ensure_cli(tools, mock.Mock(), say=lambda *a: None)
            self.assertFalse(firmware.layout(tools)['exe'].exists())

    def test_config_written_once_and_a_foreign_one_is_refused(self):
        with tempfile.TemporaryDirectory() as folder:
            tools = Path(folder) / 'arduino'
            self.assertTrue(firmware.ensure_config(tools, say=lambda *a: None))
            self.assertFalse(firmware.ensure_config(tools, say=lambda *a: None))
            settings = json.loads(firmware.layout(tools)['config'].read_text())
            self.assertTrue(all(Path(p).is_relative_to(tools) for p in settings['directories'].values()))
            firmware.layout(tools)['config'].write_text(json.dumps(firmware.settings_for(Path('C:/elsewhere'))))
            with self.assertRaisesRegex(firmware.SetupError, 'no silent replacement'):
                firmware.ensure_config(tools, say=lambda *a: None)

    def test_arduino_env_keeps_temporary_files_inside_the_tools_folder(self):
        with tempfile.TemporaryDirectory() as folder:
            tools = Path(folder) / 'arduino'
            env = firmware.arduino_env(tools, base={'PATH': 'x'})
            for key in ('TEMP', 'TMP', 'TMPDIR', 'ARDUINO_DIRECTORIES_DATA', 'ARDUINO_BUILD_CACHE_PATH'):
                self.assertTrue(Path(env[key]).is_relative_to(tools), key)

    def index(self):
        return {'packages': [{'name': 'teensy', 'platforms': [
            {'architecture': 'avr', 'version': '1.62.0', 'archiveFileName': 'teensy-package-1.62.0.tar.zst',
             'size': '3', 'checksum': 'SHA-256:' + hashlib.sha256(b'pkg').hexdigest(),
             'toolsDependencies': [{'packager': 'teensy', 'name': 'teensy-compile', 'version': '15.2.1'}]},
            {'architecture': 'avr', 'version': '1.63.0', 'archiveFileName': 'new.tar.zst', 'size': '1',
             'checksum': 'SHA-256:00'}],
            'tools': [{'name': 'teensy-compile', 'version': '15.2.1', 'systems': [
                {'host': 'i686-mingw32', 'archiveFileName': 'compile-i686.tar.zst', 'size': '1', 'checksum': 'SHA-256:00'},
                {'host': 'x86_64-mingw32', 'archiveFileName': 'compile-x64.tar.zst', 'size': '3',
                 'checksum': 'SHA-256:' + hashlib.sha256(b'gcc').hexdigest()}]}]}]}

    def test_platform_archives_pick_the_pinned_core_and_64_bit_tools(self):
        archives = firmware.platform_archives(self.index())
        self.assertEqual([a[0] for a in archives], ['teensy-package-1.62.0.tar.zst', 'compile-x64.tar.zst'])
        with self.assertRaisesRegex(firmware.SetupError, '9.9.9'):
            firmware.platform_archives(self.index(), version='9.9.9')

    def test_missing_archives_checks_size_and_checksum(self):
        with tempfile.TemporaryDirectory() as folder:
            archives = firmware.platform_archives(self.index())
            packages = Path(folder) / 'packages'
            packages.mkdir()
            self.assertEqual(len(firmware.missing_archives(archives, folder)), 2)
            (packages / 'teensy-package-1.62.0.tar.zst').write_bytes(b'pkg')
            (packages / 'compile-x64.tar.zst').write_bytes(b'bad')       # right size, wrong checksum
            self.assertEqual(firmware.missing_archives(archives, folder), ['compile-x64.tar.zst'])
            (packages / 'compile-x64.tar.zst').write_bytes(b'gcc')
            self.assertEqual(firmware.missing_archives(archives, folder), [])

    def test_core_cache_only_stops_before_install_when_an_archive_is_missing(self):
        with tempfile.TemporaryDirectory() as folder:
            tools = Path(folder) / 'arduino'
            index = self.index()
            calls = []

            def run(cmd, **kw):
                args = cmd[3:]
                calls.append(args)
                if args == ['version']:
                    return done('Version: 1.5.1')
                if args == ['core', 'install', '--help']:
                    return done('--skip-post-install   Do not run post-install scripts')
                if args == ['core', 'update-index']:
                    firmware.layout(tools)['data'].mkdir(parents=True, exist_ok=True)
                    (firmware.layout(tools)['data'] / 'package_teensy_index.json').write_text(json.dumps(index))
                    return done()
                raise AssertionError(f'unexpected {args}')
            with self.assertRaisesRegex(firmware.SetupError, 'cache-only'):
                firmware.ensure_core(tools, run, cache_only=True, say=lambda *a: None)
            self.assertFalse([a for a in calls if a[:2] == ['core', 'install'] and '--help' not in a])

    def test_core_install_uses_skip_post_install_and_the_pinned_version(self):
        with tempfile.TemporaryDirectory() as folder:
            tools = Path(folder) / 'arduino'
            calls = []

            def run(cmd, **kw):
                args = cmd[3:]
                calls.append(args)
                if args == ['version']:
                    return done('Version: 1.5.1')
                if args == ['core', 'install', '--help']:
                    return done('--skip-post-install')
                if args == ['core', 'update-index']:
                    data = firmware.layout(tools)['data']
                    data.mkdir(parents=True, exist_ok=True)
                    (data / 'package_teensy_index.json').write_text(json.dumps(self.index()))
                    return done()
                if args[:2] == ['core', 'install']:
                    platform = firmware.layout(tools)['platform']
                    platform.mkdir(parents=True)
                    (platform / 'platform.txt').write_text('x')
                    return done()
                return done()
            self.assertTrue(firmware.ensure_core(tools, run, say=lambda *a: None))
            self.assertIn(['core', 'install', '--skip-post-install', 'teensy:avr@1.62.0'], calls)
            self.assertFalse(firmware.ensure_core(tools, run, say=lambda *a: None))   # already installed

    def test_long_folder_path_skips_firmware_unless_asked_for(self):
        log = []
        with mock.patch.object(firmware, 'status', return_value={'ready': False}),                 mock.patch.object(firmware, 'root_path_ok', return_value=False):
            self.assertFalse(setup.want_firmware(SimpleNamespace(firmware=None, yes=True), None, ask=None,
                                                 say=log.append, platform='win32'))
            self.assertTrue(setup.want_firmware(SimpleNamespace(firmware=True, yes=False), None, ask=None,
                                                say=log.append, platform='win32'))
        self.assertIn('shorter folder', log[0])

    def test_firmware_setup_refuses_a_too_long_folder_before_downloading(self):
        tools = Path('C:/' + 'x' * (firmware.MAX_ROOT_CHARS + 1)) / '.tools' / 'arduino'
        fetch = mock.Mock(side_effect=AssertionError('nothing may be downloaded'))
        with mock.patch.object(firmware, 'status', return_value={'ready': False}):
            with self.assertRaisesRegex(firmware.SetupError, 'shorter folder'):
                firmware.setup(tools, run=None, fetch_to=fetch, say=lambda *a: None)
        self.assertTrue(firmware.root_path_ok(Path('C:/' + 'x' * (firmware.MAX_ROOT_CHARS - 3))))
        self.assertFalse(firmware.root_path_ok(Path('C:/' + 'x' * (firmware.MAX_ROOT_CHARS - 2))))

    def test_setup_does_nothing_when_ready(self):
        log = []
        with mock.patch.object(firmware, 'status', return_value={'ready': True}):
            self.assertFalse(firmware.setup(run=None, fetch_to=None, say=log.append))
        self.assertIn('nothing to do', log[-1])


@unittest.skipUnless((ROOT / 'tools' / 'package_workspace.py').is_file(),
                     'tools/package_workspace.py is optional in a trimmed checkout')
class PackageListTests(unittest.TestCase):
    def test_every_required_package_file_exists_in_the_repo(self):
        spec = importlib.util.spec_from_file_location('package_workspace', ROOT / 'tools' / 'package_workspace.py')
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        missing = [name for name in module.REQUIRED if not (ROOT / name).is_file()]
        self.assertEqual(missing, [])


if __name__ == '__main__':
    unittest.main()
