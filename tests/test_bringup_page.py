"""Bring-up page (/bringup): every new route, path validation, every stage run through the page on SYNTHETIC
bench sessions (one passing and one failing case each), one check at a time, cancel and timeout safety, saved
results reloaded as progress memory, the listen check and guided push test on the dashboard's own data link
(a SYNTHETIC paced stream, never a physical port), and proof that no route can reach flashing.

No serial port is opened, nothing is flashed, uploaded or sent to a device."""
import json
import os
import re
import sys
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
for _p in (str(ROOT), str(ROOT / 'tools')):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import portable_server  # noqa: E402
from daq_settings import Settings  # noqa: E402
from serial_acquisition import SerialAcquisition  # noqa: E402
from tools.bringup import bench_session as bench  # noqa: E402
from tools.bringup import fixture_usb, live, report, webapi  # noqa: E402

ALL = ('frame_imu', 'drill_imu', 'axial_adc', 'torque_adc', 'power')
FORBIDDEN_TOOLS = ('teensy_post_compile', 'teensy_reboot', 'teensy_loader_cli', 'arduino-cli')
SPAWN_PATTERNS = (r'\bsubprocess\b', r'\bos\.system\b', r'\bos\.popen\b', r'\bPopen\b', r'\bos\.exec', r'\bos\.spawn',
                  r'\brunpy\b', r'\bos\.startfile\b', r'__import__', r'import_module')
SERVER_CODE = [ROOT / 'portable_server.py', ROOT / 'tools' / 'bringup' / 'webapi.py', ROOT / 'serial_acquisition.py']
WEB_CODE = sorted((ROOT / 'web').glob('*.js')) + sorted((ROOT / 'web').glob('*.html'))


def outside_repo_temp():
    """tests/test_daq.py points tempfile at the repo's .test-tmp; bring-up roots refuse the repo, so these tests
    use the OS temp folder (or the home folder) explicitly."""
    for key in ('TEMP', 'TMP', 'TMPDIR'):
        value = os.environ.get(key)
        if value and not Path(value).resolve().is_relative_to(ROOT.resolve()):
            return value
    return str(Path.home())


class ToggleStream(fixture_usb.PushStream):
    """SYNTHETIC v2 stream whose axial (or torque) counts step up while `active` is set: the test plays the
    person pushing the cell when the page says PUSH."""

    def __init__(self, **kw):
        super().__init__(**kw)
        self.active = False
        self.channel = 'axial_counts'
        self.delta = 60000

    def values(self, sequence):
        out = super().values(sequence)
        if self.active and self.channel in out:
            out[self.channel] += self.delta
        return out


class PageServer(unittest.TestCase):
    """A real portable_server on a loopback port, a SYNTHETIC paced stream behind the dashboard's data link."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(prefix='bringup-page-', dir=outside_repo_temp())
        self.tmp = Path(self._tmp.name).resolve()   # macOS: the temp folder under /var is really /private/var
        self.root = self.tmp / 'sessions'
        self.root.mkdir()
        self.live_dir = self.tmp / 'live-results'
        self.stream = ToggleStream()
        self.fixture = fixture_usb.PacedFixture(10 ** 7, stream=self.stream)
        self.opened = []

        def transport(port, settings):
            self.opened.append(port)
            return self.fixture

        def factory(store, settings):
            return SerialAcquisition(store, settings, port_provider=lambda: [
                {'device': 'FIXTURE', 'description': 'SYNTHETIC test stream, not hardware', 'vid': None, 'pid': None}],
                transport_factory=transport)

        self.ports = [SimpleNamespace(device='COM3', vid=0x0403, pid=0x6001, description='USB Serial', serial_number='1'),
                      SimpleNamespace(device='COM5', vid=0x16C0, pid=0x0483, description='USB Serial Device',
                                      serial_number='2')]
        self.server = portable_server.build_server(self.tmp / 'runs', port=0, seed=False, serial_factory=factory,
                                                   settings=Settings(heartbeat_timeout=2.0),
                                                   bringup_live_dir=self.live_dir, bringup_lister=lambda: self.ports)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.base = 'http://127.0.0.1:' + str(self.server.server_port)
        self.n = 0

    def tearDown(self):
        job = self.server.bringup.job
        if job is not None:
            job.cancel.set()
            if job.thread is not None:
                job.thread.join(timeout=30)
        self.server.shutdown()
        self.server.store.close()
        self.server.server_close()
        self.thread.join()
        self._tmp.cleanup()

    # --- helpers
    def call(self, path, payload=None, headers=None):
        body = json.dumps(payload).encode() if payload is not None else None
        h = {'Content-Type': 'application/json'}
        h.update(headers or {})
        req = urllib.request.Request(self.base + path, data=body, headers=h)
        try:
            with urllib.request.urlopen(req, timeout=20) as r:
                raw = r.read()
                return r.status, (json.loads(raw) if r.headers.get('Content-Type', '').startswith('application/json')
                                  else raw), r.headers
        except urllib.error.HTTPError as error:
            raw = error.read()
            try:
                data = json.loads(raw)
            except ValueError:
                data = raw
            return error.code, data, error.headers

    def get(self, route, **query):
        if query:
            route += '?' + urllib.parse.urlencode(query)
        return self.call(route)

    def run_check(self, payload, timeout=90, during=None):
        code, data, _ = self.call('/api/bringup/run', payload)
        self.assertEqual(code, 202, data)
        return self.wait(timeout, during)

    def wait(self, timeout=90, during=None):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            code, data, _ = self.get('/api/bringup/status')
            self.assertEqual(code, 200, data)
            job = data['job']
            if job is None:
                return None
            if during:
                during(job)
            if job['status'] != 'running' and not job['stopping']:
                return job
            time.sleep(0.05)
        self.fail('check did not finish')

    def session(self, devices=None, duration=24.0, build='default', **kw):
        self.n += 1
        return bench.write_session(self.root, duration, devices or {}, build=build, session_number=self.n,
                                   seed=self.n, **kw)

    def connect(self):
        code, data, _ = self.call('/api/connections', {'action': 'connect', 'port': 'FIXTURE',
                                                         'confirm_safe_open': True})
        self.assertEqual(code, 200, data)
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline:
            status = self.get('/api/bringup/status')[1]['data_link']
            if status['connected'] and status['state'] in ('WAITING_DATA', 'STREAMING'):
                return status
            time.sleep(0.05)
        self.fail('data link did not reach STREAMING')


class PageAndPlanTests(PageServer):
    def test_page_assets_links_and_headers(self):
        code, html, headers = self.call('/bringup')
        self.assertEqual(code, 200)
        html = html.decode()
        for marker in ('id="rootInput"', 'id="stepper"', 'id="stageMain"', 'id="rehearsal"', 'id="syntheticBanner"',
                       'src="/bringup.js"', 'href="/bringup.css"', 'href="/connections.css"', 'SYNTHETIC'):
            self.assertIn(marker, html)
        self.assertNotIn('https://', html)
        self.assertIn("script-src 'self'", headers['Content-Security-Policy'])
        for asset in ('/bringup.js', '/bringup.css'):
            code, body, _ = self.call(asset)
            self.assertEqual(code, 200)
            self.assertGreater(len(body), 500)
            self.assertNotIn(b'https://', body)
        self.assertIn(b'href="/bringup"', self.call('/mission')[1])
        self.assertIn(b'href="/bringup"', self.call('/connections')[1])
        code, wiring, headers = self.call('/bringup/wiring')
        self.assertEqual(code, 200)
        self.assertTrue(headers['Content-Type'].startswith('text/plain'))
        self.assertIn(b'## Stage B', wiring)

    def test_plan_lists_the_runbook_stages_with_copyable_flash_commands(self):
        code, plan, _ = self.get('/api/bringup/plan')
        self.assertEqual(code, 200)
        self.assertEqual([s['id'] for s in plan['stages']],
                         ['step0', 'stage-a', 'stage-b', 'stage-c', 'stage-d', 'stage-e'])
        self.assertIn('two safety questions', plan['flash_note'])
        # One default sessions folder: the one session downloads go to (beside the runs folder).
        from tools.daqlink import download
        self.assertEqual(plan['default_root'], str(download.sessions_dir(self.server.store.root)))
        self.assertEqual(plan['default_root'], str(self.tmp / 'sessions'))
        self.assertEqual(plan['old_default_root'], '~/OrbitalDAQ-sessions')
        self.assertEqual(webapi.plan()['default_root'], '~/OrbitalDAQ/sessions')
        # The page remembers a folder only when the user picks it, and treats a stored copy of the old default
        # (saved automatically before 2026-11-27) as no choice; any other stored folder is kept.
        js = (ROOT / 'web' / 'bringup.js').read_text(encoding='utf-8')
        self.assertEqual(js.count("store.set('root'"), 1)
        self.assertIn("if(chosen)store.set('root',root)", js)
        self.assertIn('savedRoot!==state.plan.old_default_root', js)
        for call in ("q('useRoot').onclick=act(()=>loadSessions(false,true))",
                     "q('createRoot').onclick=act(()=>loadSessions(true,true))"):
            self.assertIn(call, js)
        stages = {s['id']: s for s in plan['stages']}
        self.assertEqual(stages['step0']['firmware'], [])
        self.assertEqual(stages['step0']['checks'], ['ports'])
        self.assertEqual([f['variant'] for f in stages['stage-a']['firmware']], ['synth', 'stall_synth'])
        self.assertEqual([f['variant'] for f in stages['stage-d']['firmware']], ['default', 'drill_spi'])
        for s in plan['stages']:
            for f in s['firmware']:
                self.assertTrue(f['command'].endswith(f"--variant {f['variant']} --i-have-the-board"), f)
        self.assertIn('push', stages['stage-c']['checks'])
        rows = [r for t in stages['stage-c']['wiring_doc']['tables'] for r in t['rows']]
        self.assertIn(['17', 'kWire1Sda', 'SDA', 'Wire1 SDA', 'blue', ''], rows)
        self.assertEqual(stages['stage-b']['expect'], ['frame_imu'])


class SessionFolderTests(PageServer):
    def test_listing_newest_first_with_header_facts_and_groups(self):
        old = self.session({'frame_imu': {}})
        new = bench.stage_a_set(self.root, 12.0, session_number=7, seed=7)
        cuts = self.root / 'cuts'
        for k in range(3):
            bench.stage_a_set(cuts, 6.0, session_number=k + 1, clean_close=False, seed=20 + k)
        (self.root / 'notes.txt').write_text('not a session', encoding='utf-8')
        now = time.time()
        for path, age in ((old, 3000), (new, 10)):
            for f in path.iterdir():
                os.utime(f, (now - age, now - age))
        for s in cuts.iterdir():
            for f in s.iterdir():
                os.utime(f, (now - 1000, now - 1000))
        code, data, _ = self.get('/api/bringup/sessions', root=str(self.root))
        self.assertEqual(code, 200, data)
        self.assertTrue(data['exists'])
        paths = [s['path'] for s in data['sessions']]
        self.assertEqual(paths[0], new.name)
        self.assertEqual(paths[-1], old.name)
        self.assertEqual(len(paths), 5)
        first = data['sessions'][0]
        self.assertEqual(first['segments'], 1)
        self.assertEqual(first['variant'], 'synth')
        self.assertEqual(first['provenance'], 'SYNTHETIC')
        self.assertFalse(first['from_teensy'])
        self.assertGreater(first['bytes'], 0)
        oldest = data['sessions'][-1]
        self.assertEqual(oldest['variant'], 'default')
        self.assertEqual(data['groups'], [dict(data['groups'][0], path='cuts', session_count=3)])
        self.assertTrue(any(p.startswith('cuts/S0000') for p in paths))

    def test_root_is_created_on_request_and_validated(self):
        target = self.tmp / 'new-sessions'
        code, data, _ = self.get('/api/bringup/sessions', root=str(target))
        self.assertEqual((code, data['exists']), (200, False))
        self.assertFalse(target.exists())
        code, data, _ = self.call('/api/bringup/root', {'root': str(target), 'create': True})
        self.assertEqual((code, data['exists'], data['sessions']), (200, True, []))
        self.assertTrue(target.is_dir())
        for bad in (str(ROOT), str(ROOT / 'docs'), 'relative/folder', '', str(self.tmp / 'no' / 'parent')):
            code, data, _ = self.call('/api/bringup/root', {'root': bad, 'create': True})
            self.assertEqual(code, 400, (bad, data))
        self.assertFalse((ROOT / 'docs' / 'bringup').exists())
        (self.tmp / 'a-file').write_text('x', encoding='utf-8')
        code, data, _ = self.get('/api/bringup/sessions', root=str(self.tmp / 'a-file'))
        self.assertEqual(code, 400)

    def test_session_paths_are_confined_to_the_root(self):
        good = self.session({'frame_imu': {}})
        (self.root / 'file.txt').write_text('x', encoding='utf-8')
        outside = self.tmp / 'outside'
        outside.mkdir()
        bench.write_session(outside, 6.0, {'frame_imu': {}}, build='default')
        bad = ['../outside', '..', '.', '', str(good), 'C:\\Windows', 'C:Windows', '/etc', '\\\\server\\share',
               good.name + '/../../outside', 'file.txt', 'missing_folder', good.name + '/../' + good.name + '/..']
        for rel in bad:
            code, data, _ = self.call('/api/bringup/run', {'card': 'stage-b', 'check': 'session', 'root': str(self.root),
                                                           'session': rel, 'options': {'rehearsal': True}})
            self.assertIn(code, (400, 404), (rel, data))
        self.assertIsNone(self.server.bringup.job)
        self.assertFalse((outside / 'bringup').exists())
        code, data, _ = self.get('/api/bringup/result', root=str(self.root), path=str(ROOT / 'README.md'))
        self.assertEqual(code, 400)
        code, data, _ = self.get('/api/bringup/result', root=str(self.root), path=str(self.root / '..' / 'x.json'))
        self.assertEqual(code, 400)

    def test_cross_origin_and_host_checks_cover_the_new_routes(self):
        for path in ('/api/bringup/plan', '/api/bringup/status', '/bringup'):
            code, _, _ = self.call(path, headers={'Origin': 'https://evil.example'})
            self.assertEqual(code, 403, path)
            code, _, _ = self.call(path, headers={'Host': 'evil.example'})
            self.assertEqual(code, 403, path)
        code, _, _ = self.call('/api/bringup/run', {'card': 'step0', 'check': 'ports', 'options': {}},
                               headers={'Origin': 'http://evil.example'})
        self.assertEqual(code, 403)
        self.assertIsNone(self.server.bringup.job)
        req = urllib.request.Request(self.base + '/api/bringup/run', data=b'card=step0',
                                     headers={'Content-Type': 'application/x-www-form-urlencoded'})
        with self.assertRaises(urllib.error.HTTPError) as denied:
            urllib.request.urlopen(req, timeout=5)
        self.assertEqual(denied.exception.code, 415)


class StageRunTests(PageServer):
    def expect(self, job, verdict, check_name=None, status=None, text=None):
        self.assertEqual(job['status'], 'done', job)
        result = job['result']
        self.assertEqual(result['result'], verdict, json.dumps(result, indent=1)[:3000])
        saved = Path(job['saved'])
        self.assertTrue(saved.is_file())
        self.assertEqual(json.loads(saved.read_text(encoding='utf-8'))['result'], verdict)
        if check_name:
            found = [c for c in result['checks'] if c['name'] == check_name]
            self.assertTrue(found, [c['name'] for c in result['checks']])
            self.assertEqual(found[0]['status'], status)
            if text:
                self.assertIn(text, json.dumps(found[0]))
        return result, saved

    def run_session(self, card, folder, options, rel=None):
        return self.run_check({'card': card, 'check': 'session', 'root': str(self.root),
                               'session': rel or Path(folder).relative_to(self.root).as_posix(), 'options': options})

    def test_stage_a_log_stall_and_power_cuts(self):
        a = bench.stage_a_set(self.root, 20.0, session_number=1)
        result, saved = self.expect(self.run_session('stage-a', a, {'rehearsal': True, 'min_minutes': 0.3}), 'PASS')
        self.assertEqual(saved.parent, a / 'bringup')
        self.assertEqual(result['label'], 'SYNTHETIC REHEARSAL: not hardware evidence')
        self.assertEqual(result['facts']['dashboard']['card'], 'stage-a')
        self.expect(self.run_session('stage-a', a, {'rehearsal': True}), 'FAIL', 'Duration', 'FAIL',
                    'Stage A needs at least 30 min')
        self.expect(self.run_session('stage-a', a, {'rehearsal': False, 'min_minutes': 0.3}), 'FAIL',
                    'Session origin', 'FAIL', 'copy the whole S#####_xxxxxxxx folder')
        stall = bench.stage_a_set(self.root, 25.0, build='stall_synth', stall=True, session_number=2, seed=2)
        self.expect(self.run_session('stage-a', stall, {'rehearsal': True, 'mode': 'stall', 'min_minutes': 0.4}),
                    'PASS', 'Stall survived', 'PASS', '255 ms')
        for k in range(4):
            bench.stage_a_set(self.root / 'cuts', 12.0, session_number=k + 1, clean_close=False, seed=k + 1)
        result, saved = self.expect(self.run_session('stage-a', None, {'rehearsal': True, 'mode': 'power_cuts',
                                                                       'power_cuts': 3}, rel='cuts'),
                                    'PASS', 'Session count', 'PASS', '4 sessions for 3 cuts')
        self.assertEqual(saved.parent, self.root / 'cuts' / 'bringup')
        self.expect(self.run_session('stage-a', None, {'rehearsal': True, 'mode': 'power_cuts', 'power_cuts': 10},
                                     rel='cuts'), 'FAIL', 'Session count', 'FAIL', 'count the power cuts')

    def test_stage_b_pass_and_absent_imu(self):
        self.expect(self.run_session('stage-b', self.session({'frame_imu': {}}), {'rehearsal': True}), 'PASS',
                    'frame IMU 1 g at rest', 'PASS', '+z is up')
        self.expect(self.run_session('stage-b', self.session({}), {'rehearsal': True}), 'FAIL',
                    'frame IMU identity', 'FAIL', 'STEMMA QT cable')

    def test_stage_c_pass_with_push_and_missing_push(self):
        pushes = {'axial_adc': {'push': (12, 15, 60000)}, 'torque_adc': {'push': (18, 21, -45000)}}
        result, _ = self.expect(self.run_session('stage-c', self.session(pushes),
                                                 {'rehearsal': True, 'capacity_n': 196.0}), 'PASS',
                                'axial load cell ADC noise', 'PASS', 'N RMS for a 196 N cell')
        self.expect(self.run_session('stage-c', self.session({'axial_adc': {}, 'torque_adc': pushes['torque_adc']}),
                                     {'rehearsal': True}), 'FAIL', 'axial load cell ADC push response', 'FAIL',
                    'hands off for 10 s')
        result, _ = self.expect(self.run_session('stage-c', self.session({'axial_adc': {}}),
                                                 {'rehearsal': True, 'cell': 'axial', 'no_push': True}), 'PASS',
                                'axial load cell ADC push response', 'SKIP')
        self.assertFalse([c for c in result['checks'] if c['name'].startswith('torque')])

    def test_stage_d_wire1_spi_and_gap(self):
        self.expect(self.run_session('stage-d', self.session({'drill_imu': {}}), {'rehearsal': True}), 'PASS',
                    'drill IMU config readback', 'PASS', '833.0 Hz')
        self.expect(self.run_session('stage-d', self.session({'drill_imu': {}}, build='drill_spi'), {'rehearsal': True}),
                    'PASS', 'drill IMU config readback', 'PASS', '1666.0 Hz')
        self.expect(self.run_session('stage-d', self.session({'drill_imu': {'gap': (6.0, 40)}}), {'rehearsal': True}),
                    'FAIL', 'drill IMU loss', 'FAIL', '40 records missing')

    def test_stage_e_hall_pass_and_expected_hall_missing(self):
        self.expect(self.run_session('stage-e', self.session({'power': {}}, hall_edges=(5, 6, 7, 8)),
                                     {'rehearsal': True, 'expect_hall': True}), 'PASS', 'Hall input', 'PASS',
                    '4 Hall edges')
        self.expect(self.run_session('stage-e', self.session({'power': {}}), {'rehearsal': True, 'expect_hall': True}),
                    'FAIL', 'Hall input', 'FAIL', 'wave the magnet')

    def test_invalid_options_are_rejected_before_running(self):
        s = self.session({'frame_imu': {}})
        for card, check, options in (('stage-b', 'session', {'rate_tolerance': 'fast'}),
                                     ('stage-b', 'session', {'rate_tolerance': 5}),
                                     ('stage-a', 'session', {'mode': 'everything'}),
                                     ('stage-a', 'session', {'mode': 'power_cuts', 'power_cuts': 2.5}),
                                     ('stage-c', 'session', {'cell': 'left'}),
                                     ('stage-b', 'session', {'rehearsal': 'yes'}),
                                     ('stage-b', 'push', {}), ('stage-b', 'flash', {}), ('stage-z', 'session', {}),
                                     ('step0', 'session', {})):
            code, data, _ = self.call('/api/bringup/run', {'card': card, 'check': check, 'root': str(self.root),
                                                           'session': s.name, 'options': options})
            self.assertEqual(code, 400, (card, check, options, data))
        self.assertIsNone(self.server.bringup.job)

    def test_step0_ports_flags_the_teensy_and_never_opens_a_port(self):
        with mock.patch('serial.Serial', side_effect=AssertionError('a port was opened')):
            job = self.run_check({'card': 'step0', 'check': 'ports', 'options': {}})
        result, saved = self.expect(job, 'PASS', 'Teensy found', 'PASS', 'COM5 (USB 16C0:0483)')
        self.assertEqual(saved.parent, self.live_dir)
        self.assertEqual(self.opened, [])
        self.ports = [self.ports[0]]
        self.expect(self.run_check({'card': 'step0', 'check': 'ports', 'options': {}}), 'FAIL', 'Teensy found',
                    'FAIL', 'charge-only')


class ProgressTests(PageServer):
    def test_saved_results_reload_as_progress_after_a_restart(self):
        s = self.session({'frame_imu': {}})
        job = self.run_check({'card': 'stage-b', 'check': 'session', 'root': str(self.root), 'session': s.name,
                              'options': {'rehearsal': True}})
        self.assertEqual(job['status'], 'done', job)
        job2 = self.run_check({'card': 'step0', 'check': 'ports', 'options': {}})
        code, data, _ = self.get('/api/bringup/progress', root=str(self.root))
        self.assertEqual(code, 200)
        latest = data['latest']
        self.assertEqual(latest['stage-b/session']['path'], job['saved'])
        self.assertEqual(latest['stage-b/session']['result'], 'PASS')
        self.assertEqual(latest['stage-b/session']['session'], s.name)
        self.assertTrue(latest['stage-b/session']['synthetic'])
        self.assertEqual(latest['step0/ports']['path'], job2['saved'])
        code, data, _ = self.get('/api/bringup/result', root=str(self.root), path=job['saved'])
        self.assertEqual(code, 200, data)
        self.assertEqual(data['result']['checks'], job['result']['checks'])
        # a CLI result beside a session is picked up as well (same folder, same format)
        cli_res = report.StageResult('stage-d', 'drill IMU', 'session x')
        cli_res.ok('x', 'y')
        report.save(cli_res, None, s)
        # a brand new service (server restart) reads the same files back
        fresh = webapi.BringupService(live_dir=self.live_dir)
        latest = fresh.progress(str(self.root))['latest']
        self.assertEqual(latest['stage-b/session']['path'], job['saved'])
        self.assertEqual(latest['stage-d/session']['result'], 'PASS')
        self.assertEqual(latest['step0/ports']['result'], 'PASS')


class OneAtATimeTests(PageServer):
    def test_concurrent_run_rejected_and_cancel_discards_the_result(self):
        self.connect()
        code, data, _ = self.call('/api/bringup/run', {'card': 'stage-b', 'check': 'listen',
                                                       'options': {'seconds': 30, 'rehearsal': True}})
        self.assertEqual(code, 202, data)
        code, data, _ = self.call('/api/bringup/run', {'card': 'step0', 'check': 'ports', 'options': {}})
        self.assertEqual(code, 409, data)
        self.assertIn('another check is running', data['error'])
        code, data, _ = self.call('/api/bringup/cancel', {})
        self.assertEqual((code, data['job']['status']), (200, 'cancelled'))
        job = self.wait(10)
        self.assertEqual(job['status'], 'cancelled')
        self.assertIsNone(job['saved'])
        self.assertFalse(self.live_dir.exists() and list(self.live_dir.glob('*.json')))
        self.assertEqual(self.server.controllers.get('serial').taps, [])
        job = self.run_check({'card': 'step0', 'check': 'ports', 'options': {}})
        self.assertEqual(job['status'], 'done')

    def test_timeout_discards_the_result_and_blocks_until_the_worker_stops(self):
        s = bench.stage_a_set(self.root, 60.0, session_number=1)
        service = webapi.BringupService(live_dir=self.live_dir, session_timeout_s=0.01)
        service.start({'card': 'stage-a', 'check': 'session', 'root': str(self.root), 'session': s.name,
                       'options': {'rehearsal': True, 'min_minutes': 0.3}})
        time.sleep(0.05)
        status = service.status()['job']
        self.assertEqual(status['status'], 'timeout')
        self.assertIn('discarded', status['error'])
        if status['stopping']:
            with self.assertRaises(webapi.Busy):
                service.start({'card': 'step0', 'check': 'ports', 'options': {}})
        service.job.thread.join(timeout=60)
        self.assertFalse((s / 'bringup').exists() and list((s / 'bringup').glob('*.json')))
        self.assertIsNone(service.status()['job']['saved'])


class DataLinkTests(PageServer):
    def test_live_checks_need_the_dashboard_data_link(self):
        for check in ('listen', 'push'):
            code, data, _ = self.call('/api/bringup/run', {'card': 'stage-c', 'check': check,
                                                           'options': {'rehearsal': True}})
            self.assertEqual(code, 400)
            self.assertIn('Connect data link', data['error'])
        self.assertEqual(self.opened, [])
        status = self.get('/api/bringup/status')[1]
        self.assertFalse(status['data_link']['connected'])

    def test_listen_and_push_share_the_one_connection(self):
        link = self.connect()
        self.assertEqual(link['provenance'], 'SYNTHETIC')
        acq = self.server.controllers.get('serial')
        with mock.patch('serial.Serial', side_effect=AssertionError('a second port open was attempted')):
            job = self.run_check({'card': 'stage-b', 'check': 'listen',
                                  'options': {'seconds': 3, 'rehearsal': True, 'expect': ['frame_imu']}})
            self.assertEqual(job['status'], 'done', job)
            res = job['result']
            self.assertEqual(res['result'], 'PASS', json.dumps(res, indent=1))
            self.assertTrue(res['synthetic'])
            self.assertEqual(res['facts']['card'], 'stage-b')
            names = {c['name']: c['status'] for c in res['checks']}
            self.assertEqual(names['frame IMU live'], 'PASS')
            self.assertEqual(names['Hello'], 'PASS')
            self.assertEqual(Path(job['saved']).parent, self.live_dir)

            phases = []

            def person(job):
                phase = (job.get('phase') or {}).get('name')
                if phase and (not phases or phases[-1] != phase):
                    phases.append(phase)
                self.stream.active = phase == 'push'

            job = self.run_check({'card': 'stage-c', 'check': 'push',
                                  'options': {'rehearsal': True, 'cell': 'axial', 'settle_s': 2, 'rest_s': 1.5,
                                              'push_s': 1.5}}, during=person)
            self.stream.active = False
            self.assertEqual(job['status'], 'done', job)
            res = job['result']
            self.assertEqual(res['result'], 'PASS', json.dumps(res, indent=1))
            push = [c for c in res['checks'] if c['name'] == 'Live: axial live push'][0]
            self.assertEqual(push['status'], 'PASS')
            self.assertEqual(phases, ['listen', 'rest', 'push'])
            self.assertIn('PUSH the axial load cell now', ' '.join(job['messages']))

            job = self.run_check({'card': 'stage-c', 'check': 'push',
                                  'options': {'rehearsal': True, 'cell': 'axial', 'settle_s': 2, 'rest_s': 1,
                                              'push_s': 1}})
            res = job['result']
            self.assertEqual(res['result'], 'FAIL')
            push = [c for c in res['checks'] if c['name'] == 'Live: axial live push'][0]
            self.assertIn('no response', push['why'])
        self.assertEqual(self.opened, ['FIXTURE'])          # opened once, by Connect data link
        self.assertEqual(acq.taps, [])
        self.assertTrue(acq.thread.is_alive())
        progress = self.get('/api/bringup/progress', root=str(self.root))[1]['latest']
        self.assertEqual(progress['stage-c/push']['result'], 'FAIL')
        self.assertEqual(progress['stage-b/listen']['result'], 'PASS')


class StreamSessionTests(unittest.TestCase):
    """The push-test logic fed from a SYNTHETIC acquisition stream with a stepped clock (no threads)."""

    class FakeAcquisition:
        def __init__(self, stream):
            self.stream = stream
            self.taps = []
            self.now = 0.0
            self.ticks = 0
            self.last_hello_line = stream.hello().rstrip(b'\n')

        def add_tap(self, tap):
            self.taps.append(tap)

        def remove_tap(self, tap):
            self.taps.remove(tap)

        def clock(self):
            return self.now

        def wait(self, seconds):
            # 20 ms of device output per step, delivered line by line like SerialAcquisition does
            lines = [self.stream.sample()]
            if self.ticks % 250 == 249:
                lines.append(self.stream.hello())
            if self.ticks % 50 == 49:
                lines.append(self.stream.health())
            self.ticks += 1
            self.now += 0.02
            for line in lines:
                for tap in list(self.taps):
                    tap(line)

    def run_push(self, push):
        stream = ToggleStream()
        acq = self.FakeAcquisition(stream)
        session = live.StreamSession(acq, clock=acq.clock, wait=acq.wait)
        seen = []

        def phase(name, seconds, message):
            seen.append((name, seconds, message))
            stream.active = push and name == 'push'

        res = report.StageResult('stage-c', 'push test')
        try:
            live.run_live(res, session, 'stage-c', 5.0, ['axial_adc', 'torque_adc'], True,
                          ['axial_counts'], say=lambda m: None, phase=phase)
        finally:
            session.close()
        self.assertEqual(acq.taps, [])
        return res, seen

    def test_push_detected(self):
        res, seen = self.run_push(True)
        self.assertTrue(res.passed, res.render())
        self.assertEqual([s[0] for s in seen], ['listen', 'rest', 'push'])
        self.assertIn('PUSH the axial load cell now', seen[2][2])
        check = [c for c in res.checks if c.name == 'Live: axial live push'][0]
        self.assertEqual(check.status, 'PASS')
        change = float(re.search(r'largest change while pushing ([+-]\d+)', check.detail).group(1))
        self.assertAlmostEqual(change, 60000, delta=2000)
        self.assertAlmostEqual(res.facts['live_usb_rate_hz'], 50.0, delta=1.5)
        self.assertTrue(res.synthetic)

    def test_no_push_fails_with_the_plain_reason(self):
        res, _ = self.run_push(False)
        check = [c for c in res.checks if c.name == 'Live: axial live push'][0]
        self.assertEqual(check.status, 'FAIL')
        self.assertIn('no response', check.why)
        self.assertIn('four load-cell wires', check.next)

    def test_cancel_stops_listening(self):
        acq = self.FakeAcquisition(ToggleStream())
        cancel = threading.Event()
        cancel.set()
        session = live.StreamSession(acq, clock=acq.clock, wait=acq.wait, cancel=cancel)
        with self.assertRaises(live.Cancelled):
            session.collect(5.0)
        session.close()
        self.assertEqual(acq.taps, [])


class FlashUnreachableTests(PageServer):
    def test_server_and_web_code_never_reference_the_uploaders(self):
        for path in SERVER_CODE + WEB_CODE:
            text = path.read_text(encoding='utf-8')
            for name in FORBIDDEN_TOOLS:
                self.assertNotIn(name, text, f'{name} appears in {path.name}')
            self.assertIsNone(re.search(r'arduino-cli\s+upload', text), path.name)
        for path in SERVER_CODE:
            text = path.read_text(encoding='utf-8')
            for pattern in SPAWN_PATTERNS:
                self.assertIsNone(re.search(pattern, text), f'{pattern} in {path.name}')
            self.assertNotRegex(text, r'import\s+flash_teensy_logger|from\s+flash_teensy_logger')
        # the flash script is named only in the copy-to-terminal display constant, nowhere in the server or page
        for path in [ROOT / 'portable_server.py', ROOT / 'serial_acquisition.py'] + WEB_CODE:
            self.assertNotIn('flash_teensy_logger', path.read_text(encoding='utf-8'), path.name)
        mentions = [line for line in (ROOT / 'tools' / 'bringup' / 'webapi.py').read_text(encoding='utf-8').splitlines()
                    if 'flash_teensy_logger' in line]
        self.assertEqual(mentions, ["FLASH_DISPLAY = '.venv\\\\Scripts\\\\python.exe tools\\\\flash_teensy_logger.py'"])

    def test_no_route_reaches_flashing(self):
        import flash_teensy_logger
        s = self.session({'frame_imu': {}})
        self.connect()
        boom = AssertionError('flashing or a subprocess was reached from a route')
        with mock.patch('subprocess.run', side_effect=boom) as run, \
                mock.patch('subprocess.Popen', side_effect=boom) as popen, \
                mock.patch('os.system', side_effect=boom) as system, \
                mock.patch.object(flash_teensy_logger, 'main', side_effect=boom) as flash_main, \
                mock.patch.object(flash_teensy_logger, 'upload', side_effect=boom, create=True):
            for path in ('/api/flash', '/api/bringup/flash', '/api/bringup/upload', '/bringup/flash',
                         '/api/bringup/plan', '/api/bringup/status', '/api/bringup/progress', '/api/bringup/sessions'):
                code, _, _ = self.get(path, root=str(self.root))
                self.assertIn(code, (200, 404), path)
            for path, payload in (('/api/bringup/flash', {'variant': 'synth'}), ('/api/flash', {'variant': 'synth'}),
                                  ('/api/bringup/run', {'card': 'stage-a', 'check': 'flash', 'options': {}}),
                                  ('/api/bringup/run', {'card': 'stage-a', 'check': 'session', 'root': str(self.root),
                                                        'session': s.name, 'options': {'flash': True}}),
                                  ('/api/connections', {'action': 'flash'})):
                self.call(path, payload)
                self.wait(60)
            for payload in ({'card': 'step0', 'check': 'ports', 'options': {}},
                            {'card': 'stage-b', 'check': 'session', 'root': str(self.root), 'session': s.name,
                             'options': {'rehearsal': True}},
                            {'card': 'stage-b', 'check': 'listen', 'options': {'seconds': 2, 'rehearsal': True}},
                            {'card': 'stage-c', 'check': 'push', 'options': {'rehearsal': True, 'cell': 'axial',
                                                                            'settle_s': 2, 'rest_s': 1, 'push_s': 1}}):
                job = self.run_check(payload)
                self.assertIn(job['status'], ('done',), job)
            self.call('/api/bringup/cancel', {})
        for m in (run, popen, system, flash_main):
            m.assert_not_called()
        code, data, _ = self.call('/api/bringup/flash', {'variant': 'synth'})
        self.assertEqual(code, 404)
        self.assertIn('terminal-only', data['error'])


if __name__ == '__main__':
    unittest.main()
