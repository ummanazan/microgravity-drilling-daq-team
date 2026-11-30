"""IMU orientation estimate (imu_orientation.py): the Mahony filter on synthetic data, the at-rest gyro offset,
the live tracker inside the serial reader, the replay of a recorded run, and the server endpoints.

Every input here is SYNTHETIC: computed motion, or the orbital-daq/2 fixture over a loopback socket. No
physical port is opened. The raw stream and the recording must stay exactly as received.
"""
import json
import math
import socket
import sys
import tempfile
import threading
import time
import unittest
import urllib.request
from pathlib import Path

import serial

ROOT = Path(__file__).resolve().parents[1]
TMP = ROOT / '.test-tmp'
TMP.mkdir(exist_ok=True)
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / 'tools'))

import daq_protocol  # noqa: E402
import imu_orientation as imu  # noqa: E402
from daq_settings import Settings  # noqa: E402
from orbital_v2_stream import V2Stream  # noqa: E402
from portable_daq import RunStore  # noqa: E402
from serial_acquisition import SerialAcquisition  # noqa: E402

RATE = 50.0
DT = 1 / RATE


def gravity_in_sensor(q):
    """What an accelerometer at rest reads (in g) when the sensor has orientation q: earth +Z in sensor axes."""
    w, x, y, z = q
    return (2 * (x * z - w * y), 2 * (w * x + y * z), w * w - x * x - y * y + z * z)


def angle_between(a, b):
    """Rotation angle in degrees between two unit quaternions."""
    dot = abs(sum(p * q for p, q in zip(a, b)))
    return math.degrees(2 * math.acos(min(1.0, dot)))


def simulate(rate_dps, seconds, start=(1.0, 0.0, 0.0, 0.0), offset_dps=(0, 0, 0), **tracker_args):
    """Rotate at a constant body rate; feed the tracker 50 Hz samples (gyro = rate + offset, accel = gravity).
    Returns (tracker, true quaternion)."""
    channels = [{'id': 'frame_' + a, 'provenance': 'SYNTHETIC', 'scale': 1.0,
                 'scaled_unit': 'g' if a[0] == 'a' else 'dps'} for a in imu.AXES]
    tracker = imu.OrientationTracker(clock=lambda: 0.0, wall=lambda: 0.0, **tracker_args)
    tracker.configure(channels)
    truth = start
    step = imu.quat_from_rotation_vector(*(r * imu.DEG * DT for r in rate_dps))
    for k in range(int(round(seconds * RATE)) + 1):
        if k:
            truth = imu.quat_normalize(imu.quat_multiply(truth, step))
        a = gravity_in_sensor(truth)
        values = {'frame_ax': a[0], 'frame_ay': a[1], 'frame_az': a[2], 'frame_gx': rate_dps[0] + offset_dps[0],
                  'frame_gy': rate_dps[1] + offset_dps[1], 'frame_gz': rate_dps[2] + offset_dps[2]}
        tracker.update(k * DT, values, received=0.0, received_wall=0.0)
    return tracker, truth


class FilterTests(unittest.TestCase):
    def test_constant_rate_about_each_axis_gives_the_expected_angle(self):
        # 30 deg/s for 2 s from flat: 60 deg of roll, pitch or yaw.
        for axis, name in enumerate(('roll', 'pitch', 'yaw')):
            with self.subTest(axis=name):
                rate = [0.0, 0.0, 0.0]
                rate[axis] = 30.0
                tracker, truth = simulate(rate, 2.0)
                estimate = tracker.estimate('frame')
                self.assertAlmostEqual(estimate[name], 60.0, delta=0.5)
                self.assertLess(angle_between(estimate['q'], truth), 0.5)

    def test_fast_turn_tracks_the_true_orientation(self):
        # 200 deg/s about a skewed axis for 1.5 s: about 4 deg per 50 Hz step, gravity correction active.
        tracker, truth = simulate((120.0, -90.0, 130.0), 1.5)
        self.assertLess(angle_between(tracker.estimate('frame')['q'], truth), 1.0)

    def test_at_rest_converges_to_gravity_from_a_wrong_start(self):
        f = imu.MahonyFilter()
        tilt = imu.quat_from_euler(20.0, -10.0, 0.0)
        accel = gravity_in_sensor(tilt)
        f.update((0, 0, 0), accel, 0.0)                        # starts from gravity
        f.q = imu.quat_from_euler(-35.0, 25.0, 0.0)            # then knocked 50 deg off
        for _ in range(int(10 * RATE)):
            f.update((0, 0, 0), accel, DT, accel_norm=1.0)
        roll, pitch, _ = imu.quat_to_euler(f.q)
        self.assertAlmostEqual(roll, 20.0, delta=0.2)
        self.assertAlmostEqual(pitch, -10.0, delta=0.2)

    def test_known_tilt_gives_roll_and_pitch_at_once_and_flat_chip_up_is_level(self):
        for roll, pitch in ((25.0, -15.0), (0.0, 0.0), (-60.0, 40.0), (170.0, 5.0)):
            with self.subTest(roll=roll, pitch=pitch):
                tracker, _ = simulate((0, 0, 0), 3.0, start=imu.quat_from_euler(roll, pitch, 0.0))
                e = tracker.estimate('frame')
                self.assertAlmostEqual(e['roll'], roll, delta=0.1)
                self.assertAlmostEqual(e['pitch'], pitch, delta=0.1)
        # Board flat, chip up: accel z = +1 g, so roll = pitch = 0.
        self.assertEqual(gravity_in_sensor((1.0, 0.0, 0.0, 0.0)), (0.0, 0.0, 1.0))

    def test_gyro_offset_is_learned_at_rest_and_yaw_stops_drifting(self):
        offset = (0.31, -0.25, -0.61)    # the size measured on the real board (SD session S00013, at rest)
        learning, _ = simulate((0, 0, 0), 60.0, offset_dps=offset)
        plain, _ = simulate((0, 0, 0), 60.0, offset_dps=offset, learn_offset=False)
        self.assertLess(abs(learning.estimate('frame')['yaw']), 1.0)       # at most the first second's drift
        self.assertGreater(abs(plain.estimate('frame')['yaw']), 30.0)      # about 0.6 deg/s uncorrected
        snap = learning.snapshot()['imus']['frame']
        self.assertTrue(snap['offset_learned'])
        for got, want in zip(learning.offsets['frame'].offset, offset):
            self.assertAlmostEqual(got, want, places=6)

    def test_a_slow_real_turn_is_not_taken_as_offset(self):
        tracker, _ = simulate((0, 0, 5.0), 12.0)       # 5 deg/s for 12 s: above the 3 deg/s offset limit
        self.assertFalse(tracker.offsets['frame'].learned)
        self.assertAlmostEqual(tracker.estimate('frame')['yaw'], 60.0, delta=0.5)

    def test_zero_resets_yaw_and_keeps_roll_and_pitch(self):
        tracker, _ = simulate((0, 0, 20.0), 2.0, start=imu.quat_from_euler(15.0, -5.0, 0.0))
        before = tracker.estimate('frame')
        self.assertGreater(abs(before['yaw']), 30)
        tracker.zero()
        after = tracker.estimate('frame')
        self.assertAlmostEqual(after['yaw'], 0.0, places=6)
        self.assertAlmostEqual(after['roll'], before['roll'], places=6)
        self.assertAlmostEqual(after['pitch'], before['pitch'], places=6)

    def test_gap_between_lines_is_not_integrated(self):
        tracker, _ = simulate((0, 0, 0), 1.0)
        values = {'frame_ax': 0.0, 'frame_ay': 0.0, 'frame_az': 1.0, 'frame_gx': 0.0, 'frame_gy': 0.0, 'frame_gz': 90.0}
        tracker.update(1.0 + 0.5, values, received=0.0, received_wall=0.0)      # 0.5 s later: a gap
        self.assertEqual(tracker.snapshot(now=0.0)['imus']['frame']['gaps'], 1)
        self.assertLess(abs(tracker.estimate('frame')['yaw']), 0.1)

    def test_absent_or_unscaled_imu_is_reported_absent_not_level(self):
        stream = V2Stream(absent={'frame_' + a for a in imu.AXES})
        channels = stream.hello_packet()['channels']
        self.assertEqual(imu.imu_channels(channels)['frame'], None)
        self.assertEqual(imu.imu_channels(channels)['drill']['az'], ('drill_az', 0.000488))
        tracker = imu.OrientationTracker()
        tracker.configure(channels)
        snap = tracker.snapshot()['imus']
        self.assertEqual(snap['frame']['state'], 'absent')
        self.assertNotIn('q', snap['frame'])
        self.assertEqual(snap['drill']['state'], 'waiting')
        unscaled = [dict(c, scale=None) if c['id'] == 'drill_gz' else c for c in V2Stream().hello_packet()['channels']]
        self.assertIsNone(imu.imu_channels(unscaled)['drill'])


class Rig:
    """The serial reader on a loopback socket, as in tests/test_live_view.py."""

    def __init__(self, folder):
        self.store = RunStore(Path(folder))
        self.listener = socket.socket()
        self.listener.bind(('127.0.0.1', 0))
        self.listener.listen(1)
        port = self.listener.getsockname()[1]
        factory = lambda name, config: serial.serial_for_url('socket://127.0.0.1:' + str(port), timeout=.02)
        self.reader = SerialAcquisition(self.store, Settings(heartbeat_timeout=2.0),
                                        port_provider=lambda: [{'device': 'test-fixture'}], transport_factory=factory)
        self.reader.command('connect', {'port': 'test-fixture', 'confirm_safe_open': True})
        self.peer, _ = self.listener.accept()

    def close(self):
        self.reader.close()
        self.store.close()
        self.listener.close()
        self.peer.close()


def wait(condition, timeout=5, label='condition'):
    deadline = time.monotonic() + timeout
    while not condition():
        if time.monotonic() > deadline:
            raise AssertionError('Timed out waiting for ' + label)
        time.sleep(0.01)


class LiveAndReplayTests(unittest.TestCase):
    def test_raw_recording_is_unchanged_and_replay_matches_the_live_estimate(self):
        with tempfile.TemporaryDirectory(dir=TMP) as folder:
            rig = Rig(folder)
            try:
                stream = V2Stream(absent={'frame_' + a for a in imu.AXES})
                rig.peer.sendall(stream.hello())
                wait(lambda: rig.reader.snapshot()['manifest'] is not None, label='manifest')
                rig.reader.command('start_recording', {})
                run_id = rig.reader.run_id
                sent = []
                for _ in range(150):
                    packet = stream.sample_packet()
                    sent.append(packet)
                    rig.peer.sendall(daq_protocol.encode_v2(packet))
                wait(lambda: rig.reader.snapshot()['counters']['samples_received'] == 150, label='150 samples')
                live = rig.reader.orientation_snapshot()
                rig.reader.command('stop_recording', {})
                # Raw data: every recorded value is exactly the value that was sent, nothing added.
                lines = [json.loads(l) for l in (Path(folder) / run_id / 'raw.jsonl').read_text(encoding='utf-8').splitlines()]
                self.assertEqual([l['values'] for l in lines], [p['values'] for p in sent])
                self.assertEqual({k for l in lines for k in l}, {'sequence', 't', 'values'})
                self.assertFalse(any('roll' in k or 'yaw' in k for l in lines for k in l['values']))
                # Live estimate: drill IMU live, frame IMU absent (not drawn as level).
                self.assertEqual(live['imus']['frame']['state'], 'absent')
                self.assertEqual(live['imus']['drill']['state'], 'live')
                self.assertEqual(live['imus']['drill']['updates'], 150)
                # Replay from the recording gives the same estimate at the last frame.
                replay = rig.store.orientation_at(run_id, lines[-1]['t'])
                self.assertTrue(replay['available'])
                self.assertEqual(replay['imus']['frame']['state'], 'absent')
                for a, b in zip(replay['imus']['drill']['q'], live['imus']['drill']['q']):
                    self.assertAlmostEqual(a, b, places=9)
                early = rig.store.orientation_at(run_id, -1.0)
                self.assertFalse(early['available'])
            finally:
                rig.close()


class EndpointTests(unittest.TestCase):
    def test_stream_zero_and_replay_endpoints(self):
        import portable_server
        listener = socket.socket()
        listener.bind(('127.0.0.1', 0))
        listener.listen(1)
        port = listener.getsockname()[1]
        factory = lambda store, settings: SerialAcquisition(
            store, settings, port_provider=lambda: [{'device': 'TEST-FIXTURE'}],
            transport_factory=lambda name, config: serial.serial_for_url('socket://127.0.0.1:' + str(port), timeout=.02))
        with tempfile.TemporaryDirectory(dir=TMP) as folder:
            server = portable_server.build_server(Path(folder), port=0, seed=False,
                                                  settings=Settings(heartbeat_timeout=2.0), serial_factory=factory)
            threading.Thread(target=server.serve_forever, daemon=True).start()
            base = 'http://127.0.0.1:%d' % server.server_port
            peer = None

            def post(path, body):
                request = urllib.request.Request(base + path, json.dumps(body).encode(), {'Content-Type': 'application/json'})
                return json.loads(urllib.request.urlopen(request, timeout=5).read())
            try:
                post('/api/connections', {'action': 'connect', 'port': 'TEST-FIXTURE', 'project': 'microgravity',
                                          'confirm_safe_open': True})
                peer, _ = listener.accept()
                stream = V2Stream()
                peer.sendall(stream.hello())
                stop = threading.Event()

                def send():
                    while not stop.is_set():
                        peer.sendall(stream.sample())
                        time.sleep(0.02)
                sender = threading.Thread(target=send, daemon=True)
                sender.start()
                response = urllib.request.urlopen(base + '/api/connections/orientation/stream', timeout=5)
                self.assertEqual(response.headers['Content-Type'], 'text/event-stream')
                messages = []
                while len(messages) < 5:
                    line = response.readline()
                    if line.startswith(b'data: '):
                        messages.append(json.loads(line[6:]))
                response.close()
                last = messages[-1]
                self.assertEqual(last['link_state'], 'STREAMING')
                self.assertEqual(last['imus']['frame']['state'], 'live')
                self.assertIn('no magnetometer', last['label'])
                self.assertGreater(last['imus']['drill']['updates'], messages[0]['imus']['drill']['updates'] - 1)
                zeroed = post('/api/connections/orientation', {'action': 'zero'})
                self.assertLess(abs(zeroed['imus']['frame']['yaw']), 1.0)
                one = json.loads(urllib.request.urlopen(base + '/api/connections/orientation', timeout=5).read())
                self.assertIn('imus', one)
                stop.set()
                sender.join()
                # Replay endpoint for a run without raw IMU channels.
                store = server.store
                run = store.simulate('microgravity', seed=1, condition=0.16, duration=2)
                answer = json.loads(urllib.request.urlopen(base + '/api/run/%s/orientation?at=1' % run['id'], timeout=5).read())
                self.assertFalse(answer['available'])
                self.assertIn('no recorded raw IMU', answer['reason'])
            finally:
                server.shutdown()
                server.server_close()
                server.store.close()
                listener.close()
                if peer:
                    peer.close()


if __name__ == '__main__':
    unittest.main()
