"""Inertial correction of the axial load cell.

    drilling_force = cell_force - supported_mass_kg * a_axial
    a_axial = frame_imu_sign * a_frame[frame_imu_axis] (g) * g0_m_s2

a_frame is the calibrated frame-IMU specific force (gravity included: at rest it reads 1 g
upward, matching the weight the cell carries), interpolated linearly to each load-cell
sample time on the shared MCU clock. The axial calibration must be zeroed with the cell
unloaded (axial_calibration_zero = "unloaded"), otherwise the supported weight would be
removed twice. Supported mass, axis, sign and that zero reference come from the fixture
geometry file; while any is null the tool refuses to output drilling_force and names them.

Usage (from the project root):
  .venv/Scripts/python.exe -m tools.daqcal.inertial SESSION_DIR --axial-cal AXIAL.json
      --imu-cal FRAME_IMU.json --geometry GEOMETRY.json --out drilling_force.csv
      [--imu-time-offset-s 0] [--max-gap-s AUTO] [--allow-synthetic-calibration] [--allow-failed]
Exit status: 0 written, 2 refused or error.
"""
import argparse
import bisect
import csv
import json
import sys
from array import array
from pathlib import Path

if __package__ in (None, ''):
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
    __package__ = 'tools.daqcal'

from ..daqlog import codec, reader  # noqa: E402
from . import calfile, convert  # noqa: E402

TOOL_NAME = 'tools/daqcal/inertial.py'
AXIS_INDEX = {'x': 0, 'y': 1, 'z': 2}
GAP_PERIODS = 3          # default largest frame-IMU gap bridged by interpolation, in sample periods


class InertialError(ValueError):
    pass


def interpolate(t_query, t_src, v_src, max_gap):
    """Linear interpolation of (t_src, v_src) at each t_query (both ascending). None where a query
    lies outside the source span or between two source samples more than max_gap apart."""
    out = []
    n = len(t_src)
    j = 0
    for t in t_query:
        if n < 2 or t < t_src[0] or t > t_src[-1]:
            out.append(None)
            continue
        while j < n - 2 and t_src[j + 1] < t:
            j += 1
        if t < t_src[j]:
            j = min(max(0, bisect.bisect_right(t_src, t) - 1), n - 2)
        t0, t1 = t_src[j], t_src[j + 1]
        if t1 - t0 > max_gap:
            out.append(None)
            continue
        f = (t - t0) / (t1 - t0) if t1 > t0 else 0.0
        out.append(v_src[j] + (v_src[j + 1] - v_src[j]) * f)
    return out


def correct(cell_t, cell_force, imu_t, imu_axis_g, supported_mass_kg, g0, max_gap, sign=1):
    """Return (accel_axis_g, inertial_term_n, drilling_force_n) lists; None where IMU data is missing.

    imu_axis_g is the calibrated frame IMU reading along the chosen axis (before the sign)."""
    acc = interpolate(cell_t, imu_t, imu_axis_g, max_gap)
    a_axis, inertial, drilling = [], [], []
    for f, a in zip(cell_force, acc):
        if a is None:
            a_axis.append(None)
            inertial.append(None)
            drilling.append(None)
            continue
        a = sign * a
        term = supported_mass_kg * a * g0
        a_axis.append(a)
        inertial.append(term)
        drilling.append(f - term)
    return a_axis, inertial, drilling


class _Collector(reader.NullSink):
    def __init__(self, axis_index):
        self.header = None
        self.zero_us = None
        self.axis = axis_index
        self.cell_t, self.cell_ctr, self.cell_counts = array('d'), array('l'), array('d')
        self.imu_t, self.imu_counts = array('d'), array('d')

    def begin_segment(self, info):
        if self.header is None:
            self.header = info['header']
            self.zero_us = info.get('segment_open_us') or 0

    def consume(self, recs, times):
        for r, t in zip(recs[codec.TYPE_AXIAL_ADC], times[codec.TYPE_AXIAL_ADC]):
            self.cell_t.append(t)
            self.cell_ctr.append(r[1])
            self.cell_counts.append(r[3])
        k = 3 + self.axis
        for r, t in zip(recs[codec.TYPE_FRAME_IMU], times[codec.TYPE_FRAME_IMU]):
            self.imu_t.append(t)
            self.imu_counts.append(r[k])


def load_inputs(axial_cal, imu_cal, geometry):
    """Load and check the three input files. Raises InertialError naming what is missing."""
    if geometry is None:
        raise InertialError('drilling_force refused: no fixture geometry file given')
    geom = geometry if isinstance(geometry, dict) else calfile.load_geometry(geometry)
    problems = calfile.validate_geometry(geom)
    if problems:
        raise InertialError('invalid geometry: ' + '; '.join(problems))
    try:
        calfile.require_geometry(geom, calfile.DRILLING_FORCE_REQUIRES, 'drilling_force')
    except calfile.CalFileError as error:
        raise InertialError(str(error)) from None
    if axial_cal is None:
        raise InertialError('drilling_force refused: no axial_adc calibration given')
    if imu_cal is None:
        raise InertialError('drilling_force refused: no frame_imu calibration given (the inertial term needs '
                            'calibrated frame acceleration)')
    a = axial_cal if isinstance(axial_cal, dict) else calfile.load(axial_cal)
    m = imu_cal if isinstance(imu_cal, dict) else calfile.load(imu_cal)
    if a['channel'] != 'axial_adc':
        raise InertialError(f"{a['id']} is a {a['channel']} calibration, not axial_adc")
    if m['channel'] != 'frame_imu':
        raise InertialError(f"{m['id']} is a {m['channel']} calibration, not frame_imu")
    return a, m, geom


def drilling_force(session_path, axial_cal, imu_cal, geometry, out_csv, imu_time_offset_s=0.0, max_gap_s=None,
                   allow_synthetic=False, allow_failed=False):
    """Write the drilling-force CSV. Returns an info dict. Refuses (InertialError) before writing anything
    when geometry values are null or a calibration is missing or not applicable."""
    a_doc, m_doc, geom = load_inputs(axial_cal, imu_cal, geometry)
    axis = geom['frame_imu_axis']
    col = _Collector(AXIS_INDEX[axis])
    scan = reader.scan_session(session_path, col)
    if col.header is None:
        raise InertialError(f'{session_path}: no readable ODL1 segment')
    warnings = []
    try:
        for doc in (a_doc, m_doc):
            warnings += convert.check_applicable(doc, col.header, allow_synthetic, allow_failed)
    except convert.ConvertError as error:
        raise InertialError(f'drilling_force refused: {error}') from None
    rate = ((col.header.get('sources') or {}).get('frame_imu') or {}).get('rate_hz') or 416.0
    max_gap_us = (max_gap_s if max_gap_s is not None else GAP_PERIODS / rate) * 1e6
    order = sorted(range(len(col.imu_t)), key=col.imu_t.__getitem__)
    imu_t = [col.imu_t[i] + imu_time_offset_s * 1e6 for i in order]
    imu_g = [convert.imu_accel_g(m_doc, axis, col.imu_counts[i]) for i in order]
    cell_t = list(col.cell_t)
    force = [convert.loadcell_value(a_doc, c) for c in col.cell_counts]
    acc, inertial, drill = correct(cell_t, force, imu_t, imu_g, geom['supported_mass_kg'], geom['g0_m_s2'],
                                   max_gap_us, geom['frame_imu_sign'])
    decls = col.header.get('sources') or {}
    provs = {decls.get('axial_adc', {}).get('provenance'), decls.get('frame_imu', {}).get('provenance')}
    prov = 'SYNTHETIC' if 'SYNTHETIC' in provs else 'REAL'
    out_csv = Path(out_csv)
    out_csv.parent.mkdir(parents=True, exist_ok=True)
    unaligned = 0
    z = col.zero_us
    with open(out_csv, 'w', newline='', encoding='utf-8') as f:
        w = csv.writer(f)
        w.writerow(['provenance', 't_s', 'session_t_s', 'counter', 'axial_counts', 'cell_force_n',
                    'frame_accel_axis_g', 'inertial_term_n', 'drilling_force_n', 'axial_calibration_id',
                    'frame_imu_calibration_id', 'geometry_id'])
        for i, t in enumerate(cell_t):
            if drill[i] is None:
                unaligned += 1
            w.writerow([prov, f'{t / 1e6:.6f}', f'{(t - z) / 1e6:.6f}', col.cell_ctr[i], int(col.cell_counts[i]),
                        f'{force[i]:.9g}', '' if acc[i] is None else f'{acc[i]:.9g}',
                        '' if inertial[i] is None else f'{inertial[i]:.9g}',
                        '' if drill[i] is None else f'{drill[i]:.9g}', a_doc['id'], m_doc['id'], geom['id']])
    return {'file': str(out_csv), 'rows': len(cell_t), 'unaligned_rows': unaligned, 'provenance': prov,
            'session_id': scan.get('session_id'), 'axial_calibration_id': a_doc['id'],
            'frame_imu_calibration_id': m_doc['id'], 'geometry_id': geom['id'],
            'supported_mass_kg': geom['supported_mass_kg'], 'frame_imu_axis': axis,
            'frame_imu_sign': geom['frame_imu_sign'], 'g0_m_s2': geom['g0_m_s2'],
            'imu_time_offset_s': imu_time_offset_s, 'max_gap_s': max_gap_us / 1e6, 'warnings': warnings,
            'equation': 'drilling_force_n = cell_force_n - supported_mass_kg * frame_imu_sign * '
                        'a_frame[axis] (g) * g0_m_s2'}


def main(argv=None):
    ap = argparse.ArgumentParser(description='Inertially corrected drilling force from an ODL1 session.')
    ap.add_argument('session')
    ap.add_argument('--axial-cal', required=True)
    ap.add_argument('--imu-cal', required=True, help='frame_imu six-position calibration')
    ap.add_argument('--geometry', required=True, help='fixture geometry JSON (no null required values)')
    ap.add_argument('--out', required=True, help='CSV file to write')
    ap.add_argument('--imu-time-offset-s', type=float, default=0.0,
                    help='added to frame IMU timestamps before alignment (filter delay compensation)')
    ap.add_argument('--max-gap-s', type=float, help='largest IMU gap to interpolate across (default 3 periods)')
    ap.add_argument('--allow-synthetic-calibration', action='store_true')
    ap.add_argument('--allow-failed', action='store_true')
    args = ap.parse_args(argv)
    try:
        info = drilling_force(args.session, args.axial_cal, args.imu_cal, args.geometry, args.out,
                              args.imu_time_offset_s, args.max_gap_s, args.allow_synthetic_calibration,
                              args.allow_failed)
    except (OSError, ValueError) as error:
        print(f'inertial: {error}', file=sys.stderr)
        return 2
    print(json.dumps(info, indent=2))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
