"""The workspace doctor (tools/doctor.py): one PASS/FAIL/INFO line per check, the summary line and exit code.
Every subprocess, the .venv and the toolchain folder are faked; nothing is installed, no window is opened,
no serial port is opened."""
import hashlib
import io
import json
import os
import subprocess
import sys
import tarfile
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from tools import doctor  # noqa: E402
from tools import setup_firmware_tools as firmware  # noqa: E402
from tools import setup_workspace as setup  # noqa: E402
from tools.lock_requirements import parse_lock  # noqa: E402

# The lock of the system running the tests (requirements-lock-macos.txt on a Mac), as the doctor reads it.
PINS = parse_lock(setup.LOCK.read_text(encoding='utf-8'))


class AsOnWindows:
    """Mixin: run the firmware-toolchain and folder-path checks as on Windows (the Windows pins and the
    folder-length limit), so these tests check the same logic on every machine."""

    def setUp(self):
        for patcher in (mock.patch.object(setup, 'firmware_supported', return_value=True),
                        mock.patch.object(firmware, 'HOST', 'windows-x64')):
            patcher.start()
            self.addCleanup(patcher.stop)


def probe(version=(3, 13, 9), packages=None, ports=(), ports_error=None):
    return {'version': list(version), 'executable': 'x', 'prefix': 'x',
            'packages': dict(PINS) if packages is None else packages,
            'ports': None if ports is None else list(ports), 'ports_error': ports_error}


def done(stdout='', stderr='', code=0):
    return SimpleNamespace(returncode=code, stdout=stdout, stderr=stderr)


class RenderTests(unittest.TestCase):
    def test_pass_summary_counts_every_line_and_info_is_not_a_failure(self):
        checks = [doctor.Check('a', 'PASS', 'ok'), doctor.Check('b', 'INFO', 'optional')]
        text = doctor.render(checks)
        self.assertEqual(text.splitlines()[-1], 'DOCTOR: PASS (2 checks)')
        self.assertNotIn('fix:', text)

    def test_fail_line_is_followed_by_one_fix_line(self):
        checks = [doctor.Check('a', 'PASS', 'ok'), doctor.Check('b', 'FAIL', 'broken', 'do this')]
        lines = doctor.render(checks).splitlines()
        self.assertTrue(lines[1].startswith('FAIL  b'))
        self.assertEqual(lines[2].strip(), 'fix: do this')
        self.assertEqual(lines[-1], 'DOCTOR: FAIL (1 failed)')

    def test_main_exit_codes_and_json(self):
        with mock.patch.object(doctor, 'run_checks', return_value=[doctor.Check('a', 'PASS', 'ok')]):
            out = io.StringIO()
            with redirect_stdout(out):
                self.assertEqual(doctor.main([]), 0)
            self.assertTrue(out.getvalue().strip().endswith('DOCTOR: PASS (1 checks)'))
        failing = [doctor.Check('a', 'PASS', 'ok'), doctor.Check('b', 'FAIL', 'x', 'y')]
        with mock.patch.object(doctor, 'run_checks', return_value=failing):
            out = io.StringIO()
            with redirect_stdout(out):
                self.assertEqual(doctor.main(['--json']), 1)
            data = json.loads(out.getvalue())
        self.assertEqual((data['result'], data['failed'], data['count']), ('FAIL', 1, 2))
        self.assertEqual(data['checks'][1], {'name': 'b', 'status': 'FAIL', 'detail': 'x', 'fix': 'y'})

    def test_doctor_imports_with_the_standard_library_only(self):
        # -S: no site-packages at all, as with a plain Python that has nothing installed
        code = 'import tools.doctor, tools.setup_workspace, tools.bringup.live; print("ok")'
        result = subprocess.run([sys.executable, '-S', '-c', code], cwd=ROOT, capture_output=True, text=True, timeout=60)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout.strip(), 'ok')


class PythonAndVenvTests(unittest.TestCase):
    def test_python_from_pyvenv_cfg(self):
        with tempfile.TemporaryDirectory() as folder:
            root, home = Path(folder), Path(folder) / 'Python313'
            (root / '.venv').mkdir()
            home.mkdir()
            (home / ('python.exe' if os.name == 'nt' else 'python3')).write_text('')
            (root / '.venv' / 'pyvenv.cfg').write_text(f'home = {home}\nversion = 3.13.9\n')
            self.assertEqual(doctor.check_python(root).status, 'PASS')
            (root / '.venv' / 'pyvenv.cfg').write_text(f'home = {home}\nversion = 3.12.1\n')
            row = doctor.check_python(root)
            self.assertEqual(row.status, 'FAIL')
            self.assertIn('--recreate-venv', row.fix)
            (root / '.venv' / 'pyvenv.cfg').write_text(f'home = {root / "gone"}\nversion = 3.13.9\n')
            self.assertIn('no longer has Python', doctor.check_python(root).detail)

    def test_python_without_venv_uses_the_same_search_as_setup(self):
        with tempfile.TemporaryDirectory() as folder:
            def run(cmd, **kw):
                if cmd[0] == 'py':
                    raise FileNotFoundError('py')
                return done(json.dumps([[3, 11, 5], 'C:/old/python.exe']))
            row = doctor.check_python(Path(folder), run)
            self.assertEqual(row.status, 'FAIL')
            self.assertIn('3.11.5', row.detail)
            self.assertIn('python.org', row.fix)

            def run13(cmd, **kw):
                return done(json.dumps([[3, 13, 9], 'C:/Python313/python.exe']))
            row = doctor.check_python(Path(folder), run13)
            self.assertEqual(row.status, 'PASS')
            self.assertIn(' '.join(setup.python_candidates()[0]), row.detail)   # py -3.13 on Windows

    def test_venv_states(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            self.assertIn(setup.SETUP, doctor.check_venv(None, root).fix)      # Setup.cmd or Setup.command
            (root / '.venv').mkdir()
            self.assertIn('--recreate-venv', doctor.check_venv(None, root).fix)
            self.assertEqual(doctor.check_venv(probe((3, 12, 0)), root).status, 'FAIL')
            self.assertEqual(doctor.check_venv(probe(), root).status, 'PASS')


class PackageTests(unittest.TestCase):
    def test_every_pinned_package_gets_a_line(self):
        rows = doctor.check_packages(probe())
        self.assertEqual(len(rows), len(PINS))
        self.assertTrue(all(r.status == 'PASS' for r in rows))
        self.assertIn('pkg pyserial', [r.name for r in rows])

    def test_wrong_missing_and_extra_packages(self):
        packages = dict(PINS)
        packages['pyserial'] = '3.4'
        del packages['pywebview']
        packages['pytest'] = '9.2.0'
        packages['pip'] = '25.2'
        rows = {r.name: r for r in doctor.check_packages(probe(packages=packages))}
        self.assertEqual(rows['pkg pyserial'].status, 'FAIL')
        self.assertIn('3.4 installed, lock says 3.5', rows['pkg pyserial'].detail)
        self.assertIn('not installed', rows['pkg pywebview'].detail)
        self.assertEqual(rows['pkg pywebview'].fix, f'run {setup.SETUP}')
        self.assertEqual(rows['pkg extras'].status, 'INFO')
        self.assertIn('pytest', rows['pkg extras'].detail)
        self.assertNotIn('pip', rows['pkg extras'].detail.split(': ', 1)[1].split(', '))

    def test_names_compare_like_pip(self):
        packages = {n.replace('_', '-').upper(): v for n, v in PINS}
        self.assertTrue(all(r.status == 'PASS' for r in doctor.check_packages(probe(packages=packages))))

    def test_broken_venv_gives_one_fail_line(self):
        rows = doctor.check_packages(None)
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0].status, 'FAIL')


class WindowTests(unittest.TestCase):
    def test_renderer_results(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            ok = doctor.check_window(probe(), root, lambda *a, **k: done('RENDERER:edgechromium\n'), 'win32')
            self.assertEqual(ok.status, 'PASS')
            old = doctor.check_window(probe(), root, lambda *a, **k: done('RENDERER:mshtml\n'), 'win32')
            self.assertEqual(old.status, 'FAIL')
            self.assertIn('WebView2', old.fix)
            crash = doctor.check_window(probe(), root, lambda *a, **k: done('', 'ImportError: no clr', 1), 'win32')
            self.assertIn('no clr', crash.detail)
            self.assertEqual(doctor.check_window(None, root, None, 'win32').status, 'FAIL')
            self.assertEqual(doctor.check_window(probe(), root, None, 'linux').status, 'INFO')

    def test_probe_never_creates_a_window(self):
        for probe_code in (doctor.WINDOW_PROBE, doctor.MAC_WINDOW_PROBE):
            self.assertNotIn('create_window', probe_code)
            self.assertNotIn('start(', probe_code)

    def test_mac_uses_the_cocoa_backend(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            calls = []

            def run(cmd, **kw):
                calls.append(cmd)
                return done('RENDERER:wkwebview\n')
            ok = doctor.check_window(probe(), root, run, 'darwin')
            self.assertEqual(ok.status, 'PASS')
            self.assertIn('WKWebView', ok.detail)
            self.assertIn('from webview.platforms import cocoa', calls[0][-1])
            broken = doctor.check_window(probe(), root, lambda *a, **k: done('', "ModuleNotFoundError: No module named 'objc'", 1),
                                         'darwin')
            self.assertEqual(broken.status, 'FAIL')
            self.assertIn("No module named 'objc'", broken.detail)
            self.assertIn('Setup.command', broken.fix)
            self.assertIn('browser', broken.fix)
            self.assertEqual(doctor.check_window(None, root, None, 'darwin').status, 'FAIL')


class FirmwareTests(AsOnWindows, unittest.TestCase):
    def tools(self, folder, exe=b'fake-cli', core=True, compiler=True, config=True):
        tools = Path(folder) / 'arduino'
        paths = firmware.layout(tools)
        if exe is not None:
            paths['exe'].parent.mkdir(parents=True)
            paths['exe'].write_bytes(exe)
        if config:
            tools.mkdir(parents=True, exist_ok=True)
            paths['config'].write_text(json.dumps(firmware.settings_for(tools)))
        if core:
            paths['platform'].mkdir(parents=True)
            (paths['platform'] / 'platform.txt').write_text('x')
        if compiler:
            gcc = paths['data'] / 'packages' / 'teensy' / 'tools' / 'teensy-compile' / '15.2.1' / 'arm' / 'bin'
            gcc.mkdir(parents=True)
            (gcc / 'arm-none-eabi-gcc.exe').write_text('x')
        return tools

    def test_absent_toolchain_is_info_not_fail(self):
        with tempfile.TemporaryDirectory() as folder:
            rows = doctor.check_firmware(Path(folder) / 'arduino', run=None)
        self.assertEqual([r.status for r in rows], ['INFO', 'INFO'])
        self.assertIn('Setup.cmd --firmware', rows[0].detail)

    def test_linux_reports_firmware_as_windows_and_macos_only(self):
        with tempfile.TemporaryDirectory() as folder, \
                mock.patch.object(setup, 'firmware_supported', side_effect=lambda p=None: p in ('win32', 'darwin')):
            tools = self.tools(folder)                          # even a toolchain folder is not used there
            rows = doctor.check_firmware(tools, run=None, platform='linux')
            row = doctor.check_folder_path(Path('/' + 'x' * 80), tools, platform='linux')
        self.assertEqual([r.status for r in rows], ['INFO', 'INFO'])
        self.assertIn('Windows and macOS only', rows[0].detail)
        self.assertEqual(row.status, 'INFO')

    def test_pinned_toolchain_passes(self):
        with tempfile.TemporaryDirectory() as folder:
            tools = self.tools(folder)
            pin = hashlib.sha256(b'fake-cli').hexdigest()
            run = mock.Mock(return_value=done('arduino-cli  Version: 1.5.1 Commit: abc\n'))
            with mock.patch.object(firmware, 'CLI_EXE_SHA256', pin):
                rows = doctor.check_firmware(tools, run)
            self.assertEqual([r.status for r in rows], ['PASS', 'PASS'], [vars(r) for r in rows])
            self.assertEqual(run.call_args[0][0][1:], ['version'])
            self.assertIn('15.2.1', rows[1].detail)

    def test_wrong_cli_wrong_version_wrong_config_and_missing_core(self):
        with tempfile.TemporaryDirectory() as folder:
            tools = self.tools(folder, core=False, compiler=False)
            rows = doctor.check_firmware(tools, mock.Mock())            # hash differs from the pin
            self.assertEqual(rows[0].status, 'FAIL')
            self.assertIn('hash differs', rows[0].detail)
            other = firmware.layout(tools)['data'] / 'packages' / 'teensy' / 'hardware' / 'avr' / '1.63.0'
            other.mkdir(parents=True)
            self.assertEqual(rows[1].status, 'FAIL')
            self.assertIn('1.62.0 not installed', rows[1].detail)
            self.assertIn('found 1.63.0', doctor.check_firmware(tools, mock.Mock())[1].detail)
            pin = hashlib.sha256(b'fake-cli').hexdigest()
            with mock.patch.object(firmware, 'CLI_EXE_SHA256', pin):
                rows = doctor.check_firmware(tools, mock.Mock(return_value=done('Version: 1.6.0')))
                self.assertIn('expected 1.5.1', rows[0].detail)
                firmware.layout(tools)['config'].write_text('{"directories": {}}')
                rows = doctor.check_firmware(tools, mock.Mock(return_value=done('Version: 1.5.1')))
                self.assertIn('points elsewhere', rows[0].detail)

    def test_core_without_compiler_fails(self):
        with tempfile.TemporaryDirectory() as folder:
            tools = self.tools(folder, compiler=False)
            row = doctor.check_firmware(tools, mock.Mock(return_value=done('1.5.1')))[1]
        self.assertEqual(row.status, 'FAIL')
        self.assertIn('compiler', row.detail)


class MacFirmwareTests(unittest.TestCase):
    """The macOS toolchain (Apple silicon unless a test says otherwise): PASS or FAIL like on Windows, with the
    arduino-cli executable checked against the member of its pinned tar.gz. Every command is faked."""
    HOST = 'macos-arm64'

    def setUp(self):
        patcher = mock.patch.object(firmware, 'HOST', self.HOST)
        patcher.start()
        self.addCleanup(patcher.stop)

    def tools(self, folder, archive=True, exe=b'mac-cli', core=True):
        tools = Path(folder) / 'arduino'
        paths = firmware.layout(tools, self.HOST)
        tools.mkdir(parents=True)
        payload = Path(folder) / 'arduino-cli'
        payload.write_bytes(b'mac-cli')
        if archive:
            with tarfile.open(paths['archive'], 'w:gz') as bundle:
                bundle.add(payload, arcname='arduino-cli')
        if exe is not None:
            paths['exe'].parent.mkdir(parents=True)
            paths['exe'].write_bytes(exe)
        paths['config'].write_text(json.dumps(firmware.settings_for(tools)))
        if core:
            paths['platform'].mkdir(parents=True)
            (paths['platform'] / 'platform.txt').write_text('x')
            gcc = paths['data'] / 'packages' / 'teensy' / 'tools' / 'teensy-compile' / '15.2.1' / 'arm' / 'bin'
            gcc.mkdir(parents=True)
            (gcc / 'arm-none-eabi-gcc').write_text('x')
            loader = firmware.teensy_tools_dir(tools)
            loader.mkdir(parents=True)
            (loader / 'teensy_post_compile').write_text('x')
        return tools

    def pinned(self, tools):
        """Patch the macOS archive pin to the fake archive's hash."""
        archive = firmware.layout(tools, self.HOST)['archive']
        build = dict(firmware.MAC_CLI_BUILDS[self.HOST], archive_sha256=firmware.sha256(archive))
        return mock.patch.dict(firmware.MAC_CLI_BUILDS, {self.HOST: build})

    @staticmethod
    def run_for(file_says='Mach-O universal binary with 2 architectures: [x86_64] [arm64]', rosetta=0):
        calls = []

        def run(cmd, **kw):
            calls.append(cmd)
            if cmd[1:] == ['version']:
                return done('arduino-cli  Version: 1.5.1 Commit: abc\n')
            if cmd[0] == '/usr/bin/file':
                return done(file_says + '\n')
            if cmd[0] == '/usr/bin/arch':
                return done(code=rosetta)
            raise AssertionError(f'unexpected command {cmd}')
        run.calls = calls
        return run

    def test_absent_toolchain_is_info_and_names_setup_command(self):
        with tempfile.TemporaryDirectory() as folder:
            rows = doctor.check_firmware(Path(folder) / 'arduino', run=None, platform='darwin')
        self.assertEqual([r.status for r in rows], ['INFO', 'INFO'])
        self.assertIn('Setup.command --firmware', rows[0].detail)

    def test_pinned_mac_toolchain_passes_with_its_loader_architecture(self):
        with tempfile.TemporaryDirectory() as folder:
            tools = self.tools(folder)
            run = self.run_for()
            with self.pinned(tools):
                rows = doctor.check_firmware(tools, run, platform='darwin')
            self.assertEqual([r.status for r in rows], ['PASS', 'PASS'], [vars(r) for r in rows])
            self.assertTrue(run.calls[0][0].endswith('arduino-cli'))     # no .exe on a Mac
            self.assertIn('loader tools: arm64 + x86_64 (native on this Mac)', rows[1].detail)
            row = doctor.check_folder_path(Path('/Users/' + 'x' * 80), tools, platform='darwin')
            self.assertEqual(row.status, 'INFO')                        # no folder-length limit on a Mac

    def test_x86_only_loader_needs_rosetta_on_apple_silicon(self):
        with tempfile.TemporaryDirectory() as folder:
            tools = self.tools(folder)
            with self.pinned(tools):
                ok = doctor.check_firmware(tools, self.run_for('Mach-O 64-bit executable x86_64', 0), 'darwin')
                missing = doctor.check_firmware(tools, self.run_for('Mach-O 64-bit executable x86_64', 1), 'darwin')
        self.assertEqual(ok[1].status, 'PASS')
        self.assertIn('Rosetta 2', ok[1].detail)
        self.assertEqual(missing[1].status, 'FAIL')
        self.assertIn('softwareupdate --install-rosetta', missing[1].fix)

    def test_wrong_cli_and_missing_archive_fail(self):
        with tempfile.TemporaryDirectory() as folder:
            tools = self.tools(folder, exe=b'other')
            with self.pinned(tools):
                rows = doctor.check_firmware(tools, self.run_for(), 'darwin')
            self.assertEqual(rows[0].status, 'FAIL')
            self.assertIn('hash differs', rows[0].detail)
            rows = doctor.check_firmware(tools, self.run_for(), 'darwin')     # archive no longer matches its pin
            self.assertEqual(rows[0].status, 'FAIL')
            self.assertIn('cannot verify', rows[0].detail)
            self.assertIn('Setup.command --firmware', rows[0].fix)


class FolderVideoUsbTests(AsOnWindows, unittest.TestCase):
    def test_data_folder(self):
        with tempfile.TemporaryDirectory() as folder:
            self.assertEqual(doctor.check_data_folder(Path(folder), 'saved').status, 'PASS')
            row = doctor.check_data_folder(Path(folder) / 'OrbitalDAQ' / 'runs', 'default')
            self.assertEqual(row.status, 'PASS')
            self.assertIn('will be created', row.detail)
            self.assertFalse((Path(folder) / 'OrbitalDAQ').exists())   # the doctor does not create it
            self.assertEqual(os.listdir(folder), [])                      # and leaves no probe file behind

    def test_videos(self):
        with tempfile.TemporaryDirectory() as folder:
            self.assertEqual(doctor.check_videos(Path(folder)).status, 'INFO')
            videos = Path(folder) / 'web' / 'assets' / 'videos'
            videos.mkdir(parents=True)
            for name in doctor.VIDEOS:
                (videos / name).write_bytes(b'x')
            self.assertEqual(doctor.check_videos(Path(folder)).status, 'PASS')

    def test_usb_is_never_a_failure(self):
        teensy = {'device': 'COM5', 'vid': 0x16C0, 'pid': 0x0483, 'description': 'USB Serial'}
        other = {'device': 'COM3', 'vid': 0x0403, 'pid': 0x6001, 'description': 'FTDI'}
        blink = {'device': 'COM7', 'vid': 0x16C0, 'pid': 0x048B, 'description': 'Dual'}
        cases = {
            'none': (probe(ports=[other]), 'INFO', 'no Teensy'),
            'one': (probe(ports=[other, teensy]), 'PASS', 'COM5'),
            'two': (probe(ports=[teensy, dict(teensy, device='COM6')]), 'INFO', 'unplug'),
            'other type': (probe(ports=[blink]), 'INFO', 'another USB type'),
            'no venv': (None, 'INFO', 'cannot list'),
            'no pyserial': (probe(ports=None, ports_error='ModuleNotFoundError: serial'), 'INFO', 'serial'),
        }
        for label, (state, status, text) in cases.items():
            with self.subTest(label):
                row = doctor.check_usb(state)
                self.assertEqual(row.status, status)
                self.assertIn(text, row.detail)

    def test_folder_path_limit(self):
        with tempfile.TemporaryDirectory() as folder:
            short = Path('C:/dev/daq')
            self.assertEqual(doctor.check_folder_path(short, Path(folder) / 'none').status, 'PASS')
            long = Path('C:/' + 'x' * firmware.MAX_ROOT_CHARS)
            self.assertEqual(doctor.check_folder_path(long, Path(folder) / 'none').status, 'INFO')   # no firmware tools
            tools = Path(folder) / 'arduino'
            firmware.layout(tools)['exe'].parent.mkdir(parents=True)
            firmware.layout(tools)['exe'].write_bytes(b'x')
            row = doctor.check_folder_path(long, tools)
            self.assertEqual(row.status, 'FAIL')
            self.assertIn('shorter folder', row.fix)

    def test_run_checks_order_and_one_probe(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            calls = []

            def run(cmd, **kw):
                calls.append(cmd)
                return done('', '', 1)
            checks = doctor.run_checks(root, run, 'win32', folder=root, source='default')
        names = [c.name for c in checks]
        self.assertEqual(names[:2], ['python', '.venv'])
        self.assertEqual(names[-5:], ['teensy core', 'folder path', 'data folder', 'videos', 'teensy usb'])
        self.assertTrue(doctor.summary(checks).startswith('DOCTOR: FAIL'))

    def test_run_checks_on_a_mac_reads_the_macos_lock_and_passes_without_firmware_tools(self):
        # (firmware tools absent: INFO, optional, like on Windows; the folder-length limit does not apply)
        mac_pins = parse_lock(setup.lock_for('darwin').read_text(encoding='utf-8'))
        mac_probe = probe(packages=dict(mac_pins))
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            (root / 'requirements-lock-macos.txt').write_bytes(setup.lock_for('darwin').read_bytes())

            def run(cmd, **kw):
                if setup.PROBE in cmd:
                    return done('PROBE:' + json.dumps(mac_probe) + '\n')
                if doctor.MAC_WINDOW_PROBE in cmd:
                    return done('RENDERER:wkwebview\n')
                raise AssertionError(f'unexpected command {cmd}')
            with mock.patch.object(setup, 'probe_venv', return_value=mac_probe), \
                    mock.patch.object(firmware, 'HOST', 'macos-arm64'), \
                    mock.patch.object(doctor, 'check_python', return_value=doctor.Check('python', 'PASS', '3.13.9')), \
                    mock.patch.object(doctor, 'check_venv', return_value=doctor.Check('.venv', 'PASS', '3.13.9')):
                checks = doctor.run_checks(root, run, 'darwin', folder=root, source='default')
        rows = {c.name: c for c in checks}
        self.assertIn('pkg pyobjc-framework-WebKit', rows)
        self.assertNotIn('pkg pythonnet', rows)
        self.assertEqual(rows['window'].status, 'PASS')
        self.assertEqual((rows['arduino-cli'].status, rows['teensy core'].status, rows['folder path'].status),
                         ('INFO', 'INFO', 'INFO'))
        self.assertIn('Setup.command --firmware', rows['arduino-cli'].detail)
        self.assertEqual(doctor.summary(checks), f'DOCTOR: PASS ({len(checks)} checks)')


if __name__ == '__main__':
    unittest.main()
