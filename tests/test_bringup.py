"""W5 bring-up kit: every stage against SYNTHETIC firmware-shaped sessions, with at least one failing
case per stage and its plain-English message; ports and listen with fake transports; the flash
script with every uploader mocked; and a short rehearsal. No serial port is opened, nothing is
flashed, nothing is uploaded."""
import io
import json
import os
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
for _p in (str(ROOT), str(ROOT / 'tools')):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import flash_teensy_logger as flash  # noqa: E402
import rehearse  # noqa: E402
from tools.bringup import __main__ as cli  # noqa: E402
from tools.bringup import bench_session as bench  # noqa: E402
from tools.bringup import fixture_usb, live, report, stages  # noqa: E402

ALL = ('frame_imu', 'drill_imu', 'axial_adc', 'torque_adc', 'power')


def outside_repo_temp():
    """tests/test_daq.py points tempfile at the repo's .test-tmp; bring-up results refuse to be saved inside
    the repo, so these tests use the OS temp folder (or the home folder) explicitly."""
    for key in ('TEMP', 'TMP', 'TMPDIR'):
        value = os.environ.get(key)
        if value and not Path(value).resolve().is_relative_to(ROOT.resolve()):
            return value
    return str(Path.home())


def check(res, name):
    found = [c for c in res.checks if c.name == name]
    if not found:
        raise AssertionError(f'no check {name!r} in {[c.name for c in res.checks]}')
    return found[0]


def statuses(res):
    return {c.name: c.status for c in res.checks}


class Temp(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(prefix='bringup-test-', dir=outside_repo_temp())
        self.tmp = Path(self._tmp.name)
        self.n = 0

    def tearDown(self):
        self._tmp.cleanup()

    def session(self, devices=None, duration=24.0, build='default', **kw):
        self.n += 1
        return bench.write_session(self.tmp / f's{self.n}', duration, devices or {}, build=build, **kw)

    def stage_a_session(self, duration=20.0, **kw):
        self.n += 1
        return bench.stage_a_set(self.tmp / f'a{self.n}', duration, **kw)


class StageATests(Temp):
    def test_clean_synthetic_session_passes(self):
        res = stages.stage_a(self.stage_a_session(), rehearsal=True, min_minutes=0.3)
        self.assertTrue(res.passed, res.render())
        self.assertTrue(res.synthetic and res.rehearsal)
        self.assertIn('SYNTHETIC REHEARSAL', res.render())
        self.assertIn('wire the frame IMU', res.next_step())

    def test_short_session_fails_the_30_minute_rule(self):
        res = stages.stage_a(self.stage_a_session(), rehearsal=True)
        c = check(res, 'Duration')
        self.assertEqual(c.status, 'FAIL')
        self.assertIn('Stage A needs at least 30 min', c.detail)
        self.assertIn('Leave the Teensy logging for 30 minutes', c.next)

    def test_laptop_session_is_refused_without_rehearsal(self):
        res = stages.stage_a(self.stage_a_session(), min_minutes=0.3)
        c = check(res, 'Session origin')
        self.assertEqual(c.status, 'FAIL')
        self.assertIn('copy the whole S#####_xxxxxxxx folder', c.next)

    def test_golden_failure_and_wrong_build(self):
        res = stages.stage_a(self.stage_a_session(golden_ok=False, build='default'), rehearsal=True, min_minutes=0.3)
        self.assertEqual(check(res, 'Golden vector').status, 'FAIL')
        self.assertIn('refuses to log', check(res, 'Golden vector').why)
        self.assertEqual(check(res, 'Build').status, 'FAIL')
        self.assertIn('--variant synth', check(res, 'Build').next)

    def test_counter_gap_fails_zero_loss(self):
        self.n += 1
        devices = {n: {} for n in ALL}
        devices['frame_imu'] = {'gap': (8.0, 25)}
        path = bench.write_session(self.tmp / 'gap', 20.0, devices, build='synth')
        res = stages.stage_a(path, rehearsal=True, min_minutes=0.3)
        c = check(res, 'Zero loss')
        self.assertEqual(c.status, 'FAIL')
        self.assertIn('COUNTER', json.dumps(res.to_dict()).upper())
        self.assertIn('faster name-brand card', c.next)

    def test_corrupted_block_fails_integrity(self):
        path = self.stage_a_session()
        seg = path / 'SEG0000.odl'
        data = bytearray(seg.read_bytes())
        data[512 * 40 + 100] ^= 0x5A
        seg.write_bytes(bytes(data))
        res = stages.stage_a(path, rehearsal=True, min_minutes=0.3)
        c = check(res, 'Log integrity')
        self.assertEqual(c.status, 'FAIL')
        self.assertIn('lost or corrupted blocks', c.why)

    def test_stall_build_passes_and_missing_stall_fails(self):
        ok = stages.stage_a(self.stage_a_session(25.0, build='stall_synth', stall=True), rehearsal=True, stall=True,
                            min_minutes=0.4)
        self.assertTrue(ok.passed, ok.render())
        self.assertIn('255 ms', check(ok, 'Stall survived').detail)
        bad = stages.stage_a(self.stage_a_session(25.0, build='stall_synth', stall=False), rehearsal=True, stall=True,
                             min_minutes=0.4)
        self.assertEqual(check(bad, 'Stall survived').status, 'FAIL')
        wrong = stages.stage_a(self.stage_a_session(25.0, build='synth', stall=True), rehearsal=True, stall=True,
                               min_minutes=0.4)
        self.assertIn('stall_synth', check(wrong, 'Build').detail)

    def test_power_cuts(self):
        parent = self.tmp / 'cuts'
        for k in range(4):
            bench.stage_a_set(parent, 12.0, session_number=k + 1, clean_close=False, seed=k + 1)
        res = stages.stage_a(parent, rehearsal=True, power_cuts=3)
        self.assertTrue(res.passed, res.render())
        self.assertEqual(check(res, 'Session count').detail, '4 sessions for 3 cuts')
        wrong = stages.stage_a(parent, rehearsal=True, power_cuts=10)
        self.assertEqual(check(wrong, 'Session count').status, 'FAIL')
        self.assertIn('count the power cuts', check(wrong, 'Session count').next)

    def test_power_cut_with_stalled_sync_fails(self):
        parent = self.tmp / 'cuts2'
        bench.stage_a_set(parent, 12.0, session_number=1, clean_close=False)
        bench.stage_a_set(parent, 12.0, session_number=2, clean_close=False, sync_ok=False, seed=9)
        res = stages.stage_a(parent, rehearsal=True, power_cuts=1)
        names = [c.name for c in res.failed]
        self.assertTrue(any(n.endswith('Sync cadence') for n in names), res.render())


class StageBTests(Temp):
    def test_frame_imu_passes(self):
        res = stages.stage_b(self.session({'frame_imu': {}}), rehearsal=True)
        self.assertTrue(res.passed, res.render())
        self.assertIn('+z is up', check(res, 'frame IMU 1 g at rest').detail)

    def test_absent_frame_imu_message_is_plain(self):
        res = stages.stage_b(self.session({}), rehearsal=True)
        c = check(res, 'frame IMU identity')
        self.assertEqual(c.status, 'FAIL')
        self.assertIn('ABSENT', c.detail)
        self.assertIn('STEMMA QT cable', c.next)
        self.assertIn('pins 18 (SDA, blue) and 19 (SCL, yellow)', c.next)
        self.assertIn('power LED', c.next)
        self.assertIn('0x6A or 0x6B', c.why)

    def test_wrong_id_and_config_mismatch(self):
        res = stages.stage_b(self.session({'frame_imu': {'status': 'WRONG_ID', 'who_am_i': '0x69'}}), rehearsal=True)
        self.assertIn('identity byte', check(res, 'frame IMU identity').why)
        res = stages.stage_b(self.session({'frame_imu': {'readback': {'CTRL1_XL': '0x60'}}}), rehearsal=True)
        c = check(res, 'frame IMU config readback')
        self.assertEqual(c.status, 'FAIL')
        self.assertIn('accel_range_g: chip holds 2', c.detail)

    def test_wrong_gravity_and_spinning_gyro(self):
        res = stages.stage_b(self.session({'frame_imu': {'accel_g': (0.0, 0.0, 0.6)}}), rehearsal=True)
        c = check(res, 'frame IMU 1 g at rest')
        self.assertEqual(c.status, 'FAIL')
        self.assertIn('0.600 g', c.detail)
        self.assertIn('Keep the rig completely still', c.next)
        res = stages.stage_b(self.session({'frame_imu': {'gyro_dps': (20.0, 0.0, 0.0)}}), rehearsal=True)
        self.assertEqual(check(res, 'frame IMU gyro at rest').status, 'FAIL')

    def test_stuck_and_rate(self):
        res = stages.stage_b(self.session({'frame_imu': {'stuck_from_s': 10.0}}), rehearsal=True)
        self.assertEqual(check(res, 'frame IMU stuck').status, 'FAIL')
        res = stages.stage_b(self.session({'frame_imu': {'ppm': 50000}}), rehearsal=True)
        c = check(res, 'frame IMU rate')
        self.assertEqual(c.status, 'FAIL')
        self.assertIn('pins 18 SDA, 19 SCL', c.next)
        self.assertIn('no data-ready wire', c.next)

    @staticmethod
    def _ppm_for(rate_factor):
        """bench_session 'ppm' that makes the measured rate rate_factor times the nominal (ppm stretches the period)."""
        return (1 / rate_factor - 1) * 1e6

    def test_trim_decode_follows_ds13012_table_139(self):
        from tools.bringup import decode
        self.assertEqual(decode.ism330dhcx_freq_fine({'INTERNAL_FREQ_FINE': '0x2D'}), 45)
        self.assertEqual(decode.ism330dhcx_freq_fine({'INTERNAL_FREQ_FINE': '0xD3'}), -45)   # two's complement
        self.assertEqual(decode.ism330dhcx_freq_fine({'INTERNAL_FREQ_FINE': '0x80'}), -128)
        self.assertIsNone(decode.ism330dhcx_freq_fine({'CTRL1_XL': '0x68'}))
        self.assertIsNone(decode.ism330dhcx_freq_fine({'INTERNAL_FREQ_FINE': None}))
        self.assertEqual(decode.ism330dhcx_odr_code({'CTRL1_XL': '0x68'}), 0x6)
        self.assertEqual(decode.ism330dhcx_odr_code({}, 833.0), 0x7)
        # Real board S00006/S00007 (416 Hz) and S00008 (208 Hz), trim 0x2D: 444.81 and 222.41 Hz.
        self.assertAlmostEqual(decode.ism330dhcx_trimmed_odr(0x6, 45), 6667 * 1.0675 / 16, places=6)
        self.assertAlmostEqual(decode.ism330dhcx_trimmed_odr(0x6, 45), 444.81, places=2)
        self.assertAlmostEqual(decode.ism330dhcx_trimmed_odr(0x5, 45), 222.41, places=2)
        self.assertAlmostEqual(decode.ism330dhcx_trimmed_odr(0xA, 0), 6667.0)

    def test_rate_passes_at_plus_6_9_percent_with_its_trim(self):
        expected = 6667 * (1 + 0.0015 * 45) / 16
        spec = {'ppm': self._ppm_for(expected / 416.0), 'readback': {'INTERNAL_FREQ_FINE': '0x2D'}}
        res = stages.stage_b(self.session({'frame_imu': spec}), rehearsal=True)
        c = check(res, 'frame IMU rate')
        self.assertEqual(c.status, 'PASS', res.render())
        self.assertIn('444.81 Hz expected', c.detail)
        self.assertIn('nominal 416 Hz', c.detail)
        self.assertIn('INTERNAL_FREQ_FINE +45 (0x2D)', c.detail)
        self.assertIn('vs nominal', c.detail)
        self.assertTrue(res.passed, res.render())

    def test_negative_trim_is_signed(self):
        expected = 6667 * (1 - 0.0015 * 45) / 16
        spec = {'ppm': self._ppm_for(expected / 416.0), 'readback': {'INTERNAL_FREQ_FINE': '0xD3'}}
        c = check(stages.stage_b(self.session({'frame_imu': spec}), rehearsal=True), 'frame IMU rate')
        self.assertEqual(c.status, 'PASS', c.detail)
        self.assertIn('INTERNAL_FREQ_FINE -45 (0xD3)', c.detail)

    def test_rate_fails_when_the_trim_does_not_explain_it(self):
        spec = {'ppm': self._ppm_for(1.069), 'readback': {'INTERNAL_FREQ_FINE': '0x00'}}
        res = stages.stage_b(self.session({'frame_imu': spec}), rehearsal=True)
        c = check(res, 'frame IMU rate')
        self.assertEqual(c.status, 'FAIL', c.detail)
        self.assertIn('limit 2.0%', c.detail)
        self.assertIn('INTERNAL_FREQ_FINE +0 (0x00)', c.detail)
        self.assertIn('factory trim', c.why)

    def test_rate_without_trim_warns_inside_st_spread_and_fails_beyond(self):
        spec = {'ppm': self._ppm_for(1.069), 'readback': {'INTERNAL_FREQ_FINE': None}}
        res = stages.stage_b(self.session({'frame_imu': spec}), rehearsal=True)
        c = check(res, 'frame IMU rate')
        self.assertEqual(c.status, 'WARN', c.detail)
        self.assertIn('INTERNAL_FREQ_FINE not in the header', c.detail)
        self.assertIn('+6.90%', c.detail)
        self.assertIn('trim is unknown', c.why)
        self.assertEqual(res.failed, [], res.render())
        spec = {'ppm': self._ppm_for(1.12), 'readback': {'INTERNAL_FREQ_FINE': None}}
        c = check(stages.stage_b(self.session({'frame_imu': spec}), rehearsal=True), 'frame IMU rate')
        self.assertEqual(c.status, 'FAIL', c.detail)
        self.assertIn('beyond ST', c.detail)
        spec = {'readback': {'INTERNAL_FREQ_FINE': None}}   # on the nominal rate: no warning needed
        c = check(stages.stage_b(self.session({'frame_imu': spec}), rehearsal=True), 'frame IMU rate')
        self.assertEqual(c.status, 'PASS', c.detail)

    def test_drill_imu_rate_uses_its_trim_too(self):
        expected = 6667 * (1 + 0.0015 * 45) / 8
        spec = {'ppm': self._ppm_for(expected / 833.0), 'readback': {'INTERNAL_FREQ_FINE': '0x2D'}}
        res = stages.stage_d(self.session({'drill_imu': spec}), rehearsal=True)
        c = check(res, 'drill IMU rate')
        self.assertEqual(c.status, 'PASS', res.render())
        self.assertIn('nominal 833 Hz', c.detail)

    def test_synth_build_on_a_sensor_stage(self):
        path = self.session({'frame_imu': {}}, build='synth', firmware_name='orbital-daq-logger')
        res = stages.stage_b(path)
        c = check(res, 'frame IMU identity')
        self.assertEqual(c.status, 'FAIL')
        self.assertIn('SYNTH build', c.why)
        self.assertIn('--variant default', c.next)


class StageCTests(Temp):
    pushes = {'axial_adc': {'push': (12, 15, 60000)}, 'torque_adc': {'push': (18, 21, -45000)}}

    def test_both_cells_pass_with_push_and_estimate(self):
        res = stages.stage_c(self.session(self.pushes), rehearsal=True, capacity_n=196.0)
        self.assertTrue(res.passed, res.render())
        noise = check(res, 'axial load cell ADC noise')
        self.assertIn('N RMS for a 196 N cell', noise.detail)
        self.assertIn('fraction_of_rated_output', noise.data['estimate'])
        self.assertTrue(any('2.0 mV/V' in n for n in res.notes))
        self.assertIn('went down', check(res, 'torque load cell ADC push response').detail)

    def test_no_push_is_a_fail_with_instructions(self):
        res = stages.stage_c(self.session({'axial_adc': {}, 'torque_adc': self.pushes['torque_adc']}), rehearsal=True)
        c = check(res, 'axial load cell ADC push response')
        self.assertEqual(c.status, 'FAIL')
        self.assertIn('hands off for 10 s', c.next)
        skipped = stages.stage_c(self.session({'axial_adc': {}, 'torque_adc': {}}), rehearsal=True, push=False)
        self.assertTrue(skipped.passed, skipped.render())
        self.assertEqual(check(skipped, 'axial load cell ADC push response').status, 'SKIP')

    def test_open_bridge_noise_clip_and_absent(self):
        res = stages.stage_c(self.session({'axial_adc': {'offset': 8_000_000}, 'torque_adc': {'noise': 30000}}),
                             rehearsal=True, push=False)
        self.assertIn('bridge wire is disconnected', check(res, 'axial load cell ADC offset').why)
        self.assertEqual(check(res, 'torque load cell ADC noise').status, 'FAIL')
        res = stages.stage_c(self.session({'axial_adc': {'clip_at_s': 10.0}}), rehearsal=True, cells=('axial_adc',),
                             push=False)
        self.assertEqual(check(res, 'axial load cell ADC clipping').status, 'FAIL')
        res = stages.stage_c(self.session({'axial_adc': self.pushes['axial_adc']}), rehearsal=True)
        c = check(res, 'torque load cell ADC identity')
        self.assertEqual(c.status, 'FAIL')
        self.assertIn('SDA to pin 25', c.next)


class StageDTests(Temp):
    def test_wire1_default_and_spi_build_pass(self):
        res = stages.stage_d(self.session({'drill_imu': {}}), rehearsal=True)
        self.assertTrue(res.passed, res.render())
        self.assertIn('833.0 Hz', check(res, 'drill IMU config readback').detail)
        self.assertIn('ISM330DHCX on Wire1 at 0x6A', check(res, 'drill IMU identity').detail)
        res = stages.stage_d(self.session({'drill_imu': {}}, build='drill_spi'), rehearsal=True)
        self.assertTrue(res.passed, res.render())
        self.assertIn('1666.0 Hz', check(res, 'drill IMU config readback').detail)

    def test_absent_drill_imu_hints_differ_by_bus(self):
        i2c = check(stages.stage_d(self.session({}), rehearsal=True), 'drill IMU identity')
        self.assertIn('Wire1 (pins 17 SDA and 16 SCL', i2c.why)
        self.assertIn('frame IMU only', i2c.next)
        spi = check(stages.stage_d(self.session({}, build='drill_spi'), rehearsal=True), 'drill IMU identity')
        self.assertIn('CS pin 10', spi.why)
        self.assertIn('back on Wire1', spi.next)

    def test_missing_drill_imu_does_not_stop_the_frame_imu(self):
        """Fallback per the team rule of 2026-11-22: the drill IMU is ABSENT, the frame IMU still passes."""
        path = self.session({'frame_imu': {}})
        self.assertTrue(stages.stage_b(path, rehearsal=True).passed)
        self.assertEqual(check(stages.stage_d(path, rehearsal=True), 'drill IMU identity').status, 'FAIL')

    def test_lsm6dso_identity_is_rejected(self):
        header_spec = {'frame_imu': {}}
        path = self.session(header_spec)
        # A REAL header naming the old part's WHO_AM_I must fail the identity check.
        from tools.bringup import decode
        decl = {'status': 'FOUND', 'provenance': 'REAL', 'part': 'ISM330DHCX', 'bus': 'Wire', 'address': '0x6A',
                'identity': {'WHO_AM_I': '0x6C'}}
        res = stages.StageResult('stage-b', 't', str(path))
        self.assertIsNone(stages.check_device_identity(res, {'sources': {'frame_imu': decl}}, 'frame_imu', False))
        self.assertIn('is not 0x6b (ISM330DHCX)', res.checks[-1].detail)
        decl['identity'] = {'WHO_AM_I': hex(decode.ISM330DHCX_WHO_AM_I)}
        res = stages.StageResult('stage-b', 't', str(path))
        self.assertIsNotNone(stages.check_device_identity(res, {'sources': {'frame_imu': decl}}, 'frame_imu', False))

    def test_drill_gap_fails_loss(self):
        res = stages.stage_d(self.session({'drill_imu': {'gap': (6.0, 40)}}), rehearsal=True)
        c = check(res, 'drill IMU loss')
        self.assertEqual(c.status, 'FAIL')
        self.assertIn('40 records missing', c.detail)


class StageETests(Temp):
    def test_power_and_hall_pass(self):
        res = stages.stage_e(self.session({'power': {}}, hall_edges=(5, 6, 7, 8)), rehearsal=True, expect_hall=True)
        self.assertTrue(res.passed, res.render())
        self.assertIn('4 Hall edges', check(res, 'Hall input').detail)
        self.assertIn('motor off', check(res, 'RPM pulses').detail)

    def test_eeprom_failure_absent_power_and_missing_hall(self):
        res = stages.stage_e(self.session({'power': {'eeprom': 0xFFFFFFFF}}), rehearsal=True, expect_hall=True)
        self.assertEqual(check(res, 'power sensor EEPROM readback').status, 'FAIL')
        c = check(res, 'Hall input')
        self.assertEqual(c.status, 'FAIL')
        self.assertIn('wave the magnet', c.next)
        res = stages.stage_e(self.session({}), rehearsal=True)
        self.assertIn('high-current terminals', check(res, 'power sensor identity').next)
        self.assertEqual(check(res, 'Hall input').status, 'WARN')


class PortsTests(unittest.TestCase):
    def port(self, device, vid, pid, desc='USB Serial Device'):
        return SimpleNamespace(device=device, vid=vid, pid=pid, description=desc, serial_number='123')

    def test_flags_the_teensy_and_never_opens(self):
        with mock.patch('serial.Serial', side_effect=AssertionError('a port was opened')):
            res = live.ports(lambda: [self.port('COM3', 0x0403, 0x6001), self.port('COM5', 0x16C0, 0x0483)])
        self.assertTrue(res.passed, res.render())
        self.assertEqual(check(res, 'Teensy found').detail, 'COM5 (USB 16C0:0483)')
        self.assertIn('--port COM5', res.next_step())

    def test_no_teensy_other_usb_type_and_two_teensies(self):
        res = live.ports(lambda: [self.port('COM3', 0x0403, 0x6001)])
        self.assertIn('charge-only', check(res, 'Teensy found').why)
        res = live.ports(lambda: [self.port('COM4', 0x16C0, 0x048B)])
        self.assertIn('another USB type', check(res, 'Teensy found').detail)
        res = live.ports(lambda: [self.port('COM4', 0x16C0, 0x0483), self.port('COM6', 0x16C0, 0x0483)])
        self.assertIn('Unplug every Teensy except the logger', check(res, 'Teensy found').next)


class ListenTests(unittest.TestCase):
    def listen(self, fx, seconds=12.0, expect=(), rehearsal=True):
        return live.listen('FIXTURE', seconds, list(expect), rehearsal, transport_factory=fx.factory, clock=fx.clock)

    def test_fixture_stream_passes(self):
        res = self.listen(fixture_usb.SteppedFixture(), expect=['frame_imu', 'axial_adc'])
        self.assertTrue(res.passed, res.render())
        self.assertTrue(res.synthetic)
        self.assertAlmostEqual(res.facts['usb_rate_hz'], 50.0, delta=0.5)
        self.assertIn('session S00001', check(res, 'SD card').detail)

    def test_late_hello_and_old_drop_total_are_not_failures(self):
        # Real Teensy 2026-11-22: the first hello came 3.5 s into the listen (lines before it are not counted) and
        # the device drop total was large but constant. The old check divided by the whole listen time and
        # reported 39.7 lines/s FAIL while the raw stream had 50.1 lines/s and no sequence gaps.
        class LateHello(fixture_usb.SteppedFixture):
            def read(self, n=4096):
                self.stream.usb_dropped_lines = 8081
                lines = []
                if self.reads == 200 or (self.reads > 200 and self.reads % 250 == 0):
                    lines.append(self.stream.hello())
                lines.append(self.stream.sample())
                if self.reads % 50 == 49:
                    lines.append(self.stream.health())
                self.reads += 1
                self.now += 0.02
                return b''.join(lines)

        res = self.listen(LateHello())
        self.assertEqual(check(res, 'USB rate').status, 'PASS', res.render())
        self.assertAlmostEqual(res.facts['usb_rate_hz'], 50.0, delta=0.5)
        self.assertEqual(check(res, 'USB drops').status, 'INFO')
        self.assertIn('none during this listen', check(res, 'USB drops').detail)

    def test_sd_golden_crc_and_silence(self):
        res = self.listen(fixture_usb.SteppedFixture(sd_ok=False, golden_ok=False))
        self.assertIn('push the microSD card fully', check(res, 'SD card').next)
        self.assertEqual(check(res, 'Golden self-test').status, 'FAIL')
        res = self.listen(fixture_usb.SteppedFixture(corrupt_every=10))
        self.assertEqual(check(res, 'Line CRC').status, 'FAIL')

        class Silent(fixture_usb.SteppedFixture):
            def read(self, n=4096):
                self.now += 0.1
                return b''

        res = self.listen(Silent(), seconds=5)
        self.assertIn('wrong port', check(res, 'Hello').why)

    def test_expected_device_absent_and_open_failure(self):
        fx = fixture_usb.SteppedFixture(fixture_usb.PushStream(absent={'frame_ax', 'frame_ay', 'frame_az', 'frame_gx',
                                                                        'frame_gy', 'frame_gz'}))
        res = self.listen(fx, expect=['frame_imu'])
        self.assertIn('STEMMA QT cable', check(res, 'frame IMU live').next)

        def refuse(port, settings):
            raise OSError('access denied')

        res = live.listen('COM9', 1, transport_factory=refuse)
        self.assertIn('another program', check(res, 'Open port').why)

    def test_default_transport_is_the_read_only_host_opener(self):
        fake = mock.MagicMock()
        fake.read.return_value = b''
        with mock.patch('serial.Serial', return_value=fake) as ctor:
            session = live.LiveSession('COM42')
            session.collect(0)
            session.close()
        kwargs = ctor.call_args.kwargs
        self.assertIsNone(kwargs['port'])                    # port assigned after DTR/RTS are set
        self.assertIs(fake.dtr, False)
        self.assertIs(fake.rts, False)
        self.assertEqual(fake.port, 'COM42')
        fake.open.assert_called_once()
        fake.write.assert_not_called()


class CliTests(Temp):
    def run_cli(self, argv, transport=None):
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            rc = cli.main(argv, transport)
        return rc, out.getvalue(), err.getvalue()

    def test_stage_b_cli_saves_json_and_exit_codes(self):
        path = self.session({'frame_imu': {}})
        rc, out, _ = self.run_cli(['stage-b', '--session', str(path), '--rehearsal', '--out', str(self.tmp / 'res')])
        self.assertEqual(rc, 0, out)
        saved = json.loads(next((self.tmp / 'res').glob('stage-b_*.json')).read_text(encoding='utf-8'))
        self.assertEqual(saved['result'], 'PASS')
        self.assertEqual(saved['label'], 'SYNTHETIC REHEARSAL: not hardware evidence')
        rc, out, _ = self.run_cli(['stage-b', '--session', str(path), '--out', str(self.tmp / 'res')])
        self.assertEqual(rc, 1)
        self.assertIn('RESULT: FAIL', out)
        rc, _, err = self.run_cli(['stage-b', '--session', str(self.tmp / 'nope')])
        self.assertEqual(rc, 2)
        self.assertIn('not found', err)

    def test_default_result_folder_sits_beside_the_session(self):
        path = self.session({'frame_imu': {}})
        rc, out, _ = self.run_cli(['stage-b', '--session', str(path), '--rehearsal'])
        self.assertEqual(rc, 0)
        self.assertTrue(list((path / 'bringup').glob('stage-b_*.json')))

    def test_results_are_never_written_inside_the_repo(self):
        res = report.StageResult('ports', 'x')
        with self.assertRaises(ValueError):
            report.save(res, ROOT / 'docs' / 'should-not-exist.json')
        self.assertFalse((ROOT / 'docs' / 'should-not-exist.json').exists())

    def test_stage_c_live_guided_push(self):
        # listen 10 s (500 lines), then axial: rest 250, push 250; torque: rest 250, push 250
        stream = fixture_usb.PushStream(pushes=[('axial_counts', 760, 990, 50000), ('torque_counts', 1260, 1490, -30000)])
        fx = fixture_usb.SteppedFixture(stream)
        with mock.patch.object(live.time, 'monotonic', fx.clock):
            rc, out, _ = self.run_cli(['stage-c', '--port', 'FIXTURE', '--rehearsal', '--out', str(self.tmp / 'r')],
                                      fx.factory)
        self.assertEqual(rc, 0, out)
        self.assertIn('PUSH NOW on the axial load cell', out)
        self.assertIn('Live: axial live push', out)
        stream = fixture_usb.PushStream()
        fx = fixture_usb.SteppedFixture(stream)
        with mock.patch.object(live.time, 'monotonic', fx.clock):
            rc, out, _ = self.run_cli(['stage-c', '--port', 'FIXTURE', '--rehearsal', '--cell', 'axial', '--out',
                                       str(self.tmp / 'r')], fx.factory)
        self.assertEqual(rc, 1)
        self.assertIn('no response', out)


HEX = ':020000040000FA\n:0400000001020304F2\n:00000001FF\n'


class FlashOffWindowsTests(unittest.TestCase):
    def test_flash_script_refuses_where_no_toolchain_is_pinned_and_runs_nothing(self):
        calls = []
        out = io.StringIO()
        with mock.patch.object(flash, 'sys', SimpleNamespace(platform='linux')), \
                mock.patch.object(flash, 'core_paths', side_effect=AssertionError('toolchain looked up')):
            rc = flash.main(['--variant', 'synth', '--i-have-the-board'], runner=lambda *a, **k: calls.append(a),
                            builder=calls.append, input_fn=calls.append, say=lambda s: out.write(s + '\n'))
        self.assertEqual(rc, flash.EXIT_REFUSED)
        self.assertEqual(calls, [])
        self.assertIn('REFUSED', out.getvalue())
        self.assertIn('Windows and macOS only', out.getvalue())


def fake_core(folder, exe_suffix=''):
    """A Teensy core folder shaped like the installed 1.62.0 (platform.txt upload recipe, boards.txt,
    teensy-tools/teensy_post_compile), so the flash script's plan and command can be tested anywhere."""
    tools = Path(folder) / 'arduino'
    teensy = tools / 'data' / 'packages' / 'teensy'
    platform = teensy / 'hardware' / 'avr' / '1.62.0'
    platform.mkdir(parents=True)
    (platform / 'platform.txt').write_text(
        'tools.teensyloader.cmd.path={runtime.tools.teensy-tools.path}\n'
        'tools.teensyloader.upload.pattern="{cmd.path}/teensy_post_compile" "-file={build.project_name}" '
        '"-path={build.path}" "-tools={cmd.path}" "-board={build.board}" -reboot "-port={serial.port}" '
        '"-portlabel={serial.port.label}" "-portprotocol={serial.port.protocol}"\n', encoding='utf-8')
    (platform / 'boards.txt').write_text('teensy41.upload.tool=teensyloader\nteensy41.build.board=TEENSY41\n',
                                         encoding='utf-8')
    loader = teensy / 'tools' / 'teensy-tools' / '1.62.0'
    loader.mkdir(parents=True)
    (loader / ('teensy_post_compile' + exe_suffix)).write_bytes(b'fake uploader')
    (tools / 'toolchain-receipt.json').write_text(json.dumps({'teensy_core_version': '1.62.0'}), encoding='utf-8')
    return tools


class FlashOnMacTests(unittest.TestCase):
    """The flash script on macOS (platform patched) against a fake Teensy core: the same plan, the same two
    safety questions, the core's upload recipe with a /dev/cu. port, and --hex for a HEX built elsewhere.
    The uploader is mocked; nothing is flashed."""
    PORT = '/dev/cu.usbmodem14201'

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.tools = fake_core(self.root)
        self.fw = self.root / 'fw'
        self.fw.mkdir()
        (self.fw / 'a.cpp').write_text('int x;', encoding='utf-8')
        art = self.root / 'art'
        art.mkdir()
        self.hex = art / 'orbital_daq_logger.ino.hex'
        self.hex.write_text(HEX, encoding='ascii')
        self.receipt = self.root / 'receipt.json'
        self.receipt.write_text(json.dumps({
            'source_files': [{'path': 'fw/a.cpp', 'sha256': flash.sha256(self.fw / 'a.cpp')}],
            'builds': [{'variant': 'synth', 'wextra': False, 'returncode': 0, 'warnings_own_files': [],
                        'artifacts': [{'path': 'art/orbital_daq_logger.ino.hex', 'sha256': flash.sha256(self.hex)}]}]}),
            encoding='utf-8')
        self.calls = []
        patcher = mock.patch.object(flash, 'sys', SimpleNamespace(platform='darwin', path=sys.path))
        patcher.start()
        self.addCleanup(patcher.stop)

    def tearDown(self):
        self._tmp.cleanup()

    def runner(self, cmd, **kw):
        self.calls.append(('run', cmd, kw))
        return SimpleNamespace(returncode=0, stdout='SYNTHETIC mocked uploader output', stderr='')

    def main(self, argv, answers=('yes', 'no'), tools=None):
        it = iter(answers)
        out = io.StringIO()

        def ask(prompt):
            self.calls.append(('ask', prompt))
            return next(it)
        rc = flash.main(argv + ['--out', str(self.root / 'out')], runner=self.runner, input_fn=ask,
                        builder=lambda v: self.calls.append(('build', v)), say=lambda s: out.write(s + '\n'),
                        tools=tools or self.tools, receipt_path=self.receipt, root=self.root, firmware_dir=self.fw)
        return rc, out.getvalue()

    def test_plan_only_without_the_flag(self):
        rc, out = self.main(['--variant', 'synth'])
        self.assertEqual(rc, flash.EXIT_REFUSED)
        self.assertEqual(self.calls, [])
        self.assertIn('teensy_post_compile', out)
        self.assertIn('no --port given', out)
        self.assertFalse((self.root / 'out').exists())

    def test_confirmed_flash_uses_the_core_recipe_with_a_cu_port(self):
        rc, out = self.main(['--variant', 'synth', '--i-have-the-board', '--port', self.PORT])
        self.assertEqual(rc, 0, out)
        self.assertEqual([c[0] for c in self.calls], ['ask', 'ask', 'run'])
        self.assertIn('USB cable the ONLY power source', self.calls[0][1])
        self.assertIn('motor driver', self.calls[1][1])
        cmd = self.calls[-1][1]
        self.assertEqual(Path(cmd[0]).name, 'teensy_post_compile')                 # no .exe on a Mac
        self.assertTrue(Path(cmd[0]).is_relative_to(self.tools.resolve()))
        for arg in ('-file=orbital_daq_logger.ino', '-board=TEENSY41', '-reboot', f'-port={self.PORT}',
                    f'-portlabel={self.PORT}', '-portprotocol=serial'):
            self.assertIn(arg, cmd)
        staging = Path(next(a for a in cmd if a.startswith('-path='))[6:])
        record = json.loads((staging / 'flash_record.json').read_text(encoding='utf-8'))
        self.assertEqual((record['platform'], record['prebuilt_hex']), ('darwin', False))
        self.assertIn('.venv/bin/python -m tools.bringup ports', out)

    def test_wrong_safety_answers_refuse(self):
        rc, out = self.main(['--variant', 'synth', '--i-have-the-board'], ('yes', 'yes'))
        self.assertEqual(rc, flash.EXIT_REFUSED)
        self.assertNotIn('run', [c[0] for c in self.calls])

    def test_missing_toolchain_points_at_setup_command(self):
        rc, out = self.main(['--variant', 'synth', '--i-have-the-board'], tools=self.root / 'none')
        self.assertEqual(rc, 2)
        self.assertEqual(self.calls, [])
        self.assertIn('Setup.command --firmware', out)

    def test_prebuilt_hex_prints_its_sha256_and_checks_an_expected_one(self):
        other = self.root / 'elsewhere' / 'motor.hex'
        other.parent.mkdir()
        other.write_text(HEX, encoding='ascii')
        digest = flash.sha256(other)
        rc, out = self.main(['--hex', str(other)])                                # plan only
        self.assertEqual(rc, flash.EXIT_REFUSED)
        self.assertIn(f'SHA-256: {digest}', out)
        self.assertIn('prebuilt HEX', out)
        rc, out = self.main(['--hex', str(other), '--hex-sha256', '0' * 64, '--i-have-the-board'])
        self.assertEqual(rc, flash.EXIT_REFUSED)
        self.assertEqual(self.calls, [])                                          # refused before any question
        rc, out = self.main(['--hex', str(other), '--hex-sha256', digest.upper(), '--i-have-the-board'])
        self.assertEqual(rc, 0, out)
        self.assertEqual([c[0] for c in self.calls], ['ask', 'ask', 'run'])        # same questions, no build
        staging = Path(next(a for a in self.calls[-1][1] if a.startswith('-path='))[6:])
        self.assertEqual(flash.sha256(staging / 'orbital_daq_logger.ino.hex'), digest)
        self.assertTrue(staging.name.startswith('flash-hex-'))
        record = json.loads((staging / 'flash_record.json').read_text(encoding='utf-8'))
        self.assertEqual((record['prebuilt_hex'], record['variant'], record['sha256']), (True, None, digest))

    def test_prebuilt_hex_must_be_valid_and_excludes_rebuild(self):
        bad = self.root / 'bad.hex'
        bad.write_text(':0400000001020304F2\n', encoding='ascii')               # no end-of-file record
        rc, out = self.main(['--hex', str(bad), '--i-have-the-board'])
        self.assertEqual(rc, 2)
        self.assertIn('truncated', out)
        rc, _ = self.main(['--hex', str(self.hex), '--rebuild'])
        self.assertEqual(rc, 2)
        self.assertEqual(self.calls, [])
        with self.assertRaises(SystemExit), redirect_stderr(io.StringIO()):
            self.main(['--hex', str(self.hex), '--variant', 'synth'])          # one or the other


@unittest.skipUnless(sys.platform == 'win32', 'uses the Teensy core and the recorded HEX files in .tools/arduino of '
                                              'the Windows PC; FlashOnMacTests covers macOS with a fake core')
class FlashTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.fw = self.root / 'fw'
        self.fw.mkdir()
        (self.fw / 'a.cpp').write_text('int x;', encoding='utf-8')
        art = self.root / 'art'
        art.mkdir()
        self.hex = art / 'orbital_daq_logger.ino.hex'
        self.hex.write_text(HEX, encoding='ascii')
        self.receipt = self.root / 'receipt.json'
        self.write_receipt(flash.sha256(self.hex))
        self.calls = []

    def tearDown(self):
        self._tmp.cleanup()

    def write_receipt(self, hex_sha):
        self.receipt.write_text(json.dumps({
            'source_files': [{'path': 'fw/a.cpp', 'sha256': flash.sha256(self.fw / 'a.cpp')}],
            'builds': [{'variant': 'synth', 'wextra': False, 'returncode': 0, 'warnings_own_files': [],
                        'artifacts': [{'path': 'art/orbital_daq_logger.ino.hex', 'sha256': hex_sha}]}]}),
            encoding='utf-8')

    def runner(self, cmd, **kw):
        self.calls.append(('run', cmd, kw))
        return SimpleNamespace(returncode=0, stdout='SYNTHETIC mocked uploader output', stderr='')

    def builder(self, variant):
        self.calls.append(('build', variant))
        return {'path': self.hex, 'sha256': flash.sha256(self.hex), 'bytes': self.hex.stat().st_size}

    def main(self, argv, answers=('yes', 'no')):
        it = iter(answers)
        out = io.StringIO()

        def ask(prompt):
            self.calls.append(('ask', prompt))
            return next(it)

        rc = flash.main(argv + ['--out', str(self.root / 'out')], runner=self.runner, input_fn=ask,
                        builder=self.builder, say=lambda s: out.write(s + '\n'), receipt_path=self.receipt,
                        root=self.root, firmware_dir=self.fw)
        return rc, out.getvalue()

    def test_without_the_flag_nothing_is_executed(self):
        with mock.patch('subprocess.run', side_effect=AssertionError('subprocess called')), \
                mock.patch('subprocess.Popen', side_effect=AssertionError('subprocess called')):
            rc, out = self.main(['--variant', 'synth'])
            (self.fw / 'a.cpp').write_text('changed', encoding='utf-8')      # stale: would need a rebuild
            rc2, out2 = self.main(['--variant', 'synth'])
        self.assertEqual((rc, rc2), (flash.EXIT_REFUSED, flash.EXIT_REFUSED))
        self.assertEqual(self.calls, [])
        self.assertIn(str(self.hex), out)
        self.assertIn('REFUSED', out)
        self.assertIn('will be rebuilt first', out2)
        self.assertFalse((self.root / 'out').exists())

    def test_wrong_safety_answers_refuse(self):
        for answers in (('no', 'no'), ('yes', 'yes'), ('YES', 'maybe')):
            self.calls = []
            rc, out = self.main(['--variant', 'synth', '--i-have-the-board'], answers)
            self.assertEqual(rc, flash.EXIT_REFUSED, answers)
            self.assertEqual([c[0] for c in self.calls], ['ask', 'ask'])
            self.assertIn('Nothing was uploaded', out)

    def test_confirmed_flash_runs_the_core_uploader_once_with_the_staged_hex(self):
        rc, out = self.main(['--variant', 'synth', '--i-have-the-board', '--port', 'COM7'])
        self.assertEqual(rc, 0, out)
        runs = [c for c in self.calls if c[0] == 'run']
        self.assertEqual(len(runs), 1)
        cmd = runs[0][1]
        self.assertTrue(Path(cmd[0]).name.startswith('teensy_post_compile'))
        self.assertTrue(Path(cmd[0]).resolve().is_relative_to((ROOT / '.tools' / 'arduino').resolve()))
        staging = Path(next(a for a in cmd if a.startswith('-path='))[6:])
        self.assertEqual(flash.sha256(staging / 'orbital_daq_logger.ino.hex'), flash.sha256(self.hex))
        for arg in ('-file=orbital_daq_logger.ino', '-board=TEENSY41', '-reboot', '-port=COM7', '-portlabel=COM7',
                    '-portprotocol=serial'):
            self.assertIn(arg, cmd)
        record = json.loads((staging / 'flash_record.json').read_text(encoding='utf-8'))
        self.assertEqual(record['returncode'], 0)
        self.assertEqual(record['safety_confirmed'], {'usb_power_only': True, 'no_motor_driver': True})
        self.assertNotIn('build', [c[0] for c in self.calls])

    def test_stale_artifact_is_rebuilt_only_after_confirmation_and_failures_report(self):
        self.write_receipt('0' * 64)
        rc, out = self.main(['--variant', 'synth', '--i-have-the-board'])
        self.assertEqual(rc, 0, out)
        self.assertEqual([c[0] for c in self.calls], ['ask', 'ask', 'build', 'run'])
        self.assertFalse(any(a.startswith('-port') for a in self.calls[-1][1]))
        self.calls = []
        self.runner = lambda cmd, **kw: SimpleNamespace(returncode=1, stdout='', stderr='no board')
        rc, out = self.main(['--variant', 'synth', '--i-have-the-board'])
        self.assertEqual(rc, 1)
        self.assertIn('press the white button', out)

    def test_hex_validation_and_real_repo_plan(self):
        bad = self.root / 'bad.hex'
        bad.write_text(':0400000001020304F3\n:00000001FF\n', encoding='ascii')
        with self.assertRaises(flash.FlashError):
            flash.verify_hex(bad)
        bad.write_text(':0400000001020304F2\n', encoding='ascii')
        with self.assertRaises(flash.FlashError):
            flash.verify_hex(bad)
        self.assertEqual(flash.verify_hex(self.hex), 4)
        calls = []
        out = io.StringIO()
        rc = flash.main(['--variant', 'stall_synth'], runner=lambda *a, **k: calls.append(a), builder=calls.append,
                        input_fn=calls.append, say=lambda s: out.write(s + '\n'))
        self.assertEqual(rc, flash.EXIT_REFUSED)
        self.assertEqual(calls, [])
        self.assertIn('teensy_post_compile', out.getvalue())


class RehearsalTests(unittest.TestCase):
    def test_quick_rehearsal_passes_every_step(self):
        lines = []
        rc = rehearse.main(['--quick'], say=lines.append)
        text = '\n'.join(lines)
        self.assertEqual(rc, 0, text)
        self.assertIn('REHEARSAL: PASS (17/17 steps passed)', text)
        self.assertIn('SYNTHETIC REHEARSAL', text)

    def test_flash_plan_step_on_a_mac_without_firmware_tools_passes_and_runs_nothing(self):
        mac = SimpleNamespace(platform='darwin', path=sys.path)
        with tempfile.TemporaryDirectory() as folder, mock.patch.object(rehearse, 'sys', mac), \
                mock.patch.object(flash, 'sys', mac), mock.patch.object(flash, 'TOOLS', Path(folder) / 'none'), \
                mock.patch.object(flash, 'core_paths', side_effect=FileNotFoundError('no toolchain-receipt.json')):
            ok, text = rehearse.Rehearsal(Path(folder), quick=True, say=lambda *a: None).flash_plan()
        self.assertTrue(ok, text)
        self.assertIn('not set up on this Mac', text)


if __name__ == '__main__':
    unittest.main()
