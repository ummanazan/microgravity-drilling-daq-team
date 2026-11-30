"""logcheck: integrity and quality checker for ODL1 microSD logs, plus exports.

Usage (from the project root):
  .venv/Scripts/python.exe -m tools.daqlog.logcheck PATH [--json] [--strict]
      [--rate-tolerance 0.005] [--csv-dir DIR]
      [--export-run DIR --start S --duration D [--project microgravity]]
PATH is a session folder (S<number>_<id8>) or a single segment file (SEG<nnnn>.odl).
Exit status: 0 no FAIL findings, 1 at least one FAIL (or WARN with --strict), 2 usage or I/O error.
NO_CLEAN_CLOSE is a WARN by default (power loss is the normal flight ending) and a FAIL with --strict.
Finding codes and thresholds are specified in docs/LOG_FORMAT.md ("logcheck findings").
"""
import argparse
import bisect
import csv
import json
import math
import sys
import uuid
from datetime import datetime, timezone
from itertools import islice
from operator import or_, sub
from pathlib import Path

if __package__ in (None, ''):
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
    __package__ = 'tools.daqlog'

from . import codec, reader  # noqa: E402

ROOT = Path(__file__).resolve().parents[2]
FAIL, WARN = 'FAIL', 'WARN'
DATA_TYPES = (codec.TYPE_FRAME_IMU, codec.TYPE_DRILL_IMU, codec.TYPE_AXIAL_ADC, codec.TYPE_TORQUE_ADC,
              codec.TYPE_POWER, codec.TYPE_RPM, codec.TYPE_EVENT, codec.TYPE_HEALTH, codec.TYPE_DROP)
IMU_TYPES = (codec.TYPE_FRAME_IMU, codec.TYPE_DRILL_IMU)
ADC_TYPES = (codec.TYPE_AXIAL_ADC, codec.TYPE_TORQUE_ADC)
MAX_LISTED = 20
RING_HIGH_WATER_FRACTION = 0.75
SD_LATENCY_RING_FRACTION = 0.25
RPM_TIMEOUT_S = 0.5


def finding(code, severity, message, **detail):
    item = {'code': code, 'severity': severity, 'message': message}
    item.update(detail)
    return item


class SourceCheck:
    """Streaming per-source checks: counters, time order, rate, clipping, stuck values."""

    def __init__(self, rtype, decl):
        self.type = rtype
        self.name = codec.NAME_BY_TYPE[rtype]
        self.decl = decl
        self.provenance = decl.get('provenance', 'UNDECLARED') if decl else 'UNDECLARED'
        self.rate = decl.get('rate_hz') if decl else None
        self.count = 0
        self.first_t = None
        self.last_t = None
        self.last_ctr = None
        self.ctr_span = 0
        self.gaps = []
        self.gap_events = 0
        self.missing = 0
        self.nonmono = []
        self.nonmono_count = 0
        self.clipped = {}
        self.first_clip_t = None
        self.stuck = []
        self.mins = None
        self.maxs = None
        self.kind = 'imu' if rtype in IMU_TYPES else 'adc' if rtype in ADC_TYPES else 'plain'
        # RPM: derived speed statistics when the header declares tick_hz and pulses_per_rev
        self.rpm_k = None
        self.rpm_max_period = None
        if rtype == codec.TYPE_RPM and decl:
            tick, ppr = decl.get('tick_hz'), decl.get('pulses_per_rev')
            if isinstance(tick, (int, float)) and isinstance(ppr, (int, float)) and tick > 0 and ppr > 0:
                self.rpm_k = 60.0 * tick / ppr                 # rpm = rpm_k / period_ticks
                self.rpm_max_period = RPM_TIMEOUT_S * tick     # longer periods span a stop or spin-up
        self.rpm_n = 0
        self.rpm_sum = 0.0
        self.rpm_min = None
        self.rpm_max = None
        self.rpm_excluded = 0
        # stuck-run state carried across chunks
        self._prev_key = None
        self._run_len = 0
        self._run_start = None

    def update(self, rows, ts):
        n = len(rows)
        cols = list(zip(*rows))
        ctr = cols[1]
        # counters
        if self.last_ctr is None:
            seq = ctr
            t_seq = ts
        else:
            seq = (self.last_ctr,) + ctr
            t_seq = [self.last_t] + ts
        if len(seq) > 1:
            diffs = list(map(sub, islice(seq, 1, None), seq))
            ok = diffs.count(1) + diffs.count(1 - codec.COUNTER_MODULUS)
            self.ctr_span += len(diffs)
            if ok != len(diffs):
                for i, d in enumerate(diffs):
                    if d != 1 and d != 1 - codec.COUNTER_MODULUS:
                        lost = (d - 1) % codec.COUNTER_MODULUS
                        self.ctr_span += lost
                        self.missing += lost
                        self.gap_events += 1
                        if len(self.gaps) < MAX_LISTED:
                            self.gaps.append({'t_us': t_seq[i + 1], 'after_counter': seq[i], 'counter': seq[i + 1],
                                              'missing': lost})
            # EVENT records have several producers (ISRs and the main loop): counter order is push
            # order, time order is not guaranteed, so only single-producer sources are checked.
            tdiff_min = 1 if self.type == codec.TYPE_EVENT else min(map(sub, islice(t_seq, 1, None), t_seq))
            if tdiff_min <= 0:
                for i, (a, b) in enumerate(zip(t_seq, islice(t_seq, 1, None))):
                    if b <= a:
                        self.nonmono_count += 1
                        if len(self.nonmono) < MAX_LISTED:
                            self.nonmono.append({'t_us': b, 'previous_t_us': a, 'counter': seq[i + 1]})
        if self.first_t is None:
            self.first_t = ts[0]
        self.last_t = ts[-1]
        self.last_ctr = ctr[-1]
        self.count += n
        fields = cols[3:]
        mins = [min(c) for c in fields]
        maxs = [max(c) for c in fields]
        self.mins = mins if self.mins is None else list(map(min, self.mins, mins))
        self.maxs = maxs if self.maxs is None else list(map(max, self.maxs, maxs))
        if self.kind == 'imu':
            for axis, col, lo, hi in zip(codec.FIELDS_BY_TYPE[self.type], fields, mins, maxs):
                if lo == codec.IMU_MIN or hi == codec.IMU_MAX:
                    c = col.count(codec.IMU_MIN) + col.count(codec.IMU_MAX)
                    self.clipped[axis] = self.clipped.get(axis, 0) + c
                    if self.first_clip_t is None:
                        idx = next(i for i, v in enumerate(col) if v in (codec.IMU_MIN, codec.IMU_MAX))
                        self.first_clip_t = ts[idx]
            self._stuck(fields[:6], ts, tuple(c[-1] for c in fields[:6]))
        elif self.kind == 'adc':
            col = fields[0]
            if mins[0] <= -codec.ADC_CLIP or maxs[0] >= codec.ADC_CLIP:
                c = sum(1 for v in col if v <= -codec.ADC_CLIP or v >= codec.ADC_CLIP)
                self.clipped['count'] = self.clipped.get('count', 0) + c
                if self.first_clip_t is None:
                    idx = next(i for i, v in enumerate(col) if v <= -codec.ADC_CLIP or v >= codec.ADC_CLIP)
                    self.first_clip_t = ts[idx]
            self._stuck([col], ts, (col[-1],))
        elif self.rpm_k is not None:
            k, longest = self.rpm_k, self.rpm_max_period
            speeds = [k / p for p in fields[0] if 0 < p <= longest]
            self.rpm_excluded += n - len(speeds)
            if speeds:
                self.rpm_n += len(speeds)
                self.rpm_sum += sum(speeds)
                lo, hi = min(speeds), max(speeds)
                self.rpm_min = lo if self.rpm_min is None else min(lo, self.rpm_min)
                self.rpm_max = hi if self.rpm_max is None else max(hi, self.rpm_max)

    def derived_rpm(self):
        """Spindle speed statistics from RPM periods, or None when the header lacks the scale."""
        if self.type != codec.TYPE_RPM:
            return None
        if self.rpm_k is None:
            return {'available': False, 'reason': 'header lacks sources.rpm.tick_hz or pulses_per_rev'}
        out = {'available': True, 'tick_hz': self.decl.get('tick_hz'), 'pulses_per_rev': self.decl.get('pulses_per_rev'),
               'periods_used': self.rpm_n, 'periods_excluded': self.rpm_excluded,
               'excluded_rule': f'period 0 or longer than {RPM_TIMEOUT_S} s (spans a stop or spin-up)',
               'min_rpm': self.rpm_min, 'max_rpm': self.rpm_max,
               'mean_rpm': self.rpm_sum / self.rpm_n if self.rpm_n else None}
        return out

    def _stuck(self, keycols, ts, last_key):
        """Find runs of >= STUCK_RUN identical consecutive samples (all key columns equal)."""
        n = len(ts)
        if self._prev_key is not None:
            seqs = [(p,) + c for p, c in zip(self._prev_key, keycols)]
        else:
            seqs = keycols
        diffs = [map(sub, islice(s, 1, None), s) for s in seqs]
        combined = diffs[0]
        for d in diffs[1:]:
            combined = map(or_, combined, d)
        mask = bytes(map(bool, combined))
        if self._prev_key is None:
            mask = b'\x01' + mask          # first sample starts a run
        # mask[i] == 1 when sample i differs from sample i-1
        need = codec.STUCK_RUN - 1
        pos = 0
        carried = False
        if self._prev_key is not None:
            first_change = mask.find(b'\x01')
            if first_change == -1:
                self._run_len += n
                self._prev_key = last_key
                return
            self._run_len += first_change
            self._close_run()
            pos = first_change
        zeros = b'\x00' * need
        while True:
            z = mask.find(zeros, pos)
            if z == -1:
                break
            start = z - 1
            e = mask.find(b'\x01', z)
            if e == -1:
                self._run_len = n - start
                self._run_start = (ts[start], tuple(c[start] for c in keycols))
                carried = True
                break
            self._record_run(ts[start], tuple(c[start] for c in keycols), e - start)
            pos = e
        if not carried:
            last_change = mask.rfind(b'\x01')
            self._run_len = n - last_change
            self._run_start = (ts[last_change], tuple(c[last_change] for c in keycols))
        self._prev_key = last_key

    def _close_run(self):
        if self._run_len >= codec.STUCK_RUN and self._run_start is not None:
            self._record_run(self._run_start[0], self._run_start[1], self._run_len)
        self._run_len = 0
        self._run_start = None

    def _record_run(self, t_us, key, length):
        if self.kind == 'adc' and abs(key[0]) >= codec.ADC_CLIP:
            return  # saturated: reported as clipping, not as a stuck sensor
        self.stuck.append({'t_us': t_us, 'samples': length, 'value': list(key)})

    def finish(self):
        if self.kind != 'plain':
            self._close_run()

    def measured_rate(self):
        if self.count < 2 or self.last_t is None or self.last_t <= self.first_t:
            return None
        return self.ctr_span * 1e6 / (self.last_t - self.first_t)

    def summary(self):
        rate = self.measured_rate()
        out = {'type': self.type, 'provenance': self.provenance, 'records': self.count,
               'configured_rate_hz': self.rate, 'measured_rate_hz': rate,
               'rate_error': (rate / self.rate - 1) if rate and self.rate else None,
               'delivered_rate_hz': ((self.count - 1) * 1e6 / (self.last_t - self.first_t))
               if rate else None,
               'first_t_us': self.first_t, 'last_t_us': self.last_t,
               'counter_gaps': self.gap_events, 'missing_records': self.missing,
               'nonmonotonic': self.nonmono_count, 'clipped': self.clipped, 'stuck_runs': len(self.stuck),
               'longest_stuck': max((s['samples'] for s in self.stuck), default=0)}
        if self.mins is not None:
            out['min'] = dict(zip(codec.FIELDS_BY_TYPE[self.type], self.mins))
            out['max'] = dict(zip(codec.FIELDS_BY_TYPE[self.type], self.maxs))
        if self.type == codec.TYPE_RPM:
            out['event_driven'] = True
            out['derived_rpm'] = self.derived_rpm()
        return out


class Checker(reader.NullSink):
    def __init__(self, rate_tolerance=0.005):
        self.tol = rate_tolerance
        self.header0 = None
        self.zero_us = None
        self.sources = {}
        self.event_counts = {}
        self.events = []
        self.hall_sync = {}
        self.drops = []
        self.health = None
        self.health_temp = None
        self.health_last = None
        self.header_changes = []

    def begin_segment(self, info):
        header = info['header']
        if self.header0 is None:
            self.header0 = header
            self.zero_us = info.get('segment_open_us')
            decls = header.get('sources', {}) if isinstance(header.get('sources'), dict) else {}
            for rtype in DATA_TYPES:
                self.sources[rtype] = SourceCheck(rtype, decls.get(codec.NAME_BY_TYPE[rtype]))
        else:
            if header.get('sources') != self.header0.get('sources'):
                self.header_changes.append(info['name'])

    def consume(self, recs, times):
        for rtype in DATA_TYPES:
            rows = recs[rtype]
            if not rows:
                continue
            ts = times[rtype]
            self.sources[rtype].update(rows, ts)
            if rtype == codec.TYPE_EVENT:
                for r, t in zip(rows, ts):
                    code, arg = r[3], r[4]
                    name = codec.EVENT_NAMES.get(code, f'CODE_{code}')
                    self.event_counts[name] = self.event_counts.get(name, 0) + 1
                    if code in (codec.EVENT_HALL_EDGE, codec.EVENT_SYNC_LED):
                        first_last = self.hall_sync.setdefault(name, [t, t])
                        first_last[1] = t
                    elif len(self.events) < 1000:
                        self.events.append({'t_us': t, 'event': name, 'arg': arg, 'counter': r[1]})
            elif rtype == codec.TYPE_DROP:
                for r, t in zip(rows, ts):
                    self.drops.append({'t_us': t, 'source': codec.NAME_BY_TYPE.get(r[3], f'type_{r[3]}'),
                                       'lost': r[4]})
            elif rtype == codec.TYPE_HEALTH:
                cols = list(zip(*rows))[3:]
                maxs = [max(c) for c in cols]
                self.health = maxs if self.health is None else list(map(max, self.health, maxs))
                temps = cols[6]
                lo, hi = min(temps), max(temps)
                self.health_temp = (lo, hi) if self.health_temp is None else (min(lo, self.health_temp[0]),
                                                                              max(hi, self.health_temp[1]))
                self.health_last = rows[-1][3:]

    def finish(self):
        for s in self.sources.values():
            s.finish()


def _ring_seconds(header):
    """Seconds of nominal traffic the declared RAM ring holds."""
    ring = header.get('ring_bytes')
    if not ring:
        return None
    byte_rate = 0.0
    for name, decl in (header.get('sources') or {}).items():
        rtype = codec.TYPE_BY_NAME.get(name)
        if rtype and isinstance(decl, dict) and decl.get('rate_hz') and decl.get('provenance') != 'ABSENT':
            byte_rate += decl['rate_hz'] * codec.RECORD_SIZE[rtype]
    if not byte_rate:
        return None
    return ring / (byte_rate * codec.BLOCK_SIZE / codec.PAYLOAD_CAPACITY)


def evaluate(session, checker, strict=False):
    """Turn scan results and streaming checks into findings and a report dict."""
    findings = []
    segs = session['segments']
    accepted = [s for s in segs if s['error'] is None]
    if not segs:
        findings.append(finding('NO_SEGMENTS', FAIL, 'no SEG<nnnn>.odl files found'))
    for s in segs:
        if s['excluded']:
            findings.append(finding('SESSION_MISMATCH', FAIL, f"{s['name']}: header session id {s['session_id']} "
                                    f"does not belong to this session; segment excluded", segment=s['name']))
        elif s['error']:
            findings.append(finding('SEGMENT_UNREADABLE', FAIL, f"{s['name']}: {s['error']}", segment=s['name']))
    if session.get('folder_session_prefix') and session.get('session_id') and \
            not session['session_id'].startswith(session['folder_session_prefix']):
        findings.append(finding('SESSION_MISMATCH', FAIL, 'session folder name does not match the session id'))
    last_index = max((s['index'] for s in accepted), default=None)
    present = {s['index'] for s in segs}
    if present:
        missing = [i for i in range(0, max(present) + 1) if i not in present]
        if missing:
            findings.append(finding('SEGMENT_MISSING', FAIL, f'segment files missing: {missing}', segments=missing))
    prev = None
    synthetic_any = False
    for s in accepted:
        name = s['name']
        h = s['header'] or {}
        if s['partial_bytes']:
            findings.append(finding('TRUNCATED_FILE', FAIL, f"{name}: file ends with a partial block of "
                                    f"{s['partial_bytes']} bytes", segment=name, size=s['size']))
        if h.get('segment_index') != s['index'] or h.get('session_id') != s['session_id'] or \
                h.get('first_block_seq') != s['first_seq'] or h.get('format_version') != codec.FORMAT_VERSION:
            findings.append(finding('HEADER_MISMATCH', FAIL, f'{name}: header JSON disagrees with the block header '
                                    'or file name (segment_index, session_id, first_block_seq, format_version)',
                                    segment=name))
        provs = {d.get('provenance') for d in (h.get('sources') or {}).values() if isinstance(d, dict)}
        synthetic = 'SYNTHETIC' in provs
        synthetic_any |= synthetic
        if synthetic != s['synthetic_flag']:
            findings.append(finding('PROVENANCE_MISMATCH', FAIL, f'{name}: SYNTHETIC block flag disagrees with '
                                    'the per-source provenance in the header', segment=name))
        losses = s['mid_file_losses']
        if losses:
            runs = []
            for loss in losses:
                if runs and loss['index'] == runs[-1][-1]['index'] + 1:
                    runs[-1].append(loss)
                else:
                    runs.append([loss])
            for run in runs:
                reasons = sorted({x['reason'] for x in run})
                findings.append(finding('BLOCK_SEQ_GAP', FAIL, f"{name}: {len(run)} block(s) lost at file block "
                                        f"{run[0]['index']} (expected seq {run[0]['seq']}), reason {', '.join(reasons)}",
                                        segment=name, first_seq=run[0]['seq'], blocks=len(run), reasons=reasons))
            crc = [x for x in losses if x['reason'] == 'crc']
            if crc:
                findings.append(finding('CRC_FAIL', FAIL, f'{name}: {len(crc)} block(s) failed CRC-32 between valid '
                                        f'blocks (first at expected seq {crc[0]["seq"]})', segment=name,
                                        blocks=[x['seq'] for x in crc[:MAX_LISTED]]))
            foreign = [x for x in losses if x['reason'] == 'foreign_session']
            if foreign:
                findings.append(finding('SESSION_MISMATCH', FAIL, f'{name}: {len(foreign)} block(s) from another '
                                        'session between valid blocks', segment=name))
        for err in s['structure_errors'][:MAX_LISTED]:
            findings.append(finding('BLOCK_STRUCTURE', FAIL, f"{name}: block seq {err['seq']}: {err['error']}",
                                    segment=name))
        if s['unknown_flags']:
            findings.append(finding('UNKNOWN_FLAGS', WARN, f"{name}: {s['unknown_flags']} block(s) carry unknown "
                                    'flag bits', segment=name))
        if s['nonzero_padding']:
            findings.append(finding('NONZERO_PADDING', WARN, f"{name}: {s['nonzero_padding']} block(s) have "
                                    'nonzero bytes after bytes_used', segment=name))
        tail = s['trailing']
        stale = sum(v for k, v in tail.items() if k in ('crc', 'foreign_session', 'sequence', 'garbage'))
        is_last = s['index'] == last_index
        if stale:
            sev = WARN if (is_last and not s['segment_end']) else FAIL
            findings.append(finding('STALE_TRAILING_BLOCKS', sev, f"{name}: {stale} stale block(s) after the last "
                                    f"valid block (from file block {tail.get('first_index')}); ignored",
                                    segment=name, trailing=tail))
        elif tail.get('unwritten') and s['segment_end']:
            findings.append(finding('UNTRUNCATED_TAIL', WARN, f"{name}: {tail['unwritten']} unwritten preallocated "
                                    'block(s) after a closed segment (file was not truncated)', segment=name))
        if not is_last and not s['segment_end']:
            findings.append(finding('SEGMENT_NOT_CLOSED', FAIL, f'{name}: segment ends without SEGMENT_END but a '
                                    'later segment exists', segment=name, data_end_offset=s['data_end_offset']))
        if prev is not None and s['first_seq'] != prev['last_seq'] + 1:
            findings.append(finding('SEGMENT_GAP', FAIL, f"{prev['name']} ends at seq {prev['last_seq']} but "
                                    f"{name} starts at seq {s['first_seq']}", segment=name))
        prev = s
    truncation = None
    clean = False
    if accepted:
        last = max(accepted, key=lambda x: x['index'])
        clean = last['final']
        if not clean:
            truncation = {'segment': last['name'], 'byte_offset': last['data_end_offset'],
                          'last_block_seq': last['last_seq'], 'last_base_time_us': last['last_base_us']}
            # Power loss is the normal end of a flight (the firmware closes cleanly only on a 2 s STOP
            # long press), so this is a WARN unless --strict asks for a clean close.
            findings.append(finding('NO_CLEAN_CLOSE', FAIL if strict else WARN,
                                    f"session has no FINAL block (power loss or crash); data ends in "
                                    f"{last['name']} at byte {last['data_end_offset']} (block seq {last['last_seq']})",
                                    truncation_point=truncation))
    if checker.header_changes:
        findings.append(finding('HEADER_CHANGED', WARN, 'source configuration differs between segments: '
                                + ', '.join(checker.header_changes)))

    header = checker.header0 or {}
    sources = {}
    for rtype, sc in checker.sources.items():
        sources[sc.name] = sc.summary()
        if sc.count and sc.provenance == 'ABSENT':
            findings.append(finding('UNEXPECTED_SOURCE', FAIL, f'{sc.name}: {sc.count} records from a source '
                                    'declared ABSENT', source=sc.name))
        if sc.count and sc.provenance == 'UNDECLARED':
            findings.append(finding('UNDECLARED_SOURCE', FAIL, f'{sc.name}: records present but the source is not '
                                    'declared in the header', source=sc.name))
        if not sc.count and sc.rate and sc.provenance in ('REAL', 'SYNTHETIC'):
            findings.append(finding('SOURCE_SILENT', FAIL, f'{sc.name}: declared {sc.provenance} at {sc.rate} Hz but '
                                    'no records', source=sc.name))
        if sc.missing:
            findings.append(finding('COUNTER_GAP', FAIL, f'{sc.name}: {sc.gap_events} counter gap(s), '
                                    f'{sc.missing} record(s) missing', source=sc.name, gaps=sc.gaps))
        if sc.nonmono_count:
            findings.append(finding('TIME_NONMONOTONIC', FAIL, f'{sc.name}: {sc.nonmono_count} timestamp(s) not '
                                    'after the previous record of the same source', source=sc.name,
                                    examples=sc.nonmono))
        rate = sc.measured_rate()
        if sc.rate and rate and sc.count >= 10 and sc.last_t - sc.first_t >= 1_000_000:
            err = rate / sc.rate - 1
            if abs(err) > checker.tol:
                findings.append(finding('RATE_MISMATCH', FAIL, f'{sc.name}: measured {rate:.3f} Hz vs configured '
                                        f'{sc.rate} Hz ({err * 100:+.3f}%, limit {checker.tol * 100:.2f}%)',
                                        source=sc.name, measured_hz=rate, configured_hz=sc.rate))
        if sc.clipped:
            findings.append(finding('CLIPPING', FAIL, f'{sc.name}: clipped samples {sc.clipped} (first at t='
                                    f'{sc.first_clip_t} us)', source=sc.name, clipped=sc.clipped))
        if sc.stuck:
            longest = max(s['samples'] for s in sc.stuck)
            findings.append(finding('STUCK_VALUES', FAIL, f'{sc.name}: {len(sc.stuck)} run(s) of >= '
                                    f'{codec.STUCK_RUN} identical samples (longest {longest})', source=sc.name,
                                    runs=sc.stuck[:MAX_LISTED]))
    if checker.drops:
        totals = {}
        for d in checker.drops:
            totals[d['source']] = totals.get(d['source'], 0) + d['lost']
        findings.append(finding('DROP_NOTICE', FAIL, f'logger reported dropped records: {totals}', lost=totals,
                                notices=checker.drops[:MAX_LISTED]))
    health = None
    if checker.health is not None:
        names = codec.FIELDS_BY_TYPE[codec.TYPE_HEALTH]
        health = {'max': dict(zip(names, checker.health)),
                  'mcu_temp_c_range': [checker.health_temp[0] / 100, checker.health_temp[1] / 100],
                  'last': dict(zip(names, checker.health_last))}
        hm = health['max']
        if hm['total_drops']:
            findings.append(finding('HEALTH_DROPS', FAIL, f"health reports {hm['total_drops']} dropped records"))
        if hm['i2c_err_wire'] or hm['i2c_err_wire1'] or hm['i2c_err_wire2']:
            findings.append(finding('I2C_ERRORS', WARN, 'I2C error counters (Wire, Wire1, Wire2) reached '
                                    f"{hm['i2c_err_wire']}, {hm['i2c_err_wire1']}, {hm['i2c_err_wire2']}"))
        ring = header.get('ring_bytes')
        if ring and hm['ring_high_water'] > RING_HIGH_WATER_FRACTION * ring:
            findings.append(finding('RING_HIGH_WATER', WARN, f"ring high-water {hm['ring_high_water']} B exceeds "
                                    f'{RING_HIGH_WATER_FRACTION:.0%} of {ring} B'))
        ring_s = _ring_seconds(header)
        if ring_s and hm['sd_max_write_us'] > SD_LATENCY_RING_FRACTION * ring_s * 1e6:
            findings.append(finding('SD_LATENCY', WARN, f"SD max write latency {hm['sd_max_write_us']} us exceeds "
                                    f'{SD_LATENCY_RING_FRACTION:.0%} of the ring time ({ring_s:.2f} s)'))
    sd_errors = [e for e in checker.events if e['event'] == 'SD_ERROR']
    if sd_errors:
        findings.append(finding('SD_ERROR', FAIL, f'{len(sd_errors)} SD_ERROR event(s)', events=sd_errors[:MAX_LISTED]))

    failed = any(f['severity'] == FAIL or (strict and f['severity'] == WARN) for f in findings)
    duration = None
    if accepted and checker.zero_us is not None:
        ends = [s['last_base_us'] for s in accepted if s['last_base_us'] is not None]
        if ends:
            duration = (max(ends) - checker.zero_us) / 1e6
    provs = {sc.provenance for sc in checker.sources.values() if sc.provenance not in ('ABSENT', 'UNDECLARED')}
    report = {
        'tool': 'tools/daqlog/logcheck.py', 'format': 'ODL1', 'path': session['path'],
        'session_id': session.get('session_id'), 'session_number': session.get('session_number'),
        'provenance': 'SYNTHETIC' if 'SYNTHETIC' in provs else ('REAL' if provs else None),
        'synthetic': synthetic_any or 'SYNTHETIC' in provs,
        'firmware': header.get('firmware'), 'generator': header.get('generator'),
        'segments': [{k: s.get(k) for k in ('name', 'index', 'size', 'n_blocks', 'partial_bytes', 'header_blocks',
                                            'first_seq', 'last_seq', 'data_blocks', 'records', 'segment_end', 'final',
                                            'trailing', 'data_end_offset', 'error', 'excluded')}
                     | {'mid_file_losses': len(s['mid_file_losses'])} for s in segs],
        'blocks': sum(s['n_blocks'] for s in segs), 'records': sum(s['records'] for s in accepted),
        'duration_s': duration, 'clean_close': clean, 'truncation_point': truncation,
        'sources': sources, 'events': {'counts': checker.event_counts, 'listed': checker.events[:200],
                                       'hall_sync_first_last_us': checker.hall_sync},
        'drops': checker.drops[:200], 'health': health,
        'findings': findings, 'pass': not failed,
    }
    return report


def human(report):
    lines = []
    lines.append(f"ODL1 logcheck: {report['path']}")
    prov = report['provenance'] or 'UNKNOWN'
    dur = f"{report['duration_s']:.1f} s" if report['duration_s'] is not None else 'unknown duration'
    lines.append(f"Session {report['session_id']} (#{report['session_number']}), provenance {prov}"
                 f"{'  [SYNTHETIC DATA]' if report['synthetic'] else ''}, {len(report['segments'])} segment(s), "
                 f"{report['blocks']} blocks, {report['records']} records, {dur}")
    for s in report['segments']:
        state = 'FINAL' if s['final'] else 'closed' if s['segment_end'] else 'open'
        extra = ''
        if s['error']:
            extra = f" ERROR: {s['error']}"
        elif s['trailing'].get('blocks'):
            extra = f" trailing {s['trailing']}"
        lines.append(f"  {s['name']}: seq {s['first_seq']}-{s['last_seq']}, {s['data_blocks']} data blocks, "
                     f"{s['records']} records, {state}{extra}")
    lines.append(f"Clean close: {'yes' if report['clean_close'] else 'NO'}"
                 + (f"; truncation point {report['truncation_point']}" if report['truncation_point'] else ''))
    lines.append('Sources:')
    for name, s in report['sources'].items():
        rate = ''
        if s['measured_rate_hz'] is not None:
            rate = f"{s['measured_rate_hz']:.3f} Hz"
            if s['rate_error'] is not None:
                rate += f" (cfg {s['configured_rate_hz']}, {s['rate_error'] * 100:+.3f}%)"
        lines.append(f"  {name:<10} {s['provenance']:<9} {s['records']:>9} rec  {rate:<34} gaps {s['counter_gaps']} "
                     f"missing {s['missing_records']} nonmono {s['nonmonotonic']} clipped "
                     f"{sum(s['clipped'].values())} stuck {s['stuck_runs']}")
    rpm = (report['sources'].get('rpm') or {}).get('derived_rpm')
    if rpm and rpm.get('available') and rpm['periods_used']:
        lines.append(f"Spindle (rpm records, event-driven, no rate check): {rpm['periods_used']} periods, "
                     f"min {rpm['min_rpm']:.1f} / mean {rpm['mean_rpm']:.1f} / max {rpm['max_rpm']:.1f} RPM "
                     f"({rpm['pulses_per_rev']} pulses/rev, {rpm['tick_hz']} Hz ticks; "
                     f"{rpm['periods_excluded']} long periods excluded)")
    elif rpm and rpm.get('available'):
        lines.append('Spindle (rpm records, event-driven): no pulses, spindle never turned')
    elif rpm:
        lines.append(f"Spindle: derived RPM unavailable ({rpm['reason']})")
    if report['health']:
        hm = report['health']['max']
        t = report['health']['mcu_temp_c_range']
        lines.append(f"Health maxima: ring {hm['ring_high_water']} B, drops {hm['total_drops']}, I2C "
                     f"{hm['i2c_err_wire']}/{hm['i2c_err_wire1']}/{hm['i2c_err_wire2']}, SD max write "
                     f"{hm['sd_max_write_us']} us, MCU {t[0]:.2f} to {t[1]:.2f} C, SD syncs "
                     f"{report['health']['last']['sd_sync_count']}")
    lines.append('Events: ' + (', '.join(f'{k} {v}' for k, v in sorted(report['events']['counts'].items())) or 'none'))
    if report['findings']:
        lines.append(f"Findings ({len(report['findings'])}):")
        for f in report['findings']:
            lines.append(f"  {f['severity']} {f['code']}: {f['message']}")
    else:
        lines.append('Findings: none')
    lines.append('RESULT: ' + ('PASS' if report['pass'] else 'FAIL'))
    return '\n'.join(lines)


class CsvExporter(reader.NullSink):
    """Per-source CSV with raw counts; time in seconds (MCU clock and session-relative)."""

    def __init__(self, folder):
        self.folder = Path(folder)
        self.folder.mkdir(parents=True, exist_ok=True)
        self.files = {}
        self.writers = {}
        self.zero_us = None
        self.prov = {}
        self.header = None

    def begin_segment(self, info):
        if self.header is None:
            self.header = info['header']
            self.zero_us = info.get('segment_open_us') or 0
            for name, decl in (self.header.get('sources') or {}).items():
                if isinstance(decl, dict):
                    self.prov[name] = decl.get('provenance', 'UNDECLARED')

    def _writer(self, rtype):
        if rtype not in self.writers:
            name = codec.NAME_BY_TYPE[rtype]
            f = open(self.folder / f'{name}.csv', 'w', newline='', encoding='utf-8')
            w = csv.writer(f)
            extra = ['event'] if rtype == codec.TYPE_EVENT else []
            w.writerow(['provenance', 't_s', 'session_t_s', 'counter', *codec.FIELDS_BY_TYPE[rtype], *extra])
            self.files[rtype] = f
            self.writers[rtype] = w
        return self.writers[rtype]

    def consume(self, recs, times):
        z = self.zero_us
        for rtype in DATA_TYPES:
            rows = recs[rtype]
            if not rows:
                continue
            w = self._writer(rtype)
            prov = self.prov.get(codec.NAME_BY_TYPE[rtype], 'UNDECLARED')
            if rtype == codec.TYPE_EVENT:
                w.writerows([prov, f'{t / 1e6:.6f}', f'{(t - z) / 1e6:.6f}', r[1], *r[3:],
                             codec.EVENT_NAMES.get(r[3], '')] for r, t in zip(rows, times[rtype]))
            else:
                w.writerows([prov, f'{t / 1e6:.6f}', f'{(t - z) / 1e6:.6f}', r[1], *r[3:]]
                            for r, t in zip(rows, times[rtype]))

    def close(self, report):
        for f in self.files.values():
            f.close()
        info = {'source': report['path'], 'session_id': report['session_id'], 'provenance': report['provenance'],
                'synthetic': report['synthetic'], 'per_source_provenance': self.prov,
                'time_columns': {'t_s': 'MCU clock seconds since boot', 'session_t_s': 'seconds since segment 0 open'},
                'values': 'raw counts as logged; no calibration applied',
                'files': sorted(f'{codec.NAME_BY_TYPE[t]}.csv' for t in self.files)}
        (self.folder / 'export_info.json').write_text(json.dumps(info, indent=2), encoding='utf-8')


class RunExporter(reader.NullSink):
    """Collects a time window of records for export into the portable_daq run format."""

    def __init__(self, start_s, duration_s):
        if not (math.isfinite(start_s) and math.isfinite(duration_s)) or start_s < 0:
            raise ValueError('start must be finite and >= 0')
        if not 0.1 <= duration_s <= 120:
            raise ValueError('run export duration must be between 0.1 and 120 s (portable_daq limit)')
        self.start_s = start_s
        self.duration_s = duration_s
        self.header = None
        self.zero_us = None
        self.lo = self.hi = None
        self.data = {t: ([], []) for t in DATA_TYPES}
        self.last_rpm_before = None

    def begin_segment(self, info):
        if self.header is None:
            self.header = info['header']
            self.zero_us = info.get('segment_open_us') or 0
            self.lo = self.zero_us + int((self.start_s - 1.0) * 1e6)       # 1 s lead for trailing windows
            self.hi = self.zero_us + int((self.start_s + self.duration_s) * 1e6)

    def consume(self, recs, times):
        lo, hi = self.lo, self.hi
        for rtype in DATA_TYPES:
            ts = times[rtype]
            if not ts or max(ts) < lo - RPM_TIMEOUT_S * 1e6 or min(ts) > hi:
                continue
            tl, rl = self.data[rtype]
            for r, t in zip(recs[rtype], ts):
                if lo <= t <= hi:
                    tl.append(t)
                    rl.append(r)
                elif rtype == codec.TYPE_RPM and t < lo:
                    self.last_rpm_before = (t, r)

    def build(self, project='microgravity', source_path=''):
        if self.header is None:
            raise ValueError('no readable segment header; nothing to export')
        project_config = json.loads((ROOT / 'projects' / f'{project}.json').read_text(encoding='utf-8'))
        decls = self.header.get('sources') or {}

        def present(name):
            d = decls.get(name)
            return isinstance(d, dict) and d.get('provenance') in ('REAL', 'SYNTHETIC') and self.data[codec.TYPE_BY_NAME[name]][0]

        def label(name):
            return 'SYNTHETIC' if decls[name].get('provenance') == 'SYNTHETIC' else 'RECORDED'

        # channel id -> (source name, per-sample value function or window reducer)
        series = {}
        if present('frame_imu'):
            k = decls['frame_imu'].get('accel_mg_per_lsb')
            if k:
                t, r = self.data[codec.TYPE_FRAME_IMU]
                series['apparent_g'] = ('frame_imu', t, [math.sqrt(x[3] * x[3] + x[4] * x[4] + x[5] * x[5]) * k / 1000
                                                         for x in r], 'mean', 'nominal datasheet scale')
        if present('drill_imu'):
            k = decls['drill_imu'].get('accel_mg_per_lsb')
            if k:
                t, r = self.data[codec.TYPE_DRILL_IMU]
                series['vibration'] = ('drill_imu', t, [math.sqrt(x[3] * x[3] + x[4] * x[4] + x[5] * x[5]) * k / 1000
                                                        for x in r], 'ac_rms', 'nominal datasheet scale, AC RMS of |a|')
        if present('power'):
            sc = decls['power'].get('scale') or {}
            if all(sc.get(k) for k in ('vrms_v_per_lsb', 'irms_a_per_lsb', 'pactive_w_per_lsb')):
                t, r = self.data[codec.TYPE_POWER]
                series['voltage'] = ('power', t, [(x[3] & 0xFFFF) * sc['vrms_v_per_lsb'] for x in r], 'mean',
                                     'declared register scale')
                series['current'] = ('power', t, [(x[3] >> 16) * sc['irms_a_per_lsb'] for x in r], 'mean',
                                     'declared register scale')
                series['power'] = ('power', t, [(((x[4] & 0xFFFF) ^ 0x8000) - 0x8000) * sc['pactive_w_per_lsb']
                                                for x in r], 'mean', 'declared register scale')
        rpm_decl = decls.get('rpm')
        if isinstance(rpm_decl, dict) and rpm_decl.get('provenance') in ('REAL', 'SYNTHETIC') and \
                rpm_decl.get('tick_hz') and rpm_decl.get('pulses_per_rev'):
            t, r = self.data[codec.TYPE_RPM]
            k = 60.0 * rpm_decl['tick_hz'] / rpm_decl['pulses_per_rev']
            t, r = list(t), list(r)
            if self.last_rpm_before:            # hold-over pulse just before the window
                t.insert(0, self.last_rpm_before[0])
                r.insert(0, self.last_rpm_before[1])
            # declared present: no pulse means the spindle is stopped, exported as 0 rpm
            series['rpm'] = ('rpm', t, [k / x[3] if x[3] else 0.0 for x in r], 'rpm',
                             'pulse period, declared tick rate')
        for name, cid in (('axial_adc', 'axial_counts'), ('torque_adc', 'torque_counts')):
            if present(name):
                t, r = self.data[codec.TYPE_BY_NAME[name]]
                series[cid] = (name, t, [x[3] for x in r], 'mean', 'raw counts, uncalibrated')

        base = {c['id']: c for c in project_config['channels']}
        channels = []
        for cid, (src, _t, _v, _mode, how) in series.items():
            if cid in base:
                ch = dict(base[cid])
            else:
                nice = {'axial_counts': 'Axial load cell (raw)', 'torque_counts': 'Torque load cell (raw)'}[cid]
                ch = {'id': cid, 'name': nice, 'unit': 'counts', 'color': '#59d9bb' if cid == 'axial_counts' else '#ffba6b',
                      'panel': 'Load cells (raw)'}
            ch['kind'] = f'{label(src)} {how}'
            channels.append(ch)
        default_rate = project_config['sample_rate_hz']
        rates = {c['id']: float(c.get('rate_hz', default_rate)) for c in channels}
        master = max(rates.values()) if rates else float(default_rate)
        ids = {c['id'] for c in channels}
        plots = []
        for p in project_config.get('plots', []):
            keep = [c for c in p['channels'] if c in ids]
            if keep and (p.get('x') == 'time' or p.get('x') in ids):
                plots.append(dict(p, channels=keep))
        raw = [c for c in ('axial_counts', 'torque_counts') if c in ids]
        if raw:
            plots.append({'name': 'Load cells (raw counts, uncalibrated)', 'x': 'time', 'channels': raw})

        start_us = self.zero_us + self.start_s * 1e6
        n_frames = int(math.floor(self.duration_s * master + 1e-9)) + 1
        frames = []
        for k in range(n_frames):
            t_rel = k / master
            t_abs = start_us + t_rel * 1e6
            values = {}
            for cid, (src, ts, vals, mode, _how) in series.items():
                r = rates[cid]
                step = max(1, round(master / r))
                if k % step:
                    continue
                a = bisect.bisect_right(ts, t_abs - 1e6 / r)
                b = bisect.bisect_right(ts, t_abs)
                window = vals[a:b]
                if mode == 'rpm':
                    if window:
                        values[cid] = sum(window) / len(window)
                    elif a > 0 and t_abs - ts[a - 1] <= RPM_TIMEOUT_S * 1e6:
                        values[cid] = vals[a - 1]
                    else:
                        values[cid] = 0.0      # no pulse for RPM_TIMEOUT_S: spindle treated as stopped
                elif not window:
                    continue
                elif mode == 'mean':
                    values[cid] = sum(window) / len(window)
                elif mode == 'ac_rms':
                    m = sum(window) / len(window)
                    values[cid] = math.sqrt(sum((v - m) * (v - m) for v in window) / len(window))
            if values:
                frames.append({'sequence': k, 't': round(t_rel, 6), 'values': {c: round(v, 6) for c, v in values.items()}})
        prov_labels = {label(src) for src, *_ in series.values()}
        provenance = 'SYNTHETIC' if 'SYNTHETIC' in prov_labels or self.header.get('provenance') == 'SYNTHETIC' \
            else 'RECORDED'
        events = []
        for r, t in zip(self.data[codec.TYPE_EVENT][1], self.data[codec.TYPE_EVENT][0]):
            if not start_us <= t <= start_us + self.duration_s * 1e6:
                continue
            code = r[3]
            if code in (codec.EVENT_HALL_EDGE, codec.EVENT_SYNC_LED):
                continue
            name = codec.EVENT_NAMES.get(code, f'CODE_{code}')
            app_code = {'MARK': 'annotation', 'STOP': 'stop_button', 'SD_ERROR': 'sd_error', 'BOOT': 'boot',
                        'CLOSE': 'session_close'}.get(name, name.lower())
            events.append({'t': round((t - start_us) / 1e6, 6), 'code': app_code,
                           'message': f'Logger event {name} (arg {r[4]})'})
        for r, t in zip(self.data[codec.TYPE_DROP][1], self.data[codec.TYPE_DROP][0]):
            if start_us <= t <= start_us + self.duration_s * 1e6:
                events.append({'t': round((t - start_us) / 1e6, 6), 'code': 'packet_gap',
                               'message': f'Logger dropped {r[4]} {codec.NAME_BY_TYPE.get(r[3], r[3])} records'})
        events.sort(key=lambda e: e['t'])
        config = dict(project_config)
        config.update(channels=channels, plots=plots, sample_rate_hz=default_rate,
                      notes=f'{provenance} microSD log replay (ODL1 session {self.header.get("session_id")}, '
                            f'start {self.start_s} s, {self.duration_s} s). Decimated to {master:g} Hz with trailing '
                            'window means. Load cells are raw uncalibrated counts; other channels use nominal '
                            'datasheet or declared register scale factors only. No calibration applied. '
                            'Orientation and depth are not exported.')
        run_id = uuid.uuid4().hex
        sid = self.header.get('session_id') or ''
        return {
            'id': run_id, 'project': project_config['id'],
            'name': f"{project_config['name']} log replay {sid[:8]} [{provenance}]",
            'created': datetime.now(timezone.utc).isoformat(), 'provenance': provenance, 'status': 'complete',
            'duration': self.duration_s, 'planned_duration': self.duration_s, 'seed': 0, 'condition': 0,
            'fault': 'none', 'schema_version': 1, 'boot_id': sid if len(sid) == 32 else uuid.uuid4().hex,
            'config': config, 'frames': frames, 'events': events,
            'calibration': 'NONE: raw counts; nominal datasheet or declared register scale factors only',
            'source_log': {'format': 'ODL1', 'path': source_path, 'session_id': sid,
                           'start_s': self.start_s, 'duration_s': self.duration_s, 'decimated_to_hz': master,
                           'per_source_provenance': {n: d.get('provenance') for n, d in decls.items()
                                                     if isinstance(d, dict)},
                           'firmware': self.header.get('firmware'), 'generator': self.header.get('generator')},
        }


def write_run(run, folder):
    """Write run.json, raw.jsonl, events.jsonl and samples.csv as portable_daq.RunStore expects."""
    folder = Path(folder)
    path = folder / run['id']
    path.mkdir(parents=True, exist_ok=False)
    (path / 'run.json').write_text(json.dumps(run, allow_nan=False), encoding='utf-8')
    (path / 'raw.jsonl').write_text(''.join(json.dumps(f, allow_nan=False) + '\n' for f in run['frames']),
                                    encoding='utf-8')
    (path / 'events.jsonl').write_text(''.join(json.dumps(e, allow_nan=False) + '\n' for e in run['events']),
                                       encoding='utf-8')
    if str(ROOT) not in sys.path:
        sys.path.insert(0, str(ROOT))
    import portable_daq
    store = portable_daq.RunStore(folder)
    (path / 'samples.csv').write_text(store.export_csv(run['id']), encoding='utf-8', newline='')
    return path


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


def check(path, rate_tolerance=0.005, strict=False, csv_dir=None, run_export=None):
    """Run all checks. run_export: None or (out_dir, start_s, duration_s, project). Returns report dict."""
    checker = Checker(rate_tolerance)
    sinks = [checker]
    csv_sink = CsvExporter(csv_dir) if csv_dir else None
    run_sink = RunExporter(run_export[1], run_export[2]) if run_export else None
    sinks += [s for s in (csv_sink, run_sink) if s]
    session = reader.scan_session(path, _Tee(sinks))
    checker.finish()
    report = evaluate(session, checker, strict)
    if csv_sink:
        csv_sink.close(report)
        report['csv_dir'] = str(csv_dir)
    if run_sink:
        run = run_sink.build(run_export[3], str(path))
        report['run_export'] = {'folder': str(write_run(run, run_export[0])), 'run_id': run['id'],
                                'frames': len(run['frames']), 'provenance': run['provenance'],
                                'channels': [c['id'] for c in run['config']['channels']]}
    return report


def main(argv=None):
    ap = argparse.ArgumentParser(description='Check an ODL1 session folder or segment file.')
    ap.add_argument('path')
    ap.add_argument('--json', action='store_true', help='print the full JSON report instead of the summary')
    ap.add_argument('--strict', action='store_true',
                    help='treat WARN findings as failures; NO_CLEAN_CLOSE (a WARN by default) becomes FAIL')
    ap.add_argument('--rate-tolerance', type=float, default=0.005, help='relative rate limit (default 0.005)')
    ap.add_argument('--csv-dir', help='write per-source raw CSV files here')
    ap.add_argument('--export-run', metavar='DIR', help='write a portable_daq run (run.json etc.) into DIR')
    ap.add_argument('--start', type=float, default=0.0, help='run export start, seconds after segment 0 open')
    ap.add_argument('--duration', type=float, default=60.0, help='run export duration, 0.1 to 120 s')
    ap.add_argument('--project', default='microgravity', help='project config for the run export')
    args = ap.parse_args(argv)
    try:
        run_export = (args.export_run, args.start, args.duration, args.project) if args.export_run else None
        report = check(args.path, args.rate_tolerance, args.strict, args.csv_dir, run_export)
    except (OSError, ValueError) as error:
        print(f'logcheck: error: {error}', file=sys.stderr)
        return 2
    if args.json:
        print(json.dumps(report, indent=2, default=str))
    else:
        print(human(report))
        if 'run_export' in report:
            print(f"Run export: {report['run_export']['folder']} ({report['run_export']['frames']} frames, "
                  f"{report['run_export']['provenance']})")
        if 'csv_dir' in report:
            print(f"CSV export: {report['csv_dir']}")
    return 0 if report['pass'] else 1


if __name__ == '__main__':
    raise SystemExit(main())
