"""App shell: one window with Connect / Checks / Live / Review tabs, app-mode heartbeat shutdown, USB
(pyserial) availability, the desktop app entry (pywebview window, Edge fallback, shutdown on close),
file locations (Documents data folder, bundled files in the .exe), the open-data-folder route and the
.exe build inputs. No real window, Edge, Explorer or serial port is opened."""
import importlib
import json
import os
import re
import shutil
import socket
import struct
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
TEMP_ROOT = Path(os.environ.get('TMPDIR') or ROOT / '.test-tmp')
TEMP_ROOT.mkdir(parents=True, exist_ok=True)
server_module = importlib.import_module('portable_server')
app = importlib.import_module('tools.app.orbital_daq_app')
paths = importlib.import_module('tools.app.paths')


class ServerCase(unittest.TestCase):
    app_mode = {}

    def setUp(self):
        self.folder = tempfile.TemporaryDirectory(dir=TEMP_ROOT)
        self.server = server_module.build_server(Path(self.folder.name), port=0, seed=False, **self.app_mode)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.base = 'http://127.0.0.1:' + str(self.server.server_port)

    def tearDown(self):
        self.server.shutdown()
        self.server.store.close()
        self.server.server_close()
        self.thread.join(timeout=5)
        self.folder.cleanup()

    def request(self, path, payload=None):
        body = json.dumps(payload).encode() if payload is not None else None
        request = urllib.request.Request(self.base + path, data=body, headers={'Content-Type': 'application/json'})
        with urllib.request.urlopen(request, timeout=5) as response:
            return response.read(), response.headers


class ShellPageTests(ServerCase):
    def test_shell_is_the_root_page_with_four_tabs_and_its_own_background(self):
        html, headers = self.request('/')
        html = html.decode()
        for tab in ('connect', 'checks', 'live', 'review'):
            self.assertIn(f'href="#{tab}"', html)
            self.assertIn(f'id="tab-{tab}"', html)
        for marker in ('class="bg-stage"', 'id="bgCanvas"', 'id="provenanceBadge"', 'id="linkStatus"',
                       'id="skin"', 'id="effects"', 'src="/shell.js"', 'href="/theme.css"'):
            self.assertIn(marker, html)
        self.assertIn('value="static" selected', html)            # lightweight still background by default
        self.assertNotIn('https://', html)
        self.assertNotRegex(html, r'\sstyle=')                     # no inline styles (CSP style-src 'self')
        self.assertIn("frame-ancestors 'none'", headers['Content-Security-Policy'])  # nobody frames the shell

    def test_every_shell_and_theme_asset_is_served_offline(self):
        for name in ('theme.css', 'embed.js', 'background.js', 'shell.js', 'shell.css', 'heartbeat-worker.js'):
            body, headers = self.request('/' + name)
            self.assertGreater(len(body), 300, name)
            self.assertNotIn(b'https://', body, name)
            self.assertNotIn('\u2014'.encode(), body, name)       # no em dash anywhere
        self.assertTrue(self.request('/theme.css')[1]['Content-Type'].startswith('text/css'))
        self.assertIn('javascript', self.request('/shell.js')[1]['Content-Type'])

    def test_old_pages_stay_reachable_and_only_they_may_be_framed_by_this_server(self):
        for path in ('/mission', '/connections', '/bringup'):
            html, headers = self.request(path)
            self.assertIn(b'src="/embed.js"', html, path)
            self.assertIn(b'href="/theme.css"', html, path)
            self.assertIn("frame-ancestors 'self'", headers['Content-Security-Policy'], path)
        self.assertIn("frame-ancestors 'none'", self.request('/api/state')[1]['Content-Security-Policy'])
        mission = self.request('/mission')[0].decode()
        self.assertNotRegex(mission, r'\sstyle=')                  # the two old inline styles moved to CSS
        self.assertIn('id="modeHardware"', mission)                # the full page keeps its mode pill

    def test_tabs_load_pages_in_embed_and_view_modes(self):
        shell = (ROOT / 'web' / 'shell.js').read_text(encoding='utf-8')
        for src in ("'/connections?embed=1'", "'/bringup?embed=1'", "'/mission?embed=1&view=live'",
                    "'/mission?embed=1&view=review'"):
            self.assertIn(src, shell)
        self.assertIn("'/heartbeat-worker.js?window=' + windowId : '/heartbeat-worker.js'", shell)
        self.assertIn('try { new Worker(heartbeat); }', shell)
        embed = (ROOT / 'web' / 'embed.js').read_text(encoding='utf-8')
        self.assertIn("classList.add('embed')", embed)
        self.assertIn("classList.add('view-' + view)", embed)
        self.assertIn("'/connections': 'connect'", embed)          # links switch tabs inside the shell
        css = (ROOT / 'web' / 'mission.css').read_text(encoding='utf-8')
        live = ' '.join(re.findall(r'html\.view-live ([^,{]+)', css))
        review = ' '.join(re.findall(r'html\.view-review ([^,{]+)', css))
        for hidden in ('.run-library', '.playback', '.compare-control', '#runEventsPanel', '#export'):
            self.assertIn(hidden, live)
        self.assertNotIn('[data-panel=video]', live)               # the camera panel shows on Live (2026-11-22)
        for hidden in ('#operationPanel', '.live-health', '.simulator'):
            self.assertIn(hidden, review)
        self.assertIn('html.embed .sidebar .connection', css)     # one place connects: the Connect tab
        connect = self.request('/connections')[0].decode()
        for marker in ('id="sourceUsb"', 'id="sourceVirtual"', 'id="connectVirtual"', 'id="usbUnavailable"',
                       'id="portSelect"', 'id="safeOpen"'):
            self.assertIn(marker, connect)
        self.assertNotIn('checked', re.search(r'<input id="safeOpen"[^>]*>', connect).group(0))

    def test_synthetic_label_still_follows_the_data_inside_the_shell(self):
        shell = (ROOT / 'web' / 'shell.js').read_text(encoding='utf-8')
        body = shell[shell.index('function renderProvenance'):shell.index('let polling')]
        for source in ("'live stream'", "'virtual rig'", "'selected run'"):
            self.assertIn(source, body)
        mission = (ROOT / 'web' / 'mission.js').read_text(encoding='utf-8')
        self.assertIn("embed.send('provenance',{sources})", mission)


class AppRouteTests(ServerCase):
    def test_heartbeat_route_is_a_harmless_no_op_without_app_mode(self):
        result = json.loads(self.request('/api/app/heartbeat', {})[0])
        self.assertEqual(result, {'ok': True, 'app_mode': False})
        info = json.loads(self.request('/api/app/info')[0])
        self.assertEqual(info['app'], 'orbital-daq')
        self.assertFalse(info['app_mode'])
        self.assertEqual(Path(info['data_dir']), Path(self.folder.name))
        with self.assertRaises(urllib.error.HTTPError) as wrong:
            self.request('/api/app/heartbeat')                     # GET is not a heartbeat
        self.assertEqual(wrong.exception.code, 404)

    def test_usb_unavailable_without_pyserial_is_reported_in_state(self):
        self.assertTrue(json.loads(self.request('/api/app/info')[0])['usb_available'])  # this suite runs in .venv
        with mock.patch.dict(sys.modules, {'serial': None}):     # makes "import serial" fail
            info = json.loads(self.request('/api/app/info')[0])
        self.assertFalse(info['usb_available'])
        self.assertIn('.venv', info['usb_note'])
        self.assertIn('Nothing was installed', info['usb_note'])


class AppModeShutdownTests(ServerCase):
    app_mode = {'app_mode': True, 'app_timeout_s': 0.3, 'app_first_beat_grace_s': 0.5, 'app_tick_s': 0.05}

    def test_server_stops_and_finalizes_recording_when_heartbeats_stop(self):
        reader = self.server.controllers.get('serial')
        run = self.server.store._create('bench', duration=1)
        reader.run_id = run['id']; reader.recording = True        # an active host recording
        self.assertTrue(json.loads(self.request('/api/app/info')[0])['app_mode'])
        for _ in range(12):                                        # window open: beats keep it alive for 1.2 s
            self.assertEqual(json.loads(self.request('/api/app/heartbeat', {})[0])['app_mode'], True)
            time.sleep(0.1)
        self.assertTrue(self.thread.is_alive())
        self.thread.join(timeout=5)                                # window closed: no more beats
        self.assertFalse(self.thread.is_alive(), 'server did not stop after heartbeats stopped')
        self.assertFalse(reader.recording)
        self.assertEqual(self.server.store.get(run['id'])['status'], 'stopped')  # same as the Stop button

    def test_server_stops_if_the_window_never_sends_a_first_heartbeat(self):
        self.thread.join(timeout=5)
        self.assertFalse(self.thread.is_alive())


class WatchdogTests(unittest.TestCase):
    def test_counts_quiet_ticks_so_beats_postpone_the_timeout(self):
        fired = threading.Event()
        dog = server_module.AppWatchdog(fired.set, timeout_s=0.2, first_beat_grace_s=0.2, tick_s=0.02)
        dog.start()
        for _ in range(20):
            dog.beat(); time.sleep(0.02)
        self.assertFalse(fired.is_set())
        self.assertTrue(fired.wait(2))
        dog.stop()


class DesktopAppTests(unittest.TestCase):
    """tools/app/orbital_daq_app.py: one process, server in a thread, pywebview window, Edge fallback."""

    def free_port(self):
        with socket.socket() as probe:
            probe.bind(('127.0.0.1', 0))
            return probe.getsockname()[1]

    def test_detects_a_running_orbital_daq_server(self):
        with tempfile.TemporaryDirectory(dir=TEMP_ROOT) as folder:
            server = server_module.build_server(Path(folder), port=0, seed=False)
            thread = threading.Thread(target=server.serve_forever, daemon=True); thread.start()
            try:
                self.assertEqual(app.server_status(server.server_port), 'running')
            finally:
                server.shutdown(); server.store.close(); server.server_close(); thread.join(5)

    def test_free_port_and_foreign_program_are_told_apart(self):
        self.assertEqual(app.server_status(self.free_port()), 'free')

        class NotOurs(BaseHTTPRequestHandler):
            def do_GET(self):
                self.send_response(404); self.end_headers()
            def log_message(self, *args):
                pass
        other = ThreadingHTTPServer(('127.0.0.1', 0), NotOurs)
        thread = threading.Thread(target=other.serve_forever, daemon=True); thread.start()
        try:
            self.assertEqual(app.server_status(other.server_address[1]), 'other')
        finally:
            other.shutdown(); other.server_close(); thread.join(5)

    def test_second_launch_only_opens_another_window_on_the_running_server(self):
        with mock.patch.object(app, 'server_status', return_value='running'), \
             mock.patch.object(app, 'start_server') as start, \
             mock.patch.object(app, 'open_window') as window:
            self.assertEqual(app.main(), 0)
        start.assert_not_called()
        window.assert_called_once()
        self.assertRegex(window.call_args[0][0], r'^http://127\.0\.0\.1:\d+/\?window=[0-9a-f]{32}$')
        self.assertEqual(window.call_args[0][1:], ())                  # no server of its own to stop

    def test_first_launch_runs_the_server_then_the_window_then_shuts_down(self):
        server, thread = mock.Mock(), mock.Mock()
        with mock.patch.object(app, 'server_status', return_value='free'), \
             mock.patch.object(app, 'start_server', return_value=(server, thread)) as start, \
             mock.patch.object(app, 'open_window', return_value='webview') as window, \
             mock.patch.object(app, 'shutdown_after_window_closed') as shutdown:
            self.assertEqual(app.main(), 0)
        start.assert_called_once()
        self.assertIs(window.call_args[0][1], server)
        window_id = re.fullmatch(r'http://127\.0\.0\.1:\d+/\?window=([0-9a-f]{32})', window.call_args[0][0]).group(1)
        shutdown.assert_called_once_with(server, thread, window_id)   # the window close is the trigger

    def test_fallback_window_waits_for_the_watchdog_then_closes_store_and_port(self):
        server, thread = mock.Mock(), mock.Mock()
        with mock.patch.object(app, 'server_status', return_value='free'), \
             mock.patch.object(app, 'start_server', return_value=(server, thread)), \
             mock.patch.object(app, 'open_window', return_value='edge'), \
             mock.patch.object(app, 'shutdown_after_window_closed') as shutdown:
            self.assertEqual(app.main(), 0)
        shutdown.assert_not_called()
        thread.join.assert_called()
        server.store.close.assert_called_once()
        server.server_close.assert_called_once()

    def test_port_taken_by_another_program_shows_a_message_instead(self):
        with mock.patch.object(app, 'server_status', return_value='other'), \
             mock.patch.object(app, 'start_server') as start, \
             mock.patch.object(app, 'open_window') as window, \
             mock.patch.object(app, 'show_message') as message:
            self.assertEqual(app.main(), 1)
        start.assert_not_called(); window.assert_not_called()
        self.assertIn('already used', message.call_args[0][0])

    def test_open_window_tries_pywebview_first_then_edge_with_the_watchdog(self):
        url = 'http://127.0.0.1:8767/'
        server = mock.Mock()
        with mock.patch.object(app, 'open_webview_window', return_value=True) as native, \
             mock.patch.object(app, 'open_edge_window') as edge:
            self.assertEqual(app.open_window(url, server), 'webview')
        native.assert_called_once_with(url, server)                     # the window gives the server its folder picker
        edge.assert_not_called(); server.start_watchdog.assert_not_called()
        with mock.patch.object(app, 'open_webview_window', return_value=False), \
             mock.patch.object(app, 'open_edge_window', return_value='edge') as edge:
            self.assertEqual(app.open_window(url, server), 'edge')
        server.start_watchdog.assert_called_once()                     # only heartbeats can tell it closed
        edge.assert_called_once_with(url)

    def test_pywebview_window_settings(self):
        fake = mock.Mock()
        with mock.patch.dict(sys.modules, {'webview': fake}), \
             mock.patch.object(app, 'webview2_available', return_value=True), \
             mock.patch.object(app, 'screen_size', return_value=(1920, 1040)):
            self.assertTrue(app.open_webview_window('http://127.0.0.1:8767/'))
        args, kwargs = fake.create_window.call_args
        self.assertEqual(args, ('Orbital DAQ', 'http://127.0.0.1:8767/'))
        self.assertEqual((kwargs['width'], kwargs['height']), (1440, 900))
        self.assertTrue(kwargs['resizable'])
        self.assertEqual(kwargs['min_size'], app.MIN_WINDOW)
        start = fake.start.call_args.kwargs
        self.assertFalse(start['private_mode'])                         # localStorage (skin, effects) persists
        self.assertFalse(start['debug'])
        self.assertEqual(Path(start['storage_path']), app.APP_DATA / 'webview')
        self.assertEqual(app.APP_DATA.name, 'OrbitalDAQ')
        # pywebview failing to start means "use the fallback", not a crash
        fake.start.side_effect = RuntimeError('no WebView2')
        with mock.patch.dict(sys.modules, {'webview': fake}), \
             mock.patch.object(app, 'webview2_available', return_value=True):
            self.assertFalse(app.open_webview_window('http://127.0.0.1:8767/'))
            server = mock.Mock()
            self.assertFalse(app.open_webview_window('http://127.0.0.1:8767/', server))
        self.assertIsNone(server.folder_picker)                          # the fallback window has no folder dialog
        with mock.patch.object(app, 'webview2_available', return_value=False):
            self.assertFalse(app.open_webview_window('http://127.0.0.1:8767/'))

    def test_the_desktop_window_hands_the_server_a_native_folder_picker(self):
        fake = mock.Mock()
        window = fake.create_window.return_value
        server = mock.Mock(folder_picker=None)
        with mock.patch.dict(sys.modules, {'webview': fake}), \
             mock.patch.object(app, 'webview2_available', return_value=True), \
             mock.patch.object(app, 'screen_size', return_value=None):
            self.assertTrue(app.open_webview_window('http://127.0.0.1:8767/', server))
            picker = server.folder_picker
            self.assertTrue(callable(picker))
            window.create_file_dialog.return_value = ('E:\\OrbitalDAQ\\runs',)
            self.assertEqual(picker(Path('C:/Users/x/OrbitalDAQ/runs')), 'E:\\OrbitalDAQ\\runs')
            window.create_file_dialog.assert_called_with(fake.FileDialog.FOLDER, directory=str(Path('C:/Users/x/OrbitalDAQ/runs')))
            window.create_file_dialog.return_value = None              # the user pressed Cancel
            self.assertIsNone(picker(Path('C:/')))

    def test_a_saved_folder_that_cannot_open_falls_back_to_the_default(self):
        from daq_settings import Settings
        built = mock.Mock()
        with mock.patch.object(server_module, 'build_server', return_value=built) as build:
            server, thread = app.start_server(Settings(port=0, data_dir=Path('E:/OrbitalDAQ/runs'), data_dir_source='saved'))
            thread.join(2)
        self.assertEqual(build.call_args.kwargs['fallback_data_dir'], paths.default_data_dir())
        with mock.patch.object(server_module, 'build_server', return_value=built) as build:
            app.start_server(Settings(port=0, data_dir=Path('D:/forced'), data_dir_source='environment'))[1].join(2)
        self.assertIsNone(build.call_args.kwargs['fallback_data_dir'])   # DAQ_DATA_DIR never silently changes

    def test_window_fits_small_screens(self):
        self.assertEqual(app.window_size(None), (1440, 900))
        self.assertEqual(app.window_size((2560, 1400)), (1440, 900))
        self.assertEqual(app.window_size((1366, 728)), (1297, 691))     # a 1366 x 768 laptop
        self.assertEqual(app.window_size((800, 600)), app.MIN_WINDOW)

    def test_edge_fallback_uses_app_mode_with_its_own_profile_or_the_browser(self):
        url = 'http://127.0.0.1:8767/'
        with mock.patch.object(app, 'find_edge', return_value=Path('C:/Edge/msedge.exe')), \
             mock.patch.object(app.subprocess, 'Popen') as popen:
            self.assertEqual(app.open_edge_window(url), 'edge')
        args = popen.call_args[0][0]
        self.assertIn('--app=' + url, args)
        self.assertTrue(any(a.startswith('--user-data-dir=') and a.endswith('window-profile') for a in args))
        for switch in ('--disable-extensions', '--disable-sync', '--disable-background-mode'):
            self.assertIn(switch, args)
        with mock.patch.object(app, 'find_edge', return_value=None), \
             mock.patch.object(app.webbrowser, 'open') as browser:
            self.assertEqual(app.open_edge_window(url), 'browser')
        browser.assert_called_once_with(url)

    def test_without_a_native_window_and_without_edge_the_default_browser_opens(self):
        # A Mac whose pywebview cannot start: the default browser shows the app, the watchdog ends the server.
        url = 'http://127.0.0.1:8767/'
        server = mock.Mock()
        with mock.patch.object(app, 'open_webview_window', return_value=False), \
             mock.patch.object(app, 'find_edge', return_value=None), \
             mock.patch.object(app.subprocess, 'Popen') as popen, \
             mock.patch.object(app.webbrowser, 'open') as browser:
            self.assertEqual(app.open_window(url, server), 'browser')
        browser.assert_called_once_with(url)
        popen.assert_not_called()
        server.start_watchdog.assert_called_once()
        if os.name != 'nt':
            self.assertIsNone(app.find_edge())                          # Edge app mode is Windows-only

    def test_mac_window_uses_the_cocoa_backend_and_windows_start_call_is_unchanged(self):
        for platform, gui in (('darwin', 'cocoa'), ('win32', None)):
            fake = mock.Mock()
            with mock.patch.dict(sys.modules, {'webview': fake}), \
                 mock.patch.object(app, 'sys', SimpleNamespace(platform=platform)), \
                 mock.patch.object(app, 'webview2_available', return_value=True), \
                 mock.patch.object(app, 'screen_size', return_value=None):
                self.assertTrue(app.open_webview_window('http://127.0.0.1:8767/'))
            start = fake.start.call_args.kwargs
            self.assertEqual(start.get('gui'), gui, platform)
            self.assertEqual(sorted(k for k in start if k != 'gui'), ['debug', 'icon', 'private_mode', 'storage_path'])

    def test_mac_native_window_needs_the_cocoa_backend(self):
        import types
        fake, cocoa = mock.Mock(), types.ModuleType('webview.platforms.cocoa')
        with_cocoa, without = types.ModuleType('webview.platforms'), types.ModuleType('webview.platforms')
        with_cocoa.cocoa = cocoa
        with mock.patch.object(app, 'sys', SimpleNamespace(platform='darwin')):
            with mock.patch.dict(sys.modules, {'webview': fake, 'webview.platforms': with_cocoa,
                                               'webview.platforms.cocoa': cocoa}):
                self.assertTrue(app.webview2_available())
            with mock.patch.dict(sys.modules, {'webview': fake, 'webview.platforms': without}):
                sys.modules.pop('webview.platforms.cocoa', None)   # restored by patch.dict
                self.assertFalse(app.webview2_available())          # pyobjc missing: ImportError

    def test_open_data_folder_uses_finder_on_a_mac(self):
        with mock.patch.object(app.subprocess, 'Popen') as popen:
            app.open_in_finder(Path('/Users/someone/OrbitalDAQ/runs'))
        self.assertEqual(popen.call_args[0][0], ['open', str(Path('/Users/someone/OrbitalDAQ/runs'))])
        self.assertNotIn('shell', popen.call_args.kwargs)
        source = (ROOT / 'tools' / 'app' / 'orbital_daq_app.py').read_text(encoding='utf-8')
        self.assertIn("elif sys.platform == 'darwin':               # macOS: Finder\n"
                      "        server.folder_opener = open_in_finder", source)

    def test_one_launcher_runs_the_desktop_app_entry(self):
        self.assertTrue((ROOT / 'Launch DAQ.cmd').exists())
        self.assertFalse((ROOT / 'Launch Mission Control.cmd').exists())
        self.assertFalse((ROOT / 'Launch Read Only Acquisition.cmd').exists())
        cmd = (ROOT / 'Launch DAQ.cmd').read_text(encoding='utf-8')
        self.assertIn(r'.venv\Scripts\pythonw.exe', cmd)
        self.assertIn(r'tools\app\orbital_daq_app.py', cmd)
        self.assertNotIn('--app-mode', cmd)
        self.assertFalse((ROOT / 'tools' / 'app' / 'launch_daq.py').exists())   # old forwarder removed 2026-11-26


class WindowClosedShutdownTests(unittest.TestCase):
    def test_closing_the_window_stops_recordings_the_server_and_frees_the_port(self):
        folder = tempfile.TemporaryDirectory(dir=TEMP_ROOT)
        self.addCleanup(folder.cleanup)
        server = server_module.build_server(Path(folder.name), port=0, seed=False)
        port = server.server_port
        thread = threading.Thread(target=server.serve_forever, daemon=True); thread.start()
        reader = server.controllers.get('serial')
        serial_run = server.store._create('bench', duration=1)
        reader.run_id = serial_run['id']; reader.recording = True       # an active USB host recording
        simulated = server.store.start('bench', duration=60, speed=1)   # an active simulated recording
        self.assertEqual(server.store.get(simulated['id'])['status'], 'acquiring')
        app.shutdown_after_window_closed(server, thread)                  # no real window involved
        self.assertFalse(thread.is_alive())
        self.assertFalse(reader.recording)
        self.assertEqual(server.store.get(serial_run['id'])['status'], 'stopped')
        self.assertNotEqual(server.store.get(simulated['id'])['status'], 'acquiring')
        self.assertTrue(app.port_is_free(port))


class LiveSidebarTests(unittest.TestCase):
    def test_usb_mode_sidebar_shows_device_rates_losses_and_recording(self):
        html = (ROOT / 'web' / 'index.html').read_text(encoding='utf-8')
        self.assertIn('<section class="live-facts hardware-only" id="liveFacts"', html)
        css = (ROOT / 'web' / 'mission.css').read_text(encoding='utf-8')
        self.assertIn('html.view-review .live-facts{display:none!important}', css)     # Review keeps its run library
        js = (ROOT / 'web' / 'mission.js').read_text(encoding='utf-8')
        facts = js[js.index('function renderLiveFacts(s)'):js.index('function renderHardwareAcquisition(s)')]
        for row in ("'Device'", "'Lines'", "'Sensors'", "'Losses'", "'Teensy SD'", "'PC recording'"):
            self.assertIn(row, facts)
        self.assertIn('renderLiveFacts(s);', js[js.index('function renderHardwareAcquisition(s)'):])

    def test_panels_menu_hides_the_virtual_procedure_choice_in_usb_mode(self):
        js = (ROOT / 'web' / 'workspace.js').read_text(encoding='utf-8')
        self.assertIn("if (id==='procedure') label.classList.add('sim-only');", js)
        css = (ROOT / 'web' / 'mission.css').read_text(encoding='utf-8')
        self.assertIn('body[data-system-mode=hardware] .sim-only{display:none!important}', css)


class TwoWindowsTests(unittest.TestCase):
    def test_closing_the_first_window_keeps_the_server_up_for_the_second(self):
        """Earlier bug: two app windows on one server; closing the window of the process that owns the
        server stopped it under the other window. Now the owner waits for heartbeats from other windows and
        hands over to the heartbeat watchdog; the server stops only after the last window goes quiet."""
        folder = tempfile.TemporaryDirectory(dir=TEMP_ROOT)
        self.addCleanup(folder.cleanup)
        server = server_module.build_server(Path(folder.name), port=0, seed=False)
        port = server.server_port
        thread = threading.Thread(target=server.serve_forever, daemon=True); thread.start()
        reader = server.controllers.get('serial')
        run = server.store._create('bench', duration=1)
        reader.run_id = run['id']; reader.recording = True             # a recording the second window shows
        second_window_open = threading.Event(); second_window_open.set()

        def second_window():                                            # its shell.js heartbeat
            while second_window_open.is_set():
                request = urllib.request.Request(f'http://127.0.0.1:{port}/api/app/heartbeat', b'{}',
                                                 {'Content-Type': 'application/json'})
                urllib.request.urlopen(request, timeout=5).read()
                time.sleep(0.2)
        beats = threading.Thread(target=second_window, daemon=True); beats.start()
        closer = threading.Thread(target=app.shutdown_after_window_closed,
                                  args=(server, thread), kwargs={'wait_s': 1.0, 'watchdog_timeout_s': 0.6}, daemon=True)
        closer.start()                                                  # the first window has just closed
        time.sleep(2.0)
        self.assertTrue(thread.is_alive(), 'server stopped while another window was open')
        self.assertTrue(reader.recording)
        second_window_open.clear(); beats.join(timeout=5)               # the second window closes too
        closer.join(timeout=10)
        self.assertFalse(thread.is_alive())
        self.assertFalse(reader.recording)
        self.assertEqual(server.store.get(run['id'])['status'], 'stopped')
        self.assertTrue(app.port_is_free(port))

    def test_without_another_window_the_server_stops_after_the_short_wait(self):
        server = mock.Mock(); server.beat_since.return_value = False
        clock = iter(i * 0.5 for i in range(100))
        self.assertFalse(app.other_window_open(server, 2.0, clock=lambda: next(clock), sleep=lambda s: None))
        server.beat_since.return_value = True
        self.assertTrue(app.other_window_open(server, 2.0, sleep=lambda s: None))


class BeatBook:
    """The server's per-window heartbeat bookkeeping (portable_server.DAQServer) without a socket."""
    record_beat = server_module.DAQServer.record_beat
    forget_window = server_module.DAQServer.forget_window
    beat_since = server_module.DAQServer.beat_since

    def __init__(self):
        self.last_beat, self.window_beats, self.closed_windows = None, {}, set()
        self.beat_lock, self.watchdog = threading.Lock(), None


class WindowIdTests(unittest.TestCase):
    """Mac close bug (2026-12-01): WKWebView keeps the closed window's page, and its heartbeat worker, running
    after webview.start() returns, so the closed window kept "another window is open" true forever and the
    process never exited. Each desktop window now has an id; its own beats are ignored once it closes."""
    OWN, OTHER = 'a' * 32, 'b' * 32

    def closed_window_sees_another(self, beaters):
        """Fake clock: the own window closes at t=100 and keeps beating every 2 s, as on a Mac; `beaters`
        are the other pages beating every 2 s. Returns other_window_open()'s answer."""
        book, now = BeatBook(), [100.0]
        book.record_beat(self.OWN, now=99.0)                            # a beat just before the close
        book.forget_window(self.OWN)                                    # what shutdown_after_window_closed does first
        due = {window: 100.0 + 0.7 * i for i, window in enumerate([self.OWN, *beaters])}

        def sleep(seconds):
            now[0] += seconds
            for window, at in due.items():
                if now[0] >= at:
                    book.record_beat(window, now=now[0]); due[window] = at + 2.0
        return app.other_window_open(book, 4.5, clock=lambda: now[0], sleep=sleep)

    def test_own_window_beats_after_close_are_ignored(self):
        self.assertFalse(self.closed_window_sees_another([]))

    def test_another_window_id_keeps_the_server_alive(self):
        self.assertTrue(self.closed_window_sees_another([self.OTHER]))

    def test_a_page_without_an_id_counts_as_another_window(self):
        self.assertTrue(self.closed_window_sees_another([None]))        # a browser tab, or an old page

    def test_bookkeeping_per_window_and_the_watchdog_ignores_a_forgotten_window(self):
        book = BeatBook(); book.watchdog = mock.Mock()
        self.assertTrue(book.record_beat(self.OWN, now=10.0))
        self.assertTrue(book.record_beat(None, now=11.0))
        self.assertEqual(book.window_beats, {self.OWN: 10.0, None: 11.0})
        self.assertTrue(book.beat_since(10.5)); self.assertFalse(book.beat_since(11.0))
        book.forget_window(self.OWN)
        book.forget_window(None)                                        # an id-less page cannot be forgotten
        self.assertEqual(book.window_beats, {None: 11.0})
        book.watchdog.reset_mock()
        self.assertFalse(book.record_beat(self.OWN, now=20.0))          # dropped: not stored, watchdog not fed
        book.watchdog.beat.assert_not_called()
        self.assertFalse(book.beat_since(11.0))
        self.assertTrue(book.record_beat(self.OTHER, now=21.0))
        book.watchdog.beat.assert_called_once()
        self.assertEqual(book.last_beat, 21.0)

    def test_at_most_a_bounded_number_of_windows_is_tracked(self):
        book = BeatBook()
        for i in range(server_module.MAX_TRACKED_WINDOWS + 10):
            book.record_beat(f'{i:032x}', now=float(i))
        self.assertEqual(len(book.window_beats), server_module.MAX_TRACKED_WINDOWS)
        self.assertNotIn(f'{0:032x}', book.window_beats)               # the oldest go first
        self.assertIn(f'{server_module.MAX_TRACKED_WINDOWS + 9:032x}', book.window_beats)

    def test_window_ids_are_random_hex_and_go_in_the_window_url(self):
        first, second = app.new_window_id(), app.new_window_id()
        self.assertNotEqual(first, second)
        self.assertRegex(first, r'^[0-9a-f]{32}$')
        self.assertTrue(server_module.WINDOW_ID.fullmatch(first))
        self.assertEqual(app.window_url(8767, first), f'http://127.0.0.1:8767/?window={first}')

    def test_page_and_worker_pass_the_id_on_only_if_it_has_the_right_format(self):
        worker = (ROOT / 'web' / 'heartbeat-worker.js').read_text(encoding='utf-8')
        self.assertIn("new URLSearchParams(self.location.search).get('window')", worker)
        self.assertIn('/^[0-9a-f]{32}$/.test(windowId) ? {window: windowId} : {}', worker)
        shell = (ROOT / 'web' / 'shell.js').read_text(encoding='utf-8')
        self.assertIn("new URLSearchParams(location.search).get('window')", shell)
        self.assertIn('/^[0-9a-f]{32}$/.test(windowId)', shell)
        node = shutil.which('node')
        if not node:      # the source checks above still ran; the behaviour check needs Node.js
            return
        script = ('const sent=[];globalThis.fetch=(url,o)=>{sent.push([url,o.body]);return Promise.resolve();};'
                  'globalThis.setInterval=()=>0;'
                  'for(const search of ["?window=' + self.OWN + '","","?window=NOT-HEX","?window=' + 'A' * 32 + '"]){'
                  'globalThis.self={location:{search}};new Function(' + json.dumps(worker) + ')();}'
                  'process.stdout.write(JSON.stringify(sent));')
        done = subprocess.run([node, '-e', script], capture_output=True, text=True, timeout=60)
        self.assertEqual(done.returncode, 0, done.stderr)
        sent = json.loads(done.stdout)
        self.assertEqual({url for url, _ in sent}, {'/api/app/heartbeat'})
        self.assertEqual([json.loads(body) for _, body in sent], [{'window': self.OWN}, {}, {}, {}])


class HeartbeatRouteTests(ServerCase):
    def post(self, payload):
        try:
            return 200, json.loads(self.request('/api/app/heartbeat', payload)[0])
        except urllib.error.HTTPError as error:
            return error.code, json.loads(error.read())

    def test_window_id_format_is_checked_strictly(self):
        for bad in ('A' * 32, 'a' * 31, 'a' * 33, 'g' * 32, ' ' + 'a' * 31, 'a' * 32 + '\n', 42, ['a' * 32], {}):
            status, body = self.post({'window': bad})
            self.assertEqual(status, 400, bad)
            self.assertIn('32 lowercase hexadecimal', body['error'])
        self.assertEqual(self.server.window_beats, {})                  # refused beats are not recorded
        self.assertEqual(self.post({'window': 'c' * 32}), (200, {'ok': True, 'app_mode': False}))
        self.assertEqual(self.post({}), (200, {'ok': True, 'app_mode': False}))
        self.assertEqual(self.post({'window': None}), (200, {'ok': True, 'app_mode': False}))
        self.assertEqual(set(self.server.window_beats), {'c' * 32, None})
        self.server.forget_window('c' * 32)
        self.assertEqual(self.post({'window': 'c' * 32})[0], 200)       # still answered, just not counted
        self.assertEqual(set(self.server.window_beats), {None})


class MacWindowCloseTests(unittest.TestCase):
    """The Mac case end to end on a real loopback server: the closed window's page keeps beating with its id."""

    def setUp(self):
        folder = tempfile.TemporaryDirectory(dir=TEMP_ROOT)
        self.addCleanup(folder.cleanup)
        self.server = server_module.build_server(Path(folder.name), port=0, seed=False)
        self.port = self.server.server_port
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True); self.thread.start()
        self.reader = self.server.controllers.get('serial')
        self.run = self.server.store._create('bench', duration=1)
        self.reader.run_id = self.run['id']; self.reader.recording = True
        self.pages = []

    def tearDown(self):
        for page in self.pages:
            page.set()
        if self.thread.is_alive():
            self.server.shutdown(); self.server.store.close(); self.server.server_close()

    def beating_page(self, window_id):
        """A page whose heartbeat worker keeps going until the returned event is set."""
        stop = threading.Event(); self.pages.append(stop)
        body = json.dumps({} if window_id is None else {'window': window_id}).encode()

        def beat():
            while not stop.is_set():
                request = urllib.request.Request(f'http://127.0.0.1:{self.port}/api/app/heartbeat', body,
                                                 {'Content-Type': 'application/json'})
                try:
                    urllib.request.urlopen(request, timeout=5).read()
                except OSError:
                    return                                              # the server has stopped
                stop.wait(0.2)
        threading.Thread(target=beat, daemon=True).start()
        return stop

    def close_own_window(self, own):
        closer = threading.Thread(target=app.shutdown_after_window_closed, args=(self.server, self.thread, own),
                                  kwargs={'wait_s': 1.0, 'watchdog_timeout_s': 0.6}, daemon=True)
        closer.start()
        return closer

    def test_closing_the_window_ends_the_server_although_its_page_keeps_beating(self):
        own = app.new_window_id()
        self.beating_page(own)                                          # outlives the window, as WKWebView does
        time.sleep(0.5)
        closer = self.close_own_window(own)
        closer.join(timeout=10)
        self.assertFalse(closer.is_alive(), 'shutdown hung: the closed window kept the server alive')
        self.assertFalse(self.thread.is_alive())
        self.assertFalse(self.reader.recording)
        self.assertEqual(self.server.store.get(self.run['id'])['status'], 'stopped')
        self.assertTrue(app.port_is_free(self.port))

    def test_a_second_window_keeps_it_alive_and_the_closed_window_does_not_feed_the_watchdog(self):
        own, other = app.new_window_id(), app.new_window_id()
        self.beating_page(own)
        second = self.beating_page(other)                               # a second double-click's window
        time.sleep(0.5)
        closer = self.close_own_window(own)
        time.sleep(2.0)
        self.assertTrue(self.thread.is_alive(), 'server stopped while another window was open')
        self.assertTrue(self.reader.recording)
        second.set()                                                    # the second window closes too
        closer.join(timeout=10)
        self.assertFalse(closer.is_alive(), 'the closed window kept the watchdog alive')
        self.assertFalse(self.thread.is_alive())
        self.assertEqual(self.server.store.get(self.run['id'])['status'], 'stopped')

    def test_a_browser_tab_without_an_id_keeps_it_alive_until_it_closes(self):
        own = app.new_window_id()
        self.beating_page(own)
        tab = self.beating_page(None)
        time.sleep(0.5)
        closer = self.close_own_window(own)
        time.sleep(2.0)
        self.assertTrue(self.thread.is_alive())
        tab.set()
        closer.join(timeout=10)
        self.assertFalse(closer.is_alive())
        self.assertFalse(self.thread.is_alive())


class PathTests(unittest.TestCase):
    """tools/app/paths.py and the data folder order in daq_settings.py (team rule, 2026-11-21: per-user default folder, changeable)."""

    def test_default_data_folder_is_in_the_home_folder_not_documents(self):
        fake_home = Path('C:/Users/someone')
        with mock.patch.object(paths.Path, 'home', return_value=fake_home):
            self.assertEqual(paths.default_data_dir(), fake_home / 'OrbitalDAQ' / 'runs')
        self.assertEqual(paths.default_data_dir(), Path.home() / 'OrbitalDAQ' / 'runs')
        self.assertNotIn('Documents', paths.default_data_dir().parts)
        self.assertNotIn('OneDrive', str(paths.default_data_dir()))
        if os.name == 'nt':                                               # %USERPROFILE%\OrbitalDAQ\runs
            self.assertEqual(paths.default_data_dir(), Path(os.environ['USERPROFILE']) / 'OrbitalDAQ' / 'runs')

    def test_machine_settings_file_location_per_system(self):
        if os.name == 'nt':
            self.assertEqual(paths.machine_settings_file(), Path(os.environ['LOCALAPPDATA']) / 'OrbitalDAQ' / 'settings.json')
        with mock.patch.object(paths.sys, 'platform', 'darwin'):
            self.assertEqual(paths.machine_settings_file(),
                             Path.home() / 'Library' / 'Application Support' / 'OrbitalDAQ' / 'settings.json')
            # App internals (log, window storage) stay out of the ~/OrbitalDAQ data folder on a Mac.
            self.assertEqual(paths.app_internal_dir(), Path.home() / 'Library' / 'Application Support' / 'OrbitalDAQ')
            self.assertEqual(paths.default_data_dir(), Path.home() / 'OrbitalDAQ' / 'runs')
            self.assertNotEqual(paths.app_internal_dir(), paths.user_data_root())
        with mock.patch.object(paths.sys, 'platform', 'linux'), \
             mock.patch.dict(os.environ, {'XDG_CONFIG_HOME': str(TEMP_ROOT / 'xdg')}):
            self.assertEqual(paths.machine_settings_file(), TEMP_ROOT / 'xdg' / 'OrbitalDAQ' / 'settings.json')

    def test_data_folder_order_environment_then_saved_choice_then_default(self):
        import daq_settings
        from daq_settings import Settings, load_settings, save_data_dir_choice
        self.assertEqual(Settings().data_dir, paths.default_data_dir())
        self.assertEqual((Settings().port, Settings().data_dir_source), (8767, 'default'))
        fake_default = TEMP_ROOT / 'fake-home' / 'OrbitalDAQ' / 'runs'
        with tempfile.TemporaryDirectory(dir=TEMP_ROOT) as folder, \
             mock.patch.object(daq_settings, 'default_data_dir', return_value=fake_default):
            root = Path(folder)
            machine = root / 'machine' / 'settings.json'                  # stands in for %LOCALAPPDATA%
            load = lambda **environ: load_settings(root, environ=environ, settings_file=machine)
            first = load()
            self.assertEqual((first.data_dir, first.data_dir_source), (fake_default, 'default'))
            chosen = (root / 'Z drive' / 'OrbitalDAQ' / 'runs').resolve()
            save_data_dir_choice(chosen, machine)                         # what Change data folder writes
            self.assertEqual(json.loads(machine.read_text(encoding='utf-8')), {'data_dir': str(chosen)})
            saved = load()
            self.assertEqual((saved.data_dir, saved.data_dir_source), (chosen, 'saved'))
            forced = (root / 'forced').resolve()
            env = load(DAQ_DATA_DIR=str(forced))                           # the environment always wins
            self.assertEqual((env.data_dir, env.data_dir_source), (forced, 'environment'))
            (root / '.env').write_text('DAQ_DATA_DIR=runs\n', encoding='utf-8')
            dotenv = load()                                                # so does .env
            self.assertEqual((dotenv.data_dir, dotenv.data_dir_source), ((root / 'runs').resolve(), 'environment'))
            (root / '.env').unlink()
            self.assertEqual(load(DAQ_PORT='8790').port, 8790)
            # Other keys survive a save; a broken or relative saved value falls back to the default.
            machine.write_text(json.dumps({'data_dir': str(chosen), 'profile': 'kept'}), encoding='utf-8')
            save_data_dir_choice(forced, machine)
            self.assertEqual(json.loads(machine.read_text(encoding='utf-8')), {'data_dir': str(forced), 'profile': 'kept'})
            for broken in ('not json', '[]', '{"data_dir": "relative/runs"}', '{"data_dir": 5}'):
                machine.write_text(broken, encoding='utf-8')
                self.assertEqual(load().data_dir_source, 'default', broken)
            self.assertFalse(list(machine.parent.glob('*.tmp')))          # written through a temporary file
        self.assertFalse(fake_default.exists())                           # settings never create folders

    def test_resource_root_in_the_repo_and_inside_the_exe(self):
        self.assertEqual(paths.resource_root(), ROOT)
        self.assertEqual(paths.settings_root(), ROOT)
        self.assertFalse(paths.is_frozen())
        bundle = TEMP_ROOT / '_MEI12345'
        exe = TEMP_ROOT / 'install' / 'OrbitalDAQ.exe'
        with mock.patch.object(sys, 'frozen', True, create=True), \
             mock.patch.object(sys, '_MEIPASS', str(bundle), create=True), \
             mock.patch.object(sys, 'executable', str(exe)):
            self.assertTrue(paths.is_frozen())
            self.assertEqual(paths.resource_root(), bundle)               # bundled read-only files
            self.assertEqual(paths.settings_root(), exe.resolve().parent)  # .env beside the .exe
            self.assertNotIn(bundle, paths.default_data_dir().parents)     # data never inside the bundle
        self.assertEqual(paths.app_internal_dir().name, 'OrbitalDAQ')

    def test_bundled_files_are_read_through_resource_root(self):
        import portable_daq
        from tools.bringup import report, webapi
        self.assertEqual(portable_daq.ROOT, paths.resource_root())
        self.assertEqual(webapi.WIRING_DOC, paths.resource_root() / 'docs' / 'WIRING_BENCH.md')
        self.assertEqual(report.ROOT, paths.resource_root())               # results are never saved in the bundle
        server_text = (ROOT / 'portable_server.py').read_text(encoding='utf-8')
        self.assertIn('from portable_daq import ROOT', server_text)


class OpenDataFolderTests(ServerCase):
    def post(self, payload):
        try:
            body, _ = self.request('/api/app/open-data-folder', payload)
            return 200, json.loads(body)
        except urllib.error.HTTPError as error:
            return error.code, json.loads(error.read())

    def test_route_opens_only_the_data_folder(self):
        opener = mock.Mock()
        self.server.folder_opener = opener
        self.assertTrue(json.loads(self.request('/api/app/info')[0])['can_open_data_dir'])
        folder = Path(self.folder.name).resolve()
        for other in (str(ROOT), 'C:\\Windows', str(folder.parent), str(folder / 'sub'), '..', 'calc.exe', 42):
            status, body = self.post({'path': other})
            self.assertEqual(status, 403, other)
            self.assertIn('Only the app data folder', body['error'])
        opener.assert_not_called()
        self.assertEqual(self.post({'path': str(folder)})[0], 200)
        self.assertEqual(self.post({})[0], 200)                            # no path means the data folder
        self.assertEqual([c.args[0] for c in opener.call_args_list], [folder, folder])

    def test_without_the_desktop_app_nothing_is_opened(self):
        self.assertFalse(json.loads(self.request('/api/app/info')[0])['can_open_data_dir'])
        status, body = self.post({})
        self.assertEqual(status, 501)
        self.assertIn(str(Path(self.folder.name).resolve()), body['error'])

    def test_settings_menu_has_the_button(self):
        html = self.request('/')[0].decode()
        self.assertIn('id="openDataFolder"', html)
        shell = (ROOT / 'web' / 'shell.js').read_text(encoding='utf-8')
        self.assertIn("'/api/app/open-data-folder'", shell)
        self.assertIn('info.can_open_data_dir', shell)
        source = (ROOT / 'tools' / 'app' / 'orbital_daq_app.py').read_text(encoding='utf-8')
        self.assertIn('server.folder_opener = open_in_explorer', source)


class ChangeDataFolderTests(ServerCase):
    """Settings > Change data folder: POST /api/app/change-data-folder with the desktop app's folder picker
    (a mock here; no dialog opens). Runs are never moved, copied or deleted."""

    def setUp(self):
        super().setUp()
        self.other = tempfile.TemporaryDirectory(dir=TEMP_ROOT)
        self.addCleanup(self.other.cleanup)
        self.machine = Path(self.other.name) / 'machine-settings' / 'settings.json'  # not the real %LOCALAPPDATA%
        self.server.settings_file = self.machine
        # A temp folder passed to build_server counts as fixed ('command line'); act as the default folder.
        self.assertEqual(self.server.data_dir_source, 'command line')
        self.server.data_dir_source = 'default'
        self.target = Path(self.other.name) / 'Z OrbitalDAQ' / 'runs'

    def post(self):
        try:
            body, _ = self.request('/api/app/change-data-folder', {})
            return 200, json.loads(body)
        except urllib.error.HTTPError as error:
            return error.code, json.loads(error.read())

    def info(self):
        return json.loads(self.request('/api/app/info')[0])

    def test_without_the_desktop_window_the_control_is_hidden_and_nothing_changes(self):
        info = self.info()
        self.assertFalse(info['can_change_data_dir'])
        self.assertEqual(info['data_dir_source'], 'default')
        status, body = self.post()
        self.assertEqual(status, 501)
        self.assertIn('desktop window', body['error'])
        self.assertFalse(self.machine.exists())
        html = self.request('/')[0].decode()
        self.assertIn('id="changeDataFolder"', html)
        self.assertRegex(html, r'<button id="changeDataFolder"[^>]*hidden')
        shell = (ROOT / 'web' / 'shell.js').read_text(encoding='utf-8')
        self.assertIn("q('changeDataFolder').hidden = !info.can_change_data_dir", shell)
        self.assertIn("'/api/app/change-data-folder'", shell)
        self.assertIn('location.reload()', shell)                          # every tab then lists the new folder

    def test_switch_saves_the_choice_uses_the_new_folder_and_leaves_old_runs_alone(self):
        old_root = Path(self.server.store.root)
        old_run = self.server.store.simulate('bench', duration=1)
        before = sorted(p.name for p in old_root.iterdir())
        picker = mock.Mock(return_value=str(self.target))
        self.server.folder_picker = picker
        self.assertTrue(self.info()['can_change_data_dir'])
        status, body = self.post()
        self.assertEqual(status, 200, body)
        self.assertTrue(body['changed'])
        self.assertTrue(body['example_added'])
        picker.assert_called_once_with(old_root.resolve())                 # the dialog starts in the current folder
        self.assertEqual(Path(self.server.store.root), self.target.resolve())
        self.assertEqual(json.loads(self.machine.read_text(encoding='utf-8')), {'data_dir': str(self.target.resolve())})
        info = self.info()
        self.assertEqual((Path(info['data_dir']), info['data_dir_source']), (self.target.resolve(), 'saved'))
        runs = json.loads(self.request('/api/state')[0])['runs']
        self.assertEqual([r['name'] for r in runs], [server_module.EXAMPLE_RUN_NAME])   # one example in the empty folder
        self.assertEqual(runs[0]['provenance'], 'SYNTHETIC')
        self.assertEqual(sorted(p.name for p in old_root.iterdir()), before)  # nothing moved, copied or deleted
        self.assertTrue((old_root / old_run['id'] / 'run.json').is_file())
        self.assertNotIn(old_run['id'], [r['id'] for r in runs])
        # the fresh controllers write into the new folder
        self.assertIs(self.server.controllers.get('serial').store, self.server.store)
        self.assertIs(self.server.controller.store, self.server.store)
        # a folder that already holds runs gets no example
        picker.return_value = str(old_root)
        status, body = self.post()
        self.assertEqual((status, body['changed'], body['example_added']), (200, True, False))
        self.assertEqual(len(json.loads(self.request('/api/state')[0])['runs']), 1)

    def test_cancel_or_the_same_folder_changes_nothing(self):
        self.server.folder_picker = mock.Mock(return_value=None)
        self.assertEqual(self.post(), (200, {'changed': False, 'data_dir': str(Path(self.folder.name).resolve())}))
        self.server.folder_picker = mock.Mock(return_value=self.folder.name)
        self.assertFalse(self.post()[1]['changed'])
        self.assertFalse(self.machine.exists())

    def test_refused_while_connected_or_recording_and_the_dialog_never_opens(self):
        picker = mock.Mock(return_value=str(self.target))
        self.server.folder_picker = picker
        reader = self.server.controllers.get('serial')
        cases = []
        self.server.controller.command('connect', {'project': 'microgravity'})          # virtual rig connected
        cases.append(('virtual rig', self.post()))
        self.server.controller.command('disconnect')
        reader.state = 'STREAMING'                                                       # USB device connected
        cases.append(('USB device', self.post()))
        reader.state = 'DISCONNECTED'
        reader.recording = True                                                          # USB host recording
        cases.append(('recording is running', self.post()))
        reader.recording = False
        simulated = self.server.store.start('bench', duration=60, speed=1)                # simulated recording
        cases.append(('recording is running', self.post()))
        self.server.store.stop(simulated['id'])
        for expected, (status, body) in cases:
            self.assertEqual(status, 409, expected)
            self.assertIn(expected, body['error'])
        picker.assert_not_called()
        self.assertEqual(Path(self.server.store.root), Path(self.folder.name))
        self.assertFalse(self.machine.exists())

    def test_refused_if_something_connects_while_the_dialog_is_open(self):
        def connect_then_pick(start):
            self.server.controller.command('connect', {'project': 'microgravity'})
            return str(self.target)
        self.server.folder_picker = connect_then_pick
        status, body = self.post()
        self.assertEqual(status, 409)
        self.assertIn('virtual rig', body['error'])
        self.assertEqual(Path(self.server.store.root), Path(self.folder.name))
        self.assertFalse(self.target.exists())
        self.server.controller.command('disconnect')

    def test_data_dir_environment_override_wins_and_a_bad_folder_changes_nothing(self):
        self.server.folder_picker = mock.Mock(return_value=str(self.target))
        for source, text in (('environment', 'DAQ_DATA_DIR'), ('command line', '--data-dir')):
            self.server.data_dir_source = source
            status, body = self.post()
            self.assertEqual(status, 409, source)
            self.assertIn(text, body['error'])
        self.server.folder_picker.assert_not_called()
        from daq_settings import Settings                                  # how build_server names the source
        for folder, settings, expected in ((self.folder.name, Settings(data_dir=Path(self.folder.name), data_dir_source='saved'), 'saved'),
                                           (self.folder.name, Settings(data_dir_source='default'), 'command line')):
            built = server_module.build_server(Path(folder), port=0, seed=False, settings=settings)
            built.store.close(); built.server_close()
            self.assertEqual(built.data_dir_source, expected)
        self.server.data_dir_source = 'default'
        a_file = Path(self.other.name) / 'not-a-folder.txt'
        a_file.write_text('x', encoding='utf-8')
        self.server.folder_picker = mock.Mock(return_value=str(a_file))
        status, body = self.post()
        self.assertEqual(status, 500)
        self.assertIn('unchanged', body['error'])
        self.assertEqual(Path(self.server.store.root), Path(self.folder.name))
        self.assertFalse(self.machine.exists())

    def test_server_code_never_opens_the_dialog_itself(self):
        server_text = (ROOT / 'portable_server.py').read_text(encoding='utf-8')
        self.assertNotIn('import webview', server_text)
        self.assertNotIn('create_file_dialog', server_text)
        source = (ROOT / 'tools' / 'app' / 'orbital_daq_app.py').read_text(encoding='utf-8')
        self.assertIn('server.folder_picker = make_folder_picker(window)', source)
        self.assertIn('webview.FileDialog.FOLDER', source)


class ExampleRunTests(unittest.TestCase):
    def test_an_empty_folder_gets_exactly_one_synthetic_example_once(self):
        with tempfile.TemporaryDirectory(dir=TEMP_ROOT) as folder:
            for _ in range(2):                                             # the second start must not add another
                server = server_module.build_server(Path(folder), port=0, settings_file=Path(folder) / 'none.json')
                runs = list(server.store.runs.values())
                server.store.close(); server.server_close()
                self.assertEqual(len(runs), 1)
            self.assertEqual(runs[0]['name'], 'Example run (SYNTHETIC)')
            self.assertEqual(runs[0]['provenance'], 'SYNTHETIC')
            self.assertEqual(runs[0]['status'], 'complete')

    def test_a_saved_folder_that_cannot_open_uses_the_fallback_and_says_why(self):
        with tempfile.TemporaryDirectory(dir=TEMP_ROOT) as folder:
            blocked = Path(folder) / 'a-file'
            blocked.write_text('x', encoding='utf-8')                      # a file where the folder should be
            fallback = Path(folder) / 'fallback'
            server = server_module.build_server(blocked, port=0, seed=False, fallback_data_dir=fallback)
            try:
                self.assertEqual(Path(server.store.root), fallback)
                self.assertIn(str(blocked), server.data_dir_notice)
            finally:
                server.store.close(); server.server_close()
            with self.assertRaises(OSError):                               # without a fallback the error shows
                server_module.open_run_store(blocked)


class LiveCameraTests(unittest.TestCase):
    """Team rule, 2026-11-22: camera on Live, never required, never opened without a click."""

    def test_live_shows_the_camera_panel_and_review_keeps_attach_and_sync(self):
        css = (ROOT / 'web' / 'mission.css').read_text(encoding='utf-8')
        live = ' '.join(re.findall(r'html\.view-live ([^,{]+)', css))
        review = ' '.join(re.findall(r'html\.view-review ([^,{]+)', css))
        self.assertNotIn('[data-panel=video]', live + review)
        for tool in ('#attachVideo', '#demoVideo', '.media-sync'):
            self.assertIn(tool, live)
            self.assertNotIn(tool, review)
        for button in ('#cameraPreview', '#cameraRecord', '#cameraStop'):
            self.assertIn(button, review)
            self.assertNotIn(button, live)
        workspace = (ROOT / 'web' / 'workspace.js').read_text(encoding='utf-8')
        live_defaults = workspace[workspace.index("if (embedView==='live')"):workspace.index("} else if (embedView==='review')")]
        self.assertIn('value.panels.video.hidden=false', live_defaults)
        shell = (ROOT / 'web' / 'shell.js').read_text(encoding='utf-8')
        self.assertIn("view=live', title: 'Live: the current stream', allow: 'camera'", shell)

    def test_panels_menu_offers_only_what_each_tab_can_show(self):
        workspace = (ROOT / 'web' / 'workspace.js').read_text(encoding='utf-8')
        self.assertIn("const VIEW_SECTIONS={live:['procedure'], review:['events','help']};", workspace)
        self.assertIn('if (!offeredSections.includes(id)) continue;', workspace)
        css = (ROOT / 'web' / 'mission.css').read_text(encoding='utf-8')
        live = ' '.join(re.findall(r'html\.view-live ([^,{]+)', css))
        review = ' '.join(re.findall(r'html\.view-review ([^,{]+)', css))
        self.assertIn('#runEventsPanel', live); self.assertIn('#projectHelp', live)   # not offered on Live
        self.assertIn('#operationPanel', review)                                      # not offered on Review

    def test_camera_opens_only_from_the_enable_camera_click_and_is_optional(self):
        js = (ROOT / 'web' / 'mission.js').read_text(encoding='utf-8')
        self.assertEqual(js.count('getUserMedia('), 1)
        click = js[js.index("$('cameraPreview').onclick"):js.index("$('cameraRecord').onclick")]
        self.assertIn('getUserMedia(', click)
        self.assertIn('NotAllowedError', js)                              # a refused permission is explained
        self.assertIn("liveTab && view.run.status!=='acquiring'", js)     # Live clips go into the recording in progress
        for name in ('connections.js', 'app.js', 'shell.js', 'workspace.js'):
            self.assertNotIn('getUserMedia', (ROOT / 'web' / name).read_text(encoding='utf-8'), name)


class ConnectTabTextTests(unittest.TestCase):
    def test_stale_firmware_text_is_gone_and_the_note_follows_the_device(self):
        html = (ROOT / 'web' / 'connections.html').read_text(encoding='utf-8')
        self.assertNotIn('No compatible sensor firmware was supplied or flashed', html)
        self.assertIn('id="firmwareNote"', html)
        js = (ROOT / 'web' / 'connections.js').read_text(encoding='utf-8')
        note = js[js.index('function firmwareNote(s)'):js.index('window.connectionFirmwareNote')]
        for state_text in ('Connected firmware: ${m.firmware} on ${m.device_id}', 'Data provenance: ${s.provenance}',
                           'physical wiring and calibration are not verified', 'Port open, waiting for a valid hello',
                           'No device connected.'):
            self.assertIn(state_text, note)
        self.assertIn("q('firmwareNote').textContent=note", js)

    def test_refresh_prefers_the_first_listed_port_unless_the_user_picked_one(self):
        """Mac bug (2026-12-01): opened before the Teensy was plugged in, the list auto-selected
        /dev/cu.debug-console and kept it after Refresh although the server listed the Teensy first."""
        js = (ROOT / 'web' / 'connections.js').read_text(encoding='utf-8')
        discover = js[js.index('async function discover()'):js.index('function portInfo()')]
        self.assertIn("q('portSelect').value=choosePort(state.ports,state.userPort,openPort);", discover)
        self.assertIn("openPort=a&&!['DISCONNECTED','ERROR'].includes(a.state)?a.port:null", discover)
        self.assertTrue(discover.rstrip().endswith('render(data.acquisition);portInfo();}'))   # VID/PID text and gates
        self.assertNotIn("request('/api/connections',{", discover)        # listing never opens a port
        self.assertIn("q('portSelect').onchange=()=>{state.userPort=q('portSelect').value||null;portInfo();};", js)
        self.assertIn('if(!state.ports.some(p=>p.device===state.userPort))state.userPort=null;', discover)
        node = shutil.which('node')
        if not node:      # the source checks above still ran; the behaviour check needs Node.js
            return
        source = js[js.index(' function choosePort('):js.index(' window.connectionChoosePort')]
        teensy = {'device': '/dev/cu.usbmodem216050901', 'vid': 0x16C0, 'pid': 0x0483}
        debug = {'device': '/dev/cu.debug-console', 'vid': None, 'pid': None}
        cases = [([debug], None), ([teensy, debug], None),               # automatic default, then the Teensy appears
                 ([teensy, debug], debug['device']),                     # the user picked debug-console: kept
                 ([teensy], debug['device']), ([], None)]                # picked port gone; nothing listed
        cases = [(ports, user, None) for ports, user in cases] + [([teensy, debug], None, debug['device'])]  # open port shown
        script = source + '\nprocess.stdout.write(JSON.stringify([' + ','.join(
            f'choosePort({json.dumps(ports)},{json.dumps(user)},{json.dumps(open_port)})'
            for ports, user, open_port in cases) + ']));'
        done = subprocess.run([node, '-e', script], capture_output=True, text=True, timeout=60)
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertEqual(json.loads(done.stdout), ['/dev/cu.debug-console', '/dev/cu.usbmodem216050901',
                                                   '/dev/cu.debug-console', '/dev/cu.usbmodem216050901', '',
                                                   '/dev/cu.debug-console'])

    def test_card_lists_sessions_by_itself_once_per_connection(self):
        """Bench finding (2026-12-02): the Download buttons appeared only after List sessions, and nobody found
        them. Each new connection (a new boot id) now lists the sessions once by itself, and the section says
        what to click while there is no list."""
        html = (ROOT / 'web' / 'connections.html').read_text(encoding='utf-8')
        self.assertIn('<p id="cardHint" class="card-hint" role="status" hidden></p>', html)
        js = (ROOT / 'web' / 'connections.js').read_text(encoding='utf-8')
        self.assertIn('if(m.autoList)listSessions(true);', js)
        self.assertIn("q('cardList').onclick=action(async()=>{q('cardList').disabled=true;await listSessions(false);});", js)
        self.assertIn("q('cardHint').textContent=m.hint;", js)
        node = shutil.which('node')
        if not node:      # the source checks above still ran; the behaviour check needs Node.js
            return
        source = js[js.index(' const megabytes='):js.index(' window.connectionCardModel')]
        commands = {'protocol': 'orbital-cmd/1', 'ops': ['sessions', 'files', 'read', 'crc', 'put_config', 'cancel'],
                    'enabled': True}
        base = {'available': True, 'reason': '', 'commands': commands, 'busy': None, 'sessions_dir': 'S',
                'sessions': None, 'job': None, 'config': None}
        listing = {'sessions': [{'name': 'S00027_aaaaaaaa', 'files': 3, 'bytes': 1000000, 'current': True},
                                {'name': 'S00026_c04b7db7', 'files': 9, 'bytes': 9000000, 'current': False}]}
        cases = [
            (dict(base), {'boot': 'b1', 'listedBoot': None}),                       # new connection: list by itself
            (dict(base), {'boot': 'b1', 'listedBoot': 'b1'}),                       # already asked for this boot
            (dict(base, busy='listing sessions'), {'boot': 'b1', 'listedBoot': 'b1'}),
            (dict(base, sessions=listing), {'boot': 'b1', 'listedBoot': 'b1'}),
            (dict(base, sessions=listing), {'boot': 'b2', 'listedBoot': 'b1'}),     # replugged: new boot, list again
            (dict(base), {'boot': 'b1', 'listedBoot': 'b1', 'autoError': 'timeout'}),
            (dict(base, available=False, reason='Connect the Teensy above first.'), {'boot': None, 'listedBoot': None}),
            (dict(base, job={'status': 'running', 'session': 'S00026_c04b7db7', 'progress': {}}),
             {'boot': 'b2', 'listedBoot': 'b1'}),                                   # never during a download
        ]
        script = source + '\nprocess.stdout.write(JSON.stringify([' + ','.join(
            f'cardModel({json.dumps(c)},{json.dumps(ctx)})' for c, ctx in cases) + ']));'
        done = subprocess.run([node, '-e', script], capture_output=True, text=True, timeout=60)
        self.assertEqual(done.returncode, 0, done.stderr)
        got = json.loads(done.stdout)
        self.assertEqual([m['autoList'] for m in got], [True, False, False, False, True, False, False, False])
        self.assertEqual(got[0]['hint'], 'Listing the sessions on the card...')
        self.assertEqual(got[1]['hint'], 'Click List sessions to see the sessions on the card and their Download buttons.')
        self.assertEqual(got[1]['emptyText'], 'No list yet. Click List sessions to see the sessions on the card and '
                                              'their Download buttons.')
        self.assertEqual(got[2]['emptyText'], 'Listing the sessions on the card...')
        self.assertIn('Press Download on a row marked closed', got[3]['hint'])
        self.assertEqual([(r['name'], r['state'], r['canDownload']) for r in got[3]['rows']],
                         [('S00027_aaaaaaaa', 'being written now', False), ('S00026_c04b7db7', 'closed', True)])
        self.assertIn('could not be listed by themselves (timeout)', got[5]['hint'])
        self.assertEqual((got[6]['hint'], got[6]['emptyText'], got[6]['canList']), ('', 'No list yet.', False))

    def test_rejected_frames_label_says_what_it_counts(self):
        js = (ROOT / 'web' / 'connections.js').read_text(encoding='utf-8')
        self.assertNotIn('Rejected frames', js)
        self.assertIn('Lines set aside, not used as data: ${s.invalid_frames}', js)
        self.assertIn("'Lines set aside (before first hello, or invalid)'", js)

    def test_lines_before_the_first_hello_are_what_the_counter_counts(self):
        """Why the real Teensy showed 128 with 0 CRC rejects: the logger sends its hello every 5 s, and
        every sample line that arrives before it is set aside in serial_acquisition.py _line ("Waiting for
        a compatible hello manifest") and counted in invalid_frames. 128 lines is about 2.6 s at 50 lines/s."""
        sys.path.insert(0, str(ROOT / 'tools'))
        from orbital_v2_stream import V2Stream
        from portable_daq import RunStore
        from serial_acquisition import SerialAcquisition
        with tempfile.TemporaryDirectory(dir=TEMP_ROOT) as folder:
            store = RunStore(Path(folder))
            reader = SerialAcquisition(store)
            stream = V2Stream()
            try:
                for _ in range(128):                                       # connected mid-cycle: samples first
                    reader._line(stream.sample().rstrip(b'\n'))
                counters = reader.snapshot()['counters']
                self.assertEqual((counters['invalid_frames'], counters['crc_rejects'], counters['undecodable_lines']), (128, 0, 0))
                self.assertIn('Waiting for a compatible hello manifest', reader.errors[-1])
                reader._line(stream.hello().rstrip(b'\n'))
                for _ in range(10):
                    reader._line(stream.sample().rstrip(b'\n'))
                counters = reader.snapshot()['counters']
                self.assertEqual((counters['invalid_frames'], counters['samples_received']), (128, 10))
            finally:
                store.close()


class SliceOneFixTests(unittest.TestCase):
    def test_review_shows_an_empty_state_instead_of_loading_forever(self):
        js = (ROOT / 'web' / 'app.js').read_text(encoding='utf-8')
        self.assertIn('function showNoRuns()', js)
        self.assertIn("'No recorded runs yet'", js)
        self.assertIn('on the Connect tab and press Start recording.', js)
        body = js[js.index('async function initialize()'):]
        self.assertIn('else if (!first && !view.run) showNoRuns();', body[:body.index('$(\'project\').onchange')])

    def test_live_metric_captions_wrap_instead_of_overlapping(self):
        css = (ROOT / 'web' / 'workspace.css').read_text(encoding='utf-8')
        self.assertIn('.metric { min-width:0; }', css)
        self.assertIn('.metric .kind { white-space:normal; overflow-wrap:anywhere;', css)
        js = (ROOT / 'web' / 'app.js').read_text(encoding='utf-8')
        self.assertIn('kindText.title = kindText.textContent', js)


class BuildFilesTests(unittest.TestCase):
    def test_exe_build_bundles_the_needed_files_but_not_the_videos(self):
        build = importlib.import_module('tools.app.build_exe')
        files = {source.relative_to(ROOT).as_posix(): folder.as_posix() for source, folder in build.data_files()}
        for needed, folder in (('web/shell.html', 'web'), ('web/theme.css', 'web'), ('web/demo-video.webm', 'web'),
                               ('web/assets/textures/moon.jpg', 'web/assets/textures'),
                               ('projects/microgravity.json', 'projects'),
                               ('hardware/teensy41_bench_profile.json', 'hardware'),
                               ('docs/WIRING_BENCH.md', 'docs'), ('tools/app/orbital_daq.ico', 'tools/app')):
            self.assertEqual(files.get(needed), folder, needed)
        self.assertFalse([name for name in files if '/videos/' in name])
        for name in files:
            self.assertTrue((ROOT / name).is_file(), name)
        command = build.pyinstaller_command()
        for flag in ('--onefile', '--windowed', '--noconfirm'):
            self.assertIn(flag, command)
        self.assertEqual(Path(command[command.index('--distpath') + 1]), ROOT / 'dist' / 'app')
        self.assertEqual(command[command.index('--name') + 1], 'OrbitalDAQ')
        for module in ('webview.platforms.winforms', 'serial.tools.list_ports', 'tools.bringup.__main__',
                       'tools.bringup.stages', 'tools.daqlog.logcheck'):
            self.assertIn(module, command)

    def test_icon_is_an_original_multi_size_ico(self):
        data = (ROOT / 'tools' / 'app' / 'orbital_daq.ico').read_bytes()
        reserved, kind, count = struct.unpack('<HHH', data[:6])
        self.assertEqual((reserved, kind), (0, 1))
        sizes = {struct.unpack('<B', data[6 + 16 * i:7 + 16 * i])[0] or 256 for i in range(count)}
        self.assertTrue({16, 32, 48, 256} <= sizes)
        self.assertIn(b'\x89PNG', data)
        self.assertIn('color_at', (ROOT / 'tools' / 'app' / 'make_icon.py').read_text(encoding='utf-8'))

    def test_app_dependencies_are_pinned_separately(self):
        pins = (ROOT / 'tools' / 'app' / 'requirements-app.txt').read_text(encoding='utf-8')
        self.assertIn('pywebview==6.2.1', pins)
        self.assertIn('pyinstaller==6.22.3', pins)
        self.assertEqual([line for line in (ROOT / 'requirements.txt').read_text(encoding='utf-8').splitlines()
                          if line and not line.startswith('#')], ['pyserial==3.5'])


if __name__ == '__main__':
    unittest.main()
