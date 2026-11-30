"""Download a whole session off the Teensy's microSD card, verified and restartable.

Where it goes: <sessions folder>/S#####_xxxxxxxx/SEG####.odl, the same layout the card has, so every stage
tool takes it as is (python -m tools.bringup stage-b --session <that folder>). The sessions folder sits next
to the app's data folder (sessions_dir below): C:\\Users\\<name>\\OrbitalDAQ\\sessions by default.

How each file is checked:
  1. every data line: the orbital-daq/2 line CRC-32, then offset, length and the CRC-32 of its own bytes
     (client.py); a line that fails is not written and the rest of that burst is requested again;
  2. the whole file: CRC-32 of the file on the PC against the Teensy's CRC-32 of the same file, either the one
     it built while sending (a file read from offset 0 without gaps) or a separate crc request;
  3. only then is SEG####.odl.part renamed to SEG####.odl.
Restartable: a cancelled or broken download leaves the .part file; the next download of that session
continues from its last whole chunk. Finished files whose size and CRC-32 were checked (download.json) are
skipped. Nothing on the card is changed.

Speed (firmware 0.4.1, orbital-cmd/2): 1 MB read requests by default, and the optional Teensy knobs chunk
(bytes per data line) and budget (microseconds of work per Teensy loop pass); every done line then carries the
Teensy's timing, summed here into report['teensy'] (docs/READING_THE_CHECKS.md section 8). An orbital-cmd/1
logger (0.4.0) gets exactly the 0.4.0 requests: 128 kB bursts, no knobs.
"""
import json
import os
import threading
import time
import zlib
from datetime import datetime, timezone
from pathlib import Path

from . import proto
from .client import CommandError, CommandTimeout

BURST = 1048576         # bytes per read request for orbital-cmd/2 (firmware 0.4.1; its limit, proto.MAX_READ)
BURST_V1 = 131072       # orbital-cmd/1 (firmware 0.4.0, limit proto.MAX_READ_V1)
RETRIES = 6             # read requests in a row that may make no progress before the download stops
RECEIPT = 'download.json'
SUMMED = ('us', 'lines', 'sd_us', 'enc_us', 'usb_wait_us', 'usb_waits', 'pause_us', 'pauses', 'passes', 'budget_ends')
PEAKS = ('sd_max_us', 'ring_max')


def plan(commands, burst=None, chunk=None, budget=None):
    """The read requests to send, from the hello's commands block (proto.commands_from_hello) and the user's
    choices. Raises ValueError for a choice the logger cannot take, before anything is sent."""
    knobs = bool(commands and commands.get('knobs'))
    protocol = (commands or {}).get('protocol', proto.PROTOCOL_V1)
    limit = (commands or {}).get('max_read', proto.MAX_READ_V1)
    if (chunk is not None or budget is not None) and not knobs:
        raise ValueError(f'the logger speaks {protocol} (firmware 0.4.0), which has no tuning knobs; '
                         'leave out --chunk and --budget, or flash firmware 0.4.1')
    if chunk is not None and not proto.valid_chunk(chunk):
        raise ValueError(f'chunk must be a multiple of {proto.CHUNK_STEP} from {proto.CHUNK_MIN} to {proto.CHUNK_MAX} '
                         f'bytes, not {chunk}')
    if budget is not None and not proto.valid_budget(budget):
        raise ValueError(f'budget must be {proto.BUDGET_MIN_US} to {proto.BUDGET_MAX_US} microseconds, not {budget}')
    burst = burst if burst is not None else (BURST if knobs else BURST_V1)
    if not proto.CHUNK <= burst <= limit:
        raise ValueError(f'burst must be {proto.CHUNK} to {limit} bytes for {protocol}, not {burst}')
    return {'protocol': protocol, 'knobs': knobs, 'burst': burst, 'chunk': chunk, 'budget': budget}


class TeensyStats:
    """Sums the orbital-cmd/2 'stats' of every done line of a download (None-safe for orbital-cmd/1)."""

    def __init__(self):
        self.bursts = 0
        self.bytes = 0
        self.sums = dict.fromkeys(SUMMED, 0)
        self.peaks = dict.fromkeys(PEAKS, 0)
        self.chunk = None
        self.budget_us = None

    def add(self, done):
        stats = (done or {}).get('stats')
        if not isinstance(stats, dict):
            return
        self.bursts += 1
        self.bytes += int(done.get('len') or 0)
        for k in SUMMED:
            self.sums[k] += int(stats.get(k) or 0)
        for k in PEAKS:
            self.peaks[k] = max(self.peaks[k], int(stats.get(k) or 0))
        self.chunk, self.budget_us = stats.get('chunk'), stats.get('budget_us')

    def report(self):
        if not self.bursts:
            return None
        return dict(self.sums, **self.peaks, bursts=self.bursts, bytes=self.bytes, chunk=self.chunk,
                    budget_us=self.budget_us)


def sessions_dir(data_dir):
    """The folder downloads go to: next to the runs folder when the data folder is called 'runs' (the default
    C:\\Users\\<name>\\OrbitalDAQ\\runs gives C:\\Users\\<name>\\OrbitalDAQ\\sessions), else a 'sessions' folder
    inside the data folder. The data folder itself follows daq_settings.py (DAQ_DATA_DIR, then the folder
    saved with Change data folder, then the default)."""
    data_dir = Path(data_dir)
    return (data_dir.parent if data_dir.name.lower() == 'runs' else data_dir) / 'sessions'


def file_crc(path, chunk=1 << 20):
    crc = 0
    with open(path, 'rb') as f:
        while True:
            block = f.read(chunk)
            if not block:
                return format(crc & 0xffffffff, '08x')
            crc = zlib.crc32(block, crc)


class Cancelled(RuntimeError):
    pass


def _load_receipt(folder):
    try:
        data = json.loads((folder / RECEIPT).read_text(encoding='utf-8'))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _save_receipt(folder, receipt):
    tmp = folder / (RECEIPT + '.tmp')
    tmp.write_text(json.dumps(receipt, indent=2) + '\n', encoding='utf-8')
    os.replace(tmp, folder / RECEIPT)


def download_file(client, session, name, size, folder, progress=None, cancel=None, burst=BURST_V1,
                  clock=time.monotonic, chunk=None, budget=None, stats=None):
    """One SEG####.odl, verified. Returns {'name', 'bytes', 'crc', 'crc_source', 'resumed_from'}. chunk and budget
    are passed to every read (orbital-cmd/2 only); stats (a TeensyStats) collects each done line's timing."""
    final = folder / name
    part = folder / (name + '.part')
    offset = 0
    if part.exists():
        offset = part.stat().st_size // proto.CHUNK * proto.CHUNK   # keep whole chunks only
        if offset > size:
            offset = 0
        with open(part, 'r+b') as f:
            f.truncate(offset)
    else:
        part.write_bytes(b'')
    resumed_from = offset
    device_crc = None
    stalls = 0
    with open(part, 'r+b') as out:
        out.seek(offset)

        def write(at, data):
            out.seek(at)
            out.write(data)
            if progress:
                progress(name, at + len(data), size)

        while offset < size:
            if cancel is not None and cancel.is_set():
                raise Cancelled('download cancelled')
            # After a burst that made no progress, ask for less (down to one chunk) before giving up.
            want = min(max(proto.CHUNK, burst >> stalls), size - offset)
            try:
                done, end = client.read(session, name, offset, want, write, chunk=chunk, budget=budget)
                if stats is not None:
                    stats.add(done)
            except CommandTimeout:
                client.cancel()
                done, end = None, offset
            if end > offset:
                stalls = 0
            else:
                stalls += 1
                if stalls >= RETRIES:
                    raise CommandTimeout(f'{name}: no progress after {RETRIES} read requests at offset {offset}')
            offset = end
            if done and done.get('file_crc') and done.get('eof') and offset == size:
                device_crc = done['file_crc']
        out.truncate(size)
    local = file_crc(part)
    source = 'sent with the last chunk'
    if device_crc is None:
        device_crc = client.crc(session, name, size)
        source = 'crc request'
    if local != device_crc:
        raise CommandError('crc_mismatch', f'{name}: CRC-32 on the PC {local}, on the Teensy {device_crc}; '
                                           'the .part file is kept; download again to retry')
    os.replace(part, final)
    return {'name': name, 'bytes': size, 'crc': local, 'crc_source': source, 'resumed_from': resumed_from}


def download_session(client, session, dest_root, progress=None, cancel=None, burst=None, clock=time.monotonic,
                     chunk=None, budget=None):
    """Every SEG####.odl of `session` into dest_root/session. progress(dict) is called often. burst, chunk and
    budget default to what the connected logger supports best (plan()). Returns a report dict (also written to
    dest_root/session/download.json) with 'tuning' and, for orbital-cmd/2, 'teensy' (summed timing)."""
    if not proto.SESSION.match(session):
        raise ValueError(f'not a session folder name: {session!r} (S#####_xxxxxxxx)')
    tuning = plan(client.capabilities(), burst, chunk, budget)
    teensy = TeensyStats()
    listing = client.files(session)
    if listing.get('current'):
        raise CommandError('current_session', f'{session} is being written now; it can be downloaded after the '
                                              'Teensy has started a new session (power-cycle it)')
    files = listing['files']
    folder = Path(dest_root) / session
    folder.mkdir(parents=True, exist_ok=True)
    receipt = _load_receipt(folder)
    done_files = {f['name']: f for f in receipt.get('files', []) if isinstance(f, dict)}
    total = sum(f['bytes'] for f in files)
    started = clock()
    state = {'base': 0, 'current': 0}
    report_files = []

    def tick(name, file_done, file_size):
        if progress:
            elapsed = max(clock() - started, 1e-6)
            sent = state['base'] + file_done
            progress({'session': session, 'file': name, 'file_done': file_done, 'file_bytes': file_size,
                      'done': sent, 'total': total, 'seconds': elapsed,
                      'rate': (sent - state['skipped']) / elapsed if elapsed > 0 else 0.0})

    state['skipped'] = 0
    for f in files:
        name, size = f['name'], f['bytes']
        final = folder / name
        previous = done_files.get(name)
        if final.exists() and final.stat().st_size == size and previous and previous.get('bytes') == size \
                and previous.get('crc') == file_crc(final):
            report_files.append(dict(previous, skipped=True))
            state['base'] += size
            state['skipped'] += size
            tick(name, 0, size)
            continue
        if final.exists():
            final.replace(folder / (name + '.part'))   # unverified leftover: resume or redo it
        result = download_file(client, session, name, size, folder, tick, cancel, tuning['burst'], clock,
                               tuning['chunk'], tuning['budget'], teensy)
        report_files.append(result)
        state['base'] += size
        receipt = {'session': session, 'files': report_files + [x for x in done_files.values()
                                                                 if x['name'] not in {r['name'] for r in report_files}],
                   'complete': False, 'source': f"Teensy microSD card over USB ({tuning['protocol']})"}
        _save_receipt(folder, receipt)
    elapsed = clock() - started
    moved = total - state['skipped']
    report = {'session': session, 'folder': str(folder), 'files': report_files, 'bytes': total,
              'bytes_transferred': moved, 'seconds': round(elapsed, 2),
              'rate_bytes_per_s': round(moved / elapsed, 1) if elapsed > 0 else None, 'complete': True,
              'verified': 'every chunk CRC-32 and every file CRC-32 matched the Teensy',
              'tuning': tuning, 'teensy': teensy.report(),
              'finished_utc': datetime.now(timezone.utc).isoformat(timespec='seconds'),
              'source': f"Teensy microSD card over USB ({tuning['protocol']})"}
    _save_receipt(folder, report)
    return report


class DownloadJob:
    """A download on a worker thread, for the app (progress for polling, cancel by event)."""

    def __init__(self, client, session, dest_root, on_finish=None):
        self.client = client
        self.session = session
        self.dest_root = dest_root
        self.cancel = threading.Event()
        self.progress = {'session': session, 'done': 0, 'total': 0, 'rate': 0.0, 'file': None}
        self.status = 'running'
        self.result = None
        self.error = None
        self.on_finish = on_finish
        self.thread = threading.Thread(target=self._run, name='card-download', daemon=True)

    def start(self):
        self.thread.start()
        return self

    def _tick(self, info):
        self.progress = info

    def _run(self):
        try:
            self.result = download_session(self.client, self.session, self.dest_root, self._tick, self.cancel)
            self.status = 'done'
        except Cancelled:
            self.status = 'cancelled'
            self.client.cancel()
        except (CommandError, CommandTimeout, OSError, ValueError) as error:
            self.status = 'failed'
            self.error = str(error)
        finally:
            if self.on_finish:
                self.on_finish(self)

    def snapshot(self):
        return {'session': self.session, 'status': self.status, 'progress': dict(self.progress),
                'result': self.result, 'error': self.error}
