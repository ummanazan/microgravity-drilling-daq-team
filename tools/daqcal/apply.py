"""Convert an ODL1 session to calibrated per-source CSV files.

For each calibrated channel a file <channel>_calibrated.csv is written with the MCU time,
session time, counter, raw counts, the physical value and the calibration id:
  axial_adc  -> force_n          torque_adc -> torque_nm
  frame_imu, drill_imu -> ax_g ay_g az_g (six-position calibration), gx_dps gy_dps gz_dps
                          (gyro bias calibrated, nominal datasheet scale)
A channel named with --channel but without a calibration file is refused (exit 2) rather than
converted with a guessed scale. Without --channel every calibrated channel is converted and the
uncalibrated ones are listed as not converted. With --geometry, drilling_force.csv is added
(tools/daqcal/inertial.py); null geometry values refuse it by name.
apply_info.json records the session, provenance, calibration ids and what was refused.

Usage (from the project root):
  .venv/Scripts/python.exe -m tools.daqcal.apply SESSION_DIR --cal CAL.json [--cal CAL2.json ...]
      --out DIR [--channel NAME ...] [--geometry GEOMETRY.json] [--allow-synthetic-calibration]
      [--allow-failed] [--imu-time-offset-s 0]
Exit status: 0 written, 2 refused or error.
"""
import argparse
import csv
import json
import sys
from pathlib import Path

if __package__ in (None, ''):
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
    __package__ = 'tools.daqcal'

from ..daqlog import codec, reader  # noqa: E402
from . import TOOL_VERSION, calfile, convert, inertial  # noqa: E402

TOOL_NAME = 'tools/daqcal/apply.py'
CONVERTIBLE = ('axial_adc', 'torque_adc', 'frame_imu', 'drill_imu')
VALUE_COLUMN = {'axial_adc': 'force_n', 'torque_adc': 'torque_nm'}
AXES = ('x', 'y', 'z')


class ApplyError(ValueError):
    pass


class _Peek(reader.NullSink):
    """Reads only the first segment header (records are skipped by an empty time window)."""
    time_window = (1, 0)

    def __init__(self):
        self.header = None

    def begin_segment(self, info):
        if self.header is None:
            self.header = info['header']


class _Writer(reader.NullSink):
    def __init__(self, folder, cals):
        self.folder = Path(folder)
        self.cals = cals            # channel -> doc
        self.zero_us = None
        self.header = None
        self.files = {}
        self.writers = {}
        self.rows = {c: 0 for c in cals}
        self.prov = {}

    def begin_segment(self, info):
        if self.header is None:
            self.header = info['header']
            self.zero_us = info.get('segment_open_us') or 0
            for name, decl in (self.header.get('sources') or {}).items():
                if isinstance(decl, dict):
                    self.prov[name] = decl.get('provenance', 'UNDECLARED')
            for channel in self.cals:
                f = open(self.folder / f'{channel}_calibrated.csv', 'w', newline='', encoding='utf-8')
                w = csv.writer(f)
                if channel in VALUE_COLUMN:
                    w.writerow(['provenance', 't_s', 'session_t_s', 'counter', 'status', 'raw_counts',
                                VALUE_COLUMN[channel], 'calibration_id'])
                else:
                    w.writerow(['provenance', 't_s', 'session_t_s', 'counter', 'ax_counts', 'ay_counts', 'az_counts',
                                'gx_counts', 'gy_counts', 'gz_counts', 'ax_g', 'ay_g', 'az_g', 'gx_dps', 'gy_dps',
                                'gz_dps', 'calibration_id'])
                self.files[channel] = f
                self.writers[channel] = w

    def consume(self, recs, times):
        z = self.zero_us
        for channel, doc in self.cals.items():
            rtype = codec.TYPE_BY_NAME[channel]
            rows = recs[rtype]
            if not rows:
                continue
            w = self.writers[channel]
            prov = self.prov.get(channel, 'UNDECLARED')
            cid = doc['id']
            ts = times[rtype]
            if channel in VALUE_COLUMN:
                c = doc['model']['coefficients']
                if len(c) == 2:
                    w.writerows([prov, f'{t / 1e6:.6f}', f'{(t - z) / 1e6:.6f}', r[1], r[4], r[3],
                                 f'{c[0] + c[1] * r[3]:.9g}', cid] for r, t in zip(rows, ts))
                else:
                    w.writerows([prov, f'{t / 1e6:.6f}', f'{(t - z) / 1e6:.6f}', r[1], r[4], r[3],
                                 f'{c[0] + (c[1] + c[2] * r[3]) * r[3]:.9g}', cid] for r, t in zip(rows, ts))
            else:
                m = doc['model']
                b, s = m['accel_bias_counts'], m['accel_counts_per_g']
                gb, k = m['gyro_bias_counts'], m['gyro_dps_per_lsb']
                bx, by, bz, sx, sy, sz = b['x'], b['y'], b['z'], s['x'], s['y'], s['z']
                gx, gy, gz = gb['x'], gb['y'], gb['z']
                w.writerows([prov, f'{t / 1e6:.6f}', f'{(t - z) / 1e6:.6f}', r[1], *r[3:9],
                             f'{(r[3] - bx) / sx:.7g}', f'{(r[4] - by) / sy:.7g}', f'{(r[5] - bz) / sz:.7g}',
                             f'{(r[6] - gx) * k:.6g}', f'{(r[7] - gy) * k:.6g}', f'{(r[8] - gz) * k:.6g}', cid]
                            for r, t in zip(rows, ts))
            self.rows[channel] += len(rows)

    def close(self):
        for f in self.files.values():
            f.close()


def load_calibrations(paths):
    cals = {}
    for p in paths:
        doc = calfile.load(p)
        if doc['channel'] in cals:
            raise ApplyError(f"two calibrations for {doc['channel']}: {cals[doc['channel']]['id']} and {doc['id']}")
        cals[doc['channel']] = doc
    return cals


def apply_session(session_path, cal_paths, out_dir, channels=None, geometry=None, allow_synthetic=False,
                  allow_failed=False, imu_time_offset_s=0.0):
    """Convert a session. Returns the apply_info dict. Raises ApplyError on refusal, before writing data."""
    cals = load_calibrations(cal_paths)
    peek = _Peek()
    reader.scan_session(session_path, peek)
    if peek.header is None:
        raise ApplyError(f'{session_path}: no readable ODL1 segment')
    decls = peek.header.get('sources') or {}
    present = [c for c in CONVERTIBLE if isinstance(decls.get(c), dict) and decls[c].get('provenance') != 'ABSENT']
    if channels:
        unknown = [c for c in channels if c not in CONVERTIBLE]
        if unknown:
            raise ApplyError(f'cannot convert {", ".join(unknown)}: supported channels are {", ".join(CONVERTIBLE)}')
        uncal = [c for c in channels if c not in cals]
        if uncal:
            raise ApplyError(f'refused: no calibration file for {", ".join(uncal)} (not guessing a scale)')
        chosen = list(channels)
    else:
        chosen = [c for c in CONVERTIBLE if c in cals]
    if not chosen and geometry is None:
        raise ApplyError('nothing to convert: no calibration files for any channel')
    warnings = []
    use = {}
    for c in chosen:
        try:
            warnings += convert.check_applicable(cals[c], peek.header, allow_synthetic, allow_failed)
        except convert.ConvertError as error:
            raise ApplyError(f'refused: {error}') from None
        use[c] = cals[c]
    geom = None
    if geometry is not None:
        try:
            inertial.load_inputs(cals.get('axial_adc'), cals.get('frame_imu'), geometry)
        except (inertial.InertialError, calfile.CalFileError) as error:
            raise ApplyError(str(error)) from None
        geom = geometry
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    writer = _Writer(out, use)
    try:
        scan = reader.scan_session(session_path, writer)
    finally:
        writer.close()
    info = {'tool': TOOL_NAME, 'version': TOOL_VERSION, 'session': str(session_path),
            'session_id': scan.get('session_id'), 'provenance': peek.header.get('provenance'),
            'synthetic': peek.header.get('provenance') in ('SYNTHETIC', 'MIXED'),
            'per_source_provenance': {n: d.get('provenance') for n, d in decls.items() if isinstance(d, dict)},
            'converted': {c: {'file': f'{c}_calibrated.csv', 'rows': writer.rows[c], 'calibration_id': use[c]['id'],
                              'calibration_provenance': use[c]['provenance'], 'calibration_status': use[c]['status']}
                          for c in use},
            'not_converted_no_calibration': [c for c in present if c not in use],
            'time_columns': {'t_s': 'MCU clock seconds since boot',
                             'session_t_s': 'seconds since the first readable segment opened'},
            'warnings': warnings}
    if geom is not None:
        try:
            info['drilling_force'] = inertial.drilling_force(session_path, cals['axial_adc'], cals['frame_imu'], geom,
                                                             out / 'drilling_force.csv', imu_time_offset_s, None,
                                                             allow_synthetic, allow_failed)
        except inertial.InertialError as error:
            raise ApplyError(str(error)) from None
    (out / 'apply_info.json').write_text(json.dumps(info, indent=2), encoding='utf-8')
    return info


def main(argv=None):
    ap = argparse.ArgumentParser(description='Apply calibration files to an ODL1 session (per-source CSV).')
    ap.add_argument('session')
    ap.add_argument('--cal', action='append', default=[], help='calibration JSON (repeat per channel)')
    ap.add_argument('--out', required=True, help='output folder')
    ap.add_argument('--channel', action='append', choices=CONVERTIBLE, help='only these channels (refused if '
                    'uncalibrated)')
    ap.add_argument('--geometry', help='fixture geometry JSON: also write drilling_force.csv')
    ap.add_argument('--allow-synthetic-calibration', action='store_true')
    ap.add_argument('--allow-failed', action='store_true')
    ap.add_argument('--imu-time-offset-s', type=float, default=0.0)
    args = ap.parse_args(argv)
    try:
        info = apply_session(args.session, args.cal, args.out, args.channel, args.geometry,
                             args.allow_synthetic_calibration, args.allow_failed, args.imu_time_offset_s)
    except (OSError, ValueError) as error:
        print(f'apply: {error}', file=sys.stderr)
        return 2
    label = '  [SYNTHETIC DATA]' if info['synthetic'] else ''
    print(f"Session {info['session_id']}{label}")
    for c, d in info['converted'].items():
        print(f"  {c}: {d['rows']} rows -> {d['file']} (calibration {d['calibration_id']})")
    if info['not_converted_no_calibration']:
        print('  not converted (no calibration): ' + ', '.join(info['not_converted_no_calibration']))
    if 'drilling_force' in info:
        df = info['drilling_force']
        print(f"  drilling_force: {df['rows']} rows ({df['unaligned_rows']} without IMU alignment) -> drilling_force.csv")
    for w in info['warnings']:
        print(f'  WARN {w}')
    print(f"Wrote {args.out}")
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
