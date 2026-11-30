"""Portable DAQ demo: dependency-free, offline and strictly non-actuating."""
import bisect
import csv
import io
import json
import math
import os
import queue
import random
import re
import threading
import time
from datetime import datetime, timezone
from pathlib import Path
from uuid import uuid4

from imu_orientation import ReplayOrientation
from tools.app.paths import resource_root

# Read-only files that ship with the app (projects/, web/, hardware/): the repo folder, or the
# unpacked bundle when running as OrbitalDAQ.exe. Never write here; runs go to RunStore(root).
ROOT = resource_root()
FIELDS = ['run_id', 'sequence', 'source_time_s', 'channel', 'value', 'unit', 'provenance', 'quality', 'kind']
RUN_ID = re.compile(r'[a-f0-9]{32}\Z')
SIMULATION_MAX_S = 120
IMPORT_MAX_S = 120
IMPORT_MAX_FRAMES = 3000
# Timeline entries that describe the run rather than a data-quality problem.
INFORMATIONAL_EVENTS = {'annotation', 'device_event', 'run_link'}


class RunWriter:
    """One background writer per run: open handles, bounded queue, periodic flush, fsync on close.

    put() never blocks the acquisition thread. A full queue increments `overflow` (the line is not
    written) and the count is exposed through stats(), the run record and the UI. Write errors are
    kept in `error`; callers must stop reporting a healthy recording once it is set.
    """
    _STOP = object()

    def __init__(self, folder, capacity=100_000, flush_interval=0.5):
        self.folder = Path(folder)
        self.queue = queue.Queue(capacity)
        self.capacity = capacity
        self.flush_interval = flush_interval
        self.handles = {}
        self.opened = {}
        self.written = 0
        self.overflow = 0
        self.write_failures = 0
        self.max_depth = 0
        self.error = None
        self.closed = False
        self.fsynced = False
        self._count_lock = threading.Lock()
        self.thread = threading.Thread(target=self._run, daemon=True, name='run-writer-' + self.folder.name[:8])
        self.thread.start()

    def put(self, name, line):
        with self._count_lock:
            if self.closed:
                raise OSError('Run writer is closed')
            try:
                self.queue.put_nowait((name, line))
            except queue.Full:
                self.overflow += 1
                return False
        depth = self.queue.qsize()
        if depth > self.max_depth:
            self.max_depth = depth
        return True

    def _handle(self, name):
        handle = self.handles.get(name)
        if handle is None:
            handle = (self.folder / name).open('a', encoding='utf-8', newline='\n')
            self.handles[name] = handle
            self.opened[name] = self.opened.get(name, 0) + 1
        return handle

    def _flush(self, fsync=False):
        for handle in self.handles.values():
            try:
                handle.flush()
                if fsync:
                    os.fsync(handle.fileno())
            except OSError as error:
                self.error = self.error or str(error)
                self.write_failures += 1

    def _run(self):
        last_flush = time.monotonic()
        dirty = False
        while True:
            try:
                item = self.queue.get(timeout=self.flush_interval)
            except queue.Empty:
                if dirty:
                    self._flush()
                    dirty = False
                last_flush = time.monotonic()
                continue
            if item is self._STOP:
                break
            if isinstance(item, threading.Event):
                self._flush()
                dirty = False
                last_flush = time.monotonic()
                item.set()
                continue
            name, line = item
            try:
                self._handle(name).write(line)
                self.written += 1
                dirty = True
            except OSError as error:
                self.error = self.error or str(error)
                self.write_failures += 1
            if dirty and time.monotonic() - last_flush >= self.flush_interval:
                self._flush()
                dirty = False
                last_flush = time.monotonic()
        self._flush(fsync=True)
        self.fsynced = self.error is None
        for handle in self.handles.values():
            try:
                handle.close()
            except OSError as error:
                self.error = self.error or str(error)
        self.handles = {}

    def flush(self, timeout=10):
        """Barrier: wait until everything queued so far is written and flushed."""
        if self.closed or not self.thread.is_alive():
            return True
        done = threading.Event()
        self.queue.put(done, timeout=timeout)
        return done.wait(timeout)

    def close(self, timeout=30):
        with self._count_lock:
            first = not self.closed
            self.closed = True
        if first:
            self.queue.put(self._STOP, timeout=timeout)
            self.thread.join(timeout)
        return self.stats()

    def stats(self):
        return {'written': self.written, 'overflow': self.overflow, 'write_failures': self.write_failures,
                'queued': self.queue.qsize(), 'max_queue_depth': self.max_depth, 'capacity': self.capacity,
                'error': self.error, 'closed': self.closed, 'fsynced': self.fsynced}


def projects():
    return {p.stem: json.loads(p.read_text(encoding='utf-8')) for p in sorted((ROOT / 'projects').glob('*.json'))}


def sensor_values(config, t, duration, rng, condition=0.16):
    """Demo models only; neither model represents measured physical behavior."""
    if config['simulator'] == 'bench':
        voltage = 12 + 0.05 * math.sin(t * 1.3)
        current = 0.5 + 0.2 * (1 - math.exp(-t / 8)) + rng.gauss(0, 0.004)
        return {'temperature': 22 + 13 * (1 - math.exp(-t / 12)) + rng.gauss(0, 0.03),
                'voltage': voltage, 'current': current, 'power': voltage * current}
    phase = t / duration
    active = 0.32 <= phase <= 0.72
    progress = max(0, min(1, (phase - 0.32) / 0.4))
    depth = 10 * progress if phase < 0.8 else 10 * max(0,1-(phase-0.8)/0.15)
    spindle = min(1,max(0,(phase-0.2)/0.12)) if phase < 0.72 else max(0,1-(phase-0.72)/0.08)
    load = (20 + 12 * condition) * (0.65 + 0.35 * progress) if active else 0
    voltage = 24 + rng.gauss(0, 0.02)
    current = (1 + load / 12) if active else 0.03
    return {
        'apparent_g': (condition if 0.25 < phase < 0.8 else (1.8 if phase > 0.15 else 1)) + rng.gauss(0, 0.012),
        'axial_force': load + rng.gauss(0, 0.18),
        'torque': max(0, load * 0.036 + rng.gauss(0, 0.01)),
        'rpm': max(0, (175 - load * 0.15 + rng.gauss(0, 0.4)) * spindle),
        'power': voltage * current, 'depth': depth,
        'voltage': voltage, 'current': current,
        'vibration': (0.08 if active else 0.005) + abs(rng.gauss(0, 0.003)),
        'frame_roll': 4 * math.sin(t * 0.7), 'frame_pitch': 7 * math.sin(t * 0.35),
        'frame_yaw': 12 * math.sin(t * 0.2),
        'drill_roll': 4 * math.sin(t * 0.7) + (1.5 * math.sin(t*12) if active else 0),
        'drill_pitch': 7 * math.sin(t * 0.35) + (1 * math.sin(t*10) if active else 0),
        'drill_yaw': 12 * math.sin(t * 0.2),
    }


class RunStore:
    def __init__(self, root, writer_capacity=100_000, flush_interval=0.5):
        self.root = Path(root)
        self.root.mkdir(parents=True, exist_ok=True)
        self.lock = threading.RLock()
        self.runs = {}
        self.workers = {}
        self.writers = {}
        self.writer_capacity = writer_capacity
        self.flush_interval = flush_interval
        self.recovery_errors = []
        self._orientation = {}                    # run id -> imu_orientation.ReplayOrientation (display only)
        self._orientation_lock = threading.Lock()
        for folder in sorted(p for p in self.root.iterdir() if p.is_dir() and RUN_ID.fullmatch(p.name)):
            path = folder / 'run.json'
            run = None
            problem = None
            if path.exists():
                try:
                    run = json.loads(path.read_text(encoding='utf-8'))
                    if not isinstance(run, dict) or run.get('id') != folder.name or not isinstance(run.get('frames'), list) \
                            or not isinstance(run.get('config'), dict) or 'status' not in run:
                        raise ValueError('run.json is not a valid run record')
                except (ValueError, OSError, UnicodeDecodeError) as error:
                    problem = str(error)
                    run = None
            elif (folder / 'raw.jsonl').exists():
                problem = 'run.json missing'
            if run is None:
                if problem is None:
                    continue
                self.recovery_errors.append(f'{folder.name}: {problem}')
                try:
                    run = self._rebuild(folder, problem)
                except Exception as error:  # one damaged folder must never stop the app from starting
                    self.runs.pop(folder.name, None)
                    self.recovery_errors.append(f'{folder.name}: not recoverable: {error}')
                    continue
            elif run['status'] == 'acquiring':
                self._recover_interrupted(folder, run)
            self.runs[run['id']] = run

    # ----- recovery -------------------------------------------------------------------------
    def _read_jsonl(self, path, label, folder_name):
        """Yield parsed JSON lines; a damaged line is reported, never silently turned into data."""
        if not path.exists():
            return
        with path.open('r', encoding='utf-8', errors='strict', newline='\n') as file:
            for number, line in enumerate(file, 1):
                if not line.strip():
                    continue
                try:
                    yield json.loads(line)
                except ValueError:
                    self.recovery_errors.append(f'{folder_name}: truncated or corrupt {label} line {number}')

    def _load_raw(self, folder, window_s=None, frames=None):
        frames = list(frames or [])
        count = len(frames)
        for frame in self._read_jsonl(folder / 'raw.jsonl', 'raw frame', folder.name):
            if not isinstance(frame, dict) or not {'sequence', 't', 'values'} <= set(frame):
                self.recovery_errors.append(f'{folder.name}: raw line without sequence/t/values skipped')
                continue
            if frames and frame['sequence'] <= frames[-1]['sequence']:
                continue
            frames.append(frame)
            count += 1
            if window_s and frames[0]['t'] < frame['t'] - window_s * 1.1:
                del frames[:bisect.bisect_left(frames, frame['t'] - window_s, key=lambda f: f['t'])]
        return frames, count

    def _load_events(self, folder, events):
        for event in self._read_jsonl(folder / 'events.jsonl', 'event', folder.name):
            if event not in events:
                events.append(event)
        return events

    def _recover_interrupted(self, folder, run):
        window = run.get('window_s')
        if window:
            frames, count = self._load_raw(folder, window)
        else:
            frames, count = self._load_raw(folder, None, run['frames'])
        run['frames'] = frames
        run['frame_count'] = count
        run['status'] = 'interrupted'
        if window:
            run['duration'] = frames[-1]['t'] if frames else 0
        self._load_events(folder, run['events'])
        run['events'].append({'t': run['frames'][-1]['t'] if run['frames'] else 0,
                              'code': 'interrupted', 'message': 'Acquisition interrupted; recovered available raw frames'})

    def _rebuild(self, folder, reason):
        """Rebuild a run whose run.json is unreadable from manifest.json and raw.jsonl."""
        meta = None
        try:
            candidate = json.loads((folder / 'manifest.json').read_text(encoding='utf-8'))
            if isinstance(candidate, dict) and candidate.get('id') == folder.name and isinstance(candidate.get('config'), dict):
                meta = candidate
        except (ValueError, OSError, UnicodeDecodeError):
            meta = None
        window = (meta or {}).get('window_s')
        frames, count = self._load_raw(folder, window)
        if not frames and meta is None:
            raise ValueError('no manifest and no readable raw frames')
        if meta is None:
            seen = {key for frame in frames for key in frame['values']}
            config = None
            for candidate in projects().values():
                known = {c['id'] for c in candidate['channels']}
                if seen <= known:
                    config = candidate
                    break
            if config is None:
                config = dict(projects()['microgravity'])
                config['channels'] = [{'id': key, 'name': key, 'unit': 'unknown', 'color': '#9bafc2', 'kind': 'recovered'}
                                      for key in sorted(seen)]
                config['plots'] = [{'name': key, 'x': 'time', 'channels': [key]} for key in sorted(seen)][:8]
            created = datetime.fromtimestamp(folder.stat().st_mtime, timezone.utc).isoformat()
            meta = {'id': folder.name, 'project': config['id'], 'name': 'Recovered run ' + folder.name[:8],
                    'created': created, 'provenance': 'UNKNOWN', 'fault': 'none', 'schema_version': 1,
                    'planned_duration': frames[-1]['t'] if frames else 0, 'config': config,
                    'calibration': 'UNKNOWN: rebuilt from raw.jsonl without metadata'}
        run = dict(meta)
        run.update({'frames': frames, 'events': [], 'status': 'recovered', 'recovered': True, 'frame_count': count,
                    'duration': frames[-1]['t'] if frames else 0})
        run.setdefault('fault', 'none')
        self._load_events(folder, run['events'])
        run['events'].append({'t': run['duration'], 'code': 'recovered',
                              'message': 'run.json was unreadable (' + reason[:120] + '); rebuilt from raw.jsonl'})
        corrupt = folder / 'run.json'
        if corrupt.exists():
            corrupt.replace(folder / ('run.json.corrupt-' + datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%SZ')))
        self.runs[run['id']] = run
        self._save(run)
        return run

    # ----- record access ----------------------------------------------------------------------
    def get(self, run_id):
        with self.lock:
            return json.loads(json.dumps(self.runs[run_id], allow_nan=False))

    def view(self, run_id, after=None, at=None):
        """Serialized run for the browser without deep-copying the whole record.

        after: return only frames whose sequence is greater (incremental live fetch).
        at: replay time for health; None or 'latest' uses the newest in-memory frame.
        """
        with self.lock:
            run = self.runs[run_id]
            frames = run['frames']
            if at is None or at == 'latest':
                at = frames[-1]['t'] if frames else 0
            at = float(at)
            if not math.isfinite(at):
                raise ValueError('Replay time must be finite')
            selected = frames
            if after is not None:
                after = int(after)
                selected = frames[bisect.bisect_right(frames, after, key=lambda f: f['sequence']):]
            body = {key: value for key, value in run.items() if key != 'frames'}
            body['frames'] = selected
            body['incremental'] = after is not None
            body['frames_in_memory'] = len(frames)
            body['window_start_sequence'] = frames[0]['sequence'] if frames else None
            body['last_sequence'] = frames[-1]['sequence'] if frames else None
            writer = self.writers.get(run_id)
            if writer:
                body['storage'] = writer.stats()
            body['health'] = health(run, at)
            return json.dumps(body, allow_nan=False).encode()

    def _manifest(self, run):
        return {key: value for key, value in run.items() if key not in {'frames', 'events'}}

    def _save(self, run):
        path = self.root / run['id']
        path.mkdir(exist_ok=True)
        for name, record in [('manifest.json', self._manifest(run)), ('run.json', run)]:
            temp = path / (name + '.tmp')
            temp.write_text(json.dumps(record, allow_nan=False), encoding='utf-8')
            temp.replace(path / name)
        if not run.get('window_s'):
            # Disk-backed (windowed) runs export straight from raw.jsonl on demand instead.
            (path / 'samples.csv').write_text(self.export_csv(run['id']), encoding='utf-8', newline='')

    def _create(self, project, duration=40, seed=7, condition=0.16, fault='none', max_duration=SIMULATION_MAX_S, window_s=None):
        config = projects()[project]
        duration = float(duration)
        if not math.isfinite(duration) or not 0.1 <= duration <= max_duration:
            raise ValueError(f'Duration must be between 0.1 and {max_duration:g} seconds')
        condition = float(condition)
        seed = int(seed)
        if not math.isfinite(condition) or not 0 <= condition <= 2:
            raise ValueError('Condition must be between 0 and 2 g')
        if fault not in {'none', 'gap', 'malformed', 'stale', 'disconnect'}:
            raise ValueError('Unknown fault scenario')
        run_id = uuid4().hex
        run = {'id': run_id, 'project': project, 'name': config['name'] + ' simulation',
               'created': datetime.now(timezone.utc).isoformat(), 'provenance': 'SYNTHETIC',
               'status': 'acquiring', 'duration': duration, 'planned_duration': duration, 'seed': seed, 'condition': condition,
               'fault': fault, 'schema_version': 1, 'boot_id': uuid4().hex,
               'config': config, 'frames': [], 'events': [], 'calibration': 'NONE: synthetic demo', 'frame_count': 0}
        if window_s:
            run.update({'window_s': float(window_s), 'duration': 0, 'storage_mode': 'disk-backed'})
        with self.lock:
            self.runs[run_id] = run
            self._save(run)
            self.writers[run_id] = RunWriter(self.root / run_id, self.writer_capacity, self.flush_interval)
        return run

    # ----- writing ----------------------------------------------------------------------------
    def _write(self, run, name, record):
        line = json.dumps(record, allow_nan=False) + '\n'
        writer = self.writers.get(run['id'])
        if writer is not None:
            if writer.error:
                raise OSError('Run writer failed: ' + writer.error)
            writer.put(name, line)
            return
        with (self.root / run['id'] / name).open('a', encoding='utf-8') as file:
            file.write(line)

    def write_record(self, run_id, name, record):
        """Append one JSON line to a run file through its writer (source wire, health, ...)."""
        with self.lock:
            self._write(self.runs[run_id], name, record)

    def add_event(self, run_id, t, code, message):
        with self.lock:
            self._event(self.runs[run_id], t, code, message)

    def flush(self, run_id, timeout=10):
        writer = self.writers.get(run_id)
        return writer.flush(timeout) if writer else True

    def storage(self, run_id):
        writer = self.writers.get(run_id)
        if writer:
            return writer.stats()
        with self.lock:
            return dict(self.runs[run_id].get('storage') or {})

    def _close_writer(self, run):
        writer = self.writers.pop(run['id'], None)
        if writer is None:
            return None
        stats = writer.close()
        run['storage'] = stats
        t = run['frames'][-1]['t'] if run['frames'] else 0
        if stats['overflow']:
            self._event(run, t, 'storage_overflow',
                        f"Host writer queue overflowed: {stats['overflow']} lines were not written to disk")
        if stats['error']:
            self._event(run, t, 'recording_error', 'Host write failure: ' + stats['error'])
            run['status'] = 'recording_error'
        return stats

    def finalize(self, run_id, status, message=None, code='serial'):
        """Close the writer (flush + fsync), set final status and save run.json."""
        with self.lock:
            run = self.runs[run_id]
            run['status'] = status
            run['duration'] = run['frames'][-1]['t'] if run['frames'] else 0
            if message:
                self._event(run, run['duration'], code, message)
            self._close_writer(run)
            self._save(run)
            return run['status']

    def _event(self, run, t, code, message):
        event = {'t': t, 'code': code, 'message': message}
        run['events'].append(event)
        self._write(run, 'events.jsonl', event)

    def _persist_frame(self, run, frame):
        self._write(run, 'raw.jsonl', frame)

    def _append(self, run, frame):
        self._persist_frame(run, frame)
        frames = run['frames']
        frames.append(frame)
        run['frame_count'] = run.get('frame_count', 0) + 1
        window = run.get('window_s')
        if window:
            run['duration'] = frame['t']
            if frames[0]['t'] < frame['t'] - window * 1.1:
                del frames[:bisect.bisect_left(frames, frame['t'] - window, key=lambda f: f['t'])]

    def append_frame(self, run_id, sequence, t, values):
        """Serial path: append one validated frame without re-parsing or copying the run."""
        with self.lock:
            run = self.runs[run_id]
            if type(sequence) is not int or sequence < 0 or type(t) not in (int, float) or not math.isfinite(t) \
                    or not 0 <= t <= run['planned_duration']:
                raise ValueError('Invalid sequence or timestamp')
            if any(type(v) not in (int, float) or not math.isfinite(v) for v in values.values()):
                raise ValueError('Nonfinite or nonnumeric channel value')
            if run['frames'] and (sequence <= run['frames'][-1]['sequence'] or t < run['frames'][-1]['t']):
                raise ValueError('Out-of-order or repeated frame')
            self._append(run, {'sequence': sequence, 't': t, 'values': values})
            return True

    def accept_wire(self, run_id, wire, source_now):
        """Shared simulator/parser seam; future adapters may submit JSON text here."""
        with self.lock:
            run = self.runs[run_id]
            received = time.monotonic()
            try:
                frame = json.loads(wire)
                if not isinstance(frame, dict) or set(frame) != {'sequence', 't', 'values'}:
                    raise ValueError('Frame requires sequence, t and values')
                sequence, t, values = frame['sequence'], frame['t'], frame['values']
                if type(sequence) is not int or sequence < 0 or type(t) not in (int, float) or not math.isfinite(t) or not 0 <= t <= run['planned_duration']:
                    raise ValueError('Invalid sequence or timestamp')
                if not isinstance(values, dict) or any(k not in {c['id'] for c in run['config']['channels']} for k in values):
                    raise ValueError('Unknown channel or invalid values object')
                if any(type(v) not in (int, float) or not math.isfinite(v) for v in values.values()):
                    raise ValueError('Nonfinite or nonnumeric channel value')
                if run['frames'] and (sequence <= run['frames'][-1]['sequence'] or t <= run['frames'][-1]['t']):
                    raise ValueError('Out-of-order or repeated frame')
            except (ValueError, TypeError) as error:
                self._write(run, 'rejected.jsonl', {'receive_monotonic_s': received, 'source_now': source_now, 'wire': wire, 'reason': str(error)})
                self._event(run, source_now, 'malformed', 'Rejected wire frame: ' + str(error))
                return False
            self._write(run, 'wire.jsonl', {'receive_monotonic_s': received, 'wire': wire})
            self._append(run, frame)
            return True

    def _produce(self, run, stop=None, speed=1):
        config = run['config']
        rng = random.Random(run['seed'])
        rate = config['sample_rate_hz']
        mark = max(1, int(run['duration'] * rate * 0.45))
        outcome = 'complete'
        try:
            for sequence in range(int(run['duration'] * rate) + 1):
                if stop and (stop.is_set() or (sequence > 0 and stop.wait(1 / rate / speed))):
                    outcome = 'stopped'
                    break
                t = sequence / rate
                values = sensor_values(config, t, run['duration'], rng, run['condition'])
                fault = run['fault']
                with self.lock:
                    if sequence == mark and fault == 'disconnect':
                        self._event(run, t, 'disconnect', 'Simulated transport disconnected')
                        outcome = 'disconnected'
                        break
                    if fault == 'gap' and mark <= sequence < mark + max(2, int(rate * 0.2)):
                        if sequence == mark:
                            self._event(run, t, 'packet_gap', 'Simulated dropped packets; missing samples not filled')
                        continue
                    if fault == 'malformed' and sequence == mark:
                        self.accept_wire(run['id'], '{broken:', t)
                        continue
                    if fault == 'stale' and sequence >= mark:
                        values.pop(config['channels'][0]['id'])
                    for channel in run.get('suppressed_channels',[]):
                        values.pop(channel,None)
                    frame = {'sequence': sequence, 't': t, 'values': {k: round(v, 6) for k, v in values.items()}}
                    self.accept_wire(run['id'], json.dumps(frame), t)
            with self.lock:
                run['status'] = outcome
                if outcome == 'stopped':
                    run['duration'] = run['frames'][-1]['t'] if run['frames'] else 0
                self._close_writer(run)
                self._save(run)
        except OSError as error:
            with self.lock:
                run['status'] = 'recording_error'
                run['events'].append({'t': run['frames'][-1]['t'] if run['frames'] else 0,
                                      'code': 'recording_error', 'message': str(error)})
                writer = self.writers.pop(run['id'], None)
                if writer:
                    run['storage'] = writer.close()

    def simulate(self, project, duration=40, seed=7, condition=0.16, fault='none'):
        run = self._create(project, duration, seed, condition, fault)
        self._produce(run)
        return self.get(run['id'])

    def start(self, project, duration=40, seed=7, condition=0.16, fault='none', speed=1):
        speed = float(speed)
        if not math.isfinite(speed) or not 0.25 <= speed <= 10:
            raise ValueError('Simulation speed must be between 0.25 and 10')
        run = self._create(project, duration, seed, condition, fault)
        stop = threading.Event()
        thread = threading.Thread(target=self._produce, args=(run, stop, speed), daemon=True)
        self.workers[run['id']] = (stop, thread)
        thread.start()
        return self.get(run['id'])

    def stop(self, run_id):
        worker = self.workers.get(run_id)
        if worker:
            worker[0].set()
            worker[1].join(timeout=3)
        return self.get(run_id)

    def close(self):
        for stop, thread in list(self.workers.values()):
            stop.set()
        for stop, thread in list(self.workers.values()):
            thread.join(timeout=3)
        with self.lock:
            for run_id in list(self.writers):
                run = self.runs.get(run_id)
                if run is not None:
                    self._close_writer(run)
                    if run['status'] == 'acquiring':
                        self._save(run)
                else:
                    self.writers.pop(run_id).close()

    def annotate(self, run_id, t, text):
        t = float(t)
        if not math.isfinite(t) or not str(text).strip() or len(str(text)) > 240:
            raise ValueError('Annotation requires finite time and 1-240 characters')
        with self.lock:
            run = self.runs[run_id]
            if not 0 <= t <= run['duration']:
                raise ValueError('Annotation is outside run')
            self._event(run, t, 'annotation', str(text).strip())
            self._save(run)
        return self.get(run_id)

    def import_csv(self, project, text):
        config = projects()[project]
        channels = {c['id']: c for c in config['channels']}
        reader = csv.DictReader(io.StringIO(text))
        if reader.fieldnames != FIELDS:
            raise ValueError('Import requires the DAQ long-form CSV export schema')
        frames = {}
        provenance = set()
        source_ids = set()
        for row in reader:
            source_ids.add(row['run_id'])
            if len(source_ids) != 1 or not re.fullmatch(r'[a-f0-9]{32}', row['run_id']):
                raise ValueError('CSV must contain exactly one valid source run ID')
            sequence, t, value = int(row['sequence']), float(row['source_time_s']), float(row['value'])
            channel = row['channel']
            if channel not in channels or row['unit'] != channels[channel]['unit']:
                raise ValueError('Unknown channel or incompatible units')
            if not all(math.isfinite(v) for v in (t, value)) or not 0 <= t <= IMPORT_MAX_S or not 0 <= sequence <= 100000:
                raise ValueError('Invalid sequence, time or nonfinite sample')
            if row['quality'] != 'valid' or row['kind'] != channels[channel]['kind']:
                raise ValueError('Sample quality or kind does not match project schema')
            if row['provenance'] not in {'SYNTHETIC', 'RECORDED'}:
                raise ValueError('Unknown provenance')
            provenance.add(row['provenance'])
            frame = frames.setdefault(sequence, {'sequence': sequence, 't': t, 'values': {}})
            if frame['t'] != t or channel in frame['values']:
                raise ValueError('Conflicting timestamps or duplicate samples')
            frame['values'][channel] = value
            if len(frames) > IMPORT_MAX_FRAMES:
                raise ValueError(f'Demo import is limited to {IMPORT_MAX_FRAMES} frames')
        ordered = sorted(frames.values(), key=lambda f: f['sequence'])
        if not ordered or len(provenance) != 1 or any(a['t'] >= b['t'] for a, b in zip(ordered, ordered[1:])):
            raise ValueError('Empty, mixed-provenance or nonmonotonic CSV')
        run = self._create(project, max(0.1, ordered[-1]['t']), max_duration=IMPORT_MAX_S)
        run.update({'frames': ordered, 'provenance': provenance.pop(), 'status': 'complete', 'frame_count': len(ordered),
                    'name': config['name'] + ' imported CSV'})
        with self.lock:
            for frame in ordered:
                self._persist_frame(run, frame)
            self._close_writer(run)
            self._save(run)
        return self.get(run['id'])

    def _csv_rows(self, run_id, frames, channels, provenance):
        out = io.StringIO(newline='')
        writer = csv.DictWriter(out, fieldnames=FIELDS)
        for frame in frames:
            for channel, value in frame['values'].items():
                info = channels.get(channel, {'unit': 'unknown', 'kind': 'unknown'})
                writer.writerow({'run_id': run_id, 'sequence': frame['sequence'], 'source_time_s': frame['t'],
                                 'channel': channel, 'value': value, 'unit': info['unit'],
                                 'provenance': provenance, 'quality': 'valid', 'kind': info['kind']})
        return out.getvalue()

    def orientation_at(self, run_id, at):
        """Replay of the display-only IMU orientation estimate at run time `at` (seconds), computed from the
        recorded raw IMU channels by the same filter as the live view (imu_orientation.py). Reads raw.jsonl
        (disk-backed runs) or the in-memory frames; never writes. Results are cached per run and extended as
        a recording grows."""
        with self.lock:
            run = self.runs[run_id]
            channels = run['config']['channels']
            disk = bool(run.get('window_s'))
            acquiring = run['status'] == 'acquiring'
            frames = None if disk else list(run['frames'])
        with self._orientation_lock:
            replay = self._orientation.get(run_id)
            if replay is None:
                replay = self._orientation[run_id] = ReplayOrientation(channels)
            if replay.any_present():
                if disk:
                    if acquiring:
                        self.flush(run_id)
                    replay.feed_file(self.root / run_id / 'raw.jsonl')
                else:
                    replay.feed_frames(frames)
            return replay.at(at)

    def iter_export_csv(self, run_id, batch=500):
        """Yield the long-form CSV in chunks. Disk-backed runs stream every frame from raw.jsonl."""
        with self.lock:
            run = self.runs[run_id]
            channels = {c['id']: c for c in run['config']['channels']}
            provenance = run['provenance']
            disk = bool(run.get('window_s'))
            frames = None if disk else list(run['frames'])
        header = io.StringIO(newline='')
        csv.DictWriter(header, fieldnames=FIELDS).writeheader()
        yield header.getvalue()
        if not disk:
            for start in range(0, len(frames), batch):
                yield self._csv_rows(run_id, frames[start:start + batch], channels, provenance)
            return
        self.flush(run_id)
        path = self.root / run_id / 'raw.jsonl'
        if not path.exists():
            return
        pending = []
        last = -1
        with path.open('r', encoding='utf-8', newline='\n') as file:
            for line in file:
                if not line.endswith('\n'):
                    break  # a line still being written; not yet part of the record
                try:
                    frame = json.loads(line)
                except ValueError:
                    continue  # reported by startup recovery; never converted to data
                if frame['sequence'] <= last:
                    continue
                last = frame['sequence']
                pending.append(frame)
                if len(pending) >= batch:
                    yield self._csv_rows(run_id, pending, channels, provenance)
                    pending = []
        if pending:
            yield self._csv_rows(run_id, pending, channels, provenance)

    def export_csv(self, run_id):
        return ''.join(self.iter_export_csv(run_id))


def health(run, at):
    """Evaluate quality on replay time. No future events survive a backward seek."""
    at = max(0, min(float(at), run['duration']))
    frames = [frame for frame in run['frames'] if frame['t'] <= at + 1e-8]
    alerts = [dict(event) for event in run['events'] if event['t'] <= at and event['code'] not in INFORMATIONAL_EVENTS]
    if any(b['sequence'] != a['sequence'] + 1 for a, b in zip(frames, frames[1:])):
        if not any(a['code'] == 'packet_gap' for a in alerts):
            alerts.append({'code': 'packet_gap', 'message': 'Packet sequence has gaps'})
    freshness = max(0.25, 3 / run['config']['sample_rate_hz'])
    channels = []
    for channel in run['config']['channels']:
        if channel.get('provenance') == 'ABSENT':
            channels.append({'id': channel['id'], 'state': 'absent', 'age_s': None, 'value': None})
            continue
        sample = next((f for f in reversed(frames) if channel['id'] in f['values']), None)
        age = at - sample['t'] if sample else None
        channel_freshness = max(0.25, 3 / channel.get('rate_hz', run['config']['sample_rate_hz']))
        state = 'missing' if sample is None else ('stale' if age > channel_freshness else 'valid')
        channels.append({'id': channel['id'], 'state': state, 'age_s': age,
                         'value': sample['values'][channel['id']] if sample else None})
        if state != 'valid':
            alerts.append({'code': state, 'channel': channel['id'], 'message': channel['name'] + ' is ' + state})
    energy = 0.0
    covered = 0.0
    for a, b in zip(frames, frames[1:]):
        dt = b['t'] - a['t']
        if b['sequence'] == a['sequence'] + 1 and 0 < dt <= freshness and 'power' in a['values'] and 'power' in b['values']:
            energy += dt * (a['values']['power'] + b['values']['power']) / 2
            covered += dt
    return {'state': 'degraded' if alerts else 'valid', 'alerts': alerts, 'channels': channels,
            'frame_count': len(frames), 'energy_j': energy, 'covered_s': covered, 'at': at}
