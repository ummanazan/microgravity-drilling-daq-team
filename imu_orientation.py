"""Orientation estimate from a 6-axis IMU (accelerometer plus gyroscope), for display only.

Layers:
  MahonyFilter        generic: a Mahony explicit complementary filter on unit quaternions. Knows nothing
                      about this project.
  StillOffset         generic: the gyro's zero-rate offset, learned while the IMU is still.
  OrientationTracker  project layer: reads the orbital-daq/2 IMU channels (frame_*, drill_*), applies the
                      nominal scales from the hello, and keeps one offset estimate and one filter per IMU.
  ReplayOrientation   the same tracker run over a recorded run's raw frames.

Filter: R. Mahony, T. Hamel, J.-M. Pflimlin, "Nonlinear Complementary Filters on the Special Orthogonal
Group", IEEE Transactions on Automatic Control 53(5), 1203-1218, 2008 (the "explicit complementary filter",
in quaternion form as in Mahony's widely used reference implementation). Each step integrates the gyro, then
the measured gravity direction pulls the estimate back with gain kp. The paper's integral term (ki) is
available but off by default, as in the reference code: the offset is learned at rest instead (StillOffset),
because during a large disturbance the integral winds up and then tilts roll and pitch for tens of seconds
(tests/test_imu_orientation.py). On this project's real board at rest (SD session S00013, 16.5 min, drill
IMU decimated to the 50 Hz line rate) the uncorrected offset of about [0.31, -0.25, -0.61] deg/s gave a yaw
drift of 23.5 deg/min; with the at-rest offset it was 0.02 deg/min.

What the estimate is and is not:
  * roll and pitch come from gravity, so they are absolute (they settle back after any disturbance);
  * yaw is the integrated gyro about the vertical; with no magnetometer nothing corrects it, so it is
    relative to the start (or the last Zero) and drifts slowly with the gyro's uncorrected offset;
  * inputs are raw counts times the nominal datasheet scale: uncalibrated;
  * the raw values are only read; nothing here changes the stream, the recording or any file.

Frame convention: the sensor's own X, Y, Z (as the ISM330DHCX reports them, printed on the Adafruit board).
Earth frame Z points up. q = (w, x, y, z) rotates sensor-frame vectors into the earth frame. Euler angles
are Z-Y-X (yaw about earth Z, then pitch about Y, then roll about X), in degrees. A board lying flat, chip
up, reads accel z = +1 g, roll = pitch = 0.
"""
import bisect
import json
import math
import threading
import time
from array import array

DEG = math.pi / 180.0


def quat_multiply(a, b):
    aw, ax, ay, az = a
    bw, bx, by, bz = b
    return (aw * bw - ax * bx - ay * by - az * bz,
            aw * bx + ax * bw + ay * bz - az * by,
            aw * by - ax * bz + ay * bw + az * bx,
            aw * bz + ax * by - ay * bx + az * bw)


def quat_normalize(q):
    n = math.sqrt(sum(c * c for c in q))
    if n == 0 or not math.isfinite(n):
        return (1.0, 0.0, 0.0, 0.0)
    return tuple(c / n for c in q)


def quat_from_rotation_vector(rx, ry, rz):
    """Unit quaternion for a rotation of |r| radians about r (exact, not a small-angle approximation)."""
    angle = math.sqrt(rx * rx + ry * ry + rz * rz)
    if angle < 1e-12:
        return (1.0, 0.5 * rx, 0.5 * ry, 0.5 * rz)
    s = math.sin(angle / 2) / angle
    return (math.cos(angle / 2), rx * s, ry * s, rz * s)


def quat_from_euler(roll_deg, pitch_deg, yaw_deg):
    """Z-Y-X Euler angles in degrees to a unit quaternion (inverse of quat_to_euler)."""
    cr, sr = math.cos(roll_deg * DEG / 2), math.sin(roll_deg * DEG / 2)
    cp, sp = math.cos(pitch_deg * DEG / 2), math.sin(pitch_deg * DEG / 2)
    cy, sy = math.cos(yaw_deg * DEG / 2), math.sin(yaw_deg * DEG / 2)
    return (cr * cp * cy + sr * sp * sy, sr * cp * cy - cr * sp * sy,
            cr * sp * cy + sr * cp * sy, cr * cp * sy - sr * sp * cy)


def quat_to_euler(q):
    """(roll, pitch, yaw) in degrees, Z-Y-X convention."""
    w, x, y, z = q
    roll = math.atan2(2 * (w * x + y * z), 1 - 2 * (x * x + y * y))
    pitch = math.asin(max(-1.0, min(1.0, 2 * (w * y - z * x))))
    yaw = math.atan2(2 * (w * z + x * y), 1 - 2 * (y * y + z * z))
    return roll / DEG, pitch / DEG, yaw / DEG


def quat_from_gravity(ax, ay, az):
    """Orientation with yaw 0 whose roll and pitch put the measured accel vector on earth +Z."""
    roll = math.atan2(ay, az)
    pitch = math.atan2(-ax, math.sqrt(ay * ay + az * az))
    return quat_from_euler(roll / DEG, pitch / DEG, 0.0)


class MahonyFilter:
    """Mahony explicit complementary filter (6-axis). Units: gyro rad/s, accel any unit (only its direction
    is used; `accel_norm` in g gates out readings far from 1 g), dt seconds.

    kp: how strongly gravity pulls roll and pitch back (1/s); about 1/kp seconds to settle a tilt error.
    ki: integral gain of the paper (1/s^2), learns a gyro offset about the horizontal axes; 0 (default) = off.
    accel_gate: accel readings whose magnitude is outside 1 g +- this fraction are not used for the
                correction in that step (the drill's shaking or a hand's push is not gravity).
    """

    def __init__(self, kp=1.0, ki=0.0, accel_gate=0.15, max_bias=5 * DEG):
        self.kp = kp
        self.ki = ki
        self.accel_gate = accel_gate
        self.max_bias = max_bias
        self.reset()

    def reset(self):
        self.q = None
        self.bias = [0.0, 0.0, 0.0]      # learned gyro correction, rad/s (added to the gyro)
        self.rate = (0.0, 0.0, 0.0)      # last corrected body rate, rad/s
        self.accel_used = False

    def initialized(self):
        return self.q is not None

    def update(self, gyro, accel, dt, accel_norm=None):
        """One step. gyro (gx, gy, gz) rad/s; accel (ax, ay, az); dt seconds (0 means correction only).
        accel_norm: |accel| in g for the gate (None: no gate). Returns the new quaternion."""
        ax, ay, az = accel
        n = math.sqrt(ax * ax + ay * ay + az * az)
        usable = n > 0 and math.isfinite(n) and (accel_norm is None or abs(accel_norm - 1.0) <= self.accel_gate)
        if self.q is None:
            # Start from gravity (roll, pitch) and yaw 0 instead of waiting seconds to converge from level.
            self.q = quat_from_gravity(ax, ay, az) if n > 0 and math.isfinite(n) else (1.0, 0.0, 0.0, 0.0)
            self.rate = tuple(gyro)
            return self.q
        # Predict with the gyro first, then correct toward this sample's gravity. (Mahony's reference code
        # compares the new accel with the estimate from before this step's rotation; at 50 Hz that lag of one
        # step adds a small lead during steady turns, 0.5 deg after 60 deg at 30 deg/s in the tests.)
        gx, gy, gz = (gyro[0] + self.bias[0], gyro[1] + self.bias[1], gyro[2] + self.bias[2])
        self.rate = (gx, gy, gz)
        if dt > 0:
            self.q = quat_normalize(quat_multiply(self.q, quat_from_rotation_vector(gx * dt, gy * dt, gz * dt)))
        self.accel_used = usable
        if usable and dt > 0:
            w, x, y, z = self.q
            ax, ay, az = ax / n, ay / n, az / n
            # Gravity direction (earth +Z) seen in the sensor frame by the estimate.
            vx = 2 * (x * z - w * y)
            vy = 2 * (w * x + y * z)
            vz = w * w - x * x - y * y + z * z
            # Error: measured cross estimated.
            ex, ey, ez = ay * vz - az * vy, az * vx - ax * vz, ax * vy - ay * vx
            if self.ki > 0:
                for i, e in enumerate((ex, ey, ez)):
                    self.bias[i] = max(-self.max_bias, min(self.max_bias, self.bias[i] + self.ki * e * dt))
            correction = quat_from_rotation_vector(self.kp * ex * dt, self.kp * ey * dt, self.kp * ez * dt)
            self.q = quat_normalize(quat_multiply(self.q, correction))
        return self.q

    def zero_yaw(self):
        """Set the current heading as yaw 0 (rotate the earth frame about vertical). Roll and pitch keep."""
        if self.q is None:
            return
        _, _, yaw = quat_to_euler(self.q)
        half = -yaw * DEG / 2
        self.q = quat_normalize(quat_multiply((math.cos(half), 0.0, 0.0, math.sin(half)), self.q))


class StillOffset:
    """Gyro zero-rate offset learned while the IMU is still (a "zero-velocity update", usual practice for IMUs
    without a magnetometer). Generic: gyro in deg/s, accel in g, one sample per call.

    A window of `window` samples counts as still when every gyro axis varies less than `gyro_sd` deg/s,
    |accel| stays within `accel_sd` g, |accel| is within 0.1 g of 1 g, and the window's mean rate is within
    `max_offset` deg/s of zero (a real slow turn faster than that is never taken as offset). The first still
    window sets the offset; later ones move it by `alpha` of the difference. A turn slower than the
    thresholds that lasts a whole window is indistinguishable from offset and is absorbed: yaw is relative.
    """

    def __init__(self, window=50, gyro_sd=0.6, accel_sd=0.01, max_offset=3.0, alpha=0.2):
        self.window = window
        self.gyro_sd = gyro_sd
        self.accel_sd = accel_sd
        self.max_offset = max_offset
        self.alpha = alpha
        self.offset = [0.0, 0.0, 0.0]
        self.learned = False
        self.still = False
        self.windows = 0
        self._clear()

    def _clear(self):
        self.n = 0
        self.s = [0.0] * 3
        self.ss = [0.0] * 3
        self.a = 0.0
        self.aa = 0.0

    def add(self, gyro_dps, accel_g):
        norm = math.sqrt(sum(c * c for c in accel_g))
        self.n += 1
        for i, g in enumerate(gyro_dps):
            self.s[i] += g
            self.ss[i] += g * g
        self.a += norm
        self.aa += norm * norm
        if self.n < self.window:
            return
        n = self.n
        mean = [s / n for s in self.s]
        sd = [math.sqrt(max(0.0, ss / n - m * m)) for ss, m in zip(self.ss, mean)]
        a_mean = self.a / n
        a_sd = math.sqrt(max(0.0, self.aa / n - a_mean * a_mean))
        self._clear()
        self.still = (max(sd) < self.gyro_sd and a_sd < self.accel_sd and abs(a_mean - 1.0) < 0.1
                      and max(abs(m) for m in mean) < self.max_offset)
        if not self.still:
            return
        weight = 1.0 if not self.learned else self.alpha
        self.offset = [o + weight * (m - o) for o, m in zip(self.offset, mean)]
        self.learned = True
        self.windows += 1


# Project layer ---------------------------------------------------------------------------------------------

IMUS = {'frame': 'Frame IMU', 'drill': 'Drill IMU'}
AXES = ('ax', 'ay', 'az', 'gx', 'gy', 'gz')
MAX_STEP_S = 0.1      # a longer gap between lines is not integrated (unknown motion); counted in `gaps`
STALE_S = 0.5         # no new sample for this long: the estimate is shown as stale
LABEL = ('Estimate from raw accel and gyro (Mahony filter), nominal datasheet scale, uncalibrated. Roll and '
         'pitch come from gravity (absolute); yaw is relative and drifts slowly (no magnetometer).')


def imu_channels(channels):
    """{'frame': {'ax': (id, scale), ...} or None, 'drill': ...} from a channel list (hello or run config).
    An IMU is present only when all six channels are declared, not ABSENT, and carry the g / dps scales."""
    by_id = {c.get('id'): c for c in channels or []}
    result = {}
    for imu in IMUS:
        found = {}
        for axis in AXES:
            channel = by_id.get(imu + '_' + axis)
            unit = 'g' if axis[0] == 'a' else 'dps'
            if (not channel or channel.get('provenance') == 'ABSENT' or channel.get('scaled_unit') != unit
                    or not isinstance(channel.get('scale'), (int, float)) or channel['scale'] <= 0):
                found = None
                break
            found[axis] = (channel['id'], float(channel['scale']))
        result[imu] = found
    return result


class OrientationTracker:
    """One MahonyFilter per IMU, fed from orbital-daq/2 sample values (raw counts). Thread-safe; readers can
    wait for the next estimate with wait_for(version)."""

    def __init__(self, clock=time.monotonic, wall=time.time, learn_offset=True, **filter_args):
        self.clock = clock
        self.wall = wall
        self.learn_offset = learn_offset
        self.filter_args = filter_args
        self.condition = threading.Condition()
        self.version = 0
        self.configure(None)

    def configure(self, channels):
        """New hello (or none): forget every estimate and read which IMUs are present."""
        with self.condition:
            self.map = imu_channels(channels) if channels is not None else {imu: None for imu in IMUS}
            self.configured = channels is not None
            self.filters = {imu: MahonyFilter(**self.filter_args) for imu in IMUS}
            self.offsets = {imu: StillOffset() for imu in IMUS}
            self.last_t = {imu: None for imu in IMUS}
            self.last = {imu: None for imu in IMUS}
            self.updates = {imu: 0 for imu in IMUS}
            self.gaps = {imu: 0 for imu in IMUS}
            # Smallest (host receive - device time) seen: a fixed clock offset plus the fastest delivery.
            # (receive - device time) minus it is how much later than the fastest line this one arrived.
            self.min_offset_s = None
            self.version += 1
            self.condition.notify_all()

    def present(self):
        with self.condition:
            return {imu: self.map[imu] is not None for imu in IMUS}

    def update(self, t_s, values, received=None, received_wall=None):
        """Feed one sample: t_s its source time in seconds (device clock or run time), values raw counts by
        channel id. IMUs whose six values are not all in this sample are left alone. Returns True if any
        estimate changed."""
        received = self.clock() if received is None else received
        received_wall = self.wall() if received_wall is None else received_wall
        changed = False
        with self.condition:
            for imu, axes in self.map.items():
                if axes is None:
                    continue
                raw = [values.get(axes[a][0]) for a in AXES]
                if any(type(v) not in (int, float) or not math.isfinite(v) for v in raw):
                    continue
                ax, ay, az, gx, gy, gz = (v * axes[a][1] for v, a in zip(raw, AXES))
                last_t = self.last_t[imu]
                dt = 0.0 if last_t is None else t_s - last_t
                if dt < 0 or dt > MAX_STEP_S:
                    if last_t is not None:
                        self.gaps[imu] += 1
                    dt = 0.0
                f = self.filters[imu]
                still = self.offsets[imu]
                if self.learn_offset:
                    still.add((gx, gy, gz), (ax, ay, az))
                    gx, gy, gz = gx - still.offset[0], gy - still.offset[1], gz - still.offset[2]
                f.update((gx * DEG, gy * DEG, gz * DEG), (ax, ay, az), dt,
                         accel_norm=math.sqrt(ax * ax + ay * ay + az * az))
                self.last_t[imu] = t_s
                self.updates[imu] += 1
                self.last[imu] = {'t_s': t_s, 'received': received, 'received_wall': received_wall}
                changed = True
            if changed:
                offset = received - t_s
                if self.min_offset_s is None or offset < self.min_offset_s:
                    self.min_offset_s = offset
                self.version += 1
                self.condition.notify_all()
        return changed

    def zero(self):
        """Zero: the current heading of every IMU becomes yaw 0. Roll and pitch stay absolute."""
        with self.condition:
            for f in self.filters.values():
                f.zero_yaw()
            self.version += 1
            self.condition.notify_all()

    def wait_for(self, version, timeout):
        """Block until the version is newer than `version` or `timeout` s pass; returns the current version."""
        with self.condition:
            self.condition.wait_for(lambda: self.version != version, timeout)
            return self.version

    def estimate(self, imu):
        """The bare estimate for one IMU (no timing), or None."""
        with self.condition:
            f = self.filters[imu]
            if self.map[imu] is None or not f.initialized():
                return None
            roll, pitch, yaw = quat_to_euler(f.q)
            return {'q': list(f.q), 'roll': roll, 'pitch': pitch, 'yaw': yaw}

    def snapshot(self, now=None):
        now = self.clock() if now is None else now
        with self.condition:
            imus = {}
            for imu, name in IMUS.items():
                f = self.filters[imu]
                entry = {'name': name, 'present': self.map[imu] is not None, 'updates': self.updates[imu],
                         'gaps': self.gaps[imu]}
                if self.map[imu] is None:
                    entry['state'] = 'absent' if self.configured else 'no device'
                elif not f.initialized():
                    entry['state'] = 'waiting'
                else:
                    last = self.last[imu]
                    age = now - last['received']
                    roll, pitch, yaw = quat_to_euler(f.q)
                    entry.update({
                        'state': 'stale' if age > STALE_S else 'live', 'age_s': age,
                        'q': list(f.q), 'roll': roll, 'pitch': pitch, 'yaw': yaw,
                        'rate': list(f.rate),
                        'gyro_offset_dps': [o - b / DEG for o, b in zip(self.offsets[imu].offset, f.bias)],
                        'offset_learned': self.offsets[imu].learned, 'still': self.offsets[imu].still,
                        'accel_used': f.accel_used, 'source_time_s': last['t_s'],
                        'received_wall': last['received_wall'],
                        'arrival_late_ms': None if self.min_offset_s is None else
                        1000 * ((last['received'] - last['t_s']) - self.min_offset_s)})
                imus[imu] = entry
            return {'version': self.version, 'label': LABEL, 'imus': imus, 'server_wall': self.wall()}


class ReplayOrientation:
    """The same estimate for a recorded run: runs an OrientationTracker over the recorded frames ({'sequence',
    't' run seconds, 'values' raw counts}) in order and keeps one quaternion per frame, so any cursor time can
    be answered. Yaw starts at 0 at the start of the recording (the live view's Zero is not recorded).
    Frames can be added incrementally (a recording that is still growing)."""

    def __init__(self, channels):
        self.tracker = OrientationTracker(clock=lambda: 0.0, wall=lambda: 0.0)
        self.tracker.configure(channels)
        self.present = self.tracker.present()
        self.times = array('d')
        self.q = {imu: array('d') for imu in IMUS}
        self.file_offset = 0
        self.last_sequence = -1

    def any_present(self):
        return any(self.present.values())

    def add(self, frame):
        sequence = frame.get('sequence')
        if isinstance(sequence, int):
            if sequence <= self.last_sequence:
                return
            self.last_sequence = sequence
        t = frame['t']
        self.tracker.update(t, frame.get('values') or {}, received=0.0, received_wall=0.0)
        self.times.append(t)
        for imu in IMUS:
            f = self.tracker.filters[imu]
            self.q[imu].extend(f.q if self.present[imu] and f.initialized() else (math.nan,) * 4)

    def feed_frames(self, frames):
        for frame in frames:
            self.add(frame)

    def feed_file(self, path):
        """Read complete new lines of a raw.jsonl from where the last call stopped (a line still being
        written is left for the next call; an unreadable line is skipped, as the CSV export does)."""
        try:
            with open(path, 'rb') as file:
                file.seek(self.file_offset)
                data = file.read()
        except FileNotFoundError:
            return
        end = data.rfind(b'\n')
        if end < 0:
            return
        self.file_offset += end + 1
        for line in data[:end].split(b'\n'):
            try:
                frame = json.loads(line)
            except ValueError:
                continue
            if isinstance(frame, dict) and isinstance(frame.get('t'), (int, float)):
                self.add(frame)

    def at(self, t):
        """The estimate at the last recorded frame whose time is <= t."""
        imus = {imu: {'name': name, 'present': self.present[imu],
                      'state': 'replay' if self.present[imu] else 'absent'} for imu, name in IMUS.items()}
        result = {'available': False, 't': None, 'frames': len(self.times), 'imus': imus,
                  'label': LABEL + ' Replay: computed from the recorded raw values; yaw starts at 0 when the '
                                   'recording starts.'}
        if not self.any_present():
            result['reason'] = 'This run has no recorded raw IMU channels.'
            return result
        index = bisect.bisect_right(self.times, t) - 1
        if index < 0:
            result['reason'] = 'No IMU sample at or before this time.'
            return result
        result['t'] = self.times[index]
        for imu in IMUS:
            q = tuple(self.q[imu][4 * index:4 * index + 4])
            if not self.present[imu]:
                continue
            if any(math.isnan(c) for c in q):
                imus[imu]['state'] = 'no data'
                continue
            roll, pitch, yaw = quat_to_euler(q)
            imus[imu].update({'q': list(q), 'roll': roll, 'pitch': pitch, 'yaw': yaw})
            result['available'] = True
        return result
