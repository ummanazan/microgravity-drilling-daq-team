"""Serial acquisition: enumerate explicitly, read the stream, never flash.

Accepts orbital-daq/1 (no line integrity check) and orbital-daq/2 (CRC-32 per line). Every frame is
streamed to disk through the run's background writer; only a rolling window stays in memory.
Rejected input (CRC mismatch, undecodable bytes, malformed JSON) is counted and never becomes data.

The live view writes nothing. Logger firmware 0.4.0 accepts a short allowlist of PC commands
(team rule 2026-11-22, allowlist only; tools/daqlink): the card commands of the Connect tab send their request lines
through send_command_line() on this one connection (the port is never opened twice), and the Teensy's
"reply" lines go to the registered reply sinks instead of the preview, the recording and the taps.
"""
import copy
import threading
import time
from collections import deque
from uuid import uuid4

from daq_settings import Settings
from daq_protocol import (PROTOCOL_V1, PROTOCOL_V2, TIMELINE_EVENTS, CrcError, event_v2, health_v2,
                          manifest as validate_manifest, same_identity, sample as validate_sample, split_crc)
from portable_daq import RunWriter
from imu_orientation import OrientationTracker

import json

RATE_WINDOW_S = 5.0
COUNTER_KEYS = ['lines_received', 'samples_received', 'invalid_frames', 'crc_rejects', 'undecodable_lines',
                'oversize_lines', 'packet_gaps', 'gap_events', 'device_resets', 'command_replies', 'command_lines_sent']
REPLY_PREFIX = b'{"type":"reply"'
MOTOR_TELEMETRY_PREFIX = b'{"type":"reply","id":0,"op":"motor","status":"telemetry"'   # motor builds (motor.cpp)
MOTOR_BUILD_WINDOW_S = 3.0   # a motor telemetry line this recent marks the connected logger as a motor build   # firmware 0.4.0 command replies always start like this (tools/daqlink/proto.py)


def discover_ports():
    try:
        from serial.tools import list_ports
    except ImportError:
        return {'available':False,'error':'Install requirements.txt in the project environment','ports':[]}
    # logger_first: the Teensy logger (USB 16C0:0483) first, so the Connect tab preselects it; on a Mac only
    # the /dev/cu. device of each port is kept (tools/serial_ports.py).
    from tools.serial_ports import logger_first
    return {'available':True,'ports':logger_first([{'device':p.device,'description':p.description,'vid':p.vid,'pid':p.pid,
             'serial_number':p.serial_number,'manufacturer':p.manufacturer} for p in list_ports.comports()])}


RECEIVE_QUEUE_BYTES=1<<20


def enlarge_receive_queue(connection,size=RECEIVE_QUEUE_BYTES):
    """Ask the Windows COM driver for a larger receive queue than the 4096 bytes pyserial requests when it opens a
    port (SetupComm(4096, 4096) in serialwin32.py). A card download arrives at megabytes per second; a small
    driver queue can make the Teensy wait for the PC between USB transfers. Host-side only: nothing is sent to
    the device. Ignored where pyserial has no set_buffer_size (not Windows) or the driver refuses."""
    setter=getattr(connection,'set_buffer_size',None)
    if setter is None:return False
    try:
        setter(rx_size=size,tx_size=16384)
        return True
    except Exception:
        return False


def open_read_only_port(port,settings):
    import serial
    connection=serial.Serial(port=None,baudrate=settings.baud,timeout=settings.serial_timeout,write_timeout=settings.serial_timeout)
    connection.dtr=settings.dtr;connection.rts=settings.rts
    connection.port=port
    connection.open()
    enlarge_receive_queue(connection)
    return connection


def _printable(raw):
    return raw.decode('utf-8',errors='backslashreplace')[:500]


class SerialAcquisition:
    def __init__(self,store,settings=None,port_provider=None,transport_factory=None,clock=time.monotonic):
        self.store=store;self.settings=settings or Settings();self.clock=clock
        self._custom_ports=port_provider is not None
        self.port_provider=port_provider or (lambda:discover_ports()['ports'])
        self.transport_factory=transport_factory or open_read_only_port
        self.lock=threading.RLock();self.connection=None;self.thread=None;self.stop_event=threading.Event()
        self.state='DISCONNECTED';self.port=None;self.project='microgravity';self.definition=None
        self.last_packet=None;self.last_sequence=None;self.last_timestamp=None;self.opened_at=None
        self.last_sample_received=None;self.record_started=None
        self.last_seen={};self.values={};self.preview=[];self.errors=[]
        self.counters=dict.fromkeys(COUNTER_KEYS,0);self.rate_times={}
        self.device_health=None;self.device_health_at=None;self.device_events=deque(maxlen=50)
        self.run_id=None;self.recording=False;self.source_origin=None;self.session_id=None;self.buffer=b'';self.session_bytes=0
        self.discard_until_newline=False;self.preview_writer=None
        self.planned_duration=None;self.record_params=None;self.pending_resume=None;self.sd_alarm=False
        # Read-only line taps (tools/bringup live checks share this one connection instead of opening the port
        # again). A tap receives each complete received line (bytes, newline included); it can never write.
        self.taps=[];self.last_hello_line=None
        # Card commands (tools/daqlink): reply sinks get each CRC-checked reply payload (JSON bytes, no suffix).
        self.reply_sinks=[];self.write_lock=threading.Lock()
        self.motor_telemetry_at=None   # receive time of the latest motor telemetry line (motor builds only)
        # Display-only orientation estimate from the raw IMU channels (imu_orientation.py). It reads the
        # validated sample values; nothing it computes goes into the stream, the recording or any file.
        self.orientation=OrientationTracker(clock=self.clock)

    def add_reply_sink(self,sink):
        with self.lock:self.reply_sinks.append(sink)

    def remove_reply_sink(self,sink):
        with self.lock:
            if sink in self.reply_sinks:self.reply_sinks.remove(sink)

    def commands(self):
        """The 'commands' block of the connected logger's hello (firmware 0.4.0), or None."""
        with self.lock:
            return copy.deepcopy(self.definition.get('commands')) if self.definition else None

    def send_command_line(self,line):
        """Write one orbital-cmd request line (bytes, built and checked by tools/daqlink/proto.py) to the open
        port. Refused unless a logger whose hello advertises enabled commands is connected. Nothing else in this
        module ever writes to the port."""
        from tools.daqlink.proto import parse_request
        from tools.daqlink.motor_proto import parse_motor_request
        if not isinstance(line,bytes) or not line.endswith(b'\n'):
            raise ValueError('Only a valid orbital-cmd request line can be sent')
        motor=False
        if parse_request(line[:-1])['error']!='none':
            # Motor package ops (tools/daqlink/motor_proto.py): only to a logger that reported a motor build
            # (its motor telemetry line), never to the default logger build.
            if parse_motor_request(line[:-1])['error']!='none':
                raise ValueError('Only a valid orbital-cmd request line can be sent')
            motor=True
        with self.lock:
            if motor and not self.motor_build():
                raise ValueError('The connected firmware is not a motor build; motor commands are not sent')
            commands=self.definition.get('commands') if self.definition else None
            connection=self.connection
            if connection is None or self.state in {'DISCONNECTED','ERROR'}:raise ValueError('No USB device is connected')
            if not commands or not commands.get('enabled'):
                raise ValueError('The connected firmware does not accept PC commands (logger 0.4.0 or later is needed)')
        with self.write_lock:
            connection.write(line)
        with self.lock:self.counters['command_lines_sent']+=1

    def motor_build(self):
        """True while the connected logger sends motor telemetry (firmware built with ORBITAL_MOTOR=1)."""
        at=self.motor_telemetry_at
        return (at is not None and self.clock()-at<=MOTOR_BUILD_WINDOW_S and self.connection is not None
                and self.state not in {'DISCONNECTED','ERROR'})

    def add_tap(self,tap):
        with self.lock:self.taps.append(tap)

    def remove_tap(self,tap):
        with self.lock:
            if tap in self.taps:self.taps.remove(tap)

    def _feed_taps(self,line):
        for tap in self.taps:
            try:tap(line+b'\n')
            except Exception as error:self._problem('Bring-up tap error (ignored): '+str(error))

    # Backward-compatible counter names used by existing callers and tests.
    @property
    def invalid_frames(self):return self.counters['invalid_frames']
    @property
    def gaps(self):return self.counters['packet_gaps']

    def ports(self):
        return {'available':True,'ports':self.port_provider()} if self._custom_ports else discover_ports()

    def _problem(self,message):
        self.errors.append(str(message));self.errors=self.errors[-20:]

    def _source_log(self,record):
        if self.recording:
            self.store.write_record(self.run_id,'source-wire.jsonl',record)
        elif self.session_bytes<8_000_000 and self.session_id:
            if self.preview_writer is None:
                folder=self.store.root/'_connections'/self.session_id;folder.mkdir(parents=True,exist_ok=True)
                self.preview_writer=RunWriter(folder,capacity=20_000)
            data=json.dumps(record,allow_nan=False)+'\n'
            self.preview_writer.put('preview-wire.jsonl',data)
            self.session_bytes+=len(data)

    def _finish(self,status='stopped',message=None):
        if not self.recording:return
        self.recording=False
        self.store.finalize(self.run_id,status,message)

    def _fail(self,message):
        self._problem(message);self.state='ERROR'
        try:self._finish('disconnected',message)
        except OSError:
            if self.run_id:
                with self.store.lock:self.store.runs[self.run_id]['status']='recording_error'
        self.stop_event.set()

    def _start_recording(self,params,previous=None):
        duration=params.get('duration',self.settings.max_capture_s)
        with self.store.lock:
            if any(run['status']=='acquiring' for run in self.store.runs.values()):raise ValueError('Another recording is active')
            run=self.store._create(self.project,duration=duration,max_duration=self.settings.max_capture_s,
                                   window_s=self.settings.live_window_s)
            run.update({'name':self.definition['device_id']+' serial capture','config':copy.deepcopy(self.definition['config']),
                'provenance':self.definition['provenance'],'boot_id':self.definition['boot_id'],
                'controller':copy.deepcopy(self.definition),'calibration':'FIRMWARE-REPORTED / NOT INDEPENDENTLY VERIFIED',
                'protocol':self.definition['protocol'],
                'transport':{'mode':'serial-read-only','port':self.port,'session_id':self.session_id}})
            if self.definition['protocol']==PROTOCOL_V2:
                run['calibration']='UNCALIBRATED RAW COUNTS; nominal firmware scales only. Calibrate on the host at analysis time.'
            run.pop('seed',None);run.pop('condition',None);run['fault']='serial stream diagnostics'
            if previous:
                run['previous_run_id']=previous
                self.store._event(run,0,'run_link','Started automatically after a device reset; previous host run '+previous)
            self.store._save(run);self.run_id=run['id']
            self.planned_duration=run['planned_duration']
        self.record_params={'duration':duration}
        self.source_origin=None;self.record_started=self.clock();self.recording=True
        if self.sd_alarm:
            self.store.add_event(self.run_id,0,'device_fault','Recording started while the device reports sd_ok false')

    def _reset_boot_state(self,now):
        self.last_sequence=None;self.last_timestamp=None
        self.last_seen={};self.values={};self.rate_times={};self.last_packet=now;self.last_sample_received=None
        self.device_health=None;self.device_health_at=None;self.sd_alarm=False

    def _hello(self,packet,now):
        definition=validate_manifest(packet,self.project)
        if same_identity(definition,self.definition):
            self.definition['device_status']=definition['device_status']
            self.last_packet=now;self._sd_status(now)
            return
        resume=None
        if self.definition:
            reset=definition['boot_id']!=self.definition['boot_id']
            if self.recording:
                if reset and definition['protocol']==PROTOCOL_V2 and self.definition['protocol']==PROTOCOL_V2:
                    resume=self.record_params
                self._finish('interrupted','Device reset: boot_id changed; host run finalized' if reset else
                             'A new firmware manifest ended this recording; explicit restart required')
            if reset:self.counters['device_resets']+=1
        elif self.pending_resume and definition['protocol']==PROTOCOL_V2:
            resume=self.pending_resume
        self.pending_resume=None
        previous=self.run_id
        self.definition=definition;self._reset_boot_state(now);self.state='WAITING_DATA'
        self.orientation.configure(definition['config']['channels'])
        if resume is not None:self._start_recording(resume,previous)
        self._sd_status(now)

    def _boot_changed(self,now):
        was_v2_recording=self.recording and self.definition['protocol']==PROTOCOL_V2
        self.counters['device_resets']+=1
        if was_v2_recording:
            self.pending_resume=self.record_params
            self._finish('interrupted','Device reset: boot_id changed; host run finalized. A new host run starts at the next orbital-daq/2 hello.')
        else:
            self._finish('interrupted','Boot identity changed; new hello and explicit recording start required')
        self.definition=None;self.state='WAITING_MANIFEST';self.opened_at=now
        self.last_packet=None;self.last_sample_received=None
        self.orientation.configure(None)

    def _run_time(self,timestamp):
        if self.source_origin is None:return 0.0
        return max(0.0,(timestamp-self.source_origin)/1_000_000)

    def _sd_status(self,now):
        status=self.definition.get('device_status',{}) if self.definition else {}
        bad=status.get('sd_ok') is False or (self.device_health is not None and self.device_health['sd_ok'] is False)
        if bad and not self.sd_alarm and self.recording:
            self.store.add_event(self.run_id,self._run_time(self.last_timestamp or 0),'device_fault',
                                 'Device reports sd_ok false: the microSD primary record is not being written')
        self.sd_alarm=bad

    def _health(self,packet,now):
        info=health_v2(packet,self.definition)
        self.device_health=info;self.device_health_at=now;self.last_packet=now
        if self.recording:
            self.store.write_record(self.run_id,'health.jsonl',{'receive_monotonic_s':now,**info})
        self._sd_status(now)

    def _device_event(self,packet,now):
        event=event_v2(packet,self.definition)
        self.device_events.append({**event,'receive_monotonic_s':now});self.last_packet=now
        if self.recording:
            code='device_fault' if event['name']=='SD_ERROR' else 'device_event'
            label='Device '+event['name']+' (arg '+str(event['arg'])+')'
            if event['name'] not in TIMELINE_EVENTS:label+=' [diagnostic]'
            self.store.add_event(self.run_id,self._run_time(event['timestamp_us']),code,label)

    def _crc_optional(self,packet):
        if packet.get('type')=='hello':return packet.get('protocol')==PROTOCOL_V1
        return self.definition is not None and self.definition['protocol']==PROTOCOL_V1

    def _reply(self,raw):
        """A command reply line: CRC-checked, then handed to the reply sinks only (never previewed, logged or
        recorded: a session download is hundreds of MB). Returns False if it is not a valid reply line."""
        try:
            payload,has_crc=split_crc(raw)
        except CrcError:
            return False
        if not has_crc:return False
        self.counters['command_replies']+=1
        if payload.startswith(MOTOR_TELEMETRY_PREFIX):self.motor_telemetry_at=self.clock()
        for sink in self.reply_sinks:
            try:sink(payload)
            except Exception as error:self._problem('Command reply handler error (ignored): '+str(error))
        return True

    def _line(self,raw):
        now=self.clock()
        if raw.startswith(REPLY_PREFIX) and self._reply(raw):
            self.last_packet=now if self.definition else self.last_packet
            return
        self.counters['lines_received']+=1
        try:
            payload,has_crc=split_crc(raw)
        except CrcError as error:
            self.counters['crc_rejects']+=1;self._problem(error)
            self.preview.append('[CRC REJECTED] '+_printable(raw));self.preview=self.preview[-12:]
            self._source_log({'receive_monotonic_s':now,'rejected':'crc','wire_escaped':_printable(raw)})
            return
        try:
            text=payload.decode('utf-8')
            wire=raw.decode('utf-8')
        except UnicodeDecodeError:
            self.counters['undecodable_lines']+=1
            self._problem('Undecodable (non UTF-8) serial line rejected; counted, not converted to text')
            self.preview.append('[UNDECODABLE] '+_printable(raw));self.preview=self.preview[-12:]
            self._source_log({'receive_monotonic_s':now,'rejected':'undecodable','hex':raw[:4096].hex()})
            return
        self.preview.append(wire[:500]);self.preview=self.preview[-12:]
        self._source_log({'receive_monotonic_s':now,'wire':wire})
        try:
            packet=json.loads(text)
            if not isinstance(packet,dict):raise ValueError('JSON object required')
            if not has_crc and not self._crc_optional(packet):
                self.counters['crc_rejects']+=1
                self._problem('orbital-daq/2 line without a CRC suffix rejected');return
            kind=packet.get('type')
            if kind=='hello':
                self._hello(packet,now);self.last_hello_line=raw;return
            if not self.definition:raise ValueError('Waiting for a compatible hello manifest; raw text is diagnostic only')
            if packet.get('boot_id')!=self.definition['boot_id']:
                self._boot_changed(now)
                raise ValueError('Boot identity changed; new hello required')
            v2=self.definition['protocol']==PROTOCOL_V2
            if kind=='heartbeat' and not v2:
                self.last_packet=now;return
            if kind=='health' and v2:
                self._health(packet,now);return
            if kind=='event' and v2:
                self._device_event(packet,now);return
            sequence,timestamp,values=validate_sample(packet,self.definition)
            if self.last_timestamp is not None and timestamp<self.last_timestamp:
                self._finish('interrupted','Source clock moved backwards; new hello and explicit recording start required')
                self.definition=None;self.state='WAITING_MANIFEST';self.opened_at=now
                self.last_packet=None;self.last_sample_received=None
                self.orientation.configure(None)
                raise ValueError('Source clock reset or out-of-order time; new hello required')
            if self.last_sequence is not None and (sequence<=self.last_sequence or (timestamp<=self.last_timestamp and not v2)):
                raise ValueError('Repeated or backward source sequence/time; no automatic clock repair')
            missing=sequence-self.last_sequence-1 if self.last_sequence is not None else 0
            if missing:
                self.counters['packet_gaps']+=missing;self.counters['gap_events']+=1
            self.counters['samples_received']+=1
            self.last_sequence=sequence;self.last_timestamp=timestamp;self.last_packet=now
            self.last_sample_received=now
            for key,value in values.items():
                self.values[key]=value;self.last_seen[key]=now
                times=self.rate_times.get(key)
                if times is None:times=self.rate_times[key]=deque(maxlen=4096)
                times.append(now)
            self.state='STREAMING'
            self.orientation.update(timestamp/1_000_000,values,received=now)
            if self.recording:
                if self.source_origin is None:
                    self.source_origin=timestamp
                    with self.store.lock:
                        self.store.runs[self.run_id]['source_time_origin_us']=timestamp
                t=(timestamp-self.source_origin)/1_000_000
                if t>self.planned_duration:
                    self._finish('complete','Configured capture duration reached; device stream remains connected')
                    return
                if missing:
                    self.store.add_event(self.run_id,t,'packet_gap',f'Serial packet sequence gap: {missing} missing')
                self.store.append_frame(self.run_id,sequence,t,values)
        except (ValueError,TypeError,KeyError) as error:
            self.counters['invalid_frames']+=1;self._problem(error)

    def _loop(self):
        try:
            while not self.stop_event.is_set():
                # Read what is waiting in one call (a card download arrives at megabytes per second), or block for
                # the first byte. A fixed 4 kB minimum made each short final reply wait out the whole port timeout.
                try:waiting=int(getattr(self.connection,'in_waiting',0) or 0)
                except (OSError,TypeError,ValueError):waiting=0
                chunk=self.connection.read(min(waiting,1<<20) if waiting>0 else 1)
                with self.lock:
                    if chunk:
                        if self.discard_until_newline:
                            _,delimiter,chunk=chunk.partition(b'\n')
                            if delimiter:self.discard_until_newline=False
                        data=self.buffer+chunk;start=0
                        while True:
                            # Index scan instead of repeated split: a 1 MB chunk holds hundreds of lines.
                            end=data.find(b'\n',start)
                            if end<0:break
                            line=data[start:end];start=end+1
                            if len(line)>self.settings.max_frame_bytes:
                                self.counters['invalid_frames']+=1;self.counters['oversize_lines']+=1
                                self._problem('Oversized serial frame rejected');continue
                            line=line.rstrip(b'\r')
                            if self.taps and not line.startswith(REPLY_PREFIX):self._feed_taps(line)
                            self._line(line)
                        self.buffer=data[start:]
                        if len(self.buffer)>self.settings.max_frame_bytes:
                            self.buffer=b'';self.discard_until_newline=True
                            self.counters['invalid_frames']+=1;self.counters['oversize_lines']+=1
                            self._problem('Oversized unterminated serial frame rejected; discarding through delimiter')
                    now=self.clock()
                    if not self.definition and now-self.opened_at>self.settings.manifest_timeout:
                        self._fail('No compatible firmware manifest received; port closed without sending commands')
                    elif self.last_packet is not None and now-self.last_packet>self.settings.heartbeat_timeout:
                        self.state='STALE';self._finish('disconnected','Serial heartbeat/data timed out; explicit recording restart required')
                    elif self.recording and self.definition:
                        rates=[channel['rate_hz'] for channel in self.definition['config']['channels'] if channel.get('provenance')!='ABSENT']
                        stream_timeout=max([self.settings.heartbeat_timeout]+[3/rate for rate in rates])
                        sample_age=now-(self.last_sample_received if self.last_sample_received is not None else self.record_started)
                        if sample_age>stream_timeout:
                            self.state='STALE'
                            self._finish('interrupted','Sensor samples stopped despite link heartbeat; explicit recording restart required')
        except Exception as error:
            with self.lock:
                if not self.stop_event.is_set():self._fail('Serial read/record failure: '+str(error))
        finally:
            if self.connection:
                try:self.connection.close()
                except OSError:pass

    def command(self,action,params=None):
        params=params or {}
        if action=='disconnect':
            self.close();return self.snapshot()
        with self.lock:
            if action=='connect':
                if self.thread and self.thread.is_alive():raise ValueError('Disconnect the active reader before opening another port')
                if params.get('confirm_safe_open') is not True:
                    raise ValueError('Explicit safe-open confirmation is required: isolate motion hardware; driver control lines may change on open')
                port=params.get('port')
                if port not in {p['device'] for p in self.port_provider()}:
                    raise ValueError('Choose a currently enumerated serial device; URL transports are not accepted by the UI')
                from portable_daq import projects
                if params.get('project','microgravity') not in projects():raise ValueError('Unknown experiment profile')
                self.project=params.get('project','microgravity');self.definition=None;self.last_packet=None
                self.last_sample_received=None
                self.last_sequence=None;self.last_timestamp=None;self.last_seen={};self.values={};self.preview=[];self.errors=[]
                self.counters=dict.fromkeys(COUNTER_KEYS,0);self.rate_times={};self.device_events.clear()
                self.device_health=None;self.device_health_at=None;self.pending_resume=None;self.sd_alarm=False
                self.source_origin=None;self.buffer=b'';self.session_bytes=0;self.last_hello_line=None
                self.discard_until_newline=False;self.orientation.configure(None)
                if self.preview_writer:self.preview_writer.close();self.preview_writer=None
                self.motor_telemetry_at=None
                self.session_id=uuid4().hex;self.connection=self.transport_factory(port,self.settings)
                self.port=port;self.state='WAITING_MANIFEST';self.opened_at=self.clock();self.stop_event.clear()
                self.thread=threading.Thread(target=self._loop,daemon=True);self.thread.start()
            elif action=='start_recording':
                if not self.definition or self.state not in {'WAITING_DATA','STREAMING'}:
                    raise ValueError('A valid firmware manifest and non-stale connection are required')
                if self.recording:raise ValueError('A serial capture is already active')
                params={'duration':params['duration']} if params.get('duration') is not None else {}
                self._start_recording(params)
            elif action=='stop_recording':self._finish('stopped','Operator stopped host capture; no device command sent')
            else:raise ValueError('Read-only acquisition supports connect/disconnect/start_recording/stop_recording only; no arm, motor or flash commands')
            return self.snapshot()

    def _measured_rate(self,key,now):
        times=self.rate_times.get(key)
        if not times or len(times)<2 or now-times[-1]>RATE_WINDOW_S:return None
        cutoff=now-RATE_WINDOW_S;first=None
        for index in range(len(times)-1,-1,-1):
            if times[index]<cutoff:break
            first=index
        if first is None or len(times)-first<2:return None
        span=times[-1]-times[first]
        return (len(times)-first-1)/span if span>0 else None

    def _alarms(self):
        alarms=[]
        status=self.definition.get('device_status',{}) if self.definition else {}
        if status.get('sd_ok') is False or (self.device_health and self.device_health['sd_ok'] is False):
            alarms.append('DEVICE SD NOT OK: the Teensy microSD primary record is not being written')
        if status.get('golden_ok') is False:
            alarms.append('GOLDEN-VECTOR SELF-TEST FAILED: firmware log encoding is not trusted')
        if self.run_id:
            storage=self.store.storage(self.run_id)
            if storage.get('overflow'):alarms.append(f"HOST WRITE OVERFLOW: {storage['overflow']} lines not written to the host files")
            if storage.get('error'):alarms.append('HOST WRITE FAILURE: '+storage['error'])
        return alarms

    def orientation_snapshot(self):
        """The orientation estimate (imu_orientation.OrientationTracker.snapshot) plus the link state. Does not
        take the acquisition lock, so a waiting browser stream never slows the reader."""
        return {'link_state':self.state,'port':self.port,**self.orientation.snapshot()}

    def snapshot(self):
        with self.lock:
            now=self.clock();channels=[]
            for channel in self.definition['config']['channels'] if self.definition else []:
                if channel.get('provenance')=='ABSENT':
                    channels.append({**channel,'state':'absent','age_s':None,'value':None,'display_value':None,
                                     'display_unit':channel['unit'],'value_kind':'absent','measured_rate_hz':None})
                    continue
                age=None if channel['id'] not in self.last_seen else now-self.last_seen[channel['id']]
                limit=max(self.settings.heartbeat_timeout,3/channel['rate_hz'])
                status='missing' if age is None else 'stale' if age>limit else 'valid'
                if self.state in {'DISCONNECTED','ERROR'}:status='disconnected'
                elif self.state=='STALE' and age is not None:status='stale'
                value=self.values.get(channel['id'])
                scale=channel.get('scale')
                if scale is not None and value is not None:
                    display,unit,kind=value*scale,channel['scaled_unit'],'scaled (nominal firmware scale, uncalibrated)'
                else:
                    display,unit,kind=value,channel['unit'],'raw' if 'scale' in channel else 'as declared by firmware'
                channels.append({**channel,'state':status,'age_s':age,'value':value,'display_value':display,
                                 'display_unit':unit,'value_kind':kind,'measured_rate_hz':self._measured_rate(channel['id'],now)})
            device=None
            if self.definition and self.definition['protocol']==PROTOCOL_V2:
                device={'status':dict(self.definition.get('device_status',{})),'health':copy.deepcopy(self.device_health),
                        'health_age_s':None if self.device_health_at is None else now-self.device_health_at,
                        'events':list(self.device_events)[-12:],'log_format':self.definition.get('log_format')}
            counters=dict(self.counters)
            counters['usb_dropped_lines']=self.device_health['usb_dropped_lines'] if self.device_health else None
            counters['device_drops']=self.device_health['drops'] if self.device_health else None
            return {'mode':'serial-read-only','state':self.state,'port':self.port,'manifest':copy.deepcopy(self.definition),
                'protocol':self.definition['protocol'] if self.definition else None,
                'channels':channels,'errors':self.errors[:],'raw_preview':self.preview[:],
                'invalid_frames':self.counters['invalid_frames'],'packet_gaps':self.counters['packet_gaps'],
                'counters':counters,'device':device,'alarms':self._alarms(),
                'storage':self.store.storage(self.run_id) if self.run_id else None,
                'run_id':self.run_id,'recording':self.recording,'pending_resume':self.pending_resume is not None,
                'provenance':self.definition['provenance'] if self.definition else 'UNKNOWN',
                'actuation_enabled':False,'hardware_verified':False,'control_lines':{'dtr':self.settings.dtr,'rts':self.settings.rts}}

    def close(self):
        self.stop_event.set()
        if self.connection:
            try:self.connection.close()
            except OSError:pass
        if self.thread and self.thread is not threading.current_thread():self.thread.join(timeout=3)
        with self.lock:
            self._finish('disconnected','Host serial connection closed; no device command sent')
            self.state='DISCONNECTED';self.connection=None
            if self.preview_writer:self.preview_writer.close();self.preview_writer=None
