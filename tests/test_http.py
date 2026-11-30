import csv
import importlib
import io
import json
from html.parser import HTMLParser
import os
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from pathlib import Path

TEMP_ROOT = Path(os.environ.get('TMPDIR') or Path(__file__).resolve().parents[1] / '.test-tmp')
TEMP_ROOT.mkdir(parents=True, exist_ok=True)


class HTTPFlowTests(unittest.TestCase):
    def test_workspace_controls_and_safe_hardware_defaults(self):
        class Elements(HTMLParser):
            def __init__(self):
                super().__init__()
                self.ids = {}
            def handle_starttag(self, tag, attrs):
                attrs = dict(attrs)
                if 'id' in attrs:
                    self.ids[attrs['id']] = attrs
        html = self.request('/mission')[0].decode()
        elements = Elements()
        elements.feed(html)
        for name in ['effects', 'panelMenu', 'toggleNav', 'toggleInspector', 'focusWorkspace', 'layoutPreset']:
            self.assertIn(name, elements.ids)
        self.assertNotIn('checked', elements.ids['safeOpenCheckbox'])
        self.assertNotIn('Calibrated Sensor Stream', html)
        self.assertNotIn('failsafe cutoffs are enforced', html)
        for asset in ['/workspace.js', '/workspace.css']:
            self.assertGreater(len(self.request(asset)[0]), 200)

    def test_main_console_stop_reaches_active_serial_capture(self):
        reader=self.server.controllers.get('serial')
        run=self.server.store._create('bench',duration=1)
        reader.run_id=run['id'];reader.recording=True
        result=json.loads(self.request('/api/stop',{'id':run['id']})[0])
        self.assertFalse(reader.recording)
        self.assertEqual(result['status'],'stopped')

    def test_wiring_profile_is_explicitly_provisional_and_has_no_motor_assignments(self):
        data=json.loads(self.request('/api/hardware/teensy41')[0])
        self.assertEqual(data['status'],'PROVISIONAL_NOT_PHYSICALLY_VERIFIED')
        self.assertFalse(data['ready_for_wiring'])
        self.assertFalse(data['board']['five_volt_tolerant'])
        self.assertEqual(data['buses']['Wire'],{'sda':18,'scl':19})
        sensors={s['id']:s for s in data['sensors']}
        self.assertNotEqual(sensors['axial']['bus'],sensors['torque']['bus'])
        self.assertFalse(sensors['power']['interface_verified'])
        self.assertEqual(data['motor_outputs'],[])

    def setUp(self):
        server_module = importlib.import_module('portable_server')
        self.folder = tempfile.TemporaryDirectory(dir=TEMP_ROOT)
        self.server = server_module.build_server(Path(self.folder.name), port=0, seed=False)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.base = 'http://127.0.0.1:' + str(self.server.server_port)

    def tearDown(self):
        if hasattr(self, 'server'):
            self.server.shutdown()
            self.server.store.close()
            self.server.server_close()
            self.thread.join()
        if hasattr(self, 'folder'):
            self.folder.cleanup()

    def request(self, path, payload=None, headers=None):
        body = json.dumps(payload).encode() if payload is not None else None
        h = {'Content-Type': 'application/json'}
        h.update(headers or {})
        with urllib.request.urlopen(urllib.request.Request(self.base + path, data=body, headers=h), timeout=5) as response:
            return response.read(), response.headers

    def test_project_run_export_import_annotation_flow(self):
        state = json.loads(self.request('/api/state')[0])
        self.assertEqual({p['id'] for p in state['projects']}, {'bench', 'microgravity'})
        run = json.loads(self.request('/api/generate', {'project':'bench', 'duration':1})[0])
        selected = json.loads(self.request('/api/run/' + run['id'] + '?at=0.5')[0])
        self.assertEqual(selected['health']['frame_count'], 11)
        csv_text = self.request('/api/export/' + run['id'])[0].decode()
        self.assertEqual(len(list(csv.DictReader(io.StringIO(csv_text)))), 84)
        copied = json.loads(self.request('/api/import', {'project':'bench', 'csv':csv_text})[0])
        self.assertEqual(run['frames'], copied['frames'])
        self.request('/api/note', {'id':run['id'], 't':0.5, 'text':'Bench note'})
        final = json.loads(self.request('/api/run/' + run['id'])[0])
        self.assertEqual(final['events'][0]['message'], 'Bench note')
        with self.assertRaises(urllib.error.HTTPError) as unknown:
            self.request('/api/motor', {})
        self.assertEqual(unknown.exception.code, 404)

    def test_rejects_cross_origin_and_invalid_parameters(self):
        with self.assertRaises(urllib.error.HTTPError) as forbidden:
            self.request('/api/generate', {'project':'bench'}, {'Origin':'https://evil.example'})
        self.assertEqual(forbidden.exception.code, 403)
        for payload in [{'project':'bench','duration':float('nan')}, {'project':'bench','duration':99999}, {'project':'not-a-project'}]:
            with self.assertRaises(urllib.error.HTTPError) as invalid:
                self.request('/api/generate', payload)
            self.assertEqual(invalid.exception.code, 400)
        with self.assertRaises(urllib.error.HTTPError) as private:
            self.request('/sources/2026-11-08/manifest.json')
        self.assertEqual(private.exception.code, 404)

    def test_offline_dashboard_assets_and_controls_exist(self):
        html, headers = self.request('/mission')
        for marker in [b'id="project"', b'id="start"', b'id="seek"', b'id="plots"', b'id="baseline"', b'id="csvFile"',
                       b'id="connectController"',b'id="systemCheck"',b'id="armController"',b'id="runProcedure"',
                       b'id="imuCanvas"',b'id="videoPlayer"',b'id="skin"',b'id="resetLayout"',
                       b'id="modeHardware"',b'id="modeSimulation"',b'id="connectSerial"',b'id="portSelect"']:
            self.assertIn(marker, html)
        self.assertNotIn(b'https://', html)
        self.assertIn("script-src 'self'", headers['Content-Security-Policy'])
        for asset in ['/app.js', '/style.css','/mission.js','/mission.css']:
            self.assertGreater(len(self.request(asset)[0]), 200)
        manifest, _ = self.request('/assets/manifest.json')
        self.assertIn(b'textures', manifest)
        tex, h_tex = self.request('/assets/textures/earth.jpg')
        self.assertGreater(len(tex), 1000)
        self.assertEqual(h_tex['Content-Type'], 'image/jpeg')
        with self.assertRaises(urllib.error.HTTPError) as traversal:
            self.request('/assets/../../portable_server.py')
        self.assertEqual(traversal.exception.code, 404)

    def test_virtual_controller_route_and_streamed_media_ranges(self):
        state=json.loads(self.request('/api/controller')[0])
        self.assertEqual(state['state'],'DISCONNECTED')
        with self.assertRaises(urllib.error.HTTPError): self.request('/api/controller',{'action':'arm'})
        state=json.loads(self.request('/api/controller',{'action':'connect','project':'microgravity'})[0])
        self.assertEqual(state['state'],'CONNECTING')
        run=json.loads(self.request('/api/generate',{'project':'bench','duration':1})[0])
        data=b'\x1aE\xdf\xa3'+b'fixture-only-not-playable'*5
        request=urllib.request.Request(self.base+'/api/media/upload?run='+run['id'],data=data,headers={'Content-Type':'video/webm','X-Media-Name':'test.webm'})
        with urllib.request.urlopen(request) as response: media=json.load(response)
        path='/api/media/'+run['id']+'/'+media['id']
        with urllib.request.urlopen(urllib.request.Request(self.base+path,headers={'Range':'bytes=4-11'})) as response:
            self.assertEqual(response.status,206)
            self.assertEqual(response.read(),data[4:12])
        self.request('/api/media/offset',{'run':run['id'],'media':media['id'],'offset_s':0.2})
        final=json.loads(self.request('/api/run/'+run['id'])[0])
        self.assertEqual(final['media'][0]['offset_s'],0.2)

    def test_read_only_connection_page_discovery_and_safe_open_guard(self):
        state=json.loads(self.request('/api/connections')[0])
        self.assertEqual(state['acquisition']['state'],'DISCONNECTED')
        self.assertFalse(state['acquisition']['actuation_enabled'])
        for payload in [{'action':'connect','port':'COM3'},{'action':'flash'},{'action':'connect','port':'not-enumerated','confirm_safe_open':True}]:
            with self.assertRaises(urllib.error.HTTPError) as denied:self.request('/api/connections',payload)
            self.assertEqual(denied.exception.code,400)
        html=self.request('/connections')[0]
        for name in [b'portSelect',b'safeOpen',b'connectPort',b'startCapture',b'stopCapture']:
            self.assertIn(name,html)
        with self.assertRaises(urllib.error.HTTPError) as hidden:self.request('/.env')
        self.assertEqual(hidden.exception.code,404)


if __name__ == '__main__':
    unittest.main()
