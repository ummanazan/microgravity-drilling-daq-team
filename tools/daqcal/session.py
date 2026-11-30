"""ODL1 session access for the calibration tools, built on tools/daqlog.

Times given to these helpers are session seconds: seconds since the first readable segment
opened, the same definition as the session_t_s column of logcheck --csv-dir exports.
"""
import bisect
import math
from pathlib import Path

from ..daqlog import codec, reader

ADC_SOURCES = ('axial_adc', 'torque_adc')
IMU_SOURCES = ('frame_imu', 'drill_imu')
AXES = ('x', 'y', 'z')


class SessionError(ValueError):
    pass


class _Base(reader.NullSink):
    def __init__(self):
        self.header = None
        self.zero_us = None
        self.segment = None
        self.segments = []

    def begin_segment(self, info):
        if self.header is None:
            self.header = info['header']
            self.zero_us = info.get('segment_open_us') or 0
            self.on_header()
        self.segment = info['name']
        self.segments.append(info['name'])

    def on_header(self):
        pass


class WindowCollector(_Base):
    """Collect one source's records inside non-overlapping session-time windows."""

    def __init__(self, source, windows_s):
        super().__init__()
        if source not in codec.TYPE_BY_NAME:
            raise SessionError(f'unknown source {source!r}')
        self.source = source
        self.rtype = codec.TYPE_BY_NAME[source]
        order = sorted(range(len(windows_s)), key=lambda i: windows_s[i][0])
        for a, b in zip(order, order[1:]):
            if windows_s[b][0] < windows_s[a][1]:
                raise SessionError(f'windows {windows_s[a]} and {windows_s[b]} overlap')
        for w in windows_s:
            if not (math.isfinite(w[0]) and math.isfinite(w[1])) or w[1] <= w[0]:
                raise SessionError(f'window {w} must have t_end_s > t_start_s')
        self.windows_s = list(windows_s)
        self.order = order
        self.rows = [[] for _ in windows_s]
        self.win_segments = [set() for _ in windows_s]
        self.starts = self.ends = None

    def on_header(self):
        self.starts = [self.zero_us + self.windows_s[i][0] * 1e6 for i in self.order]
        self.ends = [self.zero_us + self.windows_s[i][1] * 1e6 for i in self.order]

    def consume(self, recs, times):
        rows, ts = recs[self.rtype], times[self.rtype]
        if not ts or self.starts is None:
            return
        starts, ends, order = self.starts, self.ends, self.order
        if ts[-1] < starts[0] or ts[0] > ends[-1]:
            return
        for r, t in zip(rows, ts):
            k = bisect.bisect_right(starts, t) - 1
            if k >= 0 and t <= ends[k]:
                i = order[k]
                self.rows[i].append(r)
                self.win_segments[i].add(self.segment)


def session_facts(collector, scan):
    header = collector.header or {}
    decl = (header.get('sources') or {})
    return {'session_id': scan.get('session_id'), 'session_number': scan.get('session_number'),
            'path': str(scan.get('path')), 'provenance': header.get('provenance'),
            'source_provenance': {n: d.get('provenance') for n, d in decl.items() if isinstance(d, dict)},
            'firmware': header.get('firmware'), 'generator': header.get('generator'),
            'segments_read': [s['name'] for s in scan['segments'] if s['error'] is None]}


def source_decl(header, source):
    decl = ((header or {}).get('sources') or {}).get(source)
    if not isinstance(decl, dict):
        raise SessionError(f'session header does not declare source {source}')
    if decl.get('provenance') == 'ABSENT':
        raise SessionError(f'source {source} is declared ABSENT in this session')
    return decl


def _stats(values):
    n = len(values)
    m = math.fsum(values) / n
    sd = math.sqrt(math.fsum((v - m) ** 2 for v in values) / (n - 1)) if n > 1 else None
    return m, sd


def extract_windows(path, source, windows_s, exclude_status=codec.ADC_STATUS_FIRST):
    """Mean and standard deviation of raw counts per window.

    Returns (facts, decl, results). Each result has n, expected_n (window length times the
    configured rate), mean and std per payload field (ADC: count; IMU: ax..gz), counter gaps
    inside the window, excluded samples (ADC status bits in exclude_status) and segments.
    """
    path = Path(path)
    collector = WindowCollector(source, windows_s)
    scan = reader.scan_session(path, collector)
    if collector.header is None:
        raise SessionError(f'{path}: no readable ODL1 segment')
    decl = source_decl(collector.header, source)
    rate = decl.get('rate_hz')
    fields = codec.FIELDS_BY_TYPE[collector.rtype]
    adc = source in ADC_SOURCES
    results = []
    for (t0, t1), rows, segs in zip(windows_s, collector.rows, collector.win_segments):
        excluded = 0
        if adc and exclude_status:
            kept = [r for r in rows if not r[4] & exclude_status]
            excluded = len(rows) - len(kept)
        else:
            kept = rows
        gaps = 0
        for a, b in zip(rows, rows[1:]):
            d = (b[1] - a[1]) % codec.COUNTER_MODULUS
            gaps += d - 1 if d != 1 else 0
        res = {'t_start_s': t0, 't_end_s': t1, 'n': len(kept), 'excluded_samples': excluded,
               'expected_n': round((t1 - t0) * rate) if rate else None, 'missing_in_window': gaps,
               'segments': sorted(segs), 'mean': {}, 'std': {}}
        if kept:
            use = fields[:1] if adc else fields
            for k, name in enumerate(use):
                m, sd = _stats([r[3 + k] for r in kept])
                res['mean'][name] = m
                res['std'][name] = sd
        results.append(res)
    return session_facts(collector, scan), decl, results
