"""FakeLogger: a pretend Teensy with logger firmware 0.4.1 (or 0.4.0), for tests and the rehearsal. SYNTHETIC.

It behaves like a pyserial port (read, write, in_waiting, close) and answers orbital-cmd/2 requests (or, with
protocol=proto.PROTOCOL_V1, orbital-cmd/1 ones exactly as firmware 0.4.0 did) the way cmd_link.cpp does, from a folder that stands in for the microSD card (card_root/ODL/S#####_xxxxxxxx/SEG####.odl
and card_root/DAQCONFIG.TXT). Requests are parsed with proto.parse_request (the Python twin of the firmware
parser) and DAQCONFIG.TXT is judged with tools.daqconfig.evaluate (the twin of daqconfig.cpp), so the replies
have the firmware's shape. It also streams the ordinary 50 Hz orbital-daq/2 lines (tools/orbital_v2_stream)
on the wall clock, with a hello that advertises the commands, so the 50 Hz lines visibly keep flowing during a
download. Faults can be injected: corrupt every Nth data line (its line CRC then fails on the PC), go silent
for one request, or run without a card. No physical port is opened.

With motor=tools.daqlink.motor_sim.MotorSim(...) it is a SYNTHETIC motor build (ORBITAL_MOTOR=1, firmware
0.5.0-motor): it also answers the motor ops (motor_proto.py) from the simulated core and rig, sends the 10 Hz
motor telemetry line, puts the simulated axial force and drill speed into the 50 Hz sample lines, and sends a
MOTOR_STATE event line (code 8) at every state change, as the firmware does.

A read runs as a job like on the Teensy: its data lines are made as the PC reads (at most OUT_AHEAD bytes
waiting, standing in for the USB buffers), so a cancel stops it and a second request meanwhile is answered
busy. Its done line carries the fake's own timing in the orbital-cmd/2 stats fields (file reads, encoding),
which says nothing about a real Teensy.
"""
import base64
import json
import os
import threading
import time
from pathlib import Path

from tools import daqconfig
from tools.orbital_v2_stream import V2Stream, encode_v2

from . import motor_proto, proto

def _selftest_checks():
    # cmdp::selfTest(): one check per vector plus the CRC check value and one base64 round trip.
    vectors = json.loads((Path(__file__).with_name('vectors.json')).read_text(encoding='utf-8'))['vectors']
    return len(vectors) + 2


HELLO_COMMANDS = {'protocol': proto.PROTOCOL, 'enabled': True, 'selftest': {'checks': _selftest_checks(), 'failed': 0}}
OUT_AHEAD = 65536       # bytes of a running read that may wait unread (Teensy USB buffers plus the PC driver queue)


class FakeLogger:
    def __init__(self, card_root, current_session=None, telemetry=True, corrupt_every=0, silent_ids=(),
                 build='default', trims=(45, None), commands_enabled=True, clock=time.monotonic,
                 protocol=proto.PROTOCOL, motor=None):
        self.card = Path(card_root) if card_root is not None else None
        self.current = current_session
        self.telemetry = telemetry
        self.corrupt_every = corrupt_every
        self.silent_ids = set(silent_ids)
        self.build = build
        self.trims = trims
        self.commands_enabled = commands_enabled
        self.clock = clock
        self.stream = V2Stream()
        self.out = bytearray()
        self.inbox = b''
        self.lock = threading.Lock()
        self.t0 = None
        self.emitted = 0
        self.data_lines = 0
        self.counters = {'cmd_ok': 0, 'cmd_rejected': 0, 'cmd_bytes': 0, 'cmd_pauses': 0, 'cmd_aborted': 0}
        self.requests = []
        self.run = {'name': None, 'offset': 0, 'crc': 0}
        self.closed = False
        self.protocol = protocol
        self.job = None                 # a running read: a generator of reply lines
        self.job_id = 0
        self.reads = []                 # (offset, length, chunk, budget) of every read request accepted
        self.motor = motor              # a motor_sim.MotorSim: this fake is then a motor build
        self.next_telemetry = 0
        self.motor_requests = []        # (id, op, error) of every motor request
        if motor is not None:
            motor.core.on_event = self._motor_event

    # -- pyserial-like transport -----------------------------------------------------------------------
    def factory(self, port, settings):
        return self

    @property
    def in_waiting(self):
        with self.lock:
            return len(self.out)

    def _hello(self):
        packet = self.stream.hello_packet()
        version = '0.4.1' if self.protocol == proto.PROTOCOL else '0.4.0'
        if self.motor is not None:
            version = '0.5.0-motor'
        packet['firmware'] = f'orbital-daq-logger/{version}-SYNTHETIC-FIXTURE'
        packet['imu_freq_fine'] = {'frame_imu': self.trims[0], 'drill_imu': self.trims[1]}
        packet['commands'] = dict(HELLO_COMMANDS, enabled=self.commands_enabled, protocol=self.protocol)
        if self.motor is not None:   # the motor build also runs the motor vectors at boot
            packet['commands']['selftest'] = {'checks': _selftest_checks() + len(motor_proto.load_vectors()),
                                              'failed': 0}
        return encode_v2(packet)

    def _health(self):
        packet = self.stream.health_packet()
        packet.update(self.counters)
        return encode_v2(packet)

    def _pump(self):
        """Telemetry due by the wall clock (called with the lock held)."""
        now = self.clock()
        if self.t0 is None:
            self.t0 = now
            self.out += self._hello()
            if self.telemetry:
                self.out += self._health()
        if self.motor is not None:
            self._pump_motor(now)
        if not self.telemetry:
            return
        due = int((now - self.t0) * self.stream.rate_hz)
        while self.emitted < due:
            self.out += self._sample()
            self.emitted += 1
            if self.emitted % 50 == 0:
                self.out += self._health()
            if self.emitted % 250 == 0:
                self.out += self._hello()

    def _sample(self):
        if self.motor is None:
            return self.stream.sample()
        packet = self.stream.sample_packet()
        values = packet['values']
        axial, period = self.motor.axial_counts(), self.motor.rpm_period_ticks()
        if 'axial_counts' in values:
            if axial is None:
                values.pop('axial_counts')
            else:
                values['axial_counts'] = axial
        if 'rpm_period_ticks' in values and period is not None:
            values['rpm_period_ticks'] = period
        return encode_v2(packet)

    def _motor_now(self, now):
        return self.stream.start_us + int((now - self.t0) * 1_000_000)

    def _pump_motor(self, now):
        """Advance the simulated motor to now and send the telemetry lines that are due (lock held)."""
        t = self._motor_now(now)
        self.motor.advance(t)
        if t >= self.next_telemetry:
            self.out += proto.encode_reply(self.motor.telemetry())
            self.next_telemetry = t + motor_proto.CONFIG['telemetry_us']

    def _motor_event(self, event):
        if event['kind'] == 'state':
            arg = (motor_proto.STATES.index(event['value']) | motor_proto.REASONS.index(event['reason']) << 8
                   | motor_proto.REASONS.index(event['end']) << 16 | int(event['homed']) << 24)
            self.out += self.stream.event(8, arg)

    def _handle_motor(self, line, rid):
        """A line the card parser called unknown_op: a motor op of a motor build, else unknown_op (lock held)."""
        result = motor_proto.parse_motor_request(line)
        self.motor_requests.append((result['id'], result['op'], result['error']))
        if result['error'] == 'unknown_op':
            self._error(rid, None, 'unknown_op')
            return
        if self.t0 is not None:
            self.motor.advance(self._motor_now(self.clock()))
        if result['error'] != 'none':
            reply = self.motor.error(result['id'], result['op'], result['error'], result['error'], result['arg'])
            self.counters['cmd_rejected'] += 1
        elif not self.commands_enabled:
            reply = self.motor.error(result['id'], result['op'], 'disabled', 'disabled')
            self.counters['cmd_rejected'] += 1
        else:
            reply = self.motor.handle(result)
            self.counters['cmd_ok'] += 1
        self.out += proto.encode_reply(reply)

    def _run_job(self):
        """More data lines of the running read, while fewer than OUT_AHEAD bytes wait (lock held)."""
        while self.job is not None and len(self.out) < OUT_AHEAD:
            try:
                self.out += next(self.job)
            except StopIteration:
                self.job = None

    def read(self, n=4096):
        with self.lock:
            self._pump()
            self._run_job()
            data = bytes(self.out[:n])
            del self.out[:n]
        if not data:
            time.sleep(0.003)
        return data

    def write(self, data):
        with self.lock:
            self._pump()
            self.inbox += bytes(data)
            while b'\n' in self.inbox:
                line, self.inbox = self.inbox.split(b'\n', 1)
                if line in (b'', b'\r'):
                    continue
                self._handle(line)
        return len(data)

    def close(self):
        self.closed = True

    # -- replies -------------------------------------------------------------------------------------------
    def _reply(self, rid, op, status, **fields):
        packet = {'type': 'reply', 'id': rid, 'op': op, 'status': status}
        packet.update(fields)
        self.out += proto.encode_reply(packet)

    def _error(self, rid, op, code, arg='', detail=None):
        fields = {'error': code, 'detail': detail or code}
        if arg:
            fields['arg'] = arg
        self._reply(rid, op or '?', 'error', **fields)
        self.counters['cmd_rejected'] += 1

    def _sessions(self):
        root = self.card / 'ODL'
        if not root.is_dir():
            return []
        return sorted(p for p in root.iterdir() if p.is_dir() and proto.SESSION.match(p.name))

    @staticmethod
    def _segments(folder):
        return sorted(p for p in folder.iterdir() if p.is_file() and proto.SEGMENT.match(p.name))

    def _handle(self, line):
        result = proto.parse_request(line)
        rid, op = result['id'], result['op']
        self.requests.append((rid, op, result['error']))
        if result['error'] == 'unknown_op' and self.motor is not None:
            self._handle_motor(line, rid)
            return
        if result['error'] != 'none':
            self._error(rid, op, result['error'], result['arg'])
            return
        if self.protocol == proto.PROTOCOL_V1 and self._refused_by_v1(rid, op, result):
            return
        if rid in self.silent_ids:
            self.silent_ids.discard(rid)
            return
        if not self.commands_enabled:
            self._error(rid, op, 'disabled')
            return
        args = result['args']
        if op == 'cancel':
            was = self.job_id if self.job is not None else 0
            self.job = None
            self._reply(rid, 'cancel', 'ok', cancelled=was)
            self.counters['cmd_ok'] += 1
            return
        if self.job is not None:
            self._error(rid, op, 'busy')
            return
        if self.card is None:
            self._error(rid, op, 'no_card')
            return
        getattr(self, '_op_' + op)(rid, args, result)

    def _refused_by_v1(self, rid, op, result):
        """What firmware 0.4.0 (orbital-cmd/1) answers to a request only orbital-cmd/2 allows: more than 8 fields
        is malformed (id 0), a knob is an unknown argument, a read over 256 kB is out of range."""
        args = result['args']
        knobs = [k for k in ('chunk', 'budget') if k in args]
        if 3 + len(args) > 8:
            self._error(0, None, 'malformed')
        elif knobs:
            self._error(rid, op, 'bad_arg', knobs[0])
        elif op == 'read' and args['length'] > proto.MAX_READ_V1:
            self._error(rid, op, 'bad_arg', 'length')
        else:
            return False
        return True

    def _op_sessions(self, rid, args, _):
        start = args.get('start', 0)
        folders = self._sessions()
        page = []
        for p in folders[start:start + 16]:
            segs = self._segments(p)
            page.append({'name': p.name, 'files': len(segs), 'bytes': sum(s.stat().st_size for s in segs),
                         'current': p.name == self.current})
        self._reply(rid, 'sessions', 'ok', current=self.current, start=start, sessions=page, total=len(folders),
                    more=len(folders) > start + len(page))
        self.counters['cmd_ok'] += 1

    def _op_files(self, rid, args, _):
        folder = self.card / 'ODL' / args['session']
        if not folder.is_dir():
            self._error(rid, 'files', 'not_found')
            return
        start = args.get('start', 0)
        segs = self._segments(folder)
        page = [{'name': s.name, 'bytes': s.stat().st_size} for s in segs[start:start + 48]]
        self._reply(rid, 'files', 'ok', session=args['session'], current=args['session'] == self.current, start=start,
                    files=page, total=len(segs), more=len(segs) > start + len(page))
        self.counters['cmd_ok'] += 1

    def _file(self, rid, op, args):
        if args['session'] == self.current:
            self._error(rid, op, 'current_session')
            return None
        path = self.card / 'ODL' / args['session'] / args['file']
        if not path.is_file():
            self._error(rid, op, 'not_found')
            return None
        return path

    def _op_read(self, rid, args, _):
        path = self._file(rid, 'read', args)
        if path is None:
            return
        size = path.stat().st_size
        offset, length = args['offset'], args['length']
        if offset > size:
            self._error(rid, 'read', 'bad_arg', 'offset', 'offset is past the end of the file')
            return
        name = args['session'] + '/' + args['file']
        if name != self.run['name']:
            self.run = {'name': name, 'offset': 0, 'crc': 0}
        chunk = args.get('chunk', proto.CHUNK)
        budget = args.get('budget', proto.BUDGET_US)
        self.reads.append((offset, length, args.get('chunk'), args.get('budget')))
        self.job_id = rid
        self.job = self._read_job(rid, path, size, offset, length, chunk, budget)
        self._run_job()

    def _read_job(self, rid, path, size, offset, length, chunk, budget):
        started = time.perf_counter()
        stats = dict.fromkeys(proto.DONE_STATS, 0)
        left = min(length, size - offset)
        pos, sent = offset, 0
        with open(path, 'rb') as f:
            f.seek(offset)
            while left:
                t0 = time.perf_counter()
                piece = f.read(min(chunk, left))
                t1 = time.perf_counter()
                if pos == self.run['offset']:
                    self.run['crc'] = proto.crc32(piece, self.run['crc'])
                    self.run['offset'] += len(piece)
                packet = {'type': 'reply', 'id': rid, 'op': 'read', 'status': 'data', 'offset': pos, 'len': len(piece),
                          'crc': format(proto.crc32(piece), '08x'), 'data': base64.b64encode(piece).decode('ascii')}
                line = proto.encode_reply(packet)
                stats['sd_us'] += int((t1 - t0) * 1e6)
                stats['sd_max_us'] = max(stats['sd_max_us'], int((t1 - t0) * 1e6))
                stats['enc_us'] += int((time.perf_counter() - t1) * 1e6)
                stats['lines'] += 1
                self.data_lines += 1
                if self.corrupt_every and self.data_lines % self.corrupt_every == 0:
                    line = line[:60] + (b'B' if line[60:61] != b'B' else b'C') + line[61:]   # line CRC now fails
                pos += len(piece)
                left -= len(piece)
                sent += len(piece)
                self.counters['cmd_bytes'] += len(piece)
                yield line
        eof = pos == size
        file_crc = format(self.run['crc'], '08x') if eof and self.run['offset'] == size else None
        fields = {'offset': pos, 'len': sent, 'size': size, 'eof': eof, 'file_crc': file_crc}
        if self.protocol == proto.PROTOCOL:
            stats.update(us=int((time.perf_counter() - started) * 1e6), chunk=chunk, budget_us=budget,
                         passes=stats['lines'])
            fields['stats'] = stats
        self.counters['cmd_ok'] += 1
        yield proto.encode_reply(dict({'type': 'reply', 'id': rid, 'op': 'read', 'status': 'done'}, **fields))

    def _op_crc(self, rid, args, _):
        path = self._file(rid, 'crc', args)
        if path is None:
            return
        self._reply(rid, 'crc', 'ok', session=args['session'], file=args['file'], size=path.stat().st_size,
                    crc=format(proto.crc32(path.read_bytes()), '08x'))
        self.counters['cmd_ok'] += 1

    def _op_put_config(self, rid, args, result):
        data = result['config']
        verdict = daqconfig.evaluate('PRESENT', data, self.build)
        accept = verdict['problem_count'] == 0
        old = None
        if accept:
            tmp = self.card / 'DAQCONFIG.TMP'
            tmp.write_bytes(data)
            target = self.card / daqconfig.FILE_NAME
            if target.exists():
                hist = self.card / 'CFGHIST'
                hist.mkdir(exist_ok=True)
                numbers = [int(p.name[10:14]) for p in hist.glob('DAQCONFIG_????.TXT') if p.name[10:14].isdigit()]
                old = '/CFGHIST/DAQCONFIG_%04d.TXT' % (max(numbers, default=0) + 1)
                os.replace(target, self.card / old.lstrip('/'))
            os.replace(tmp, target)
        load = verdict['load_tenths']
        self.out += proto.frame(json.dumps({
            'type': 'reply', 'id': rid, 'op': 'put_config', 'status': 'ok' if accept else 'refused',
            'written': accept, 'bytes': len(data), 'used_at_next_boot': accept and verdict['from_file'],
            'source': 'file' if verdict['from_file'] else 'default',
            'reason': '' if verdict['from_file'] else verdict['reason_text'],
            'problem_count': verdict['problem_count'],
            'problems': daqconfig.problem_lines(verdict['problems']),
            'bus_load_pct': [round(t / 10, 1) for t in load], 'old_file': old,
            'applies': 'at the next power-up'}, separators=(',', ':')))
        self.counters['cmd_ok' if accept else 'cmd_rejected'] += 1
