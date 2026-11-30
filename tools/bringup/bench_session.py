"""SYNTHETIC bench sessions shaped exactly like the logger firmware's ODL1 output.

For rehearsal and tests of tools/bringup only. Every session written here is SYNTHETIC: every
block carries the SYNTHETIC flag, every present source is declared SYNTHETIC (never REAL), the
header names this generator, and firmware.name says it came from the laptop, so the bring-up
stages refuse it unless --rehearsal is given. The header keys mirror sd_writer.cpp buildHeader();
tests/test_integration_contract.py checks that they stay the same.

Device specs (all optional keys): rate_hz, ppm (oscillator error), accel_g (x, y, z), gyro_dps,
counts_per_g (to fake a wrong range), noise (counts), offset (ADC counts), push (t0_s, t1_s, delta
counts), stuck_from_s, clip_at_s, gap (at_s, n_records), status (FOUND, ABSENT, WRONG_ID,
CONFIG_MISMATCH, SETUP_FAILED: anything but FOUND writes no records), readback (dict overriding
config_readback).
"""
import random
from pathlib import Path

from tools import daqconfig
from tools.daqlog import codec
from tools.daqlog.reader import segment_file_name, session_dir_name

GENERATOR = 'tools/bringup/bench_session.py'
VERSION = 'w5-1'
LABEL = 'SYNTHETIC data, not a measurement'
FIRMWARE_NAME = 'bench_session (laptop rehearsal, not the Teensy)'
BOOT_US = 1_900_000
RING_BYTES = 262144
NOTE = 'SYNTHETIC: chosen to match the configured settings, not read from hardware'
READBACK_NOTE = 'SYNTHETIC: readback values are the configured values, not read from hardware'

IMU_PART = 'ISM330DHCX'
IMU_READBACK = {
    'frame_imu': {'CTRL1_XL': '0x68', 'CTRL2_G': '0x64', 'CTRL3_C': '0x44', 'INTERNAL_FREQ_FINE': '0x00'},
    'drill_imu': {'CTRL1_XL': '0x74', 'CTRL2_G': '0x74', 'CTRL3_C': '0x44', 'INTERNAL_FREQ_FINE': '0x00'},
    'drill_imu_spi': {'CTRL1_XL': '0x84', 'CTRL2_G': '0x84', 'CTRL3_C': '0x44', 'INTERNAL_FREQ_FINE': '0x00'},
}
ADC_READBACK = {'CTRL1': '0x2F', 'CTRL2': '0x70', 'PU_CTRL': '0x96'}
# Poll periods in microseconds (config.h kPollTickUs times kFramePollTicks / kDrillPollTicks / kAdcPollTicks).
POLL_US = {'frame_imu': 1000, 'drill_imu': 500, 'drill_imu_spi': 200, 'adc': 1400}
SAMPLING_SYNTH = 'SYNTHETIC: generated on a fixed time grid in interrupt context'
# Builds whose drill IMU is the 1666 Hz SPI configuration (the SYNTH builds keep it, as in Stage A).
SPI_DRILL_BUILDS = ('synth', 'stall_synth', 'drill_spi')
DEFAULTS = {
    'frame_imu': {'rate_hz': 416.0, 'accel_g': (0.02, -0.01, 1.0), 'counts_per_g': 1000 / 0.122, 'noise': 10.0,
                  'gyro_noise': 3.0, 'gyro_dps': (0.3, -0.2, 0.1)},
    'drill_imu': {'rate_hz': 1666.0, 'accel_g': (0.0, 0.0, 1.0), 'counts_per_g': 1000 / 0.488, 'noise': 4.0,
                  'gyro_noise': 3.0, 'gyro_dps': (-0.2, 0.4, 0.0)},
    'axial_adc': {'rate_hz': 320.0, 'offset': -48000, 'noise': 45.0},
    'torque_adc': {'rate_hz': 320.0, 'offset': 21000, 'noise': 60.0},
    'power': {'rate_hz': 50.0, 'reg20': (0 | (12 << 16)), 'reg21': 0},
}
TYPE_OF = {'frame_imu': codec.TYPE_FRAME_IMU, 'drill_imu': codec.TYPE_DRILL_IMU, 'axial_adc': codec.TYPE_AXIAL_ADC,
           'torque_adc': codec.TYPE_TORQUE_ADC, 'power': codec.TYPE_POWER}
BUILD_FLAGS = {
    'synth': 'ORBITAL_SYNTH=1 ORBITAL_STALL_TEST=0 ORBITAL_DRILL_IMU_SPI=0',
    'stall_synth': 'ORBITAL_SYNTH=1 ORBITAL_STALL_TEST=1 ORBITAL_DRILL_IMU_SPI=0',
    'default': 'ORBITAL_SYNTH=0 ORBITAL_STALL_TEST=0 ORBITAL_DRILL_IMU_SPI=0',
    'drill_spi': 'ORBITAL_SYNTH=0 ORBITAL_STALL_TEST=0 ORBITAL_DRILL_IMU_SPI=1',
}


def _hexs(v, nbytes=1):
    return '0x%0*X' % (nbytes * 2, v)


def _status(spec):
    if spec is None:
        return 'ABSENT'
    return spec.get('status', 'FOUND')


def _prov(spec):
    return 'SYNTHETIC' if _status(spec) == 'FOUND' else 'ABSENT'


def _match_note(name):
    """The per-source "match" note of the SYNTH build (drivers.cpp beginSynthetic)."""
    return f'{daqconfig.ROLE_LABEL[daqconfig.ROLES.index(name)]}: SYNTHETIC, no bus scan in the SYNTH build'


def config_block(build, sources):
    """The header's "config" object (sd_writer.cpp writeConfig) for a session without DAQCONFIG.TXT.
    Bench sessions are SYNTHETIC, so the layout is the build's built-in default and nothing is scanned."""
    result = daqconfig.evaluate('NO_FILE', b'', 'synth' if build in ('synth', 'stall_synth') else build)
    bus_map = {}
    for r, name in enumerate(daqconfig.ROLES):
        bus, _address, rate = result['roles'][r][:3]
        src = sources[name]
        bus_map[name] = {'address': src.get('address'), 'bus': daqconfig.BUSES[bus], 'note': src['match'],
                         'rate_hz': rate, 'status': src['status']}
    return {'bus_load_pct': [t / 10 for t in result['load_tenths']], 'bus_map': dict(sorted(bus_map.items())),
            'card': {'attempts': 1, 'sd_error': '0x00', 'sd_error_data': '0x00000000'},
            'detected': [], 'detected_total': 0, 'file_bytes': 0, 'file_text': None, 'file_truncated': False,
            'problem_count': 0, 'problems': [], 'reason': result['reason_text'], 'reason_code': result['reason'],
            'selftest': {'checks': daqconfig.selftest_check_count(), 'failed': 0}, 'source': 'default'}


def imu_source(name, spec, build='synth'):
    frame = name == 'frame_imu'
    spi = not frame and build in SPI_DRILL_BUILDS
    status = _status(spec)
    found = status == 'FOUND'
    key = 'drill_imu_spi' if spi else name
    readback = dict(IMU_READBACK[key]) if status in ('FOUND', 'CONFIG_MISMATCH') else {}
    readback.update((spec or {}).get('readback') or {})
    d = {'accel_mg_per_lsb': 0.122 if frame else 0.488, 'accel_range_g': 4 if frame else 16,
         'address': None if spi else '0x6A',
         'bus': 'SPI' if spi else ('Wire' if frame else 'Wire1'), 'config_readback': readback,
         'gyro_mdps_per_lsb': 17.5, 'gyro_range_dps': 500,
         'identity': {'WHO_AM_I': (spec or {}).get('who_am_i', '0x6B')} if status != 'ABSENT' else {},
         'match': _match_note(name),
         'note': NOTE if found else 'no acknowledge (SYNTHETIC test case)',
         'part': IMU_PART, 'poll_period_us': POLL_US[key], 'provenance': _prov(spec),
         'rate_hz': 416.0 if frame else (1666.0 if spi else 833.0),
         'readback_note': READBACK_NOTE, 'sampling': SAMPLING_SYNTH, 'status': 'SYNTHETIC' if found else status,
         'type': codec.TYPE_FRAME_IMU if frame else codec.TYPE_DRILL_IMU}
    if spi:
        d.update(cs_pin=10, spi_hz=4000000, spi_mode=3)
    return d


def adc_source(name, spec):
    status = _status(spec)
    found = status == 'FOUND'
    readback = dict(ADC_READBACK) if status in ('FOUND', 'CONFIG_MISMATCH') else {}
    readback.update((spec or {}).get('readback') or {})
    return {'address': '0x2A', 'bus': 'Wire1' if name == 'axial_adc' else 'Wire2', 'config_readback': readback,
            'counts_full_scale': codec.ADC_CLIP, 'gain': 128,
            'identity': {'REVISION_ID': (spec or {}).get('revision_id', '0x0F')} if status != 'ABSENT' else {},
            'ldo_v': 3.0, 'match': _match_note(name),
            'note': NOTE if found else 'no acknowledge (SYNTHETIC test case)', 'part': 'NAU7802',
            'poll_period_us': POLL_US['adc'], 'provenance': _prov(spec), 'rate_hz': 320.0,
            'readback_note': READBACK_NOTE, 'sampling': SAMPLING_SYNTH, 'status': 'SYNTHETIC' if found else status,
            'type': TYPE_OF[name]}


def power_source(spec):
    status = _status(spec)
    found = status == 'FOUND'
    eeprom = (spec or {}).get('eeprom', 0x00000000)
    readback = {n: _hexs(eeprom, 4) for n in ('EEPROM_0B', 'EEPROM_0C', 'EEPROM_0D', 'EEPROM_0E', 'EEPROM_0F')} \
        if found else {}
    return {'address': '0x60' if found else None, 'bus': 'Wire', 'config_readback': readback, 'identity': {},
            'match': _match_note('power'),
            'note': NOTE if found else 'no acknowledge in 0x60..0x6F (SYNTHETIC test case)', 'part': 'ACS37800',
            'provenance': _prov(spec), 'rate_hz': 50.0, 'readback_note': READBACK_NOTE,
            'scale': {'irms_a_per_lsb': None, 'pactive_w_per_lsb': None, 'pimag_var_per_lsb': None,
                      'vrms_v_per_lsb': None},
            'scale_note': 'depends on the fitted board divider and current range; set by host calibration',
            'status': 'SYNTHETIC' if found else status, 'type': codec.TYPE_POWER}


def firmware_header(session_id, session_number, segment_index, first_seq, open_us, devices, build='synth',
                    golden_ok=True, rpm=True, seed=1, firmware_name=FIRMWARE_NAME):
    """Header dict with the same keys, nesting and types as sd_writer.cpp buildHeader()."""
    sources = {
        'axial_adc': adc_source('axial_adc', devices.get('axial_adc')),
        'drill_imu': imu_source('drill_imu', devices.get('drill_imu'), build),
        'drop': {'provenance': 'SYNTHETIC', 'rate_hz': None, 'type': codec.TYPE_DROP},
        'event': {'provenance': 'SYNTHETIC', 'rate_hz': None, 'type': codec.TYPE_EVENT},
        'frame_imu': imu_source('frame_imu', devices.get('frame_imu')),
        'health': {'note': 'SYNTHETIC bench session', 'provenance': 'SYNTHETIC', 'rate_hz': 1.0,
                   'type': codec.TYPE_HEALTH},
        'power': power_source(devices.get('power')),
        'rpm': {'capture': 'SYNTHETIC pulse train', 'edge': 'rising', 'part': 'motor driver pulse output', 'pin': 22,
                'provenance': 'SYNTHETIC' if rpm else 'ABSENT', 'pulses_per_rev': 6 if build in ('synth', 'stall_synth')
                else None, 'rate_hz': None, 'tick_hz': 150000000,
                'time_note': 'record time is the capture interrupt entry; first edge skipped; spans over 28 s saturate',
                'type': codec.TYPE_RPM},
        'torque_adc': adc_source('torque_adc', devices.get('torque_adc')),
    }
    return {
        'boot': {'reset_cause': '0x00000001'},
        'clock_hz': codec.CLOCK_HZ,
        'clock_source': {'clksrc': 1, 'counter': 'GPT1 32-bit, extended to 64 bits in software',
                         'input_check_ok': True, 'input_hz': 24000000, 'prescaler': 24},
        'config': config_block(build, sources),
        'firmware': {'build': BUILD_FLAGS[build], 'name': firmware_name, 'version': VERSION},
        'first_block_seq': first_seq, 'format': 'ODL1', 'format_version': codec.FORMAT_VERSION,
        'generator': {'faults': [], 'label': LABEL, 'seed': seed, 'tool': GENERATOR, 'version': VERSION},
        'golden': {'crc': '0x56FC4EF8' if golden_ok else '0x00000000', 'ok': golden_ok},
        'pins': {'drill_cs': 10, 'hall': 2, 'mark': 3, 'rpm': 22, 'status': 'PROVISIONAL, not physically verified',
                 'status_led': 6, 'stop': 4, 'sync_led': 5},
        'provenance': 'SYNTHETIC', 'ring_bytes': RING_BYTES,
        'sampling': {'method': 'SYNTHETIC fixed time grid', 'poll_tick_us': 100,
                     'timestamp': '64-bit clock at the completion of the status read that found new data; '
                                  'power: the 50 Hz trigger; rpm: capture interrupt entry'},
        'segment_index': segment_index,
        'segment_open_us': open_us, 'segment_preallocated_bytes': 67108864, 'segment_seconds': 600,
        'session_id': session_id.hex(), 'session_number': session_number, 'sources': sources,
        'sync_led': {'bit_ms': 100, 'bits': 16, 'gap_ms': 100, 'period_s': 10, 'pin': 5, 'start_ms': 300,
                     'word': '(session_number & 0xFF) << 8 | (word_index & 0xFF), MSB first, LED on = 1'},
    }


def _session_id(seed, number):
    rng = random.Random(f'bench-{seed}-{number}')
    return bytes(rng.getrandbits(8) for _ in range(16))


def write_session(parent, duration_s=20.0, devices=None, build='synth', session_number=1, seed=1, golden_ok=True,
                  clean_close=True, segment_seconds=600.0, stall=False, sync_ok=True, hall_edges=(), rpm_pulses=(),
                  health_drops=0, sd_error_at_s=None, firmware_name=FIRMWARE_NAME):
    """Write one SYNTHETIC session folder under parent and return its Path.

    devices: {name: spec or None}. Missing names are ABSENT. clean_close False ends like a power
    cut (no FINAL block, unwritten preallocated tail). stall puts 255 ms SD writes every 10 s into
    health. sync_ok False makes the health sync counter fall behind (syncs stopped). firmware_name
    'orbital-daq-logger' imitates how the ORBITAL_SYNTH=1 firmware build names itself (its data is
    SYNTHETIC too); tests use it to check the stages' reaction to a SYNTH build.
    """
    devices = {k: (dict(DEFAULTS[k], **v) if v is not None else None) for k, v in (devices or {}).items()}
    sid = _session_id(seed, session_number)
    folder = Path(parent) / session_dir_name(session_number, sid)
    folder.mkdir(parents=True, exist_ok=False)
    rng = random.Random(seed * 7919 + session_number)
    t0 = BOOT_US
    end_us = t0 + int(duration_s * 1e6)
    seg_us = int(segment_seconds * 1e6)
    state = {'seq': 0, 'index': -1, 'file': None, 'packer': None, 'paths': []}

    def open_segment(open_us):
        state['index'] += 1
        path = folder / segment_file_name(state['index'])
        state['paths'].append(path)
        state['file'] = open(path, 'wb')
        header = firmware_header(sid, session_number, state['index'], state['seq'], open_us, devices, build,
                                 golden_ok, seed=seed, firmware_name=firmware_name)
        blocks = codec.header_blocks(sid, state['seq'], open_us, header, codec.FLAG_SYNTHETIC)
        state['file'].write(b''.join(blocks))
        state['seq'] += len(blocks)
        state['packer'] = codec.BlockPacker(sid, state['seq'], codec.FLAG_SYNTHETIC)

    def close_segment(flags, end):
        packer = state['packer']
        if flags or packer.pending:
            state['file'].write(packer.flush(flags, base_time_us=end))
        state['seq'] = packer.seq
        state['file'].close()

    # build every record (t_us, type, counter, fields)
    records = []
    for name, spec in devices.items():
        if spec is None or _status(spec) != 'FOUND':
            continue
        rtype = TYPE_OF[name]
        rate = spec['rate_hz']
        if name == 'drill_imu' and build not in SPI_DRILL_BUILDS:
            rate = 833.0          # default build: drill IMU polled on Wire1
        period = 1e6 / rate * (1 + spec.get('ppm', 0.0) * 1e-6)
        n = int((end_us - t0) / period)
        gap = spec.get('gap')
        gap_range = None
        if gap:
            k0 = int(gap[0] * 1e6 / period)
            gap_range = (k0, k0 + gap[1])
        stuck_k = int(spec['stuck_from_s'] * 1e6 / period) if spec.get('stuck_from_s') is not None else None
        stuck_val = None
        clip_k = int(spec['clip_at_s'] * 1e6 / period) if spec.get('clip_at_s') is not None else None
        for k in range(n):
            t = t0 + int(round(k * period))
            ts = (t - t0) / 1e6
            if name in ('frame_imu', 'drill_imu'):
                cpg = spec['counts_per_g']
                dps_lsb = 1000 / 17.5
                vals = [round(a * cpg + spec['noise'] * rng.gauss(0, 1)) for a in spec['accel_g']]
                vals += [round(w * dps_lsb + spec['gyro_noise'] * rng.gauss(0, 1)) for w in spec['gyro_dps']]
                if clip_k is not None and clip_k <= k < clip_k + 10:
                    vals[2] = codec.IMU_MAX
                vals = [max(codec.IMU_MIN, min(codec.IMU_MAX, v)) for v in vals]
                fields = tuple(vals)
            elif name in ('axial_adc', 'torque_adc'):
                count = spec['offset'] + spec['noise'] * rng.gauss(0, 1)
                push = spec.get('push')
                if push and push[0] <= ts < push[1]:
                    ramp = min(1.0, (ts - push[0]) / 0.2, (push[1] - ts) / 0.2)
                    count += push[2] * ramp
                if clip_k is not None and k >= clip_k:
                    count = codec.ADC_CLIP
                fields = (int(round(count)), codec.ADC_STATUS_CR | (codec.ADC_STATUS_FIRST if k == 0 else 0))
            else:
                fields = (spec['reg20'], spec['reg21'])
            if stuck_k is not None and k >= stuck_k:
                if stuck_val is None:
                    stuck_val = fields
                fields = stuck_val
            if gap_range and gap_range[0] <= k < gap_range[1]:
                continue
            records.append((t, rtype, k, fields))
    # health 1 Hz, sync counter one per second
    k = 0
    syncs = 0
    while True:
        t = t0 + (k + 1) * 1_000_000
        if t >= end_us:
            break
        syncs = syncs + 1 if (sync_ok or k < 3) else syncs
        sd_max = 255_000 if stall and (k + 1) % 10 == 0 else 3000 + int(abs(rng.gauss(0, 1)) * 2000)
        records.append((t, codec.TYPE_HEALTH, k, (9000, health_drops if k > 2 else 0, 0, 0, 0, sd_max, 4500, syncs)))
        k += 1
    events = [(t0 + 100, codec.EVENT_BOOT, 1)]
    events += [(t0 + j * 10_000_000 + 500, codec.EVENT_SYNC_LED, j) for j in range(int((end_us - t0) / 10_000_000) + 1)
               if t0 + j * 10_000_000 + 500 < end_us]
    events += [(t0 + int(s * 1e6), codec.EVENT_HALL_EDGE, i + 1) for i, s in enumerate(hall_edges)]
    if sd_error_at_s is not None:
        events.append((t0 + int(sd_error_at_s * 1e6), codec.EVENT_SD_ERROR, 0x0105))
    for t, code, arg in events:
        records.append((t, codec.TYPE_EVENT, None, (code, arg)))
    last = None
    for i, s in enumerate(rpm_pulses):
        t = t0 + int(s * 1e6)
        if last is not None:
            records.append((t, codec.TYPE_RPM, i - 1, (int((t - last) * 150),)))
        last = t
    records.sort(key=lambda r: r[0])
    open_segment(t0)
    boundary = t0 + seg_us
    event_ctr = 0
    for t, rtype, ctr, fields in records:
        if t >= boundary:
            close_segment(codec.FLAG_SEGMENT_END, boundary)
            open_segment(boundary)
            boundary += seg_us
        if rtype == codec.TYPE_EVENT:
            ctr = event_ctr
            event_ctr += 1
        block = state['packer'].add(rtype, ctr, t, fields)
        if block is not None:
            state['file'].write(block)
    if clean_close:
        for dt, code, arg in ((0, codec.EVENT_STOP, 1), (2, codec.EVENT_CLOSE, 1)):
            block = state['packer'].add(codec.TYPE_EVENT, event_ctr, end_us + dt, (code, arg))
            event_ctr += 1
            if block is not None:
                state['file'].write(block)
        close_segment(codec.FLAG_SEGMENT_END | codec.FLAG_FINAL, end_us + 2)
    else:
        close_segment(0, end_us)
        with open(state['paths'][-1], 'ab') as f:
            f.write(codec.ZERO_BLOCK * 16)        # preallocated, never written (power cut)
    return folder


def stage_a_set(parent, duration_s=20.0, build='synth', **kw):
    """Everything SYNTHETIC, as the ORBITAL_SYNTH=1 build logs it."""
    devices = {n: {} for n in ('frame_imu', 'drill_imu', 'axial_adc', 'torque_adc', 'power')}
    return write_session(parent, duration_s, devices, build=build, **kw)
