"""Virtual-only device lifecycle and independent health/sequence service. No hardware I/O."""
import copy
import math
import random
import threading
import time
from pathlib import Path

from portable_daq import projects, sensor_values

STAGES = [('PRE-ROLL',0),('SPIN-UP',0.20),('FEED + DRILL',0.32),('SPIN-DOWN',0.72),('RETRACT (VIRTUAL)',0.80),('FINALIZE',0.95)]
DEVICE_CHANNELS = {'frame_imu':['apparent_g','frame_roll','frame_pitch','frame_yaw'],
                   'drill_imu':['vibration','drill_roll','drill_pitch','drill_yaw'],
                   'axial':['axial_force'],'torque':['torque'],'power':['voltage','current','power'],
                   'rpm':['rpm'],'temperature':['temperature']}


class VirtualController:
    def __init__(self, store, clock=time.monotonic, background=True):
        self.store, self.clock = store, clock
        self.lock = threading.RLock()
        self.state = 'DISCONNECTED'
        self.project = 'microgravity'
        self.epoch = clock()
        self.changed = self.epoch
        self.sequence = 0
        self.condition = 0.16
        self.run_id = None
        self.stage = None
        self.checked = False
        self.checks = []
        self.events = []
        self.latest = {}
        self.devices = []
        self._stop = threading.Event()
        self._thread = None
        self._setup_devices()
        if background:
            self._thread = threading.Thread(target=self._loop, daemon=True)
            self._thread.start()

    def _setup_devices(self):
        definitions = [('frame_imu','Frame IMU','I2C Wire / 0x6A'),('drill_imu','Drill IMU','I2C Wire / 0x6B'),
                       ('axial','Axial load cell','NAU7802 / Wire1'),('torque','Reaction torque','NAU7802 / Wire2'),
                       ('power','Power sensing','ACS37800 / Wire'),('rpm','Spindle feedback','Virtual GPIO'),
                       ('limits','Limit / interlock inputs','Virtual GPIO'),('storage','Controller microSD','Virtual storage')]
        if self.project == 'bench':
            definitions = [('temperature','Temperature probe','Virtual ADC'),('power','Power sensing','Virtual ADC'),('storage','Run logging','Virtual storage')]
        self.devices = [{'id':key,'name':name,'bus':bus,'enabled':True,'fault':'none','last_seen':None,'state':'unknown'} for key,name,bus in definitions]

    def _event(self, message):
        self.events.append({'time':round(self.clock()-self.epoch,3),'message':message})
        self.events = self.events[-100:]

    def _loop(self):
        while not self._stop.wait(0.1):
            try:
                self.tick()
            except Exception as error:
                with self.lock:
                    self.state = 'FAULT'
                    self._event('Virtual service error: ' + str(error))
                    if self.run_id:
                        self.store.stop(self.run_id)

    def _ready(self):
        return bool(self.devices) and all(d['state'] == 'valid' for d in self.devices)

    def _run_event(self, message):
        if not self.run_id:
            return
        with self.store.lock:
            run = self.store.runs[self.run_id]
            t = run['frames'][-1]['t'] if run['frames'] else 0
            self.store._event(run,t,'procedure',message)
            if run['status'] != 'acquiring':
                self.store._save(run)

    def tick(self):
        with self.lock:
            now = self.clock()
            if self.state == 'DISCONNECTED':
                return
            if self.state == 'CONNECTING' and now-self.changed >= 0.35:
                self.state = 'CONNECTED'
                self._event('Identified virtual Teensy, protocol sim/1; no physical connection')
            if self.state == 'CONNECTING':
                return
            for device in self.devices:
                if not device['enabled']:
                    device['state'] = 'disabled'
                elif device['fault'] == 'fault':
                    device['state'] = 'fault'
                elif device['fault'] == 'stale':
                    device['state'] = 'stale' if device['last_seen'] is None or now-device['last_seen'] > 0.5 else 'valid'
                else:
                    device['last_seen'] = now
                    device['state'] = 'valid'
            self.sequence += 1
            t = now-self.epoch
            config = projects()[self.project]
            values = sensor_values(config,t % 40,40,random.Random(self.sequence),self.condition)
            for device in self.devices:
                if device['fault'] != 'none' or not device['enabled']:
                    for channel in DEVICE_CHANNELS.get(device['id'],[]):
                        if channel in self.latest.get('values',{}):
                            values[channel]=self.latest['values'][channel]
                        else:
                            values.pop(channel,None)
            self.latest = {'sequence':self.sequence,'source_time_s':round(t,3),'host_monotonic_s':now,
                           'values':values,'provenance':'SYNTHETIC'}
            if self.state == 'CHECKING':
                labels = [('link','Controller identity / heartbeat'),('sensors','Required sensor freshness'),
                          ('calibration','Simulation fixture / unit mapping'),('interlock','Virtual E-stop released'),
                          ('limits','Virtual limit inputs'),('logging','Host recording directory writable')]
                for i,(key,label) in enumerate(labels):
                    status = 'pending'
                    reason = 'Waiting'
                    if now-self.changed >= (i+1)*0.18:
                        passed = self._ready() if key in {'sensors','limits','interlock'} else True
                        if key == 'logging':
                            try:
                                with (self.store.root / '.recording-check').open('a'):
                                    pass
                            except OSError:
                                passed = False
                        status = 'pass' if passed else 'fail'
                        reason = 'Virtual fixture verified' if passed else 'Resolve disabled, stale or failed device / storage first'
                    self.checks[i] = {'id':key,'name':label,'status':status,'reason':reason}
                if all(c['status'] != 'pending' for c in self.checks):
                    self.checked = all(c['status'] == 'pass' for c in self.checks)
                    self.state = 'READY' if self.checked else 'CHECK_FAILED'
                    self._event('System check ' + ('passed' if self.checked else 'failed'))
            if self.state in {'READY','ARMED','RUNNING'} and not self._ready():
                if self.run_id and self.state == 'RUNNING':
                    self.store.stop(self.run_id)
                    self._run_event('ABORT: continuous virtual health interlock failed')
                self.state, self.checked = 'FAULT', False
                self._event('Virtual health interlock fault; rerun checks before arming')
            if self.state == 'RUNNING':
                with self.store.lock:
                    run = self.store.runs[self.run_id]
                    frame = copy.deepcopy(run['frames'][-1]) if run['frames'] else None
                    status, duration = run['status'], run['planned_duration']
                if frame:
                    self.latest['values'].update(frame['values'])
                    self.latest['run_source_time_s'] = frame['t']
                    phase = frame['t']/duration
                    stage = next(name for name,threshold in reversed(STAGES) if phase >= threshold)
                    if stage != self.stage:
                        self.stage = stage
                        self._event('Procedure: ' + stage)
                        self._run_event('ACK virtual stage: ' + stage)
                if status != 'acquiring':
                    self.state = 'COMPLETE' if status == 'complete' else 'FAULT'
                    self.stage = 'COMPLETE' if status == 'complete' else 'ABORTED'
                    self._run_event('Procedure ' + self.stage)
                    self._event('Procedure ' + self.stage)

    def command(self, action, params=None):
        params = params or {}
        with self.lock:
            self.tick()
            now = self.clock()
            if action == 'connect':
                if self.state != 'DISCONNECTED':
                    raise ValueError('Disconnect before changing device connection')
                project = params.get('project','microgravity')
                if project not in projects():
                    raise ValueError('Unknown project')
                self.project = project
                self._setup_devices()
                self.state, self.changed = 'CONNECTING', now
                self.checked, self.checks, self.stage = False, [], None
                self._event('Connecting to local virtual controller')
            elif action == 'disconnect':
                if self.run_id and self.state == 'RUNNING':
                    self.store.stop(self.run_id)
                    self._run_event('ABORT: virtual controller disconnected')
                self.state, self.checked = 'DISCONNECTED', False
                for device in self.devices:
                    device['state'] = 'unknown'
                self._event('Virtual connection closed')
            elif action == 'system_check':
                if self.state not in {'CONNECTED','CHECK_FAILED','READY','COMPLETE','ABORTED','FAULT'}:
                    raise ValueError('Connect and stop any running procedure before system check')
                self.state, self.changed, self.checked = 'CHECKING',now,False
                self.checks = [{'status':'pending'} for _ in range(6)]
                self._event('Non-actuating virtual system check started')
            elif action == 'arm':
                if self.state != 'READY' or not self.checked or not self._ready():
                    raise ValueError('A fresh passing system check is required before virtual arm')
                self.state = 'ARMED'
                self._event('Virtual arm acknowledged; hardware commands remain unavailable')
            elif action == 'start_drilling':
                if self.state != 'ARMED' or not self._ready():
                    raise ValueError('Explicit virtual arm and healthy required devices are required')
                with self.store.lock:
                    if any(r['status'] == 'acquiring' for r in self.store.runs.values()):
                        raise ValueError('Another recording is already active')
                condition = float(params.get('condition',0.16))
                run = self.store.start(self.project,duration=params.get('duration',20),speed=params.get('speed',1),
                                       condition=condition,fault=params.get('fault','none'))
                self.condition, self.run_id = condition,run['id']
                with self.store.lock:
                    record = self.store.runs[self.run_id]
                    record['controller'] = {'identity':'virtual-teensy-4.1','protocol':'sim/1',
                                            'checks':copy.deepcopy(self.checks),'devices':copy.deepcopy(self.devices),
                                            'procedure':[name for name,_ in STAGES]}
                    self.store._save(record)
                self.state, self.stage = 'RUNNING','PRE-ROLL'
                self._run_event('ACK virtual start; no hardware actuation')
                self._event('Recording virtual procedure ' + self.run_id[:8])
            elif action == 'abort':
                if self.state in {'DISCONNECTED','CONNECTING'}:
                    raise ValueError('No connected virtual controller to abort')
                if self.run_id and self.state == 'RUNNING':
                    self.store.stop(self.run_id)
                    self._run_event('ABORT: operator requested virtual safe stop')
                self.state, self.checked, self.stage = 'ABORTED',False,'ABORTED'
                self._event('Operator aborted virtual sequence; no retraction command sent')
            elif action == 'configure_sensor':
                if self.state in {'RUNNING','ARMED','CHECKING','CONNECTING','DISCONNECTED'}:
                    raise ValueError('Connect and disarm before changing sensor configuration')
                device = next((d for d in self.devices if d['id'] == params.get('id')),None)
                if not device or type(params.get('enabled')) is not bool:
                    raise ValueError('Valid sensor id and boolean enabled are required')
                device['enabled'] = params['enabled']
                self.checked, self.state = False,'CONNECTED'
                self._event(device['name'] + (' enabled' if device['enabled'] else ' disabled'))
            elif action == 'fault':
                device = next((d for d in self.devices if d['id'] == params.get('id')),None)
                if not device or params.get('mode') not in {'none','stale','fault'}:
                    raise ValueError('Choose a valid virtual device and fault mode')
                device['fault'] = params['mode']
                if self.run_id and self.state == 'RUNNING':
                    with self.store.lock:
                        self.store.runs[self.run_id]['suppressed_channels']=[channel for d in self.devices
                            if d['fault'] != 'none' for channel in DEVICE_CHANNELS.get(d['id'],[])]
                self._event('Virtual fault setting: ' + device['name'] + ' / ' + device['fault'])
            else:
                raise ValueError('Unknown virtual-controller operation')
            return self.snapshot()

    def snapshot(self):
        with self.lock:
            devices = copy.deepcopy(self.devices)
            for device in devices:
                device['age_s'] = None if device['last_seen'] is None else round(max(0,self.clock()-device['last_seen']),3)
                device.pop('last_seen')
            return {'state':self.state,'project':self.project,'provenance':'SYNTHETIC','hardware_enabled':False,
                    'identity':'virtual-teensy-4.1','protocol':'sim/1','devices':devices,
                    'checks':copy.deepcopy(self.checks),'events':copy.deepcopy(self.events),'latest':copy.deepcopy(self.latest),
                    'run_id':self.run_id,'stage':self.stage,'healthy':self._ready() and self.state not in {'DISCONNECTED','CONNECTING'},
                    'stages':[name for name,_ in STAGES]}

    def close(self):
        self._stop.set()
        if self._thread:
            self._thread.join(timeout=3)
