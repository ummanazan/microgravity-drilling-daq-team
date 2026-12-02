"""Permanent cross-package contracts (W5).

The firmware (W2), host live view (W3), calibration tools (W4) and the bring-up kit (W5) were built
in parallel; one mismatch already slipped through (health "segment":-1). These tests read the
firmware sources as text, produce every line and header the firmware can produce, and push them
through the host code that consumes them. No hardware, no serial port, nothing flashed.
"""
import json
import re
import sys
import tempfile
import threading
import time
import unittest
import zlib
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / 'tools'))

import daq_protocol as dp  # noqa: E402
from tools.bringup import bench_session, decode  # noqa: E402
from tools.daqcal import imu6  # noqa: E402
from tools import daqconfig  # noqa: E402
from tools.daqlog import codec, reader  # noqa: E402

FW = ROOT / 'firmware' / 'orbital_daq_logger'
BOOT = '0123456789abcdef0123456789abcdef'
U32, U64 = 2 ** 32 - 1, 2 ** 64 - 1
I32_MIN, I32_MAX = -2 ** 31, 2 ** 31 - 1


def fw(name):
    return (FW / name).read_text(encoding='utf-8')


def literals():
    text = fw('usb_protocol.h')
    found = dict(re.findall(r'constexpr char (\w+)\[\] = R"json\((.*?)\)json";', text, re.S))
    for name, value in re.findall(r'constexpr char (\w+)\[\] = "((?:[^"\\]|\\.)*)";', text):
        found[name] = value.encode().decode('unicode_escape')
    return found


def channel_table():
    text = fw('usb_protocol.h')
    rows = re.findall(r'\{"(\w+)", "([^"]+)", "(\w+)", (k\w+), (\d+), (true|false), "([^"]+)", "((?:\\.|[^"\\])*)"\}',
                      text)
    return [{'id': r[0], 'name': r[1], 'unit': r[2], 'device': int(r[4]), 'unsigned': r[5] == 'true',
             'scale': r[6], 'scaled_unit': r[7].encode().decode('unicode_escape')} for r in rows]


def config_values():
    """config.h: numeric constexpr values, and every string literal per const char * name."""
    text = fw('config.h')
    nums = {}
    for name, expr in re.findall(r'constexpr uint32_t (k\w+) = ([^;]+);', text):
        vals = [int(v) for v in re.findall(r'\b(\d+)\b', expr)] if '?' in expr else None
        if vals is not None:
            nums[name] = vals
        elif re.fullmatch(r'\d+', expr.strip()):
            nums[name] = [int(expr)]
    strs = {name: re.findall(r'"([^"]*)"', expr)
            for name, expr in re.findall(r'constexpr const char \*(k\w+) = ([^;]+);', text, re.S)}
    return nums, strs


def pins():
    return {k: int(v, 0) for k, v in re.findall(r'constexpr uint8_t (k\w+) = (0x[0-9A-Fa-f]+|\d+);', fw('pins.h'))}


def event_codes():
    body = re.search(r'enum EventCode : uint8_t \{(.*?)\};', fw('log_format.h'), re.S).group(1)
    return {name: int(v) for name, v in re.findall(r'(kEvent\w+) = (\d+)', body)}


def cfmt(fmt, *args):
    """C printf for the conversions the firmware uses, with the C type range of each argument
    (Teensy 4.1: unsigned and long are 32-bit, long long is 64-bit)."""
    it = iter(args)

    def rep(m):
        flags, length, kind = m.group(1), m.group(2) or '', m.group(3)
        if kind == '%':
            return '%'
        v = next(it)
        if kind == 's':
            assert isinstance(v, str), v
            return v
        assert isinstance(v, int), v
        if kind in 'uxX':
            hi = U64 if length == 'll' else U32
            assert 0 <= v <= hi, (m.group(0), v)
        else:
            lo, hi = (-2 ** 63, 2 ** 63 - 1) if length == 'll' else (I32_MIN, I32_MAX)
            assert lo <= v <= hi, (m.group(0), v)
        return ('%' + flags + (kind if kind in 'xX' else 'd')) % v

    out = re.sub(r'%(0?\d*)(ll|l)?([udxXs%])', rep, fmt)
    assert next(it, None) is None, 'too many arguments for ' + fmt
    return out


def frame_line(payload):
    body = payload.encode('utf-8')
    return body + cfmt(literals()['kCrcSuffixFormat'], zlib.crc32(body) & 0xFFFFFFFF).encode('ascii')


SPI_DRILL_BUILDS = ('synth', 'stall_synth', 'drill_spi')   # config.h kDrillSpiConfig
CONFIG_BUILD = {'default': 'default', 'drill_spi': 'drill_spi', 'synth': 'synth', 'stall_synth': 'synth'}


def source_rate(device, build='default'):
    """usb_link.cpp sourceRateHz() for one build variant without a DAQCONFIG.TXT on the card.

    Since firmware 0.3.0 it returns the device's effective rate (drv::g_dev[].rateHz), which without a
    valid card file is the build's built-in default layout (daqconfig.cpp, mirrored by
    tools/daqconfig DEFAULTS; tests/test_daqconfig.py checks the two tables are equal)."""
    body = re.search(r'uint32_t sourceRateHz\(.*?\n\}', fw('usb_link.cpp'), re.S).group(0)
    assert 'return drv::g_dev[c.device].rateHz;' in body and 'return 0;' in body
    if device >= len(daqconfig.ROLES):
        return 0
    return daqconfig.DEFAULTS[CONFIG_BUILD[build]][device][2]


def sensor_config_text(build='default'):
    """The hello's config, bus_map and detected text as usb_link.cpp appendSensorConfig() writes it,
    for a boot without a card file and without any sensor (default build) or the SYNTH build."""
    lit = literals()
    result = daqconfig.evaluate('NO_FILE', b'', CONFIG_BUILD[build])
    load = result['load_tenths']
    out = cfmt(lit['kConfigHeadFormat'], 'default') + cfmt(lit['kConfigReasonFormat'], result['reason_text'])
    out += lit['kConfigProblemsHead']
    out += cfmt(lit['kConfigTailFormat'], 0, load[0] // 10, load[0] % 10, load[1] // 10, load[1] % 10,
                load[2] // 10, load[2] % 10, daqconfig.selftest_check_count(), 0, 0, 1, 0, 0)
    out += lit['kBusMapHead']
    entries = []
    synth = build in ('synth', 'stall_synth')
    roles = daqconfig.synthetic_roles(result) if synth else None
    for r, name in enumerate(daqconfig.ROLES):
        bus, _address, rate = result['roles'][r][:3]
        if synth:
            status, note = 'SYNTHETIC', roles[r]['note']
            address = 'null' if roles[r]['address'] is None else '"0x%02X"' % roles[r]['address']
        else:
            status, _a, note = daqconfig.match_role(r, result['roles'][r], [])
            status = 'ABSENT' if status == 'SPI' else status      # the SPI probe finds nothing on a bare board
            address = 'null'
        entries.append(cfmt(lit['kBusMapEntryFormat'], name, daqconfig.BUSES[bus], address, rate, status)
                       + json.dumps(note) + lit['kBusMapEntryTail'])
    out += ','.join(entries) + lit['kDetectedHead']
    return out


def build_hello(provenance, chan_prov, session=1, sd_ok=True, golden_ok=True, build='default'):
    lit = literals()
    nums, strs = config_values()
    head = cfmt(lit['kHelloHeadFormat'], strs['kDeviceId'][0], BOOT, strs['kFirmwareName'][0],
                strs['kFirmwareVersion'][0], 1, session, 'true' if sd_ok else 'false',
                'true' if golden_ok else 'false', provenance)
    parts = []
    for c in channel_table():
        parts.append(cfmt(lit['kChannelFormat'], c['id'], c['name'], c['unit'], nums['kUsbRateHz'][0],
                          source_rate(c['device'], build), chan_prov(c), c['scale'], c['scaled_unit']))
    # Firmware 0.4.0: IMU clock trims (null on a bare board and in the SYNTH build) and the commands block.
    tail = (lit['kDetectedTail'] + cfmt(lit['kImuTrimFormat'], 'null', 'null')
            + cfmt(lit['kCommandsFormat'], 'true', command_selftest_checks(), 0) + lit['kHelloTail'])
    return frame_line(head + lit['kChannelSeparator'].join(parts) + lit['kChannelsEnd'] + sensor_config_text(build)
                      + tail)


def command_selftest_checks():
    """cmdp::selfTest(): one check per shared vector plus the CRC check value and one base64 round trip."""
    return len(json.loads((ROOT / 'tools' / 'daqlink' / 'vectors.json').read_text(encoding='utf-8'))['vectors']) + 2


def build_sample(sequence, timestamp, values):
    lit = literals()
    by_id = {c['id']: c for c in channel_table()}
    items = [cfmt(lit['kSampleUnsignedFormat'] if by_id[k]['unsigned'] else lit['kSampleSignedFormat'], k, v)
             for k, v in values.items()]
    return frame_line(cfmt(lit['kSampleHeadFormat'], BOOT, sequence, timestamp) + ','.join(items) + lit['kSampleTail'])


def build_health(segment=-1, big=False, sd_ok=False, polls_empty=(0, 0, 0, 0), samples_missed=(0, 0, 0, 0)):
    v = U32 if big else 0
    if big:
        polls_empty, samples_missed = (U32,) * 4, (U32,) * 4
    return frame_line(cfmt(literals()['kHealthFormat'], BOOT, U64 if big else 5, v, v, 65535 if big else 0, 0, 1,
                           'true' if sd_ok else 'false', v, v, v, segment, v, *polls_empty, *samples_missed,
                           v, v, U64 if big else 0, v, v))


def build_event(code, arg, ts=99):
    return frame_line(cfmt(literals()['kEventFormat'], BOOT, ts, code, arg))


def parse(line):
    payload, has_crc = dp.split_crc(line.rstrip(b'\n'))
    assert has_crc
    return json.loads(payload)


class UsbLinesAcceptedByHost(unittest.TestCase):
    """Every orbital-daq/2 line the firmware literals can produce is accepted by daq_protocol."""

    def all_present(self, c):
        return 'REAL'

    def test_hello_boundaries_are_accepted(self):
        cases = [
            ('LIVE', lambda c: 'REAL', dict(session=0, sd_ok=False, golden_ok=True)),           # no card: S00000
            ('LIVE', lambda c: 'ABSENT', dict(session=99999)),                                    # bare Teensy
            ('LIVE', lambda c: 'REAL' if c['device'] == 0 else 'ABSENT', dict(session=3)),        # stage B
            ('LIVE', lambda c: 'REAL' if c['device'] != 1 else 'ABSENT', dict(session=5)),        # frame IMU only fallback
            ('LIVE', lambda c: 'REAL', dict(session=4, build='drill_spi')),                       # after soldering
            ('SYNTHETIC', lambda c: 'SYNTHETIC', dict(session=1, golden_ok=False, build='synth')),  # SYNTH build
        ]
        for provenance, chan, kw in cases:
            with self.subTest(provenance=provenance, **kw):
                line = build_hello(provenance, chan, **kw)
                packet = parse(line)
                d = dp.manifest_v2(packet, 'microgravity')
                self.assertEqual(d['device_status']['session'], 'S%05d' % kw['session'])
                self.assertEqual(d['device_status']['sd_ok'], kw.get('sd_ok', True))
                self.assertEqual(d['device_status']['golden_ok'], kw.get('golden_ok', True))
                self.assertEqual(len(d['config']['channels']), len(channel_table()))
                if provenance == 'SYNTHETIC':
                    self.assertEqual(d['provenance'], 'SYNTHETIC')
                drill = next(c for c in d['config']['channels'] if c['id'] == 'drill_ax')
                self.assertEqual(drill['source_rate_hz'], 1666 if kw.get('build') in SPI_DRILL_BUILDS else 833)
                sensors = d['sensor_config']
                self.assertEqual((sensors['source'], sensors['problems'], sensors['detected']), ('default', [], []))
                self.assertEqual(sensors['bus_map']['drill_imu']['bus'],
                                 'spi' if kw.get('build') in SPI_DRILL_BUILDS else 'wire1')

    def definition(self, chan=lambda c: 'REAL' if c['device'] in (0, 2) else 'ABSENT'):
        return dp.manifest_v2(parse(build_hello('LIVE', chan)), 'microgravity')

    def test_sample_boundaries_are_accepted_and_absent_channels_rejected(self):
        d = self.definition()
        present = {'frame_ax': -32768, 'frame_ay': 32767, 'frame_az': 8197, 'frame_gx': I32_MIN, 'frame_gy': I32_MAX,
                   'frame_gz': 0, 'axial_counts': -8388608}
        for seq, ts in ((0, 0), (U64, U64), (1, 123456789012)):
            with self.subTest(sequence=seq):
                self.assertEqual(dp.sample(parse(build_sample(seq, ts, present)), d), (seq, ts, present))
        empty = parse(build_sample(5, 6, {}))                      # never sent (sendSample returns early), but legal
        self.assertEqual(dp.sample(empty, d)[2], {})
        with self.assertRaises(ValueError):                         # ABSENT channels must be omitted
            dp.sample(parse(build_sample(7, 8, {'torque_counts': 1})), d)
        d_all = self.definition(lambda c: 'REAL')
        unsigned = {'power_reg20': U32, 'power_reg21': 0, 'rpm_period_ticks': U32}
        self.assertEqual(dp.sample(parse(build_sample(9, 10, unsigned)), d_all)[2], unsigned)
        with self.assertRaises(AssertionError):                     # out of the C type: the firmware cannot send it
            build_sample(1, 1, {'power_reg20': U32 + 1})

    def test_health_boundaries_are_accepted(self):
        d = self.definition()
        h = dp.health_v2(parse(build_health(segment=-1)), d)       # no SD segment open
        self.assertEqual((h['segment'], h['sd_ok']), (-1, False))
        h = dp.health_v2(parse(build_health(segment=I32_MAX, big=True, sd_ok=True)), d)
        self.assertEqual((h['ring_high_water'], h['usb_dropped_lines'], h['sd_errors'], h['segment']),
                         (U32, U32, U32, I32_MAX))
        self.assertEqual(h['i2c_errors'], [65535, 0, 1])
        self.assertEqual((h['polls_empty'], h['samples_missed']), ([U32] * 4, [U32] * 4))
        with self.assertRaises(AssertionError):                     # %ld cannot carry anything below int32
            build_health(segment=I32_MIN - 1)

    def test_polling_counters_reach_the_host_and_the_listen_check(self):
        """Firmware health literal -> daq_protocol.health_v2 -> tools/bringup listen polling check."""
        from tools.bringup import live
        from tools.bringup.report import StageResult
        d = self.definition(lambda c: 'REAL' if c['device'] in (0, 1, 2, 3) else 'ABSENT')
        clean = dp.health_v2(parse(build_health(segment=0, sd_ok=True, polls_empty=(1400, 2800, 900, 905))), d)
        self.assertEqual((clean['polls_empty'], clean['samples_missed']), ([1400, 2800, 900, 905], [0, 0, 0, 0]))
        lossy = dp.health_v2(parse(build_health(segment=0, sd_ok=True, polls_empty=(2800, 5600, 1800, 1810),
                                                samples_missed=(0, 3, 0, 0))), d)
        prov = {'frame_imu': 'REAL', 'drill_imu': 'REAL', 'axial_adc': 'REAL', 'torque_adc': 'REAL'}
        res = StageResult('listen', 't', 't')
        live.polling_checks(res, [clean, lossy], prov)
        checks = {c.name: c for c in res.checks}
        self.assertEqual(checks['Missed samples'].status, 'WARN')
        self.assertIn('drill IMU 3', checks['Missed samples'].detail)
        self.assertEqual(res.facts['polling']['drill_imu']['samples_missed_while_listening'], 3)
        res = StageResult('listen', 't', 't')
        live.polling_checks(res, [clean], prov)
        self.assertEqual({c.name: c.status for c in res.checks}['Missed samples'], 'PASS')
        old = {k: v for k, v in clean.items() if k not in ('polls_empty', 'samples_missed')}   # firmware 0.1.0
        res = StageResult('listen', 't', 't')
        live.polling_checks(res, [old], prov)
        self.assertEqual(res.checks, [])
        packet = parse(build_health(segment=0))
        packet['samples_missed'] = [0, 0, 0]
        with self.assertRaises(ValueError):
            dp.health_v2(packet, d)

    def test_every_event_code_is_accepted_with_its_name(self):
        d = self.definition()
        codes = event_codes()
        self.assertEqual(len(codes), 12)   # 8 to 12: motor builds only
        for name, code in codes.items():
            for arg in (0, U32):
                with self.subTest(event=name, arg=arg):
                    e = dp.event_v2(parse(build_event(code, arg, ts=U64)), d)
                    self.assertEqual((e['code'], e['arg'], e['timestamp_us']), (code, arg, U64))
                    self.assertEqual(e['name'], codec.EVENT_NAMES[code])
                    self.assertEqual(dp.EVENT_CODES[code], codec.EVENT_NAMES[code])

    def test_crc_suffix_zero_padding_and_tampering(self):
        arg = next(a for a in range(1000) if zlib.crc32(cfmt(literals()['kEventFormat'], BOOT, 1, 2, a).encode()) >> 28 == 0)
        line = build_event(2, arg, ts=1)
        self.assertRegex(line, rb'\*0[0-9a-f]{7}\n$')              # %08lx keeps the leading zero
        self.assertEqual(parse(line)['arg'], arg)
        body, crc = line.rstrip(b'\n').rsplit(b'*', 1)
        tampered = body + b'*' + (b'0' if crc[:1] != b'0' else b'1') + crc[1:]
        with self.assertRaises(dp.CrcError):
            dp.split_crc(tampered)
        with self.assertRaises(dp.CrcError):
            dp.split_crc(body.replace(b'"code":2', b'"code":3') + b'*' + crc)
        upper = build_event(2, next(a for a in range(1000) if re.search(
            '[a-f]', format(zlib.crc32(cfmt(literals()['kEventFormat'], BOOT, 1, 2, a).encode()), '08x'))), ts=1)
        with self.assertRaises(dp.CrcError):
            dp.split_crc(upper.rstrip(b'\n')[:-8] + upper.rstrip(b'\n')[-8:].upper())

    def test_boot_id_and_session_folder_formats_match_the_host(self):
        ino = fw('orbital_daq_logger.ino')
        self.assertIn('kHex[] = "0123456789abcdef"', ino)            # lowercase, as BOOT_ID_V2 requires
        writer = fw('sd_writer.cpp')
        folder = re.search(r'"/ODL/(S%05lu_%\.8s)"', writer).group(1)
        name = cfmt(folder.replace('%.8s', '%s'), 7, BOOT[:8])
        self.assertRegex(name, reader.SESSION_DIR_RE)
        seg = re.search(r'"%s/(SEG%04lu\.odl)"', writer).group(1)
        self.assertRegex(cfmt(seg, 12), reader.SEGMENT_RE)

    def test_firmware_shaped_stream_through_serial_acquisition(self):
        from daq_settings import Settings
        from portable_daq import RunStore
        from serial_acquisition import SerialAcquisition
        lines = [build_hello('LIVE', lambda c: 'REAL' if c['device'] in (0, 2) else 'ABSENT', session=0, sd_ok=False)]
        n = 40
        for k in range(n):
            lines.append(build_sample(k, 1_000_000 + 20_000 * k, {'frame_ax': k, 'frame_ay': -k, 'frame_az': 8197,
                                                                    'frame_gx': 1, 'frame_gy': 2, 'frame_gz': 3,
                                                                    'axial_counts': -48000 + k}))
            if k == 10:
                lines.append(build_health(segment=-1))
            if k == 20:
                lines += [build_event(code, 1, ts=1_000_000 + 20_000 * k) for code in event_codes().values()]
        lines.append(build_health(segment=0, sd_ok=True))

        class Conn:
            def __init__(self):
                self.data = b''.join(lines)
                self.closed = False

            def read(self, n):
                if not self.data:
                    time.sleep(0.01)
                    return b''
                out, self.data = self.data[:300], self.data[300:]
                return out

            def close(self):
                self.closed = True

        with tempfile.TemporaryDirectory() as tmp:
            store = RunStore(Path(tmp))
            acq = SerialAcquisition(store, Settings(heartbeat_timeout=5.0),
                                    port_provider=lambda: [{'device': 'FAKE', 'description': 'test', 'vid': None,
                                                            'pid': None}],
                                    transport_factory=lambda port, settings: Conn())
            try:
                acq.command('connect', {'port': 'FAKE', 'confirm_safe_open': True})
                deadline = time.monotonic() + 10
                while acq.snapshot()['counters']['samples_received'] < n or \
                        (acq.snapshot()['device'] or {}).get('health', {}) is None or \
                        ((acq.snapshot()['device'] or {}).get('health') or {}).get('segment') != 0:
                    self.assertLess(time.monotonic(), deadline, acq.snapshot()['errors'])
                    time.sleep(0.02)
                snap = acq.snapshot()
            finally:
                acq.close()
                store.close()
        c = snap['counters']
        self.assertEqual((c['samples_received'], c['invalid_frames'], c['crc_rejects'], c['packet_gaps']), (n, 0, 0, 0),
                         snap['errors'])
        self.assertEqual([e['name'] for e in snap['device']['events']], list(codec.EVENT_NAMES.values()))
        self.assertEqual(snap['device']['status']['session'], 'S00000')


# ---------------------------------------------------------------------------
# Segment header JSON: what the firmware writes versus what the tools read

class Node:
    def __init__(self):
        self.types = set()
        self.children = {}


def _resolve_raw(expr):
    _, strs = config_values()
    vals = re.findall(r'"([^"]*)"', expr)
    for name in re.findall(r'cfg::(k\w+)', expr):
        vals += strs[name]
    return vals


def _walk(body, root, sources, raw_values):
    token = re.compile(r'j\.(beginObject|endObject|beginArray|endArray)\(\)'
                       r'|j\.key\(("(\w+)"|d\.name|dcfg::roleName\(dev\))\)'
                       r'|j\.(kv|kvRaw|kvU|kvI|kvB|kvNull|kvHex)\(("(\w+)"|[^,)]+)(?:,\s*((?:"[^"]*"|[^;"])*))?\);'
                       r'|write(Imu|Adc)Source\(j, drv::(k\w+)|(writePowerSource)\(j\)|(rateJson)\(j, ')
    kinds = {'kv': 'str', 'kvHex': 'str', 'kvU': 'int', 'kvI': 'int', 'kvB': 'bool', 'kvNull': 'null',
             'kvRaw': 'number'}
    stack = [root]
    pending = None
    for m in token.finditer(body):
        op, _k, key, leaf, _a, leaf_key, rest, kind, dev, power, rate = m.groups()
        if rate:
            # rateJson(j, hz): the configured rate as a number, or null for a sensor switched off.
            stack[-1].children.setdefault('rate_hz', Node()).types.update({'number', 'null'})
            continue
        if op in ('beginObject', 'beginArray'):
            if pending is None and op == 'beginObject' and len(stack) == 1 and not root.types:
                root.types.add('object')
                continue
            node = stack[-1].children.setdefault(pending, Node())
            node.types.add('object' if op == 'beginObject' else 'array')
            stack.append(node)
            pending = None
        elif op in ('endObject', 'endArray'):
            stack.pop()
        elif _k is not None:
            # d.name: one sensor source (spliced in below); roleName(dev): any role name (bus_map).
            pending = key or ('*' if 'roleName' in _k else '<SRC>')
        elif leaf:
            name = leaf_key or '*'
            stack[-1].children.setdefault(name, Node()).types.add(kinds[leaf])
            if leaf == 'kvRaw':
                raw_values.setdefault(name, set()).update(_resolve_raw(rest))
        elif dev or power:
            src = sources[dev] if dev else sources['power']
            name = {'kAxial': 'axial_adc', 'kTorque': 'torque_adc', 'kDrill': 'drill_imu',
                    'kFrame': 'frame_imu'}.get(dev, 'power')
            node = stack[-1].children.setdefault(name, Node())
            node.types |= src.types
            for k, v in src.children.items():
                tgt = node.children.setdefault(k, Node())
                tgt.types |= v.types
                tgt.children.update(v.children)
    return root


def firmware_header_tree():
    text = fw('sd_writer.cpp')

    def body(sig):
        start = text.index(sig)
        i = text.index('{', start)
        depth = 0
        for k in range(i, len(text)):
            depth += {'{': 1, '}': -1}.get(text[k], 0)
            if depth == 0:
                return text[i:k + 1]

    raw = {}
    subs = {}
    for fn, keys in (('void writeImuSource(', ('kFrame', 'kDrill')), ('void writeAdcSource(', ('kAxial', 'kTorque')),
                     ('void writePowerSource(', ('power',))):
        holder = Node()
        holder.types.add('object')
        tree = _walk(body(fn), holder, {}, raw)
        src = tree.children.get('<SRC>') or tree.children['power']
        for k in keys:
            subs[k] = src
    header = body('uint32_t buildHeader(').replace('writeConfig(j);', body('void writeConfig(JsonWriter &j)'))
    root = _walk(header, Node(), subs, raw)
    return root, raw


# Keys the host tools read, with the JSON types each accepts. 'number' accepts int too.
NUM = {'int', 'number'}
TOOL_READS = {
    (): {'format_version': {'int'}, 'first_block_seq': {'int'}, 'segment_index': {'int'}, 'session_id': {'str'},
         'ring_bytes': {'int'}, 'provenance': {'str'}, 'sources': {'object'}, 'firmware': {'object'},
         'golden': {'object'}},
    ('firmware',): {'name': {'str'}, 'version': {'str'}, 'build': {'str'}},
    ('golden',): {'ok': {'bool'}, 'crc': {'str'}},
    ('sources', 'frame_imu'): {'provenance': {'str'}, 'rate_hz': NUM | {'null'}, 'accel_range_g': {'int'},
                               'gyro_range_dps': {'int'}, 'accel_mg_per_lsb': NUM, 'gyro_mdps_per_lsb': NUM,
                               'part': {'str'}, 'bus': {'str'}, 'address': {'str', 'null'}, 'status': {'str'},
                               'identity': {'object'}, 'config_readback': {'object'}, 'note': {'str'}},
    ('sources', 'axial_adc'): {'provenance': {'str'}, 'rate_hz': NUM | {'null'}, 'gain': {'int'}, 'part': {'str'},
                               'bus': {'str'}, 'address': {'str', 'null'}, 'status': {'str'}, 'identity': {'object'},
                               'config_readback': {'object'}, 'ldo_v': NUM, 'counts_full_scale': {'int'}},
    ('sources', 'power'): {'provenance': {'str'}, 'rate_hz': NUM | {'null'}, 'scale': {'object'}, 'part': {'str'},
                           'bus': {'str'}, 'address': {'str', 'null'}, 'status': {'str'},
                           'config_readback': {'object'}},
    ('sources', 'power', 'scale'): {'vrms_v_per_lsb': NUM | {'null'}, 'irms_a_per_lsb': NUM | {'null'},
                                    'pactive_w_per_lsb': NUM | {'null'}},
    ('sources', 'rpm'): {'provenance': {'str'}, 'rate_hz': NUM | {'null'}, 'tick_hz': NUM,
                         'pulses_per_rev': NUM | {'null'}, 'pin': {'int'}},
    ('sources', 'event'): {'provenance': {'str'}, 'rate_hz': NUM | {'null'}},
    ('sources', 'health'): {'provenance': {'str'}, 'rate_hz': NUM},
    ('sources', 'drop'): {'provenance': {'str'}, 'rate_hz': NUM | {'null'}},
}
TOOL_READS[('sources', 'drill_imu')] = TOOL_READS[('sources', 'frame_imu')]
TOOL_READS[('sources', 'torque_adc')] = TOOL_READS[('sources', 'axial_adc')]
HEADER_RECEIVERS = r'(?<![\w.])(?:header|h|self\.header|peek\.header|col\.header|collector\.header|self\.header0|header0)'
SOURCE_RECEIVERS = r'(?<![\w])(?:decl|self\.decl|rpm_decl|decls\[[^\]]+\])'


def node_at(root, path):
    node = root
    for p in path:
        node = node.children[p]
    return node


class HeaderKeysMatchTools(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tree, cls.raw = firmware_header_tree()

    def test_every_key_the_tools_read_is_written_with_a_compatible_type(self):
        self.assertEqual(sorted(self.tree.children['sources'].children),
                         sorted(codec.TYPE_BY_NAME))                  # every record type is declared
        for path, keys in TOOL_READS.items():
            node = node_at(self.tree, path)
            for key, accepted in keys.items():
                with self.subTest(path='.'.join(path + (key,))):
                    self.assertIn(key, node.children, 'the firmware header does not write this key')
                    got = node.children[key].types
                    self.assertTrue(got <= accepted, f'firmware writes {got}, tools accept {accepted}')

    def test_scanned_tool_reads_exist_in_the_firmware_header(self):
        top = set(self.tree.children)
        source_keys = set()
        for src in self.tree.children['sources'].children.values():
            source_keys |= set(src.children)
        files = [ROOT / 'tools' / 'daqlog' / 'logcheck.py'] + sorted((ROOT / 'tools' / 'daqcal').glob('*.py')) + \
            sorted((ROOT / 'tools' / 'bringup').glob('*.py'))
        optional_top = {'generator'}      # written by the SYNTH build only; tools treat it as optional
        seen = set()
        for f in files:
            if f.name == 'bench_session.py':
                continue
            text = f.read_text(encoding='utf-8')
            for key in re.findall(HEADER_RECEIVERS + r"\.get\('(\w+)'", text):
                seen.add(key)
                self.assertIn(key, top | optional_top, f'{f.name} reads header key {key!r}')
            for key in re.findall(SOURCE_RECEIVERS + r"\.get\('(\w+)'", text):
                seen.add(key)
                self.assertIn(key, source_keys, f'{f.name} reads source key {key!r}')
            for group in re.findall(r"decl\.get\(k\) for k in \(([^)]*)\)", text):
                for key in re.findall(r"'(\w+)'", group):
                    self.assertIn(key, source_keys, f'{f.name} reads source key {key!r}')
        self.assertTrue({'rate_hz', 'provenance', 'tick_hz', 'accel_range_g', 'sources'} <= seen)

    def test_raw_number_literals_parse_and_agree_with_the_calibration_tables(self):
        for key, values in self.raw.items():
            for v in values:
                self.assertIsInstance(json.loads(v), (int, float), (key, v))
        nums, strs = config_values()
        # Sensor rates are runtime values since firmware 0.3.0 (rateJson from the effective layout); only
        # the health rate is a literal. The default rates are checked in tests/test_daqconfig.py.
        self.assertEqual({float(v) for v in self.raw['rate_hz']}, {1.0})
        self.assertIn('snprintf(t, sizeof(t), "%u.0", static_cast<unsigned>(hz));', fw('sd_writer.cpp'))
        self.assertEqual(float(strs['kFrameRateJson'][0]), nums['kFrameHz'][0])
        self.assertEqual(sorted(float(v) for v in strs['kDrillRateJson']), sorted(float(v) for v in nums['kDrillHz']))
        frame_mg, drill_mg = float(strs['kFrameAccelMgPerLsb'][0]), float(strs['kDrillAccelMgPerLsb'][0])
        mdps = float(strs['kGyroMdpsPerLsb'][0])
        imu6.nominal_scales(4, 500, frame_mg, mdps)                  # raises if the tools disagree
        imu6.nominal_scales(16, 500, drill_mg, mdps)
        self.assertEqual((decode.ACCEL_MG_PER_LSB[4], decode.ACCEL_MG_PER_LSB[16]), (frame_mg, drill_mg))
        self.assertEqual(decode.GYRO_MDPS_PER_LSB[500], mdps)
        sd = fw('sd_writer.cpp')
        self.assertIn('j.kvU("accel_range_g", frame ? 4 : 16)', sd)
        self.assertIn('j.kvU("gyro_range_dps", 500)', sd)
        self.assertIn('j.kvU("gain", 128)', sd)
        self.assertIn('j.kvU("tick_hz", cfg::kSynthetic ? 150000000UL : inputs::rpmTickHz())', sd)

    def test_config_register_values_decode_to_the_declared_rates_and_ranges(self):
        text = fw('config.h')

        def reg(name):
            return [int(v, 16) for v in re.findall(r'0x[0-9A-Fa-f]+', re.search(name + r' = ([^;]+);', text).group(1))]

        frame = decode.decode_ism330dhcx({'CTRL1_XL': hex(reg('kFrameCtrl1Xl')[0]),
                                          'CTRL2_G': hex(reg('kFrameCtrl2G')[0])})[0]
        self.assertEqual(frame, {'accel_odr_hz': 416.0, 'accel_range_g': 4, 'gyro_odr_hz': 416.0, 'gyro_range_dps': 500})
        spi, i2c = reg('kDrillCtrl1Xl')            # kDrillSpiConfig ? 1666 Hz : 833 Hz
        g_spi, g_i2c = reg('kDrillCtrl2G')
        self.assertEqual(decode.decode_ism330dhcx({'CTRL1_XL': hex(spi), 'CTRL2_G': hex(g_spi)})[0],
                         {'accel_odr_hz': 1666.0, 'accel_range_g': 16, 'gyro_odr_hz': 1666.0, 'gyro_range_dps': 500})
        self.assertEqual(decode.decode_ism330dhcx({'CTRL1_XL': hex(i2c), 'CTRL2_G': hex(g_i2c)})[0],
                         {'accel_odr_hz': 833.0, 'accel_range_g': 16, 'gyro_odr_hz': 833.0, 'gyro_range_dps': 500})
        self.assertEqual(decode.EXPECTED['drill_imu']['rate_hz'], 833.0)
        self.assertEqual(decode.EXPECTED['drill_imu_spi']['rate_hz'], 1666.0)
        adc = decode.decode_nau7802({'CTRL1': hex(reg('kAdcCtrl1')[0]), 'CTRL2': hex(reg('kAdcCtrl2')[0])})[0]
        self.assertEqual(adc, {'gain': 128, 'ldo_v': 3.0, 'rate_sps': 320.0})
        self.assertIn('j.kvRaw("ldo_v", "3.0")', fw('sd_writer.cpp'))
        self.assertEqual(int(re.search(r'kImuWhoAmI = (0x\w+)', text).group(1), 16), decode.ISM330DHCX_WHO_AM_I)

    def test_bench_session_header_has_the_firmware_shape(self):
        """tools/bringup tests run on bench sessions, so those must look exactly like firmware output."""
        devices = {n: {} for n in ('frame_imu', 'drill_imu', 'axial_adc', 'torque_adc', 'power')}
        header = bench_session.firmware_header(bytes(16), 1, 0, 0, 0, devices)
        drivers = fw('drivers.cpp')

        def names(sig):
            return set(re.findall(r'addReadback\(d, "(\w+)"', re.search(re.escape(sig) + r'.*?\n\}', drivers, re.S).group(0)))

        imu, nau = names('Status initImu('), names('Status initNau(')
        synth = names('void beginSynthetic(')
        acs = re.findall(r'"(EEPROM_\w+)"', re.search(r'kNames\[5\] = \{([^}]*)\}', drivers).group(1))
        # the registers the bring-up stages decode are read back in the real and the synthetic builds
        self.assertTrue({'CTRL1_XL', 'CTRL2_G'} <= imu & synth)
        self.assertTrue({'CTRL1', 'CTRL2'} <= nau & synth)
        conditional = {'cs_pin', 'spi_hz', 'spi_mode', 'readback_note', 'note', 'generator', 'first_failed', 'reason'}

        def compare(node, value, path):
            if '*' in node.children or not isinstance(value, dict) or not node.children:
                return
            self.assertEqual(set(value) - set(node.children), set(), path + ': keys the firmware never writes')
            self.assertEqual(set(node.children) - set(value) - conditional, set(), path + ': firmware keys missing')
            for k, v in value.items():
                compare(node.children[k], v, path + '.' + k)

        compare(self.tree, header, 'header')
        src = header['sources']
        self.assertEqual(set(src['frame_imu']['config_readback']), imu)
        self.assertEqual(set(src['axial_adc']['config_readback']), synth - imu)
        self.assertEqual(sorted(src['power']['config_readback']), sorted(acs))
        self.assertTrue(all(d.get('provenance') in ('SYNTHETIC', 'ABSENT') for d in src.values()))


# ---------------------------------------------------------------------------
# Channels and pins

class ChannelsAndPins(unittest.TestCase):
    def test_firmware_channels_match_the_project_device_channels(self):
        project = json.loads((ROOT / 'projects' / 'microgravity.json').read_text(encoding='utf-8'))
        dev = {c['id']: c for c in project['device_channels']}
        chans = channel_table()
        self.assertEqual([c['id'] for c in chans], list(dev))
        for c in chans:
            with self.subTest(channel=c['id']):
                self.assertEqual(c['unit'], dev[c['id']]['unit'])
                declared = dev[c['id']].get('source_rate_hz')
                if declared is not None:
                    self.assertEqual(declared, source_rate(c['device']))
        devices = {d for d, ids in decode.DEVICE_CHANNELS.items() for _ in ids}
        self.assertEqual(sorted(i for ids in decode.DEVICE_CHANNELS.values() for i in ids), sorted(dev))
        self.assertEqual(devices, {'frame_imu', 'drill_imu', 'axial_adc', 'torque_adc', 'power', 'rpm'})

    def test_synthetic_usb_fixture_declares_the_firmware_channels(self):
        from orbital_v2_stream import CHANNELS, V2Stream
        fixture = {c[0]: c for c in CHANNELS}
        for c in channel_table():
            with self.subTest(channel=c['id']):
                cid, _name, unit, rate, scale, scaled_unit = fixture[c['id']]
                self.assertEqual(unit, c['unit'])
                self.assertEqual(rate, source_rate(c['device']))
                self.assertEqual(scale, json.loads(c['scale']))
                self.assertEqual(scaled_unit, json.loads(c['scaled_unit']))
        self.assertEqual(V2Stream().hello_packet()['provenance'], 'SYNTHETIC')

    def test_pins_match_the_bench_profile(self):
        p = pins()
        profile = json.loads((ROOT / 'hardware' / 'teensy41_bench_profile.json').read_text(encoding='utf-8'))
        sensors = {s['id']: s for s in profile['sensors']}
        for s in sensors.values():                                  # no data-ready wires in the no-solder build
            self.assertFalse({'int_pin', 'drdy_pin'} & set(s), s['id'])
        self.assertEqual(sensors['drill_imu']['after_soldering']['cs_pin'], p['kDrillCs'])
        self.assertEqual((sensors['rpm']['pin'], sensors['hall']['pin']), (p['kRpm'], p['kHall']))
        self.assertEqual(int(sensors['frame_imu']['address'], 16), p['kImuAddrDefault'])
        self.assertEqual(int(sensors['drill_imu']['address'], 16), p['kImuAddrDefault'])
        self.assertEqual(int(sensors['frame_imu']['alternate_address'], 16), p['kImuAddrAlt'])
        self.assertEqual(int(sensors['axial']['address'], 16), p['kNau7802Addr'])
        nums, _ = config_values()
        poll_us = {k: nums[k][-1] * nums['kPollTickUs'][0] for k in ('kFramePollTicks', 'kDrillPollTicks', 'kAdcPollTicks')}
        self.assertEqual((sensors['frame_imu']['poll_hz'], sensors['drill_imu']['poll_hz'], sensors['axial']['poll_hz']),
                         tuple(round(1e6 / poll_us[k]) for k in ('kFramePollTicks', 'kDrillPollTicks', 'kAdcPollTicks')))

    def test_pins_match_the_wiring_document(self):
        p = pins()
        text = (ROOT / 'docs' / 'WIRING_BENCH.md').read_text(encoding='utf-8')
        self.assertIn('PROVISIONAL', text.splitlines()[0] + text.splitlines()[2])
        rows = re.findall(r'^\|\s*(\d+)\s*\|\s*`(k\w+)`', text, re.M)
        self.assertGreater(len(rows), 15)
        for pin, name in rows:
            with self.subTest(constant=name):
                self.assertEqual(int(pin), p[name])
        needed = {'kWireSda', 'kWireScl', 'kWire1Sda', 'kWire1Scl', 'kWire2Sda', 'kWire2Scl', 'kSpiMosi', 'kSpiMiso',
                  'kSpiSck', 'kDrillCs'}
        self.assertEqual(needed - {n for _, n in rows}, set())
        self.assertIn('UNVERIFIED', text)                                 # cable colours not yet checked on the bench
        self.assertIn('black GND, red 3.3 V, blue SDA, yellow SCL', text)
        self.assertNotRegex(text, r'(?i)\|\s*\d+\s*\|\s*`k\w*(step|dir|enable|motor)')

    def test_bringup_hints_quote_the_right_pins(self):
        p = pins()
        hints = decode.ABSENT_HINT
        self.assertIn(f"pins {p['kWireSda']} SDA and {p['kWireScl']} SCL", hints['frame_imu'][0])
        self.assertIn(f"pins {p['kWire1Sda']} SDA and {p['kWire1Scl']} SCL", hints['axial_adc'][0])
        self.assertIn(f"pins {p['kWire2Sda']} SDA and {p['kWire2Scl']} SCL", hints['torque_adc'][0])
        self.assertIn(f"pins {p['kWire1Sda']} SDA and {p['kWire1Scl']} SCL", hints['drill_imu'][0])
        self.assertIn(f"CS pin {p['kDrillCs']}, MOSI {p['kSpiMosi']}, MISO {p['kSpiMiso']}, SCK {p['kSpiSck']}",
                      hints['drill_imu_spi'][0])
        self.assertEqual(decode.absent_hint('drill_imu', 'SPI'), hints['drill_imu_spi'])
        self.assertEqual(decode.absent_hint('drill_imu', 'Wire1'), hints['drill_imu'])
        from tools.bringup import stages
        self.assertIn(f"pins {p['kWireSda']} SDA, {p['kWireScl']} SCL", stages._poll_hint('frame_imu'))
        self.assertIn(f"pins {p['kWire1Sda']} SDA, {p['kWire1Scl']} SCL", stages._poll_hint('drill_imu'))
        self.assertIn(f"pins {p['kWire1Sda']} SDA, {p['kWire1Scl']} SCL", stages._poll_hint('axial_adc'))
        self.assertIn(f"pins {p['kWire2Sda']} SDA, {p['kWire2Scl']} SCL", stages._poll_hint('torque_adc'))
        self.assertEqual(decode.EXPECTED['frame_imu']['rate_hz'], float(config_values()[0]['kFrameHz'][0]))


if __name__ == '__main__':
    unittest.main()
