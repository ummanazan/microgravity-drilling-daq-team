"""W3 host live-view repair: orbital-daq/2 parsing, lossless disk streaming, recovery and labels.

Every stream here is SYNTHETIC and travels over a loopback socket (pyserial socket://); no physical
serial port is opened and nothing is sent to a device.
"""
import json
import os
import re
import socket
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request
from contextlib import contextmanager
from html.parser import HTMLParser
from pathlib import Path
from unittest import mock

try:
    import serial
except ImportError as error:
    raise ImportError('pyserial 3.5 is required; run with .venv/Scripts/python.exe') from error

ROOT = Path(__file__).resolve().parents[1]
TMP = ROOT / '.test-tmp'
TMP.mkdir(exist_ok=True)
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / 'tools'))

import daq_protocol  # noqa: E402
from daq_settings import Settings  # noqa: E402
from portable_daq import RunStore, RunWriter  # noqa: E402
from serial_acquisition import SerialAcquisition  # noqa: E402
from orbital_v2_stream import CHANNELS, UNDECODABLE_LINE, V2Stream, corrupt_crc  # noqa: E402


def wait(condition, timeout=5, label='condition'):
    deadline = time.monotonic() + timeout
    while not condition():
        if time.monotonic() > deadline:
            raise AssertionError('Timed out waiting for ' + label)
        time.sleep(0.01)


def raw_lines(folder, run_id, name='raw.jsonl'):
    path = Path(folder) / run_id / name
    return [json.loads(line) for line in path.read_text(encoding='utf-8').splitlines() if line.strip()]


class ProtocolV2Tests(unittest.TestCase):
    def test_documented_crc_vector_and_framing(self):
        packet = {'type': 'event', 'boot_id': '0000000000000000000000005e000001', 'timestamp_us': 1000000, 'code': 2, 'arg': 1}
        line = daq_protocol.encode_v2(packet)
        self.assertEqual(line, b'{"type":"event","boot_id":"0000000000000000000000005e000001","timestamp_us":1000000,"code":2,"arg":1}*59655990\n')
        self.assertIn(line.decode().strip(), (ROOT / 'docs' / 'USB_PROTOCOL.md').read_text(encoding='utf-8'))
        payload, has_crc = daq_protocol.split_crc(line.rstrip(b'\n'))
        self.assertTrue(has_crc)
        self.assertEqual(json.loads(payload), packet)

    def test_crc_mismatch_uppercase_and_missing_suffix(self):
        line = daq_protocol.encode_v2({'type': 'sample', 'x': 1}).rstrip(b'\n')
        with self.assertRaises(daq_protocol.CrcError):
            daq_protocol.split_crc(corrupt_crc(line))
        with self.assertRaises(daq_protocol.CrcError):
            daq_protocol.split_crc(line[:-8] + line[-8:].upper().replace(b'0', b'A'))
        self.assertEqual(daq_protocol.split_crc(b'{"type":"hello"}'), (b'{"type":"hello"}', False))

    def test_v2_manifest_validation(self):
        stream = V2Stream(absent={'rpm_period_ticks'})
        definition = daq_protocol.manifest(stream.hello_packet(), 'microgravity')
        self.assertEqual(definition['protocol'], 'orbital-daq/2')
        self.assertEqual(definition['provenance'], 'SYNTHETIC')
        self.assertEqual(len(definition['config']['channels']), 17)
        self.assertIn('Load cells (raw counts)', [p['name'] for p in definition['config']['plots']])
        self.assertEqual(definition['device_status'], {'session': 'S00001', 'sd_ok': True, 'golden_ok': True})
        absent = next(c for c in definition['config']['channels'] if c['id'] == 'rpm_period_ticks')
        self.assertEqual(absent['provenance'], 'ABSENT')
        for mutate in [lambda p: p.update(boot_id='not-hex'),
                       lambda p: p['channels'][0].update(scaled_unit=None),
                       lambda p: p['channels'][0].update(provenance='REAL'),
                       lambda p: p['channels'][0].update(unit='g'),
                       lambda p: p.update(sd_ok='yes'),
                       lambda p: p.pop('session')]:
            packet = stream.hello_packet()
            mutate(packet)
            with self.assertRaises(ValueError):
                daq_protocol.manifest(packet, 'microgravity')
        changed = stream.hello_packet()
        changed['sd_ok'] = False
        self.assertTrue(daq_protocol.same_identity(definition, daq_protocol.manifest(changed, 'microgravity')))

    def test_v2_sample_health_and_event(self):
        stream = V2Stream(absent={'rpm_period_ticks'})
        definition = daq_protocol.manifest(stream.hello_packet(), 'microgravity')
        packet = stream.sample_packet()
        packet['sequence'] = 2**64 - 1
        self.assertEqual(daq_protocol.sample(packet, definition)[0], 2**64 - 1)
        packet['values']['rpm_period_ticks'] = 5
        with self.assertRaises(ValueError):
            daq_protocol.sample(packet, definition)
        health = stream.health_packet()
        self.assertEqual(daq_protocol.health_v2(health, definition)['usb_dropped_lines'], 0)
        # Firmware sends segment -1 and sd_errors while no SD segment is open (card missing or failed).
        no_card = dict(health, segment=-1, sd_ok=False, sd_errors=2)
        parsed = daq_protocol.health_v2(no_card, definition)
        self.assertEqual((parsed['segment'], parsed['sd_ok'], parsed['sd_errors']), (-1, False, 2))
        with self.assertRaises(ValueError):
            daq_protocol.health_v2(dict(health, segment=-2), definition)
        del health['segment']
        with self.assertRaises(ValueError):
            daq_protocol.health_v2(health, definition)
        event = json.loads(daq_protocol.split_crc(stream.event(7, 3).rstrip(b'\n'))[0])
        self.assertEqual(daq_protocol.event_v2(event, definition)['name'], 'CLOSE')


class Harness:
    def __init__(self, folder, settings):
        self.store = RunStore(Path(folder))
        self.listener = socket.socket()
        self.listener.bind(('127.0.0.1', 0))
        self.listener.listen(1)
        port = self.listener.getsockname()[1]
        factory = lambda name, config: serial.serial_for_url('socket://127.0.0.1:' + str(port), timeout=.02)
        self.reader = SerialAcquisition(self.store, settings, port_provider=lambda: [{'device': 'test-fixture'}],
                                        transport_factory=factory)
        self.reader.command('connect', {'port': 'test-fixture', 'confirm_safe_open': True})
        self.peer, _ = self.listener.accept()

    def send(self, *lines):
        self.peer.sendall(b''.join(lines))

    def snap(self):
        return self.reader.snapshot()

    def close(self):
        self.reader.close()
        self.store.close()
        self.listener.close()
        self.peer.close()


class LiveAcquisitionTests(unittest.TestCase):
    @contextmanager
    def harness(self, **settings):
        with tempfile.TemporaryDirectory(dir=TMP) as folder:
            rig = Harness(folder, Settings(**{'heartbeat_timeout': 2.0, **settings}))
            try:
                yield rig, folder
            finally:
                rig.close()

    def test_v2_stream_records_losslessly_and_surfaces_every_fault(self):
        with self.harness() as (rig, folder):
            stream = V2Stream()
            rig.send(stream.hello())
            wait(lambda: rig.snap()['manifest'] is not None, label='v2 manifest')
            rig.reader.command('start_recording', {})
            run_id = rig.reader.run_id
            sent = []
            # No deep copy of the run anywhere in the per-sample path.
            with mock.patch.object(rig.store, 'get', side_effect=AssertionError('store.get called per sample')):
                for _ in range(20):
                    sent.append(stream.sequence); rig.send(stream.sample())
                rig.send(corrupt_crc(stream.sample()))            # CRC fault: that sequence is lost
                rig.send(UNDECODABLE_LINE)                         # undecodable bytes
                stream.skip(5)                                     # silent sequence gap
                for _ in range(10):
                    sent.append(stream.sequence); rig.send(stream.sample())
                stream.skip(10, usb_drop=True)                     # device-reported USB drops
                rig.send(stream.health(), stream.event(2, 7))      # health + MARK
                for _ in range(10):
                    sent.append(stream.sequence); rig.send(stream.sample())
                wait(lambda: rig.snap()['counters']['samples_received'] == 40, label='40 samples')
                stream.sd_ok = False
                rig.send(stream.hello(), stream.health())
                # Wait for the second health line itself, not the alarm: the alarm already fires on the hello's
                # sd_ok false, and the health line may still be in the socket when it does (the test then stopped
                # the recording before the reader had received that line; 1 run in 3 failed with 1 != 2).
                wait(lambda: ((rig.snap()['device'] or {}).get('health') or {}).get('sd_ok') is False,
                     label='second health line (sd_ok false) received')
            snap = rig.snap()
            counters = snap['counters']
            self.assertEqual(counters['crc_rejects'], 1)
            self.assertEqual(counters['undecodable_lines'], 1)
            # corrupt sample (1) + silent skip (5) form one 6-sample gap; the USB drop is a 10-sample gap.
            self.assertEqual(counters['packet_gaps'], 16)
            self.assertEqual(counters['gap_events'], 2)
            self.assertEqual(counters['usb_dropped_lines'], 10)
            self.assertEqual(counters['invalid_frames'], 0)
            self.assertTrue(snap['recording'], 'sd_ok change must not end the recording')
            self.assertTrue(any('SD NOT OK' in alarm for alarm in snap['alarms']))
            self.assertTrue(any(line.startswith('Undecodable') for line in snap['errors']))
            self.assertFalse(any('�' in line for line in snap['raw_preview'] + snap['errors']))
            az = next(c for c in snap['channels'] if c['id'] == 'frame_az')
            self.assertEqual(az['display_unit'], 'g')
            self.assertAlmostEqual(az['display_value'], az['value'] * 0.000122)
            self.assertTrue(az['value_kind'].startswith('scaled'))
            axial = next(c for c in snap['channels'] if c['id'] == 'axial_counts')
            self.assertEqual((axial['display_unit'], axial['value_kind']), ('counts', 'raw'))
            self.assertEqual(snap['device']['events'][-1]['name'], 'MARK')
            rig.reader.command('stop_recording', {})
            run = rig.store.get(run_id)
            self.assertEqual([f['sequence'] for f in raw_lines(folder, run_id)], sent)
            self.assertEqual(run['frame_count'], 40)
            codes = [e['code'] for e in run['events']]
            self.assertEqual(codes.count('packet_gap'), 2)
            self.assertIn('Device MARK (arg 7)', [e['message'] for e in run['events']])
            self.assertIn('device_fault', codes)
            self.assertTrue(run['storage']['fsynced'])
            self.assertEqual(run['storage']['overflow'], 0)
            wire = raw_lines(folder, run_id, 'source-wire.jsonl')
            self.assertEqual(sorted(r['rejected'] for r in wire if 'rejected' in r), ['crc', 'undecodable'])
            self.assertEqual(len(raw_lines(folder, run_id, 'health.jsonl')), 2)

    def test_v2_line_without_crc_is_rejected_and_v1_hello_still_accepted(self):
        with self.harness() as (rig, folder):
            stream = V2Stream()
            rig.send(stream.hello())
            wait(lambda: rig.snap()['manifest'] is not None, label='manifest')
            plain = json.dumps(stream.sample_packet()).encode() + b'\n'
            rig.send(plain, stream.sample())
            wait(lambda: rig.snap()['counters']['samples_received'] == 1, label='one sample')
            self.assertEqual(rig.snap()['counters']['crc_rejects'], 1)
            v1 = {'type': 'hello', 'protocol': 'orbital-daq/1', 'device_id': 'fixture', 'boot_id': 'boot-1',
                  'firmware': 'probe', 'provenance': 'SYNTHETIC', 'channels': [{'id': 'axial_force', 'unit': 'N', 'rate_hz': 20}]}
            rig.send(json.dumps(v1).encode() + b'\n')
            wait(lambda: rig.snap()['protocol'] == 'orbital-daq/1', label='v1 manifest')

    def test_golden_vector_failure_is_a_red_alarm(self):
        with self.harness() as (rig, folder):
            stream = V2Stream(golden_ok=False)
            rig.send(stream.hello())
            wait(lambda: rig.snap()['manifest'] is not None, label='manifest')
            self.assertTrue(any('GOLDEN-VECTOR' in alarm for alarm in rig.snap()['alarms']))

    def test_boot_id_change_finalizes_run_and_starts_linked_run(self):
        for hello_first in (True, False):
            with self.subTest(hello_first=hello_first), self.harness() as (rig, folder):
                stream = V2Stream()
                rig.send(stream.hello())
                wait(lambda: rig.snap()['manifest'] is not None, label='manifest')
                rig.reader.command('start_recording', {})
                first = rig.reader.run_id
                rig.send(*[stream.sample() for _ in range(5)])
                wait(lambda: rig.snap()['counters']['samples_received'] == 5, label='five samples')
                stream.reboot()
                if hello_first:
                    rig.send(stream.hello(), *[stream.sample() for _ in range(3)])
                else:
                    early = stream.sample()   # new boot sample before its hello: rejected, run finalized
                    rig.send(early)
                    wait(lambda: rig.snap()['pending_resume'], label='pending resume')
                    rig.send(stream.hello(), *[stream.sample() for _ in range(3)])
                wait(lambda: rig.reader.run_id != first and rig.snap()['counters']['samples_received'] >= 8,
                     label='second run')
                self.assertTrue(rig.snap()['recording'])
                old, new = rig.store.get(first), rig.store.get(rig.reader.run_id)
                self.assertEqual(old['status'], 'interrupted')
                self.assertTrue(old['storage']['fsynced'])
                self.assertEqual(new['previous_run_id'], first)
                self.assertIn('run_link', [e['code'] for e in new['events']])
                self.assertEqual(new['boot_id'], stream.boot_id)
                self.assertEqual(rig.snap()['counters']['device_resets'], 1)

    def test_capture_beyond_120_seconds_keeps_rolling_window_and_full_disk_stream(self):
        with self.harness(live_window_s=5.0) as (rig, folder):
            stream = V2Stream()
            rig.send(stream.hello())
            wait(lambda: rig.snap()['manifest'] is not None, label='manifest')
            rig.reader.command('start_recording', {})
            run_id = rig.reader.run_id
            total = 10_000   # 200 s of source time at 50 Hz, sent faster than real time
            for start in range(0, total, 500):
                rig.send(*[stream.sample() for _ in range(500)])
            wait(lambda: rig.snap()['counters']['samples_received'] == total, timeout=60, label='all samples')
            with rig.store.lock:
                live = rig.store.runs[run_id]
                in_memory = len(live['frames'])
                self.assertGreater(live['duration'], 120)
                self.assertEqual(live['frame_count'], total)
            self.assertLessEqual(in_memory, int(5.5 * 50) + 2)
            body = json.loads(rig.store.view(run_id, after=total - 11, at='latest'))
            self.assertEqual([f['sequence'] for f in body['frames']], list(range(total - 10, total)))
            self.assertTrue(body['incremental'])
            rig.reader.command('stop_recording', {})
            frames = raw_lines(folder, run_id)
            self.assertEqual(len(frames), total)
            self.assertEqual(frames[-1]['sequence'] - frames[0]['sequence'] + 1, total)
            csv_lines = rig.store.export_csv(run_id).splitlines()
            self.assertEqual(len(csv_lines) - 1, total * len(CHANNELS))
            self.assertEqual(rig.snap()['counters']['packet_gaps'], 0)

    def test_measured_rate_is_reported_next_to_declared_rate(self):
        with self.harness() as (rig, folder):
            stream = V2Stream()
            rig.send(stream.hello())
            wait(lambda: rig.snap()['manifest'] is not None, label='manifest')
            for _ in range(40):
                rig.send(stream.sample())
                time.sleep(0.02)
            wait(lambda: rig.snap()['counters']['samples_received'] == 40, label='samples')
            channel = next(c for c in rig.snap()['channels'] if c['id'] == 'axial_counts')
            self.assertEqual(channel['rate_hz'], 50)
            self.assertEqual(channel['source_rate_hz'], 320)
            self.assertIsNotNone(channel['measured_rate_hz'])
            self.assertTrue(25 < channel['measured_rate_hz'] < 60, channel['measured_rate_hz'])


class GatedWriter(RunWriter):
    def __init__(self, *args, **kwargs):
        self.gate = threading.Event()
        super().__init__(*args, **kwargs)

    def _run(self):
        self.gate.wait()
        super()._run()


class StorageTests(unittest.TestCase):
    def test_writer_opens_each_file_once_and_fsyncs_on_close(self):
        with tempfile.TemporaryDirectory(dir=TMP) as folder:
            with mock.patch('portable_daq.os.fsync', wraps=os.fsync) as fsync:
                writer = RunWriter(Path(folder), flush_interval=0.05)
                for index in range(500):
                    writer.put('a.jsonl', f'{index}\n')
                    writer.put('b.jsonl', f'{index}\n')
                stats = writer.close()
            self.assertEqual(writer.opened, {'a.jsonl': 1, 'b.jsonl': 1})
            self.assertEqual(fsync.call_count, 2)
            self.assertEqual((stats['written'], stats['overflow'], stats['fsynced']), (1000, 0, True))
            self.assertEqual(len((Path(folder) / 'a.jsonl').read_text().splitlines()), 500)

    def test_queue_overflow_is_counted_and_surfaced_never_silent(self):
        with tempfile.TemporaryDirectory(dir=TMP) as folder:
            store = RunStore(Path(folder))
            run = store._create('bench', duration=10)
            store.writers[run['id']].close()
            gated = store.writers[run['id']] = GatedWriter(Path(folder) / run['id'], capacity=3)
            for sequence in range(10):
                store.accept_wire(run['id'], json.dumps({'sequence': sequence, 't': sequence / 10, 'values': {'temperature': 20}}), 0)
            reader = SerialAcquisition(store, port_provider=lambda: [])
            reader.run_id = run['id']
            self.assertTrue(any('HOST WRITE OVERFLOW' in alarm for alarm in reader.snapshot()['alarms']))
            gated.gate.set()
            store.finalize(run['id'], 'stopped')
            final = store.get(run['id'])
            self.assertGreater(final['storage']['overflow'], 0)
            self.assertIn('storage_overflow', [e['code'] for e in final['events']])
            store.close()

    def test_corrupt_run_json_is_rebuilt_from_raw_jsonl(self):
        for lose_manifest in (False, True):
            with self.subTest(lose_manifest=lose_manifest), tempfile.TemporaryDirectory(dir=TMP) as folder:
                store = RunStore(Path(folder))
                original = store.simulate('bench', duration=1)
                store.close()
                run_dir = Path(folder) / original['id']
                (run_dir / 'run.json').write_text('{"id": "trunc', encoding='utf-8')
                if lose_manifest:
                    (run_dir / 'manifest.json').write_text('garbage', encoding='utf-8')
                reloaded = RunStore(Path(folder))
                run = reloaded.get(original['id'])
                self.assertTrue(run['recovered'])
                self.assertEqual(run['status'], 'recovered')
                self.assertEqual(run['frames'], original['frames'])
                self.assertEqual(run['provenance'], 'UNKNOWN' if lose_manifest else 'SYNTHETIC')
                self.assertEqual(run['project'], 'bench')
                self.assertTrue(reloaded.recovery_errors)
                self.assertTrue(list(run_dir.glob('run.json.corrupt-*')))
                self.assertIn('recovered', [e['code'] for e in run['events']])
                self.assertEqual(RunStore(Path(folder)).get(original['id'])['frames'], original['frames'])
                reloaded.close()

    def test_csv_import_keeps_its_caps(self):
        with tempfile.TemporaryDirectory(dir=TMP) as folder:
            store = RunStore(Path(folder))
            run = store.simulate('bench', duration=1)
            header, first = store.export_csv(run['id']).splitlines()[:2]
            fields = first.split(',')
            self.assertEqual(store.import_csv('bench', header + '\n' + first)['frame_count'], 1)
            fields[2] = '130.0'
            with self.assertRaisesRegex(ValueError, 'Invalid sequence, time'):
                store.import_csv('bench', header + '\n' + ','.join(fields))
            with self.assertRaises(ValueError):
                store._create('bench', duration=121)
            store.close()


class HttpIncrementalTests(unittest.TestCase):
    def test_run_endpoint_returns_only_frames_after_sequence(self):
        import portable_server
        with tempfile.TemporaryDirectory(dir=TMP) as folder:
            server = portable_server.build_server(Path(folder), port=0, seed=False)
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            base = 'http://127.0.0.1:' + str(server.server_port)
            try:
                run = server.store.simulate('bench', duration=1)
                get = lambda path: json.loads(urllib.request.urlopen(base + path, timeout=5).read())
                update = get(f"/api/run/{run['id']}?after=15&at=latest")
                self.assertEqual([f['sequence'] for f in update['frames']], [16, 17, 18, 19, 20])
                self.assertTrue(update['incremental'])
                self.assertEqual(update['last_sequence'], 20)
                self.assertEqual(update['health']['at'], 1.0)
                self.assertEqual(len(get(f"/api/run/{run['id']}?after=-1")['frames']), 21)
                self.assertEqual(len(get(f"/api/run/{run['id']}")['frames']), 21)
                with self.assertRaises(urllib.error.HTTPError) as bad:
                    get(f"/api/run/{run['id']}?after=abc")
                self.assertEqual(bad.exception.code, 400)
                csv_text = urllib.request.urlopen(base + '/api/export/' + run['id'], timeout=5).read().decode()
                self.assertEqual(csv_text, server.store.export_csv(run['id']))
            finally:
                server.shutdown()
                server.store.close()
                server.server_close()
                thread.join()


class SkipGuardTests(unittest.TestCase):
    def test_serial_suite_fails_rather_than_skips_without_pyserial(self):
        script = (
            'import sys, unittest\n'
            'class Block:\n'
            '    def find_spec(self, name, path=None, target=None):\n'
            '        if name == "serial" or name.startswith("serial."): raise ImportError("blocked for test")\n'
            'sys.meta_path.insert(0, Block())\n'
            f'sys.path[:0] = [{str(ROOT / "tests")!r}, {str(ROOT)!r}]\n'
            'suite = unittest.defaultTestLoader.loadTestsFromName("test_serial_acquisition")\n'
            'result = unittest.TextTestRunner(stream=open("nul" if sys.platform=="win32" else "/dev/null","w")).run(suite)\n'
            'print(len(result.skipped), len(result.errors) + len(result.failures), result.testsRun)\n'
            'print(" ".join(str(e[1]) for e in result.errors)[:2000])\n')
        output = subprocess.run([sys.executable, '-c', script], capture_output=True, text=True, timeout=60, cwd=str(TMP))
        first, _, rest = output.stdout.partition('\n')
        skipped, failed, ran = (int(v) for v in first.split())
        self.assertEqual(skipped, 0)
        self.assertGreaterEqual(failed, 1)
        self.assertIn('pyserial 3.5 is required', rest)


class LabelAndProfileTests(unittest.TestCase):
    def test_synthetic_badge_is_driven_by_provenance_in_every_mode(self):
        class Ancestry(HTMLParser):
            VOID = {'meta', 'link', 'input', 'br', 'img', 'source'}

            def __init__(self):
                super().__init__()
                self.stack = []
                self.found = {}

            def handle_starttag(self, tag, attrs):
                attrs = dict(attrs)
                if attrs.get('id') in {'provenanceBadge', 'deviceAlarm', 'linkCounters'}:
                    self.found[attrs['id']] = [c for _, c in self.stack] + [attrs.get('class') or '']
                if tag not in self.VOID:
                    self.stack.append((tag, attrs.get('class') or ''))

            def handle_endtag(self, tag):
                while self.stack:
                    if self.stack.pop()[0] == tag:
                        break

        html = (ROOT / 'web' / 'index.html').read_text(encoding='utf-8')
        parser = Ancestry()
        parser.feed(html)
        self.assertEqual(set(parser.found), {'provenanceBadge', 'deviceAlarm', 'linkCounters'})
        for element, classes in parser.found.items():
            joined = ' '.join(classes)
            self.assertNotIn('sim-only', joined, element)
            self.assertNotIn('hardware-only', joined, element)
        css = (ROOT / 'web' / 'mission.css').read_text(encoding='utf-8')
        self.assertIsNone(re.search(r'(synthetic-badge|provenanceBadge|device-alarm)[^{]*\{[^}]*display:\s*none', css))
        mission = (ROOT / 'web' / 'mission.js').read_text(encoding='utf-8')
        body = mission[mission.index('function renderProvenance'):mission.index('mission.renderProvenance')]
        self.assertIn("view.run?.provenance==='SYNTHETIC'", body)
        self.assertIn("'live stream'", body)
        self.assertIn('NO DEVICE', mission)
        self.assertNotIn('TEENSY UNCONNECTED', mission)
        app = (ROOT / 'web' / 'app.js').read_text(encoding='utf-8')
        self.assertIn('?after=${view.lastSeq}', app)

    def test_project_declares_per_channel_rates_and_raw_device_channels(self):
        project = json.loads((ROOT / 'projects' / 'microgravity.json').read_text(encoding='utf-8'))
        for channel in project['channels']:
            self.assertIn('rate_hz', channel, channel['id'])
            self.assertTrue(channel['requires_calibration'], channel['id'])
        device = {c['id']: c for c in project['device_channels']}
        self.assertEqual(list(device), [c[0] for c in CHANNELS])
        for cid, _, unit, _, _, _ in CHANNELS:
            self.assertEqual(device[cid]['unit'], unit)
            self.assertEqual(device[cid]['rate_hz'], 50)
            self.assertTrue(device[cid]['requires_calibration'])
        doc = (ROOT / 'docs' / 'USB_PROTOCOL.md').read_text(encoding='utf-8')
        for cid in device:
            self.assertIn('`' + cid + '`', doc)


if __name__ == '__main__':
    unittest.main()
