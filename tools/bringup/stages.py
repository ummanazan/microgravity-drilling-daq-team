"""Bring-up stages A to E checked against a session folder copied off the Teensy microSD card.

Every stage runs the ODL1 integrity checks of tools/daqlog/logcheck.py and then the stage's own
checks, and explains each failure in plain words with the next thing to try.
"""
import math
import re
from pathlib import Path

from tools.daqlog import codec, logcheck, reader

from . import decode
from .report import FAIL, INFO, PASS, SKIP, WARN, StageResult

FIRMWARE_NAME = 'orbital-daq-logger'
GRAVITY_TOLERANCE = 0.05          # at-rest |a| within 5% of 1 g before calibration (brief)
GYRO_REST_LIMIT_DPS = 5.0         # ISM330DHCX zero-rate level +-1 dps typical, +-3 dps (DS13012 Table 2)
MOVING_LIMIT_G = 0.05             # accel magnitude noise above this means the sensor was moving
ADC_NEAR_RAIL = 0.9               # mean beyond 90% of +-2^23 counts means a bridge wire is off
ADC_NOISE_WARN = 2000             # counts RMS, about 0.05% of a 2 mV/V cell's rated output at gain 128
ADC_NOISE_FAIL = 20000            # counts RMS, about 0.5%: loose or floating input
PUSH_MIN_COUNTS = 1000
PUSH_NOISE_FACTOR = 20
STALL_MIN_US = 250_000
END_SPREAD_LIMIT_S = 1.0
SYNC_LAG_LIMIT = 2.0
INTEGRITY_CODES = ('BLOCK_SEQ_GAP', 'CRC_FAIL', 'SEGMENT_GAP', 'SEGMENT_MISSING', 'TRUNCATED_FILE',
                   'BLOCK_STRUCTURE', 'SEGMENT_UNREADABLE', 'SESSION_MISMATCH', 'HEADER_MISMATCH',
                   'PROVENANCE_MISMATCH', 'SEGMENT_NOT_CLOSED', 'NO_SEGMENTS')
LOSS_CODES = ('COUNTER_GAP', 'DROP_NOTICE', 'HEALTH_DROPS')
STAGE_NEXT = {
    'stage-a': 'Stage A passed. Unplug USB, wire the frame IMU (docs/WIRING_BENCH.md, Stage B), flash the default '
               'build, then run: python -m tools.bringup listen --port COMx --seconds 20',
    'stage-b': 'Stage B passed. Unplug USB, wire the two load-cell ADCs (docs/WIRING_BENCH.md, Stage C), then record '
               'a session with the push routine and run stage-c.',
    'stage-c': 'Stage C passed. Unplug USB, connect the drill IMU to Wire1 with its STEMMA QT cable '
               '(docs/WIRING_BENCH.md, Stage D), then record a still session and run stage-d.',
    'stage-d': 'Stage D passed. Stage E (power sensor and RPM input path) is next; motor running needs its own '
               'approval and is not part of this kit.',
    'stage-e': 'Stage E input checks passed. Stop here: running the motor needs a separate team approval.',
}
COPY_HINT = ('Take the microSD card out of the Teensy (power off first), put it in the card reader, and copy the '
             'whole S#####_xxxxxxxx folder from the card\'s ODL folder to the laptop. Run the stage on the copy.')


class StatsSink(reader.NullSink):
    """Streaming statistics for the bring-up checks: a rest window and 100 ms bins per source."""

    def __init__(self, rest_start_s, rest_end_s, bin_s=0.1):
        self.rest = (rest_start_s, rest_end_s)
        self.bin_s = bin_s
        self.zero_us = None
        self.header = None
        self.rest_n = {}
        self.rest_sum = {}
        self.rest_sq = {}
        self.rest_mag = {}
        self.bins = {}
        self.events = []

    def begin_segment(self, info):
        if self.header is None:
            self.header = info['header']
            self.zero_us = info.get('segment_open_us') or 0

    def consume(self, recs, times):
        z = self.zero_us
        r0, r1 = self.rest
        for rtype in (codec.TYPE_FRAME_IMU, codec.TYPE_DRILL_IMU, codec.TYPE_AXIAL_ADC, codec.TYPE_TORQUE_ADC,
                      codec.TYPE_POWER):
            rows = recs[rtype]
            if not rows:
                continue
            nf = 6 if rtype in (codec.TYPE_FRAME_IMU, codec.TYPE_DRILL_IMU) else (2 if rtype == codec.TYPE_POWER else 1)
            n = self.rest_n.get(rtype, 0)
            s = self.rest_sum.setdefault(rtype, [0.0] * nf)
            q = self.rest_sq.setdefault(rtype, [0.0] * nf)
            mag = self.rest_mag.setdefault(rtype, [0.0, 0.0])
            bins = self.bins.setdefault(rtype, {})
            for r, t in zip(rows, times[rtype]):
                ts = (t - z) / 1e6
                vals = r[3:3 + nf]
                if r0 <= ts < r1:
                    n += 1
                    for i, v in enumerate(vals):
                        s[i] += v
                        q[i] += v * v
                    if nf == 6:
                        m = math.sqrt(vals[0] * vals[0] + vals[1] * vals[1] + vals[2] * vals[2])
                        mag[0] += m
                        mag[1] += m * m
                if nf == 1:
                    b = int(ts / self.bin_s)
                    acc = bins.get(b)
                    if acc is None:
                        bins[b] = [vals[0], 1]
                    else:
                        acc[0] += vals[0]
                        acc[1] += 1
            self.rest_n[rtype] = n
        for r, t in zip(recs[codec.TYPE_EVENT], times[codec.TYPE_EVENT]):
            if len(self.events) < 5000:
                self.events.append(((t - z) / 1e6, codec.EVENT_NAMES.get(r[3], f'CODE_{r[3]}'), r[4]))

    def rest_stats(self, rtype):
        n = self.rest_n.get(rtype, 0)
        if n < 2:
            return None
        mean = [v / n for v in self.rest_sum[rtype]]
        std = [math.sqrt(max(0.0, q / n - m * m)) for q, m in zip(self.rest_sq[rtype], mean)]
        out = {'n': n, 'mean': mean, 'std': std}
        if len(mean) == 6:
            mm = self.rest_mag[rtype][0] / n
            out['mag_mean'] = mm
            out['mag_std'] = math.sqrt(max(0.0, self.rest_mag[rtype][1] / n - mm * mm))
        return out


class _Tee(reader.NullSink):
    def __init__(self, sinks):
        self.sinks = sinks

    def begin_segment(self, info):
        for s in self.sinks:
            s.begin_segment(info)

    def consume(self, recs, times):
        for s in self.sinks:
            s.consume(recs, times)

    def end_segment(self, info):
        for s in self.sinks:
            s.end_segment(info)


def analyse(path, rest_start_s=1.0, rest_s=5.0, rate_tolerance=0.005):
    """Run logcheck plus the bring-up statistics in one pass. Returns (report, header, stats)."""
    checker = logcheck.Checker(rate_tolerance)
    stats = StatsSink(rest_start_s, rest_start_s + rest_s)
    session = reader.scan_session(path, _Tee([checker, stats]))
    checker.finish()
    report = logcheck.evaluate(session, checker)
    return report, checker.header0 or {}, stats


def _finding(report, code, source=None):
    return [f for f in report['findings'] if f['code'] == code and (source is None or f.get('source') == source)]


def _session_target(path):
    return f'session {Path(path).name}'


def check_origin(res, header, rehearsal):
    """Hardware session from the Teensy, or a laptop rehearsal session (allowed only with --rehearsal)."""
    fw = header.get('firmware') or {}
    name = fw.get('name')
    if name == FIRMWARE_NAME:
        res.ok('Session origin', f"written by the Teensy logger firmware {fw.get('version')} ({fw.get('build')})")
        return True
    if rehearsal:
        res.rehearsal = True
        res.synthetic = True
        res.info('Session origin', f'SYNTHETIC laptop rehearsal session ({name}); allowed by --rehearsal')
        return True
    res.fail('Session origin', f'this session was not written by the Teensy firmware (firmware name {name!r})',
             'it is a laptop rehearsal or virtual-logger session, not data off the SD card',
             COPY_HINT)
    return False


def check_integrity(res, report, device_sources=()):
    """Block-level problems are FAIL; problems of other sources become warnings."""
    blocks = [f for f in report['findings'] if f['code'] in INTEGRITY_CODES]
    if blocks:
        codes = sorted({f['code'] for f in blocks})
        res.fail('Log integrity', '; '.join(f['message'] for f in blocks[:3]),
                 'the SD card lost or corrupted blocks (bad card, card removed while powered, or a copy error)',
                 'Copy the session folder off the card again. If it repeats, reformat the card (FAT32 or exFAT, '
                 'full format) or try another card, then repeat the recording.', data={'codes': codes})
    else:
        res.ok('Log integrity', f"{report['blocks']} blocks, {report['records']} records, CRC and block sequence clean")
    if report['clean_close']:
        res.info('Session end', 'clean close (STOP button held 2 s)')
    else:
        res.info('Session end', 'no clean close (power removed); expected when you unplug USB to stop')
    sd = _finding(report, 'SD_ERROR')
    if sd:
        res.fail('SD errors', sd[0]['message'], 'the card reported write errors while logging',
                 'Try another microSD card (a name-brand card, FAT32 or exFAT), then repeat.')
    for f in report['findings']:
        src = f.get('source')
        if src and src not in device_sources and f['severity'] == FAIL:
            res.warn(f'Other source {src}', f['message'], 'a device that is not part of this stage has a problem',
                     'Ignore it for this stage, or unplug that device.')


def check_device_identity(res, header, device, rehearsal):
    decl = (header.get('sources') or {}).get(device)
    label = decode.FRIENDLY[device]
    if not isinstance(decl, dict):
        res.fail(f'{label} identity', f'the session header does not declare {device}',
                 'the session was written by a different firmware', 'Flash the logger firmware from this repo.')
        return None
    status, prov = decl.get('status'), decl.get('provenance')
    where = f"{decl.get('part')} on {decl.get('bus')}" + (f" at {decl.get('address')}" if decl.get('address') else '')
    ident = ', '.join(f'{k} {v}' for k, v in (decl.get('identity') or {}).items())
    if prov == 'SYNTHETIC':
        if not rehearsal:
            res.fail(f'{label} identity', 'the session is SYNTHETIC (generated data, not this sensor)',
                     'the SYNTH build is flashed; sensor stages need the default build',
                     'Flash the default build: .venv\\Scripts\\python.exe tools\\flash_teensy_logger.py --variant default '
                     '--i-have-the-board')
            return None
        res.synthetic = True
        res.ok(f'{label} identity', f'SYNTHETIC {where} ({ident})')
        return decl
    if status == 'FOUND' and prov == 'REAL':
        expect_id = decode.ISM330DHCX_WHO_AM_I if device in ('frame_imu', 'drill_imu') else None
        got = decode.parse_hex((decl.get('identity') or {}).get('WHO_AM_I'))
        if expect_id is not None and got != expect_id:
            why, nxt = decode.STATUS_HINT['WRONG_ID']
            res.fail(f'{label} identity', f'WHO_AM_I {got} is not {expect_id:#04x} (ISM330DHCX)', why, nxt)
            return None
        res.ok(f'{label} identity', f'found {where} ({ident or "acknowledge only"})')
        return decl
    if status in decode.STATUS_HINT:
        why, nxt = decode.STATUS_HINT[status]
        note = decl.get('note') or decl.get('match')   # match: what the boot-time scan found (firmware 0.3.0)
        res.fail(f'{label} identity', f'{label} {status} at {where}' + (f': {note}' if note else ''), why, nxt)
        return None
    why, nxt = decode.absent_hint(device, decl.get('bus'))
    # Firmware 0.3.0 writes where it looked and what the boot-time scan found there in "match".
    res.fail(f'{label} identity', f'{label} ABSENT ({decl.get("match") or decl.get("note") or "no answer"})', why, nxt)
    return None


def check_imu_config(res, decl, device):
    label = decode.FRIENDLY[device]
    got, missing = decode.decode_ism330dhcx(decl.get('config_readback'))
    expected = decode.EXPECTED[decode.imu_expected_key(device, decl.get('bus'))]
    if missing:
        res.fail(f'{label} config readback', f'registers missing from the header: {", ".join(missing)}',
                 'the firmware could not read the settings back', 'Power-cycle and rerun; if it repeats, report it.')
        return
    problems = []
    declared = {'rate_hz': decl.get('rate_hz'), 'accel_range_g': decl.get('accel_range_g'),
                'gyro_range_dps': decl.get('gyro_range_dps')}
    # Since firmware 0.3.0 DAQCONFIG.TXT may choose another allowed rate; the ranges stay fixed per role.
    expected = dict(expected, rate_hz=decode.expected_rate(device, decl, expected['rate_hz']))
    for key, value in (('rate_hz', got.get('accel_odr_hz')), ('rate_hz', got.get('gyro_odr_hz')),
                       ('accel_range_g', got.get('accel_range_g')), ('gyro_range_dps', got.get('gyro_range_dps'))):
        if value != declared[key]:
            problems.append(f'{key}: chip holds {value}, header declares {declared[key]}')
        if value != expected[key]:
            problems.append(f'{key}: chip holds {value}, firmware should configure {expected[key]}')
    detail = (f"CTRL1_XL {decl['config_readback'].get('CTRL1_XL')} = {got.get('accel_odr_hz')} Hz +-{got.get('accel_range_g')} g, "
              f"CTRL2_G {decl['config_readback'].get('CTRL2_G')} = {got.get('gyro_odr_hz')} Hz {got.get('gyro_range_dps')} dps")
    if problems:
        res.fail(f'{label} config readback', detail + '; ' + '; '.join(sorted(set(problems))),
                 'the chip did not keep the configured rate or range', decode.STATUS_HINT['CONFIG_MISMATCH'][1])
    else:
        res.ok(f'{label} config readback', detail)


def check_adc_config(res, decl, device):
    label = decode.FRIENDLY[device]
    got, missing = decode.decode_nau7802(decl.get('config_readback'))
    if missing:
        res.fail(f'{label} config readback', f'registers missing from the header: {", ".join(missing)}',
                 'the firmware could not read the settings back', 'Power-cycle and rerun; if it repeats, report it.')
        return
    problems = []
    if got['gain'] != decl.get('gain') or got['gain'] != 128:
        problems.append(f"gain: chip holds {got['gain']}, header declares {decl.get('gain')}, expected 128")
    want = decode.expected_rate(device, decl, decode.EXPECTED[device]['rate_hz'])
    if got.get('rate_sps') != decl.get('rate_hz') or got.get('rate_sps') != want:
        problems.append(f"rate: chip holds {got.get('rate_sps')} SPS, header declares {decl.get('rate_hz')}, "
                        f"expected {want:g}")
    if decl.get('ldo_v') is not None and abs(got['ldo_v'] - decl['ldo_v']) > 1e-6:
        problems.append(f"LDO: chip holds {got['ldo_v']} V, header declares {decl['ldo_v']} V")
    detail = f"gain {got['gain']}, {got.get('rate_sps')} SPS, LDO {got['ldo_v']} V"
    note = decl.get('note') or ''
    if 'CAL_ERR' in note or 'did not finish' in note:
        res.warn(f'{label} offset calibration', note, 'the ADC\'s internal offset calibration at boot failed',
                 'Power-cycle with nothing touching the load cell and rerun.')
    if problems:
        res.fail(f'{label} config readback', detail + '; ' + '; '.join(problems),
                 'the ADC did not keep the configured gain or rate', decode.STATUS_HINT['CONFIG_MISMATCH'][1])
    else:
        res.ok(f'{label} config readback', detail)


def _imu_trim(decl, device, cfg):
    """(odr_code, freq_fine) for an ISM330DHCX source, freq_fine None when the header has no trim; None when the
    source is not an ISM330DHCX or its rate code is unknown."""
    if device not in ('frame_imu', 'drill_imu') or not isinstance(decl, dict):
        return None
    if (decl.get('part') or 'ISM330DHCX') != 'ISM330DHCX':
        return None
    readback = decl.get('config_readback')
    code = decode.ism330dhcx_odr_code(readback, cfg)
    if code is None:
        return None
    return code, decode.ism330dhcx_freq_fine(readback)


def check_imu_rate(res, label, device, rate, cfg, trim, tolerance):
    """ISM330DHCX rate: judged against the rate this chip should run at from its own factory trim
    (INTERNAL_FREQ_FINE, DS13012 Table 139), not against the nominal rate. Every sample is still timestamped
    by the Teensy's crystal clock; the trim only tells the check what the chip's oscillator is expected to do."""
    code, fine = trim
    nominal_err = rate / cfg - 1
    if fine is None:
        detail = (f'{rate:.2f} Hz measured vs {cfg:g} Hz nominal ({nominal_err * 100:+.2f}%); INTERNAL_FREQ_FINE '
                  'not in the header')
        spread = decode.ISM330DHCX_UNTRIMMED_SPREAD
        if abs(nominal_err) <= tolerance:
            if abs(nominal_err) > 0.005:
                res.warn(f'{label} rate', detail, 'within the bring-up limit but outside the 0.5% logcheck default',
                         'Write it in the run notes; logcheck needs --rate-tolerance for this part.')
            else:
                res.ok(f'{label} rate', detail)
        elif abs(nominal_err) <= spread:
            res.warn(f'{label} rate', detail + f', outside {tolerance * 100:.1f}% but inside ST\'s +-10% clock spread',
                     'the chip\'s factory clock trim is unknown (firmware before 0.2.0 or a laptop session), so this '
                     'deviation may be the chip\'s own oscillator, which ST allows to be off by up to about 10%',
                     'Record a session with firmware 0.2.0 or later (it logs INTERNAL_FREQ_FINE) and rerun.')
        else:
            res.fail(f'{label} rate', detail + f', beyond ST\'s +-10% clock spread',
                     'the status polls are missing samples (bus too busy or failing) or the chip runs at another rate',
                     _poll_hint(device))
        return
    expected = decode.ism330dhcx_trimmed_odr(code, fine)
    err = rate / expected - 1
    detail = (f'{rate:.2f} Hz measured vs {expected:.2f} Hz expected ({err * 100:+.2f}%); nominal {cfg:g} Hz, '
              f'INTERNAL_FREQ_FINE {fine:+d} (0x{fine & 0xFF:02X}) = {fine * 0.15:+.2f}% chip clock, '
              f'{nominal_err * 100:+.2f}% vs nominal')
    if abs(err) > tolerance:
        res.fail(f'{label} rate', detail + f', limit {tolerance * 100:.1f}%',
                 'the status polls are missing samples (bus too busy or failing), or the chip runs at another rate than '
                 'its own factory trim says',
                 _poll_hint(device))
    elif abs(err) > 0.005:
        res.warn(f'{label} rate', detail, 'within the bring-up limit but outside the 0.5% logcheck default',
                 'Write it in the run notes; logcheck needs --rate-tolerance for this part.')
    else:
        res.ok(f'{label} rate', detail)


def check_rate_and_loss(res, report, device, tolerance, decl=None):
    label = decode.FRIENDLY[device]
    s = report['sources'].get(device) or {}
    if not s.get('records'):
        res.fail(f'{label} data', 'no records from this device in the session',
                 'the device was found at boot but its status never reported new data (or every read failed)',
                 f'{_poll_hint(device)} Unplug USB before touching wires.')
        return False
    rate, cfg = s.get('measured_rate_hz'), s.get('configured_rate_hz')
    trim = _imu_trim(decl, device, cfg) if rate is not None and cfg else None
    if rate is None or not cfg:
        res.warn(f'{label} rate', 'session too short to measure the rate (needs at least 1 s and 10 records)',
                 None, 'Record at least 30 s.')
    elif trim is not None:
        check_imu_rate(res, label, device, rate, cfg, trim, tolerance)
    else:
        err = rate / cfg - 1
        detail = f'{rate:.2f} Hz measured vs {cfg} Hz configured ({err * 100:+.2f}%)'
        if abs(err) > tolerance:
            res.fail(f'{label} rate', detail + f', limit {tolerance * 100:.1f}%',
                     'the status polls are missing samples (bus too busy or failing) or the chip runs at another rate',
                     _poll_hint(device))
        elif abs(err) > 0.005:
            res.warn(f'{label} rate', detail, 'within the bring-up limit but outside the 0.5% logcheck default',
                     'Write it in the run notes; logcheck needs --rate-tolerance for this part.')
        else:
            res.ok(f'{label} rate', detail)
    loss = [f for f in report['findings'] if f['code'] in LOSS_CODES and f.get('source') in (device, None)]
    if s.get('missing_records') or loss:
        res.fail(f'{label} loss', f"{s.get('missing_records', 0)} records missing; "
                 + '; '.join(f['message'] for f in loss[:2]),
                 'samples were dropped: a status poll came too late and the sensor overwrote a sample (the firmware '
                 'counts these as suspected missed samples), a bus error, or a slow SD card',
                 'Reseat the sensor cable, check the I2C error counters in listen, try another SD card; rerun.')
    else:
        res.ok(f'{label} loss', 'no counter gaps, no drop notices')
    stuck = _finding(report, 'STUCK_VALUES', device)
    clip = _finding(report, 'CLIPPING', device)
    if stuck:
        res.fail(f'{label} stuck', stuck[0]['message'], 'the reading froze (bus returns an old value or the chip stopped)',
                 'Power-cycle the board; check the cable; rerun.')
    if clip:
        res.fail(f'{label} clipping', clip[0]['message'], 'the reading hit the end of its range',
                 'For a load cell this usually means a bridge wire is off or swapped; for an IMU, the board was '
                 'knocked. Check and rerun with the rig still.')
    if not stuck and not clip:
        res.ok(f'{label} stuck/clip', 'no stuck runs, no clipped samples')
    return True


def _poll_hint(device):
    """What to check when a polled sensor delivers no or too few samples (no data-ready wires exist)."""
    bus = {'frame_imu': 'Wire (pins 18 SDA, 19 SCL)', 'drill_imu': 'Wire1 (pins 17 SDA, 16 SCL)',
           'axial_adc': 'Wire1 (pins 17 SDA, 16 SCL)', 'torque_adc': 'Wire2 (pins 25 SDA, 24 SCL)',
           'power': 'Wire (pins 18 SDA, 19 SCL); it is read at 50 Hz'}.get(device, 'its bus')
    return (f'The firmware polls this sensor over {bus}; there is no data-ready wire. Reseat its STEMMA QT cable, '
            'check the I2C error counters and samples_missed in listen, and rerun.')


def check_imu_rest(res, stats, decl, device):
    label = decode.FRIENDLY[device]
    rtype = codec.TYPE_BY_NAME[device]
    r = stats.rest_stats(rtype)
    if r is None:
        res.fail(f'{label} at rest', 'not enough samples in the rest window (seconds 1 to 6)',
                 'the session is too short or the device started late', 'Record at least 30 s with the rig still.')
        return
    mg = decl.get('accel_mg_per_lsb') or decode.ACCEL_MG_PER_LSB.get(decl.get('accel_range_g'))
    mdps = decl.get('gyro_mdps_per_lsb') or decode.GYRO_MDPS_PER_LSB.get(decl.get('gyro_range_dps'))
    ax, ay, az = (m * mg / 1000 for m in r['mean'][:3])
    mag = math.sqrt(ax * ax + ay * ay + az * az)
    up = max(zip((abs(ax), abs(ay), abs(az)), ('x', 'y', 'z'), (ax, ay, az)))
    detail = (f'|a| = {mag:.3f} g (a = {ax:+.3f}, {ay:+.3f}, {az:+.3f} g; {"+" if up[2] > 0 else "-"}{up[1]} is up), '
              'nominal scale, uncalibrated')
    if abs(mag - 1.0) > GRAVITY_TOLERANCE:
        res.fail(f'{label} 1 g at rest', detail + f'; expected 0.95 to 1.05 g',
                 'the sensor is not reading gravity correctly: wrong range setting, a damaged part, or it was moving',
                 'Keep the rig completely still for the first 10 s of the recording and rerun. If it repeats, '
                 'report the numbers: the part may be damaged.',
                 data={'magnitude_g': mag})
    else:
        res.ok(f'{label} 1 g at rest', detail, data={'magnitude_g': mag})
    moving = r['mag_std'] * mg / 1000
    if moving > MOVING_LIMIT_G:
        res.warn(f'{label} stillness', f'accel magnitude noise {moving:.3f} g RMS during the rest window',
                 'the rig was moving or vibrating', 'Do not touch the bench during the first 10 s.')
    g = [m * mdps / 1000 for m in r['mean'][3:6]]
    gn = [s * mdps / 1000 for s in r['std'][3:6]]
    detail = 'gyro mean ' + ', '.join(f'{v:+.2f}' for v in g) + ' dps, noise ' + ', '.join(f'{v:.2f}' for v in gn) + \
             ' dps RMS'
    if max(abs(v) for v in g) > GYRO_REST_LIMIT_DPS:
        res.fail(f'{label} gyro at rest', detail + f'; limit {GYRO_REST_LIMIT_DPS} dps',
                 'the gyro reads rotation while the rig is still (moving, wrong range, or a faulty part)',
                 'Keep the rig still and rerun; if it repeats, report the numbers.')
    else:
        res.ok(f'{label} gyro at rest', detail)


def check_adc_rest_and_push(res, stats, decl, device, push, capacity_n, mv_per_v, rest_end_s):
    label = decode.FRIENDLY[device]
    rtype = codec.TYPE_BY_NAME[device]
    r = stats.rest_stats(rtype)
    if r is None:
        res.fail(f'{label} at rest', 'not enough samples in the rest window', 'the session is too short',
                 'Record at least 30 s: 10 s hands off, then the push.')
        return
    mean, noise = r['mean'][0], r['std'][0]
    if abs(mean) > ADC_NEAR_RAIL * decode.NAU7802_FULL_SCALE_COUNTS:
        res.fail(f'{label} offset', f'mean {mean:.0f} counts, near the end of the +-8388608 range',
                 'a bridge wire is disconnected or two colours are swapped (an open input drifts to the rail)',
                 'Check the four load-cell wires into E+, E-, A+, A- on the ADC board against the colour table in '
                 'docs/WIRING_BENCH.md; rerun.')
    else:
        res.ok(f'{label} offset', f'mean {mean:.0f} counts at rest (zero load; offset is normal)')
    est = decode.loadcell_estimate(noise, decl.get('ldo_v') or 3.0, decl.get('gain') or 128, mv_per_v, capacity_n)
    detail = (f"noise {noise:.1f} counts RMS = {est['input_uV_rms']:.3f} uV at the input = "
              f"{est['fraction_of_rated_output'] * 100:.4f}% of rated output")
    if capacity_n:
        detail += f" = {est['noise_n_rms']:.4f} N RMS for a {capacity_n:g} N cell"
    data = {'noise_counts_rms': noise, 'estimate': est}
    if noise <= 0:
        res.fail(f'{label} noise', 'zero noise: every reading identical', 'the reading is frozen',
                 'Power-cycle; check the ADC cable; rerun.', data=data)
    elif noise > ADC_NOISE_FAIL:
        res.fail(f'{label} noise', detail, 'very noisy: a loose or unconnected bridge wire',
                 'Check the load-cell wires are screwed tight into the terminal block; keep cables short; rerun.',
                 data=data)
    elif noise > ADC_NOISE_WARN:
        res.warn(f'{label} noise', detail, 'noisier than expected for a bench cell',
                 'Keep the load-cell cable away from the laptop charger and USB cable; rerun.', data=data)
    else:
        res.ok(f'{label} noise', detail, data=data)
    res.notes.append(f"{label}: {est['assumptions']}")
    if not push:
        res.add(f'{label} push response', SKIP, 'skipped (--no-push)')
        return
    bins = stats.bins.get(rtype, {})
    expected = decl.get('rate_hz', 320.0) * stats.bin_s
    best, best_t = 0.0, None
    for b, (total, n) in bins.items():
        t = b * stats.bin_s
        if t < rest_end_s or n < 0.5 * expected:
            continue
        dev = total / n - mean
        if abs(dev) > abs(best):
            best, best_t = dev, t
    need = max(PUSH_NOISE_FACTOR * noise, PUSH_MIN_COUNTS)
    if best_t is not None and abs(best) >= need:
        sign = 'up' if best > 0 else 'down'
        res.ok(f'{label} push response', f'{best:+.0f} counts at {best_t:.1f} s (needed {need:.0f}); the reading went '
               f'{sign} when pushed', data={'response_counts': best, 'at_s': best_t})
    else:
        res.fail(f'{label} push response', f'largest change after the rest window {best:+.0f} counts (needed {need:.0f})',
                 'no push in the recording, or this ADC is not wired to the cell that was pushed',
                 'Record again: hands off for 10 s, then push the cell firmly for 3 s, release. Check which ADC board '
                 'the pushed cell is wired to.', data={'response_counts': best})


# ---------------------------------------------------------------------------
# Stage A: bare Teensy plus SD card, SYNTH build

def _session_dirs(path):
    path = Path(path)
    return sorted(p for p in path.iterdir() if p.is_dir() and reader.SESSION_DIR_RE.match(p.name))


def _stage_a_session(res, path, rehearsal, stall, prefix=''):
    report, header, stats = analyse(path)
    if not check_origin(res, header, rehearsal):
        return report, header
    build = (header.get('firmware') or {}).get('build') or ''
    if 'ORBITAL_SYNTH=1' not in build:
        res.fail(prefix + 'Build', f'firmware build {build!r} is not the SYNTH build',
                 'Stage A needs the synthetic build so no sensor is required',
                 'Flash it: .venv\\Scripts\\python.exe tools\\flash_teensy_logger.py --variant '
                 + ('stall_synth' if stall else 'synth') + ' --i-have-the-board')
    elif stall and 'ORBITAL_STALL_TEST=1' not in build:
        res.fail(prefix + 'Build', 'the stall test needs the stall_synth build', 'the plain SYNTH build was flashed',
                 'Flash --variant stall_synth and record again.')
    else:
        res.ok(prefix + 'Build', f'{build} (SYNTHETIC data by design for Stage A)')
    res.synthetic = True
    golden = header.get('golden') or {}
    if golden.get('ok') is True:
        res.ok(prefix + 'Golden vector', f"boot self-test passed (crc {golden.get('crc')})")
    else:
        res.fail(prefix + 'Golden vector', f'boot self-test result {golden!r}',
                 'the firmware\'s log encoder disagrees with the format, so it refuses to log',
                 'Reflash the verified build. If it still fails, stop and report it; do not use the logger.')
    check_integrity(res, report)
    codes = {f['code'] for f in report['findings']}
    loss = [f for f in report['findings'] if f['code'] in LOSS_CODES]
    if loss:
        res.fail(prefix + 'Zero loss', '; '.join(f['message'] for f in loss[:3]),
                 'the SD card was too slow at some moment and the 256 kB buffer overflowed',
                 'Use a faster name-brand card (A1/A2 or U3), full-format it, and repeat.')
    else:
        res.ok(prefix + 'Zero loss', 'no counter gaps, no drop notices, health drops 0')
    bad_rate = [f for f in report['findings'] if f['code'] in ('RATE_MISMATCH', 'SOURCE_SILENT')]
    if bad_rate:
        res.fail(prefix + 'Rates', '; '.join(f['message'] for f in bad_rate[:3]),
                 'the timing of the synthetic sources is off (firmware timer problem)', 'Report it with the JSON result.')
    else:
        rates = ', '.join(f"{n} {s['measured_rate_hz']:.1f}" for n, s in report['sources'].items()
                          if s.get('measured_rate_hz') and s.get('configured_rate_hz') and n != 'health')
        res.ok(prefix + 'Rates', f'within 0.5% of configured ({rates} Hz)')
    others = [f for f in report['findings'] if f['severity'] == FAIL and f['code'] not in INTEGRITY_CODES
              and f['code'] not in LOSS_CODES and f['code'] not in ('RATE_MISMATCH', 'SOURCE_SILENT', 'SD_ERROR')]
    for f in others:
        res.fail(prefix + f['code'], f['message'], 'logcheck found a problem', 'Report it with the JSON result.')
    hm = (report.get('health') or {}).get('max') or {}
    if stall:
        worst = hm.get('sd_max_write_us', 0)
        if worst >= STALL_MIN_US:
            res.ok(prefix + 'Stall survived', f'SD write stalls up to {worst / 1000:.0f} ms with zero loss')
        else:
            res.fail(prefix + 'Stall survived', f'largest SD write was {worst / 1000:.0f} ms, expected at least 250 ms',
                     'the stall build did not stall (wrong build flashed?)', 'Flash --variant stall_synth and repeat.')
    elif hm:
        res.info(prefix + 'SD timing', f"max SD write {hm.get('sd_max_write_us', 0) / 1000:.1f} ms, ring high-water "
                 f"{hm.get('ring_high_water')} B")
    return report, header


def stage_a(path, rehearsal=False, stall=False, power_cuts=None, min_minutes=30.0):
    res = StageResult('stage-a', 'bare Teensy and SD card (SYNTH build)', _session_target(path))
    res.next_on_pass = STAGE_NEXT['stage-a']
    path = Path(path)
    if power_cuts is not None:
        return _stage_a_power_cuts(res, path, rehearsal, power_cuts)
    report, header = _stage_a_session(res, path, rehearsal, stall)
    dur = report.get('duration_s') or 0.0
    res.facts.update(duration_s=dur, session_id=report.get('session_id'))
    if dur >= min_minutes * 60:
        res.ok('Duration', f'{dur / 60:.1f} min (needs {min_minutes:g} min)')
    else:
        res.fail('Duration', f'{dur / 60:.1f} min logged, Stage A needs at least {min_minutes:g} min',
                 'the recording was stopped too early', f'Leave the Teensy logging for {min_minutes:g} minutes, then '
                 'unplug and copy the session again.')
    return res


def _stage_a_power_cuts(res, parent, rehearsal, cuts):
    res.title = f'bare Teensy and SD card, {cuts} power cuts (SYNTH build)'
    res.target = f'folder {parent.name}'
    sessions = _session_dirs(parent)
    if len(sessions) != cuts + 1:
        res.fail('Session count', f'{len(sessions)} session folders found, expected {cuts + 1} (one per boot)',
                 'some boots did not create a session (no card, card not seated), or the wrong folder was given',
                 'Pass the folder that contains all the S#####_xxxxxxxx folders from this test (copy the card\'s whole '
                 'ODL folder), and count the power cuts you made.')
    else:
        res.ok('Session count', f'{len(sessions)} sessions for {cuts} cuts')
    numbers = [int(reader.SESSION_DIR_RE.match(p.name).group(1)) for p in sessions]
    if numbers and numbers != list(range(numbers[0], numbers[0] + len(numbers))):
        res.warn('Session numbers', f'not consecutive: {numbers}', 'a boot may have failed to create a folder, or '
                 'older sessions are mixed in', 'Use a freshly formatted card for the power-cut test.')
    for i, s in enumerate(sessions):
        prefix = f'{s.name}: '
        report, header = _stage_a_session(res, s, rehearsal, stall=False, prefix=prefix)
        if i < len(sessions) - 1:
            if report.get('clean_close'):
                res.warn(prefix + 'Cut', 'clean close found where a power cut was expected', None,
                         'Cut power by unplugging USB, not with the STOP button.')
        bad = [f for f in report['findings'] if f['severity'] == WARN and f['code'] not in
               ('NO_CLEAN_CLOSE', 'STALE_TRAILING_BLOCKS', 'UNTRUNCATED_TAIL')]
        for f in bad:
            res.warn(prefix + f['code'], f['message'])
        srcs = {n: v for n, v in report['sources'].items() if v.get('records') and v.get('configured_rate_hz')}
        if srcs:
            end = max(v['last_t_us'] for v in srcs.values())
            spread = max((end - v['last_t_us']) / 1e6 for v in srcs.values())
            if spread > END_SPREAD_LIMIT_S:
                res.fail(prefix + 'Cut loss', f'sources stop {spread:.2f} s apart at the end',
                         'data from before the cut was lost (more than 1 s)', 'Repeat with another card; report it.')
            else:
                res.ok(prefix + 'Cut loss', f'all sources end within {spread * 1000:.0f} ms of each other')
        hl = (report.get('health') or {}).get('last') or {}
        dur = report.get('duration_s') or 0.0
        if hl:
            lag = dur - hl.get('sd_sync_count', 0)
            if lag > SYNC_LAG_LIMIT:
                res.fail(prefix + 'Sync cadence', f"{hl.get('sd_sync_count')} syncs in {dur:.1f} s",
                         'the 1 s file sync stopped, so a cut could lose more than 1 s',
                         'Try another card; report it.')
            else:
                res.ok(prefix + 'Sync cadence', f"{hl.get('sd_sync_count')} syncs in {dur:.1f} s: at most the last "
                       'second before the cut is lost')
    res.notes.append('The log cannot show data that never reached the card; the cut-loss bound comes from the 1 s '
                     'sync cadence and from all sources ending together.')
    return res


# ---------------------------------------------------------------------------
# Stages B to E: one sensor group at a time, default build

def _sensor_stage(stage, title, path, devices, rehearsal, rate_tolerance):
    res = StageResult(stage, title, _session_target(path))
    res.next_on_pass = STAGE_NEXT[stage]
    report, header, stats = analyse(path)
    res.facts.update(duration_s=report.get('duration_s'), session_id=report.get('session_id'))
    if not check_origin(res, header, rehearsal):
        return res, None, None, None
    check_integrity(res, report, devices)
    golden = header.get('golden') or {}
    if golden.get('ok') is not True:
        res.fail('Golden vector', f'boot self-test {golden!r}', 'the firmware refuses to trust its own encoder',
                 'Reflash the verified build; if it repeats, stop and report it.')
    if (report.get('duration_s') or 0) < 20:
        res.warn('Duration', f"{report.get('duration_s') or 0:.1f} s recorded", 'short recordings give weak rate and '
                 'noise numbers', 'Record at least 30 s.')
    return res, report, header, stats


def stage_imu(stage, device, path, rehearsal=False, rate_tolerance=0.02):
    title = 'frame IMU (ISM330DHCX on Wire)' if device == 'frame_imu' else \
        'drill IMU (ISM330DHCX on Wire1, or SPI after soldering)'
    res, report, header, stats = _sensor_stage(stage, title, path, (device,), rehearsal, rate_tolerance)
    if report is None:
        return res
    decl = check_device_identity(res, header, device, rehearsal)
    if decl is None:
        return res
    check_imu_config(res, decl, device)
    if check_rate_and_loss(res, report, device, rate_tolerance, decl):
        check_imu_rest(res, stats, decl, device)
    return res


def stage_b(path, rehearsal=False, rate_tolerance=0.02):
    return stage_imu('stage-b', 'frame_imu', path, rehearsal, rate_tolerance)


def stage_d(path, rehearsal=False, rate_tolerance=0.02):
    return stage_imu('stage-d', 'drill_imu', path, rehearsal, rate_tolerance)


def stage_c(path, rehearsal=False, rate_tolerance=0.02, cells=('axial_adc', 'torque_adc'), push=True,
            capacity_n=None, mv_per_v=2.0, rest_s=5.0):
    res, report, header, stats = _sensor_stage('stage-c', 'load cells (two NAU7802 on Wire1 and Wire2)', path, cells,
                                               rehearsal, rate_tolerance)
    if report is None:
        return res
    for device in cells:
        decl = check_device_identity(res, header, device, rehearsal)
        if decl is None:
            continue
        check_adc_config(res, decl, device)
        if check_rate_and_loss(res, report, device, rate_tolerance):
            check_adc_rest_and_push(res, stats, decl, device, push, capacity_n, mv_per_v, 1.0 + rest_s)
    return res


def stage_e(path, rehearsal=False, rate_tolerance=0.02, expect_hall=False):
    res, report, header, stats = _sensor_stage('stage-e', 'power sensor and RPM input path (motor OFF)', path,
                                               ('power', 'rpm'), rehearsal, rate_tolerance)
    if report is None:
        return res
    decl = check_device_identity(res, header, 'power', rehearsal)
    if decl is not None:
        eeprom = {k: v for k, v in (decl.get('config_readback') or {}).items()}
        bad = [k for k, v in eeprom.items() if decode.parse_hex(v) == 0xFFFFFFFF]
        if bad:
            res.fail('power sensor EEPROM readback', f'{", ".join(bad)} read as 0xFFFFFFFF',
                     'the chip acknowledged but reads failed (bus problem or wrong part variant)',
                     'Check the part is the I2C variant and reseat the Qwiic cable; rerun.')
        elif eeprom:
            res.ok('power sensor EEPROM readback', ', '.join(f'{k} {v}' for k, v in sorted(eeprom.items())))
        if check_rate_and_loss(res, report, 'power', rate_tolerance):
            r = stats.rest_stats(codec.TYPE_POWER)
            if r:
                reg20 = int(r['mean'][0])
                res.info('power sensor raw words', f'reg 0x20 mean {reg20:#010x} (vrms {reg20 & 0xFFFF}, irms '
                         f'{reg20 >> 16} raw); no scale applied, no load connected')
    rpm = (header.get('sources') or {}).get('rpm') or {}
    if rpm.get('provenance') in ('REAL', 'SYNTHETIC') and rpm.get('tick_hz'):
        if rpm.get('provenance') == 'SYNTHETIC' and not rehearsal:
            res.fail('RPM input', 'RPM declared SYNTHETIC', 'the SYNTH build is flashed', 'Flash the default build.')
        else:
            res.ok('RPM input', f"capture armed on pin {rpm.get('pin')}, {rpm.get('tick_hz')} Hz ticks, "
                   f"pulses per rev {rpm.get('pulses_per_rev')} (unknown until measured with the motor)")
    else:
        why, nxt = decode.ABSENT_HINT['rpm']
        res.fail('RPM input', 'RPM capture ABSENT in the header', why, nxt)
    n_rpm = (report['sources'].get('rpm') or {}).get('records', 0)
    res.info('RPM pulses', f'{n_rpm} pulse periods logged' + ('' if n_rpm else ' (none: motor off, as expected)'))
    hall = sum(1 for e in stats.events if e[1] == 'HALL_EDGE')
    if hall >= 3:
        res.ok('Hall input', f'{hall} Hall edges seen (pin 2 input path works)')
    elif expect_hall:
        res.fail('Hall input', f'{hall} Hall edges seen, expected at least 3',
                 'the Hall sensor output is not reaching pin 2, or no magnet passed it',
                 'Check the Hall sensor wiring (3.3 V, GND, output to pin 2), then wave the magnet past it 5 times '
                 'while recording.')
    else:
        res.warn('Hall input', f'{hall} Hall edges seen', 'nobody waved a magnet past the Hall sensor',
                 'To test pin 2 without the motor, wave a magnet past the Hall sensor while recording and rerun with '
                 '--expect-hall.')
    res.notes.append('Motor running is out of scope for this kit (separate approval).')
    return res
