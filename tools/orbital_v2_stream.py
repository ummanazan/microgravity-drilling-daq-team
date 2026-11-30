"""SYNTHETIC orbital-daq/2 line generator with injectable faults.

Test and QA tooling only: produces byte lines exactly as docs/USB_PROTOCOL.md specifies, labelled
SYNTHETIC everywhere. It never opens a physical serial port and sends nothing to a device.
"""
import math
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
from daq_protocol import encode_v2  # noqa: E402
from tools import daqconfig  # noqa: E402

# id, name, unit, source_rate_hz, nominal scale, scaled_unit (scales are datasheet-nominal, uncalibrated).
# Must match firmware/orbital_daq_logger/usb_protocol.h and usb_link.cpp sourceRateHz()
# for the default real-sensor build (tests/test_integration_contract.py): drill IMU 833 Hz on Wire1,
# gyro 17.5 mdps/LSB at +-500 dps, power 50 Hz, RPM event driven (0).
CHANNELS = [
    ('frame_ax', 'Frame IMU accel X', 'counts', 416, 0.000122, 'g'),
    ('frame_ay', 'Frame IMU accel Y', 'counts', 416, 0.000122, 'g'),
    ('frame_az', 'Frame IMU accel Z', 'counts', 416, 0.000122, 'g'),
    ('frame_gx', 'Frame IMU gyro X', 'counts', 416, 0.0175, 'dps'),
    ('frame_gy', 'Frame IMU gyro Y', 'counts', 416, 0.0175, 'dps'),
    ('frame_gz', 'Frame IMU gyro Z', 'counts', 416, 0.0175, 'dps'),
    ('drill_ax', 'Drill IMU accel X', 'counts', 833, 0.000488, 'g'),
    ('drill_ay', 'Drill IMU accel Y', 'counts', 833, 0.000488, 'g'),
    ('drill_az', 'Drill IMU accel Z', 'counts', 833, 0.000488, 'g'),
    ('drill_gx', 'Drill IMU gyro X', 'counts', 833, 0.0175, 'dps'),
    ('drill_gy', 'Drill IMU gyro Y', 'counts', 833, 0.0175, 'dps'),
    ('drill_gz', 'Drill IMU gyro Z', 'counts', 833, 0.0175, 'dps'),
    ('axial_counts', 'Axial load cell', 'counts', 320, None, None),
    ('torque_counts', 'Torque load cell', 'counts', 320, None, None),
    ('power_reg20', 'Power sensor register 0x20', 'raw', 50, None, None),
    ('power_reg21', 'Power sensor register 0x21', 'raw', 50, None, None),
    ('rpm_period_ticks', 'RPM pulse period', 'ticks', 0, None, None),
]


# Sensor-configuration example (sensor_example=True): what the default build reports when the card holds
# a DAQCONFIG.TXT with a mistake and the drill IMU is plugged into the wrong bus. SYNTHETIC: no scan
# happened; the scan list below is invented to exercise the Connect tab's sensor map.
SENSOR_EXAMPLE_FILE = ('version = 1\nframe_imu = wire0\ndrill_imu = wire1\naxial_adc = wire1\n'
                       'torque_adc = wire2, 640   # 640 SPS is not a NAU7802 rate\npower = wire0\n')
SENSOR_EXAMPLE_SCAN = [(0, 0x60, 'ACS37800'), (0, 0x6A, 'ISM330DHCX'), (1, 0x2A, 'NAU7802'), (2, 0x6A, 'ISM330DHCX')]
ROLE_CHANNELS = {'frame_imu': 'frame_', 'drill_imu': 'drill_', 'axial_adc': 'axial_', 'torque_adc': 'torque_',
                 'power': 'power_'}


def sensor_example_fields():
    """(hello fields, absent channel ids) for the sensor-configuration example."""
    result = daqconfig.evaluate('PRESENT', SENSOR_EXAMPLE_FILE.encode('ascii'), 'default')
    roles = []
    absent = set()
    for r, role in enumerate(result['roles']):
        status, address, note = daqconfig.match_role(r, role, SENSOR_EXAMPLE_SCAN)
        roles.append({'status': status, 'address': address or None, 'note': note})
        if status != 'FOUND':
            absent |= {c[0] for c in CHANNELS if c[0].startswith(ROLE_CHANNELS[daqconfig.ROLES[r]])}
    return daqconfig.hello_fields(result, roles, SENSOR_EXAMPLE_SCAN), absent


class V2Stream:
    """Stateful SYNTHETIC device. Every method returns complete wire lines (bytes with newline).

    The hello carries the logger's sensor-configuration fields (firmware 0.3.0): by default what the
    SYNTH build reports (no DAQCONFIG.TXT, built-in layout, statuses SYNTHETIC); with
    sensor_example=True the example above (a bad file and a drill IMU on the wrong bus)."""

    def __init__(self, boot_index=1, rate_hz=50, sd_ok=True, golden_ok=True, absent=(), start_us=1_000_000,
                 sensor_example=False):
        self.rate_hz = rate_hz
        self.period_us = int(round(1_000_000 / rate_hz))
        self.sd_ok = sd_ok
        self.golden_ok = golden_ok
        self.absent = set(absent)
        if sensor_example:
            self.sensor_fields, example_absent = sensor_example_fields()
            self.absent |= example_absent
        else:
            synth = daqconfig.evaluate('NO_FILE', b'', 'synth')
            self.sensor_fields = daqconfig.hello_fields(synth, daqconfig.synthetic_roles(synth))
            # The fixture declares the default build's channel rates (drill IMU 833 Hz on Wire1).
            self.sensor_fields['bus_map']['drill_imu'].update(bus='wire1', rate_hz=833)
        self.start_us = start_us
        self.boot_index = boot_index
        self._boot(boot_index)

    def _boot(self, index):
        self.boot_index = index
        self.boot_id = format(0x5e000000 + index, '032x')
        self.session = 'S%05d' % index
        self.sequence = 0
        self.time_us = self.start_us
        self.usb_dropped_lines = 0
        self.drops = 0
        self.block_seq = 0
        self.ring_high_water = 0

    def reboot(self):
        self._boot(self.boot_index + 1)

    def hello_packet(self):
        channels = []
        for cid, name, unit, source_rate, scale, scaled_unit in CHANNELS:
            channels.append({'id': cid, 'name': name, 'unit': unit, 'rate_hz': self.rate_hz, 'source_rate_hz': source_rate,
                             'provenance': 'ABSENT' if cid in self.absent else 'SYNTHETIC',
                             'calibration_id': 'UNCALIBRATED', 'scale': scale, 'scaled_unit': scaled_unit})
        return {'type': 'hello', 'protocol': 'orbital-daq/2', 'device_id': 'TEENSY41-ORBITAL-LOGGER',
                'boot_id': self.boot_id, 'firmware': 'orbital-daq-logger/0.0-SYNTHETIC-FIXTURE', 'log_format': 1,
                'session': self.session, 'sd_ok': self.sd_ok, 'golden_ok': self.golden_ok, 'provenance': 'SYNTHETIC',
                'channels': channels, **self.sensor_fields}

    def hello(self):
        return encode_v2(self.hello_packet())

    def values(self, sequence):
        phase = sequence / self.rate_hz
        out = {}
        for index, (cid, _, unit, _, _, _) in enumerate(CHANNELS):
            if cid in self.absent:
                continue
            if cid.endswith('az'):
                base = 8197 if cid.startswith('frame') else 2049
            elif unit == 'ticks':
                base = 20000
            elif unit == 'raw':
                base = 1200
            else:
                base = 0
            out[cid] = int(base + 400 * math.sin(phase * (0.7 + index * 0.13)))
        return out

    def sample_packet(self):
        packet = {'type': 'sample', 'boot_id': self.boot_id, 'sequence': self.sequence, 'timestamp_us': self.time_us,
                  'values': self.values(self.sequence)}
        self.sequence += 1
        self.time_us += self.period_us
        return packet

    def sample(self):
        return encode_v2(self.sample_packet())

    def skip(self, count, usb_drop=False):
        """Advance the device sequence without emitting lines (a gap). usb_drop also counts them as
        device-reported usb_dropped_lines, as the firmware does when the USB buffer is full."""
        self.sequence += count
        self.time_us += count * self.period_us
        if usb_drop:
            self.usb_dropped_lines += count

    def health_packet(self):
        self.block_seq += 100
        self.ring_high_water = max(self.ring_high_water, 4096)
        return {'type': 'health', 'boot_id': self.boot_id, 'timestamp_us': self.time_us,
                'ring_high_water': self.ring_high_water, 'drops': self.drops, 'i2c_errors': [0, 0, 0],
                'sd_ok': self.sd_ok, 'sd_max_write_us': 850, 'usb_dropped_lines': self.usb_dropped_lines,
                'block_seq': self.block_seq, 'segment': 0,
                # status-polling counters (firmware 0.2.0): frame, drill, axial, torque; zero in SYNTHETIC data
                'polls_empty': [0, 0, 0, 0], 'samples_missed': [0, 0, 0, 0]}

    def health(self):
        return encode_v2(self.health_packet())

    def event(self, code, arg=0):
        return encode_v2({'type': 'event', 'boot_id': self.boot_id, 'timestamp_us': self.time_us, 'code': code, 'arg': arg})


def corrupt_crc(line):
    """Flip one JSON byte after the CRC was computed so the CRC no longer matches."""
    payload, star, rest = line.rpartition(b'*')
    index = payload.find(b'"type"')
    damaged = payload[:index] + b'"tYpe"' + payload[index + 6:] if index >= 0 else payload[:-2] + b'0}'
    return damaged + star + rest


UNDECODABLE_LINE = b'\xff\xfe\x80 SYNTHETIC undecodable fixture bytes \xc3\x28\n'


class FaultPlan:
    """Applies cumulative fault requests from a control dict exactly once each.

    Control keys (cumulative integers unless noted): corrupt_crc, undecodable, gap, usb_drop, reboot, mark;
    booleans: sd_ok, golden_ok, pause_samples. gap skips gap_size sequences silently; usb_drop skips
    usb_drop_size sequences and adds them to the device usb_dropped_lines counter.
    """
    KEYS = ['corrupt_crc', 'undecodable', 'gap', 'usb_drop', 'reboot', 'mark']

    def __init__(self, gap_size=5, usb_drop_size=10):
        self.done = dict.fromkeys(self.KEYS, 0)
        self.gap_size = gap_size
        self.usb_drop_size = usb_drop_size
        self.pending_corrupt = 0
        self.last_status = (True, True)

    def before_sample(self, stream, control, emit):
        """Apply pending faults; emit(bytes) sends extra lines. Returns True if a hello is needed."""
        stream.sd_ok = bool(control.get('sd_ok', True))
        stream.golden_ok = bool(control.get('golden_ok', True))
        hello = (stream.sd_ok, stream.golden_ok) != self.last_status
        self.last_status = (stream.sd_ok, stream.golden_ok)
        if int(control.get('reboot', 0)) > self.done['reboot']:
            self.done['reboot'] += 1
            stream.reboot()
            hello = True
        while int(control.get('gap', 0)) > self.done['gap']:
            self.done['gap'] += 1
            stream.skip(self.gap_size)
        while int(control.get('usb_drop', 0)) > self.done['usb_drop']:
            self.done['usb_drop'] += 1
            stream.skip(self.usb_drop_size, usb_drop=True)
        while int(control.get('undecodable', 0)) > self.done['undecodable']:
            self.done['undecodable'] += 1
            emit(UNDECODABLE_LINE)
        while int(control.get('mark', 0)) > self.done['mark']:
            self.done['mark'] += 1
            emit(stream.event(2, self.done['mark']))
        self.pending_corrupt += max(0, int(control.get('corrupt_crc', 0)) - self.done['corrupt_crc'])
        self.done['corrupt_crc'] = max(self.done['corrupt_crc'], int(control.get('corrupt_crc', 0)))
        return hello

    def sample_line(self, stream):
        line = stream.sample()
        if self.pending_corrupt:
            self.pending_corrupt -= 1
            return corrupt_crc(line)
        return line
