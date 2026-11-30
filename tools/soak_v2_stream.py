"""SYNTHETIC orbital-daq/2 soak through the real host acquisition path (no physical port).

A sender thread emits 50 Hz samples, 1 Hz health and a 5 s hello in real time (device timestamps
advance exactly 20 ms per sample) over a loopback TCP socket that pyserial opens as socket://.
The full HTTP server runs in-process with a browser-like poller (incremental /api/run fetch every
300 ms, /api/connections/state every 500 ms). At the end it checks that every sent sample is on
disk, that the on-disk count equals the sequence span, and reports process memory over time.

Example: .venv/Scripts/python.exe tools/soak_v2_stream.py --minutes 30 --report <temp>/soak.json
"""
import argparse
import ctypes
import json
import socket
import sys
import tempfile
import threading
import time
import tracemalloc
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / 'tools'))
import serial  # noqa: E402
from daq_settings import Settings  # noqa: E402
from portable_server import build_server  # noqa: E402
from serial_acquisition import SerialAcquisition  # noqa: E402
from orbital_v2_stream import V2Stream  # noqa: E402


def rss_bytes():
    if sys.platform == 'win32':
        from ctypes import wintypes

        class Counters(ctypes.Structure):
            _fields_ = [('cb', wintypes.DWORD), ('PageFaultCount', wintypes.DWORD)] + \
                       [(name, ctypes.c_size_t) for name in ['PeakWorkingSetSize', 'WorkingSetSize', 'QuotaPeakPagedPoolUsage',
                                                            'QuotaPagedPoolUsage', 'QuotaPeakNonPagedPoolUsage',
                                                            'QuotaNonPagedPoolUsage', 'PagefileUsage', 'PeakPagefileUsage']]
        counters = Counters()
        counters.cb = ctypes.sizeof(counters)
        process = ctypes.windll.kernel32.GetCurrentProcess
        process.restype = wintypes.HANDLE
        get = ctypes.windll.psapi.GetProcessMemoryInfo
        get.argtypes = [wintypes.HANDLE, ctypes.POINTER(Counters), wintypes.DWORD]
        get(process(), ctypes.byref(counters), counters.cb)
        return counters.WorkingSetSize
    import resource
    return resource.getrusage(resource.RUSAGE_SELF).ru_maxrss * 1024


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument('--minutes', type=float, default=30)
    parser.add_argument('--data-dir', type=Path, default=None)
    parser.add_argument('--report', type=Path, default=None)
    parser.add_argument('--no-tracemalloc', action='store_true')
    args = parser.parse_args()
    if not args.no_tracemalloc:
        tracemalloc.start()
    temp = None
    if args.data_dir is None:
        temp = tempfile.TemporaryDirectory(prefix='orbital-soak-')
        args.data_dir = Path(temp.name)

    listener = socket.socket()
    listener.bind(('127.0.0.1', 0))
    listener.listen(1)
    stop_samples = threading.Event()
    stop_all = threading.Event()
    sent = {'samples': 0, 'first': None, 'last': None, 'late_max_s': 0.0}

    def sender():
        peer, _ = listener.accept()
        stream = V2Stream()
        origin = time.monotonic()
        ticks = 0
        last_hello = -10.0
        last_health = 0.0
        try:
            while not stop_all.is_set():
                due = origin + ticks / stream.rate_hz
                delay = due - time.monotonic()
                if delay > 0 and stop_all.wait(delay):
                    break
                sent['late_max_s'] = max(sent['late_max_s'], -delay)
                ticks += 1
                elapsed = time.monotonic() - origin
                lines = []
                if elapsed - last_hello >= 5:
                    lines.append(stream.hello())
                    last_hello = elapsed
                if not stop_samples.is_set():
                    if sent['first'] is None:
                        sent['first'] = stream.sequence
                    sent['last'] = stream.sequence
                    lines.append(stream.sample())
                    sent['samples'] += 1
                if elapsed - last_health >= 1:
                    lines.append(stream.health())
                    last_health = elapsed
                peer.sendall(b''.join(lines))
        finally:
            peer.close()

    def factory(store, settings):
        return SerialAcquisition(store, settings, port_provider=lambda: [{'device': 'SOAK-FIXTURE', 'description': 'SYNTHETIC soak'}],
                                 transport_factory=lambda port, config: serial.serial_for_url(
                                     'socket://127.0.0.1:' + str(listener.getsockname()[1]), timeout=.05))

    threading.Thread(target=sender, daemon=True).start()
    server = build_server(args.data_dir, port=0, seed=False, settings=Settings(), serial_factory=factory)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    base = 'http://127.0.0.1:' + str(server.server_port)

    def call(path, payload=None):
        data = json.dumps(payload).encode() if payload is not None else None
        request = urllib.request.Request(base + path, data=data, headers={'Content-Type': 'application/json'})
        with urllib.request.urlopen(request, timeout=30) as response:
            return json.loads(response.read())

    call('/api/connections', {'action': 'connect', 'port': 'SOAK-FIXTURE', 'confirm_safe_open': True})
    deadline = time.monotonic() + 15
    while call('/api/connections/state')['state'] != 'STREAMING':
        if time.monotonic() > deadline:
            raise SystemExit('stream never reached STREAMING')
        time.sleep(0.05)
    run_id = call('/api/connections', {'action': 'start_recording'})['run_id']
    started = time.monotonic()

    poll = {'requests': 0, 'frames': 0, 'last_seq': -1, 'discontinuities': 0, 'max_body_bytes': 0, 'errors': 0}

    def poller():
        next_state = 0.0
        while not stop_all.is_set():
            try:
                with urllib.request.urlopen(f"{base}/api/run/{run_id}?after={poll['last_seq']}&at=latest", timeout=30) as response:
                    raw = response.read()
                poll['max_body_bytes'] = max(poll['max_body_bytes'], len(raw))
                body = json.loads(raw)
                poll['requests'] += 1
                for frame in body['frames']:
                    if poll['last_seq'] >= 0 and frame['sequence'] != poll['last_seq'] + 1:
                        poll['discontinuities'] += 1
                    poll['last_seq'] = frame['sequence']
                    poll['frames'] += 1
                if time.monotonic() >= next_state:
                    call('/api/connections/state')
                    next_state = time.monotonic() + 0.5
            except Exception:  # counted, reported
                poll['errors'] += 1
            stop_all.wait(0.3)

    threading.Thread(target=poller, daemon=True).start()
    memory = []
    total_s = args.minutes * 60
    next_sample = 0.0
    while True:
        elapsed = time.monotonic() - started
        if elapsed >= next_sample:
            entry = {'elapsed_s': round(elapsed, 1), 'rss_mb': round(rss_bytes() / 2**20, 2)}
            if tracemalloc.is_tracing():
                current, peak = tracemalloc.get_traced_memory()
                entry.update({'traced_mb': round(current / 2**20, 2), 'traced_peak_mb': round(peak / 2**20, 2)})
            with server.store.lock:
                live = server.store.runs[run_id]
                entry.update({'frames_in_memory': len(live['frames']), 'frame_count': live['frame_count']})
            memory.append(entry)
            print(json.dumps(entry), flush=True)
            next_sample += 60
        if elapsed >= total_s:
            break
        time.sleep(min(1.0, max(0.05, total_s - elapsed)))

    stop_samples.set()
    time.sleep(1.0)
    state = call('/api/connections/state')
    call('/api/connections', {'action': 'stop_recording'})
    stop_all.set()
    time.sleep(0.5)
    run = call(f'/api/run/{run_id}?after={2**62}')
    raw_path = args.data_dir / run_id / 'raw.jsonl'
    sequences = [json.loads(line)['sequence'] for line in raw_path.read_text(encoding='utf-8').splitlines() if line.strip()]
    contiguous = all(b == a + 1 for a, b in zip(sequences, sequences[1:]))
    csv_rows = 0
    with urllib.request.urlopen(base + '/api/export/' + run_id, timeout=300) as response:
        for _ in response:
            csv_rows += 1
    call('/api/connections', {'action': 'disconnect'})
    server.shutdown()
    server.store.close()
    server.server_close()
    listener.close()
    report = {
        'what': 'SYNTHETIC orbital-daq/2 real-time soak over loopback socket:// through SerialAcquisition, RunStore writer and HTTP server',
        'minutes': args.minutes, 'run_id': run_id,
        'sent_samples': sent['samples'], 'sent_first_sequence': sent['first'], 'sent_last_sequence': sent['last'],
        'sender_max_lateness_s': round(sent['late_max_s'], 4),
        'disk_samples': len(sequences), 'disk_first_sequence': sequences[0] if sequences else None,
        'disk_last_sequence': sequences[-1] if sequences else None,
        'sequence_span': (sequences[-1] - sequences[0] + 1) if sequences else 0,
        'disk_contiguous': contiguous, 'csv_rows_including_header': csv_rows,
        'counters_at_end': state['counters'], 'alarms_at_end': state['alarms'],
        'run_status': run['status'], 'run_frame_count': run['frame_count'], 'storage': run.get('storage'),
        'poller': poll, 'memory': memory,
    }
    # The device streams before host recording starts, so the recorded span starts at the first
    # sample after start_recording. Zero loss: the host received every sent line, and every sample
    # the sender emitted from the first recorded sequence to the last is on disk exactly once.
    report['sent_since_first_recorded'] = (sent['last'] - sequences[0] + 1) if sequences else 0
    report['zero_loss'] = (state['counters']['samples_received'] == sent['samples']
                           and report['disk_samples'] == report['sequence_span'] == report['sent_since_first_recorded']
                           and report['disk_last_sequence'] == sent['last'] and contiguous
                           and state['counters']['packet_gaps'] == 0 and state['counters']['crc_rejects'] == 0
                           and (run.get('storage') or {}).get('overflow') == 0
                           and poll['discontinuities'] == 0 and poll['frames'] == report['disk_samples'])
    text = json.dumps(report, indent=2)
    if args.report:
        args.report.write_text(text, encoding='utf-8')
    print(text, flush=True)
    if temp:
        temp.cleanup()
    return 0 if report['zero_loss'] else 1


if __name__ == '__main__':
    raise SystemExit(main())
