"""Virtual ODL1 logger: writes byte-exact SYNTHETIC session folders.

Every file it writes is SYNTHETIC: the FLAG_SYNTHETIC bit is set on every block, the
segment header JSON declares provenance SYNTHETIC per source and names this generator.
Output is deterministic for a given (seed, duration, segment length, faults, session number).

Usage (from the project root):
  .venv/Scripts/python.exe -m tools.daqlog.virtual_logger OUT_PARENT --duration 60 [--seed 1]
      [--segment-seconds 600] [--session-number 1] [--fault NAME ...]
      [--profile flight|deadweight|six_position] [--write-plan DIR]
Faults: drop, drop_notice, crc, truncate, stale, clip, stale_tail, no_close
Profiles: flight (default: parabolas, drilling in micro-g with the spindle near 200 RPM),
deadweight (static load steps on both load cells, for tools/daqcal/loadcell.py) and
six_position (IMU static in each axis-up and axis-down orientation, for tools/daqcal/imu6.py).
--write-plan writes the calibration plan CSV files (the injected loads and windows) for the
calibration profiles. All of it is SYNTHETIC.
"""
import argparse
import csv
import math
import random
import sys
from pathlib import Path

if __package__ in (None, ''):
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
    __package__ = 'tools.daqlog'

from . import codec  # noqa: E402
from .reader import session_dir_name, segment_file_name  # noqa: E402

GENERATOR = 'tools/daqlog/virtual_logger.py'
GENERATOR_VERSION = 'w4-1'
FAULTS = ('drop', 'drop_notice', 'crc', 'truncate', 'stale', 'clip', 'stale_tail', 'no_close')
PROFILES = ('flight', 'deadweight', 'six_position')
RING_BYTES = 262144
RPM_TICK_HZ = 150_000_000
PULSES_PER_REV = 6
BOOT_US = 2_150_000           # MCU time at which logging starts (segment 0 open)
G0 = 9.80665                  # standard gravity, m/s^2
G_FRAME_LSB = 1000 / 0.122    # counts per g at +-4 g
G_DRILL_LSB = 1000 / 0.488    # counts per g at +-16 g
DPS_LSB = 1000 / 17.5         # counts per deg/s at +-500 dps
POWER_SCALE = {'vrms_v_per_lsb': 0.001, 'irms_a_per_lsb': 0.0005, 'pactive_w_per_lsb': 0.01,
               'pimag_var_per_lsb': 0.01}
# SYNTHETIC sensor truth. Load cell: count = offset + k * value + q * value^2 + noise.
ADC_MODEL = {'axial_adc': {'offset_counts': -48000, 'counts_per_unit': 15000.0, 'quadratic_counts_per_unit2': 0.0,
                           'unit': 'N', 'noise': 45.0},
             'torque_adc': {'offset_counts': 21000, 'counts_per_unit': 220000.0,
                            'quadratic_counts_per_unit2': -1100.0, 'unit': 'N m', 'noise': 60.0}}
# SYNTHETIC IMU errors: count = bias + nominal_counts_per_g * (1 + scale_error) * a_g + noise (per axis x, y, z)
IMU_ERRORS = {'frame_imu': {'accel_bias_counts': [40, -25, 60], 'accel_scale_error': [0.008, -0.005, 0.012],
                            'gyro_bias_counts': [4, 0, -2]},
              'drill_imu': {'accel_bias_counts': [-12, 18, -30], 'accel_scale_error': [-0.006, 0.004, 0.009],
                            'gyro_bias_counts': [0, 0, 0]}}
# Flight profile: mass carried by the axial load cell (sled, motor, chuck, bit), seen along frame IMU +z
FLIGHT_SUPPORTED_MASS_KG = 0.35
FLIGHT_INERTIAL_AXIS = ('z', 1)
# Deadweight profile: axial loads (N) and torque masses (kg on a lever arm), up then down, two cycles
DEADWEIGHT_AXIAL_N = (0.0, 2.0, 5.0, 10.0, 20.0, 30.0)
DEADWEIGHT_TORQUE_KG = (0.0, 0.1, 0.2, 0.5, 0.8, 1.0)
DEADWEIGHT_LEVER_ARM_M = 0.1
DEADWEIGHT_CYCLES = 2
DEADWEIGHT_HYSTERESIS_N = 0.05     # axial output while unloading reads high by up to this (mid-range)
STEP_S, SETTLE_S, WINDOW_START_S, WINDOW_END_S, LEAD_S, TAIL_S = 4.0, 0.3, 1.5, 3.5, 3.0, 2.0
SIX_ORIENTATIONS = ('+x', '-x', '+y', '-y', '+z', '-z')


def spindle_rpm(force_n):
    """SYNTHETIC spindle speed: about 210 RPM free running, 200 RPM at the 25 N plateau."""
    return 210.0 - 0.4 * force_n

# Periodic sources: rate, read latency (sample edge to ring push, us), oscillator error (ppm)
PERIODIC = {
    'frame_imu': (codec.TYPE_FRAME_IMU, 416.0, 380, 120.0),
    'drill_imu': (codec.TYPE_DRILL_IMU, 1666.0, 35, -80.0),
    'axial_adc': (codec.TYPE_AXIAL_ADC, 320.0, 160, 250.0),
    'torque_adc': (codec.TYPE_TORQUE_ADC, 320.0, 170, -210.0),
    'power': (codec.TYPE_POWER, 50.0, 220, 0.0),
    'health': (codec.TYPE_HEALTH, 1.0, 40, 0.0),
}


def source_header(provenance='SYNTHETIC'):
    """Per-source header entries as the synthetic build declares them."""
    note = 'SYNTHETIC: chosen to match the configured settings, not read from hardware'
    return {
        'frame_imu': {'type': codec.TYPE_FRAME_IMU, 'provenance': provenance, 'part': 'ISM330DHCX', 'bus': 'Wire',
                      'address': '0x6A', 'rate_hz': 416.0, 'accel_range_g': 4, 'gyro_range_dps': 500,
                      'accel_mg_per_lsb': 0.122, 'gyro_mdps_per_lsb': 17.5, 'identity': {'WHO_AM_I': '0x6B'},
                      'config_readback': {'CTRL1_XL': '0x68', 'CTRL2_G': '0x64', 'CTRL3_C': '0x44'},
                      'readback_note': note, 'synthetic_model': IMU_ERRORS['frame_imu']},
        'drill_imu': {'type': codec.TYPE_DRILL_IMU, 'provenance': provenance, 'part': 'ISM330DHCX', 'bus': 'SPI',
                      'address': None, 'rate_hz': 1666.0, 'accel_range_g': 16, 'gyro_range_dps': 500,
                      'accel_mg_per_lsb': 0.488, 'gyro_mdps_per_lsb': 17.5, 'identity': {'WHO_AM_I': '0x6B'},
                      'config_readback': {'CTRL1_XL': '0x84', 'CTRL2_G': '0x84', 'CTRL3_C': '0x44'},
                      'readback_note': note, 'synthetic_model': IMU_ERRORS['drill_imu']},
        'axial_adc': {'type': codec.TYPE_AXIAL_ADC, 'provenance': provenance, 'part': 'NAU7802', 'bus': 'Wire1',
                      'address': '0x2A', 'rate_hz': 320.0, 'gain': 128, 'counts_full_scale': codec.ADC_CLIP,
                      'identity': {'REVISION_ID': '0x0F'}, 'config_readback': {'CTRL1': '0x27', 'CTRL2': '0x70'},
                      'readback_note': note, 'synthetic_model': ADC_MODEL['axial_adc']},
        'torque_adc': {'type': codec.TYPE_TORQUE_ADC, 'provenance': provenance, 'part': 'NAU7802', 'bus': 'Wire2',
                       'address': '0x2A', 'rate_hz': 320.0, 'gain': 128, 'counts_full_scale': codec.ADC_CLIP,
                       'identity': {'REVISION_ID': '0x0F'}, 'config_readback': {'CTRL1': '0x27', 'CTRL2': '0x70'},
                       'readback_note': note, 'synthetic_model': ADC_MODEL['torque_adc']},
        'power': {'type': codec.TYPE_POWER, 'provenance': provenance, 'part': 'ACS37800', 'bus': 'Wire',
                  'address': '0x60', 'rate_hz': 50.0, 'scale': dict(POWER_SCALE), 'identity': {},
                  'config_readback': {}, 'readback_note': note},
        'rpm': {'type': codec.TYPE_RPM, 'provenance': provenance, 'part': 'motor driver pulse output',
                'rate_hz': None, 'tick_hz': RPM_TICK_HZ, 'pulses_per_rev': PULSES_PER_REV},
        'event': {'type': codec.TYPE_EVENT, 'provenance': provenance, 'rate_hz': None},
        'health': {'type': codec.TYPE_HEALTH, 'provenance': provenance, 'rate_hz': 1.0},
        'drop': {'type': codec.TYPE_DROP, 'provenance': provenance, 'rate_hz': None},
    }


def make_header(session_id, session_number, segment_index, segment_seconds, first_seq, open_us, seed, faults,
                profile='flight'):
    return {
        'format': 'ODL1', 'format_version': codec.FORMAT_VERSION, 'provenance': 'SYNTHETIC',
        'firmware': {'name': 'virtual_logger', 'version': GENERATOR_VERSION, 'build': 'SYNTHETIC host generator'},
        'session_id': session_id.hex(), 'session_number': session_number, 'segment_index': segment_index,
        'segment_seconds': segment_seconds, 'first_block_seq': first_seq, 'segment_open_us': open_us,
        'clock_hz': codec.CLOCK_HZ, 'ring_bytes': RING_BYTES, 'sources': source_header(),
        'generator': {'tool': GENERATOR, 'version': GENERATOR_VERSION, 'seed': seed, 'faults': sorted(faults),
                      'profile': profile, 'synthetic_truth': PROFILE_CLASSES[profile].truth(),
                      'label': 'SYNTHETIC data, not a measurement'},
    }


class Profile:
    """Plausible flight and drilling profile (illustrative, not a physical model).

    Every profile provides accel_g (specific force in g on both IMUs, sensor axes), gyro_dps,
    drilling (spindle on, drilling force N), axial_n (what the axial cell feels, N) and
    torque_nm. Values are the physical truth before sensor errors are applied.
    """

    name = 'flight'
    duration_s = None

    @staticmethod
    def truth():
        return {'supported_mass_kg': FLIGHT_SUPPORTED_MASS_KG, 'frame_imu_axis': FLIGHT_INERTIAL_AXIS[0],
                'frame_imu_sign': FLIGHT_INERTIAL_AXIS[1], 'g0_m_s2': G0,
                'axial_cell': 'drilling force (25 N plateau, 1.5 N 5 Hz ripple) plus supported_mass_kg * '
                              'frame accel z (g) * g0', 'spindle_rpm': '210 - 0.4 * drilling force (N) while drilling'}

    def accel_g(self, t):
        g = self.g_level(t)
        return 0.02 * g, -0.01 * g, g

    def gyro_dps(self, t):
        return 0.0, self.pitch_rate_dps(t), 0.0

    def axial_n(self, t):
        _on, force = self.drilling(t)
        value = force + (1.5 * math.sin(2 * math.pi * 5 * t) if force else 0.0)
        return value + FLIGHT_SUPPORTED_MASS_KG * self.g_level(t) * G0

    def torque_nm(self, t):
        on, force = self.drilling(t)
        return (0.04 * force + 0.1) if on else 0.0

    @staticmethod
    def g_level(t):
        if t < 5:
            return 1.0
        p = (t - 5) % 80
        if p < 20 or 42 <= p < 62:
            return 1.8
        if p < 42:
            return 0.02
        return 1.0

    @staticmethod
    def pitch_rate_dps(t):
        if t < 5:
            return 0.0
        p = (t - 5) % 80
        if p < 20:
            return 2.0
        if 42 <= p < 62:
            return -2.0
        return 0.0

    @staticmethod
    def drilling(t):
        """Return (spindle_on, axial force N) for session time t (s)."""
        if t < 5:
            return False, 0.0
        p = (t - 5) % 80
        if 24 <= p < 40:
            ramp = min(1.0, (p - 24) / 3.0)
            return True, 25.0 * ramp
        return False, 0.0


class _StepProfile(Profile):
    """Static steps held for STEP_S each after a LEAD_S lead-in; spindle off, IMUs static."""

    steps = ()          # filled by subclasses: list of per-step dicts
    transition_s = SETTLE_S

    @classmethod
    def step_starts(cls):
        return [LEAD_S + k * STEP_S for k in range(len(cls.steps))]

    @classmethod
    def duration(cls):
        return LEAD_S + len(cls.steps) * STEP_S + TAIL_S

    def _step(self, t):
        """Return (previous step index or None, current step index or None, transition fraction 0..1)."""
        if t < LEAD_S:
            return None, None, 1.0
        k = int((t - LEAD_S) // STEP_S)
        if k >= len(self.steps):
            return len(self.steps) - 1, len(self.steps) - 1, 1.0
        frac = min(1.0, (t - LEAD_S - k * STEP_S) / self.transition_s)
        return (k - 1 if k else None), k, frac

    def drilling(self, t):
        return False, 0.0

    def gyro_dps(self, t):
        return 0.0, 0.0, 0.0

    def accel_g(self, t):
        return 0.0, 0.0, 1.0

    def axial_n(self, t):
        return 0.0

    def torque_nm(self, t):
        return 0.0


def _deadweight_steps():
    n = len(DEADWEIGHT_AXIAL_N)
    order = []
    for cycle in range(1, DEADWEIGHT_CYCLES + 1):
        order += [(i, 'up', cycle) for i in range(n)]
        order += [(i, 'down', cycle) for i in range(n - 2, -1, -1)]
    return [{'level': i, 'direction': d, 'cycle': c, 'axial_n': DEADWEIGHT_AXIAL_N[i],
             'torque_kg': DEADWEIGHT_TORQUE_KG[i]} for i, d, c in order]


class DeadweightProfile(_StepProfile):
    """Dead weights on both load cells (calibrated unloaded, so no sled weight), IMUs static z up."""

    name = 'deadweight'
    steps = _deadweight_steps()

    @staticmethod
    def truth():
        return {'axial_loads_n': list(DEADWEIGHT_AXIAL_N), 'torque_masses_kg': list(DEADWEIGHT_TORQUE_KG),
                'lever_arm_m': DEADWEIGHT_LEVER_ARM_M, 'g0_m_s2': G0, 'cycles': DEADWEIGHT_CYCLES,
                'axial_hysteresis_n_max': DEADWEIGHT_HYSTERESIS_N,
                'axial_hysteresis_shape': 'unloading reads high by max * 4 x (1 - x), x = load / max load',
                'adc_model': ADC_MODEL, 'step_s': STEP_S, 'lead_s': LEAD_S}

    @staticmethod
    def _axial_effective(step):
        load = step['axial_n']
        if step['direction'] == 'down':
            x = load / max(DEADWEIGHT_AXIAL_N)
            load += DEADWEIGHT_HYSTERESIS_N * 4 * x * (1 - x)
        return load

    def _ramp(self, t, value_of):
        prev, cur, frac = self._step(t)
        if cur is None:
            return 0.0
        a = value_of(self.steps[prev]) if prev is not None else 0.0
        b = value_of(self.steps[cur])
        return a + (b - a) * frac

    def axial_n(self, t):
        return self._ramp(t, self._axial_effective)

    def torque_nm(self, t):
        return self._ramp(t, lambda s: s['torque_kg'] * G0 * DEADWEIGHT_LEVER_ARM_M)


_AXIS_VECTORS = {'+x': (1.0, 0.0, 0.0), '-x': (-1.0, 0.0, 0.0), '+y': (0.0, 1.0, 0.0), '-y': (0.0, -1.0, 0.0),
                 '+z': (0.0, 0.0, 1.0), '-z': (0.0, 0.0, -1.0)}


class SixPositionProfile(_StepProfile):
    """Both IMUs held static with each axis up and down in turn (90 degree turns between), cells unloaded."""

    name = 'six_position'
    # every consecutive pair is a 90 degree turn, so the blended gravity vector never passes through zero
    steps = [{'orientation': o} for o in ('+z', '+x', '+y', '-x', '-y', '-z')]
    transition_s = 1.0

    @staticmethod
    def truth():
        return {'orientations': [s['orientation'] for s in SixPositionProfile.steps],
                'meaning': 'orientation names the sensor axis pointing up (that axis reads +1 g at rest)',
                'imu_errors': IMU_ERRORS, 'step_s': STEP_S, 'lead_s': LEAD_S}

    def _vectors(self, t):
        prev, cur, frac = self._step(t)
        new = _AXIS_VECTORS[self.steps[cur]['orientation']] if cur is not None else (0.0, 0.0, 1.0)
        old = _AXIS_VECTORS[self.steps[prev]['orientation']] if prev is not None else (0.0, 0.0, 1.0)
        return old, new, frac

    def accel_g(self, t):
        old, new, frac = self._vectors(t)
        if frac >= 1.0:
            return new
        v = [a + (b - a) * frac for a, b in zip(old, new)]
        norm = math.sqrt(sum(c * c for c in v))
        return tuple(c / norm for c in v)

    def gyro_dps(self, t):
        old, new, frac = self._vectors(t)
        if frac >= 1.0 or old == new:
            return 0.0, 0.0, 0.0
        axis = (old[1] * new[2] - old[2] * new[1], old[2] * new[0] - old[0] * new[2], old[0] * new[1] - old[1] * new[0])
        rate = 90.0 / self.transition_s
        return tuple(rate * c for c in axis)


PROFILE_CLASSES = {'flight': Profile, 'deadweight': DeadweightProfile, 'six_position': SixPositionProfile}


def _fmt(v):
    return f'{v:.6g}'


def calibration_plan(profile, seed=1):
    """Return {file name: (comment lines, header, rows)} for a calibration profile (SYNTHETIC)."""
    cls = PROFILE_CLASSES[profile]
    if cls is Profile:
        raise ValueError('the flight profile has no calibration plan')
    starts = cls.step_starts()
    comment = [f'SYNTHETIC calibration plan from {GENERATOR} {GENERATOR_VERSION}, profile {profile}, seed {seed}.',
               'Loads and orientations are the injected SYNTHETIC values, not measurements.',
               'Times are session seconds (seconds since segment 0 opened, as logcheck --csv-dir session_t_s).']
    if profile == 'deadweight':
        head = ['load', 'unit', 'direction', 'cycle', 't_start_s', 't_end_s', 'holdout', 'note']
        axial, torque = [], []
        for step, t0 in zip(cls.steps, starts):
            w0, w1 = _fmt(t0 + WINDOW_START_S), _fmt(t0 + WINDOW_END_S)
            mid = step['level'] == 2 and step['direction'] == 'up' and step['cycle'] == DEADWEIGHT_CYCLES
            hold = '1' if mid else '0'
            axial.append([_fmt(step['axial_n']), 'N', step['direction'], step['cycle'], w0, w1, hold, ''])
            torque.append([_fmt(step['torque_kg']), 'kg', step['direction'], step['cycle'], w0, w1, hold, ''])
        return {'axial_adc_plan.csv': (comment, head, axial),
                'torque_adc_plan.csv': (comment + [f'Masses hang on a {DEADWEIGHT_LEVER_ARM_M} m lever arm: '
                                                   f'run loadcell with --lever-arm-m {DEADWEIGHT_LEVER_ARM_M}.'],
                                        head, torque)}
    head = ['orientation', 't_start_s', 't_end_s']
    rows = [[s['orientation'], _fmt(t0 + WINDOW_START_S), _fmt(t0 + WINDOW_END_S)] for s, t0 in zip(cls.steps, starts)]
    return {'imu_six_position_plan.csv': (comment, head, rows)}


def write_plan(profile, folder, seed=1):
    folder = Path(folder)
    folder.mkdir(parents=True, exist_ok=True)
    paths = []
    for name, (comment, head, rows) in calibration_plan(profile, seed).items():
        path = folder / name
        with open(path, 'w', newline='', encoding='utf-8') as f:
            for line in comment:
                f.write(f'# {line}\n')
            w = csv.writer(f)
            w.writerow(head)
            w.writerows(rows)
        paths.append(path)
    return paths


def _session_id(seed, salt=0):
    rng = random.Random(f'odl1-session-{seed}-{salt}')
    return bytes(rng.getrandbits(8) for _ in range(16))


class _Noise:
    def __init__(self, seed, size=65521):
        rng = random.Random(seed)
        self.table = [rng.gauss(0.0, 1.0) for _ in range(size)]
        self.size = size
        self.i = 0

    def __call__(self):
        self.i = (self.i + 7919) % self.size
        return self.table[self.i]


class _SegmentWriter:
    def __init__(self, folder, session_id, session_number, segment_seconds, seed, faults, profile='flight'):
        self.profile = profile
        self.folder = folder
        self.session_id = session_id
        self.session_number = session_number
        self.segment_seconds = segment_seconds
        self.seed = seed
        self.faults = faults
        self.flags = codec.FLAG_SYNTHETIC
        self.seq = 0
        self.index = -1
        self.file = None
        self.packer = None
        self.paths = []

    def open(self, open_us):
        self.index += 1
        path = self.folder / segment_file_name(self.index)
        self.paths.append(path)
        self.file = open(path, 'wb')
        header = make_header(self.session_id, self.session_number, self.index, self.segment_seconds,
                             self.seq, open_us, self.seed, self.faults, self.profile)
        blocks = codec.header_blocks(self.session_id, self.seq, open_us, header, self.flags)
        self.file.write(b''.join(blocks))
        self.seq += len(blocks)
        self.packer = codec.BlockPacker(self.session_id, self.seq, self.flags)

    def add(self, rtype, counter, t_us, fields):
        block = self.packer.add(rtype, counter, t_us, fields)
        if block is not None:
            self.file.write(block)

    def close(self, end_us, flags):
        if flags or self.packer.pending:
            self.file.write(self.packer.flush(flags, base_time_us=end_us))
        self.seq = self.packer.seq
        self.file.close()
        self.file = None


def write_session(parent, duration_s=None, seed=1, segment_seconds=600, faults=(), session_number=1,
                  profile='flight'):
    """Write one SYNTHETIC session folder under parent. Returns the folder Path.

    duration_s may be None for the calibration profiles (their schedule sets the length).
    """
    faults = tuple(faults)
    for f in faults:
        if f not in FAULTS:
            raise ValueError(f'unknown fault {f!r}; choose from {", ".join(FAULTS)}')
    if profile not in PROFILE_CLASSES:
        raise ValueError(f'unknown profile {profile!r}; choose from {", ".join(PROFILES)}')
    prof = PROFILE_CLASSES[profile]()
    if duration_s is None:
        if profile == 'flight':
            raise ValueError('the flight profile needs a duration')
        duration_s = prof.duration()
    if not 0 < duration_s:
        raise ValueError('duration must be positive')
    if profile != 'flight' and duration_s < prof.duration():
        raise ValueError(f'profile {profile} needs at least {prof.duration()} s')
    session_id = _session_id(seed)
    folder = Path(parent) / session_dir_name(session_number, session_id)
    folder.mkdir(parents=True, exist_ok=False)
    noise = _Noise(seed)
    jit = _Noise(seed + 1000)
    writer = _SegmentWriter(folder, session_id, session_number, segment_seconds, seed, faults, profile)
    t0 = BOOT_US
    end_us = t0 + int(round(duration_s * 1e6))
    seg_us = int(segment_seconds * 1e6)
    writer.open(t0)
    next_boundary = t0 + seg_us
    # fault times as fractions of the session, kept apart so combined faults never overlap
    fault_at = {name: t0 + int(duration_s * 1e6 * frac)
                for name, frac in (('drop_notice', 0.45), ('drop', 0.50), ('clip', 0.55), ('stale', 0.60))}

    counters = {name: 0 for name in PERIODIC}
    counters.update(rpm=0, event=0, drop=0)
    next_k = {name: 0 for name in PERIODIC}
    event_ctr = [0]
    total_drops = [0]
    sync_count = [0]
    pulse_phase = [0.0]        # spindle pulse phase accumulator (pulses)
    pulse_count = [0]
    last_pulse_us = [None]
    hall_count = [0]
    mark_count = [0]
    stale_value = [None]
    drop_fault = {'drill': None, 'frame': None}

    def emit(out, push, rtype, name, t_us, fields):
        out.append((push, rtype, counters[name] & 0xFFFF, t_us, fields))
        counters[name] += 1

    def periodic_samples(name, w0, w1, out):
        rtype, rate, latency, ppm = PERIODIC[name]
        period = 1e6 / rate * (1 + ppm * 1e-6)
        k = next_k[name]
        while True:
            ideal = t0 + k * period
            if ideal >= w1:
                break
            t_us = int(round(ideal + 1.2 * jit()))
            tsec = (t_us - t0) / 1e6
            push = t_us + latency + int(abs(jit()) * 6)
            fields = sample_fields(name, tsec, t_us)
            skip = False
            if 'drop' in faults and name == 'drill_imu' and t_us >= fault_at['drop'] and drop_fault['drill'] is None:
                drop_fault['drill'] = (counters[name], counters[name] + 25)
            if drop_fault['drill'] and name == 'drill_imu' and drop_fault['drill'][0] <= counters[name] < drop_fault['drill'][1]:
                skip = True
            if 'drop_notice' in faults and name == 'frame_imu' and t_us >= fault_at['drop_notice'] and drop_fault['frame'] is None:
                drop_fault['frame'] = (counters[name], counters[name] + 12)
            if drop_fault['frame'] and name == 'frame_imu' and drop_fault['frame'][0] <= counters[name] < drop_fault['frame'][1]:
                skip = True
                if counters[name] == drop_fault['frame'][1] - 1:
                    total_drops[0] += 12
                    out.append((push + 50, codec.TYPE_DROP, counters['drop'] & 0xFFFF, push + 50,
                                (codec.TYPE_FRAME_IMU, 12)))
                    counters['drop'] += 1
            if skip:
                counters[name] += 1
            else:
                emit(out, push, rtype, name, t_us, fields)
            k += 1
        next_k[name] = k

    def imu_counts(name, acc, gyr, lsb, accel_noise, gyro_noise):
        err = IMU_ERRORS[name]
        out = [round(b + lsb * (1 + s) * a + accel_noise * noise())
               for a, b, s in zip(acc, err['accel_bias_counts'], err['accel_scale_error'])]
        out += [round(b + w * DPS_LSB + gyro_noise * noise()) for w, b in zip(gyr, err['gyro_bias_counts'])]
        return [max(codec.IMU_MIN, min(codec.IMU_MAX, v)) for v in out]

    def sample_fields(name, tsec, t_us):
        if name == 'frame_imu':
            return tuple(imu_counts(name, prof.accel_g(tsec), prof.gyro_dps(tsec), G_FRAME_LSB, 10, 3))
        if name == 'drill_imu':
            on, force = prof.drilling(tsec)
            ax, ay, az = prof.accel_g(tsec)
            gx, gy, gz = prof.gyro_dps(tsec)
            if on:
                fr = spindle_rpm(force) / 60.0
                w = 2 * math.pi * fr * tsec
                ax += 0.15 * math.sin(w) + 0.4 * math.sin(4 * w) + 0.25 * noise()
                ay += 0.15 * math.cos(w) + 0.6 * math.sin(2 * math.pi * 210 * tsec) * (0.5 + 0.02 * force)
                az += 0.05 * force / 25 * math.sin(2 * math.pi * 5 * tsec) + 0.25 * noise()
                gx += 1.5 * math.sin(w)
                gy += 1.5 * math.cos(w)
            counts = imu_counts(name, (ax, ay, az), (gx, gy, gz), G_DRILL_LSB, 4, 3)
            if 'clip' in faults and fault_at['clip'] <= t_us < fault_at['clip'] + 8 * 1e6 / 1666.0:
                counts[2] = codec.IMU_MAX
            return tuple(counts)
        if name in ('axial_adc', 'torque_adc'):
            model = ADC_MODEL[name]
            value = prof.axial_n(tsec) if name == 'axial_adc' else prof.torque_nm(tsec)
            count = round(model['offset_counts'] + model['counts_per_unit'] * value
                          + model['quadratic_counts_per_unit2'] * value * value + model['noise'] * noise())
            if name == 'axial_adc' and 'stale' in faults and fault_at['stale'] <= t_us < fault_at['stale'] + 1.25e6:
                if stale_value[0] is None:
                    stale_value[0] = count
                count = stale_value[0]
            return (count, codec.ADC_STATUS_CR)
        if name == 'power':
            on, force = prof.drilling(tsec)
            v = 24.0 + 0.02 * noise()
            i = 0.25 + (0.6 + 0.045 * force if on else 0.0) + 0.004 * noise()
            p = v * i
            vr = int(v / POWER_SCALE['vrms_v_per_lsb']) & 0xFFFF
            ir = int(i / POWER_SCALE['irms_a_per_lsb']) & 0xFFFF
            pa = int(p / POWER_SCALE['pactive_w_per_lsb']) & 0xFFFF
            pi = int(0.05 * p / POWER_SCALE['pimag_var_per_lsb']) & 0xFFFF
            return (vr | (ir << 16), pa | (pi << 16))
        if name == 'health':
            sync_count[0] += 1
            return (9000 + int(abs(noise()) * 3000), total_drops[0], 0, 0, 0, 4000 + int(abs(noise()) * 9000),
                    4500 + int(50 * noise()), sync_count[0])
        raise KeyError(name)

    def rpm_and_hall(w0, w1, out):
        # Integrate pulse phase at 1 ms resolution; a pulse is emitted on each integer crossing.
        step = 1000
        t = w0
        while t < w1:
            tsec = (t - t0) / 1e6
            on, force = prof.drilling(tsec)
            if on:
                rpm = spindle_rpm(force)
                f_pulse = rpm / 60.0 * PULSES_PER_REV
                before = pulse_phase[0]
                pulse_phase[0] += f_pulse * step / 1e6
                if int(pulse_phase[0]) > int(before):
                    frac = (pulse_phase[0] - int(pulse_phase[0])) / (f_pulse * step / 1e6)
                    t_edge = int(t + step - frac * step + jit())
                    pulse_count[0] += 1
                    if last_pulse_us[0] is not None:
                        ticks = int((t_edge - last_pulse_us[0]) * RPM_TICK_HZ / 1e6)
                        emit(out, t_edge + 8, codec.TYPE_RPM, 'rpm', t_edge, (ticks,))
                    last_pulse_us[0] = t_edge
                    if pulse_count[0] % PULSES_PER_REV == 0:
                        hall_count[0] += 1
                        emit(out, t_edge + 12, codec.TYPE_EVENT, 'event', t_edge + 3, (codec.EVENT_HALL_EDGE, hall_count[0]))
            else:
                last_pulse_us[0] = None
            t += step

    w = t0
    emit_boot = True
    while w < end_us:
        w1 = min(w + 1_000_000, end_us)
        out = []
        if emit_boot:
            emit(out, t0 + 5, codec.TYPE_EVENT, 'event', t0 + 1, (codec.EVENT_BOOT, 0x00000001))
            emit_boot = False
        for name in PERIODIC:
            periodic_samples(name, w, w1, out)
        rpm_and_hall(w, w1, out)
        # Sync LED every 10 s, MARK at each micro-g entry
        for k in range(int((w - t0) // 10_000_000), int((w1 - t0) // 10_000_000) + 1):
            ts = t0 + k * 10_000_000 + 500
            if w <= ts < w1:
                emit(out, ts + 4, codec.TYPE_EVENT, 'event', ts, (codec.EVENT_SYNC_LED, k))
        for k in range(int((w - t0) // 80_000_000), int((w1 - t0) // 80_000_000) + 1):
            ts = t0 + 25_000_000 + k * 80_000_000
            if w <= ts < w1:
                mark_count[0] += 1
                emit(out, ts + 900, codec.TYPE_EVENT, 'event', ts, (codec.EVENT_MARK, mark_count[0]))
        out.sort(key=lambda r: r[0])
        for push, rtype, ctr, t_us, fields in out:
            if push >= next_boundary:
                writer.close(next_boundary, codec.FLAG_SEGMENT_END)
                writer.open(next_boundary)
                next_boundary += seg_us
            if rtype == codec.TYPE_EVENT:
                # firmware assigns the shared EVENT counter at ring push, so it follows push order
                ctr = event_ctr[0] & 0xFFFF
                event_ctr[0] += 1
            writer.add(rtype, ctr, t_us, fields)
        w = w1

    if 'no_close' in faults or 'truncate' in faults:
        writer.close(end_us, 0)
    else:
        for dt, code, arg in ((0, codec.EVENT_STOP, 1), (2, codec.EVENT_CLOSE, 1)):
            writer.add(codec.TYPE_EVENT, event_ctr[0] & 0xFFFF, end_us + dt, (code, arg))
            event_ctr[0] += 1
        writer.close(end_us + 2, codec.FLAG_SEGMENT_END | codec.FLAG_FINAL)

    last = writer.paths[-1]
    if 'no_close' in faults:
        with open(last, 'ab') as f:
            f.write(codec.ZERO_BLOCK * 32)       # preallocated, never written
    if 'stale_tail' in faults:
        old_sid = _session_id(seed, salt=99)
        packer = codec.BlockPacker(old_sid, 50_000, codec.FLAG_SYNTHETIC)
        blocks = []
        k = 0
        while len(blocks) < 24:
            b = packer.add(codec.TYPE_FRAME_IMU, k, 900_000_000 + k * 2404, (100, -200, 8197, 1, 2, 3))
            k += 1
            if b:
                blocks.append(b)
        with open(last, 'ab') as f:
            f.write(b''.join(blocks))
    if 'crc' in faults:
        first = writer.paths[0]
        data = bytearray(first.read_bytes())
        n = len(data) // codec.BLOCK_SIZE
        target = max(8, n // 2)
        if target >= n - 1:
            raise ValueError('session too short for the crc fault; use a longer duration')
        data[target * codec.BLOCK_SIZE + 100] ^= 0x5A
        first.write_bytes(bytes(data))
    if 'truncate' in faults:
        data = last.read_bytes()
        cut = int(len(data) * 0.7)
        if cut % codec.BLOCK_SIZE == 0:
            cut -= 100
        last.write_bytes(data[:cut])
    return folder


def main(argv=None):
    ap = argparse.ArgumentParser(description='Write a SYNTHETIC ODL1 session folder (deterministic).')
    ap.add_argument('out', help='parent folder; the session folder S<number>_<id> is created inside it')
    ap.add_argument('--duration', type=float, default=None,
                    help='seconds of logging (required for the flight profile; calibration profiles default to '
                         'their schedule length)')
    ap.add_argument('--seed', type=int, default=1)
    ap.add_argument('--segment-seconds', type=float, default=600.0)
    ap.add_argument('--session-number', type=int, default=1)
    ap.add_argument('--fault', action='append', default=[], choices=FAULTS)
    ap.add_argument('--profile', default='flight', choices=PROFILES)
    ap.add_argument('--write-plan', metavar='DIR', help='write the calibration plan CSV files (calibration profiles)')
    args = ap.parse_args(argv)
    if args.profile == 'flight' and args.duration is None:
        ap.error('--duration is required for the flight profile')
    if args.write_plan and args.profile == 'flight':
        ap.error('--write-plan needs a calibration profile (deadweight or six_position)')
    try:
        folder = write_session(args.out, args.duration, args.seed, args.segment_seconds, args.fault,
                               args.session_number, args.profile)
    except ValueError as error:
        ap.error(str(error))
    print(folder)
    if args.write_plan:
        for path in write_plan(args.profile, args.write_plan, args.seed):
            print(path)
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
