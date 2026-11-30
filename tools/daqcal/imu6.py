"""Six-position IMU calibration: accelerometer bias and scale per axis, gyro bias.

The IMU is held static with each axis pointing up and then down (six windows). At rest the
accelerometer measures the reaction to gravity, so the axis pointing up reads +1 g. Per axis
with u the mean counts axis-up and d axis-down:
    bias_counts = (u + d) / 2,  counts_per_g = (u - d) / 2,  a_g = (counts - bias) / counts_per_g
The nominal counts per g comes from the header's configured range (ISM330DHCX datasheet
sensitivity); the scale error is counts_per_g / nominal - 1. The gyro bias is the mean of all
static windows (gyro scale stays nominal). The residual is |a| - 1 g of the calibrated vector
in each window, which includes cross-axis and misalignment effects this model does not remove.

Input CSV (docs/CALIBRATION.md, "IMU window table"): orientation (+x, -x, +y, -y, +z, -z: the
axis pointing up), t_start_s, t_end_s (session seconds); or mean counts in ax, ay, az, gx, gy, gz.

Usage (from the project root):
  .venv/Scripts/python.exe -m tools.daqcal.imu6 WINDOWS.csv --source frame_imu --session SESSION_DIR
      --out CAL.json [--residual-limit 0.01] [--scale-limit 0.05] [--gyro-spread-limit 0.5]
      [--accel-range-g 4 --gyro-range-dps 500 --provenance ...] [--note TEXT] [--json]
Exit status: 0 PASS, 1 a check FAILED (file still written, status FAIL), 2 error.
"""
import argparse
import csv
import io
import json
import math
import sys
from pathlib import Path

if __package__ in (None, ''):
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
    __package__ = 'tools.daqcal'

from . import calfile, session  # noqa: E402

TOOL_NAME = 'tools/daqcal/imu6.py'
# ISM330DHCX datasheet sensitivities: accel mg/LSB by full scale g, gyro mdps/LSB by full scale dps
ACCEL_MG_PER_LSB = {2: 0.061, 4: 0.122, 8: 0.244, 16: 0.488}
GYRO_MDPS_PER_LSB = {125: 4.375, 250: 8.75, 500: 17.5, 1000: 35.0, 2000: 70.0}
ORIENTATIONS = ('+x', '-x', '+y', '-y', '+z', '-z')
AXES = ('x', 'y', 'z')
ACCEL = ('ax', 'ay', 'az')
GYRO = ('gx', 'gy', 'gz')
DEFAULT_RESIDUAL_LIMIT_G = 0.01
DEFAULT_SCALE_LIMIT = 0.05
DEFAULT_GYRO_SPREAD_DPS = 0.5
STATIC_STD_LIMIT_G = 0.05
MIN_WINDOW_SAMPLES = 20


class ImuCalError(ValueError):
    pass


def nominal_scales(accel_range_g, gyro_range_dps, declared_mg=None, declared_mdps=None):
    """Counts per g and dps per LSB for the configured ranges; checks header declarations agree."""
    try:
        mg = ACCEL_MG_PER_LSB[int(accel_range_g)]
        mdps = GYRO_MDPS_PER_LSB[int(gyro_range_dps)]
    except (KeyError, TypeError, ValueError):
        raise ImuCalError(f'unsupported ISM330DHCX range: accel {accel_range_g} g, gyro {gyro_range_dps} dps') from None
    if declared_mg is not None and abs(declared_mg - mg) > 1e-9:
        raise ImuCalError(f'header accel_mg_per_lsb {declared_mg} disagrees with {mg} for +-{accel_range_g} g')
    if declared_mdps is not None and abs(declared_mdps - mdps) > 1e-9:
        raise ImuCalError(f'header gyro_mdps_per_lsb {declared_mdps} disagrees with {mdps} for {gyro_range_dps} dps')
    return 1000.0 / mg, mdps / 1000.0


def read_windows(path_or_text):
    if isinstance(path_or_text, Path) or (isinstance(path_or_text, str) and '\n' not in path_or_text):
        text = Path(path_or_text).read_text(encoding='utf-8-sig')
    else:
        text = str(path_or_text)
    lines = [ln for ln in text.splitlines() if ln.strip() and not ln.lstrip().startswith('#')]
    rows = [{(k or '').strip().lower(): (v or '').strip() for k, v in r.items()}
            for r in csv.DictReader(io.StringIO('\n'.join(lines)))]
    out = []
    for i, row in enumerate(rows, start=1):
        o = row.get('orientation', '').lower()
        if o not in ORIENTATIONS:
            raise ImuCalError(f'row {i}: orientation {o!r} must be one of {", ".join(ORIENTATIONS)}')
        w = {'index': i, 'orientation': o, 't_start_s': None, 't_end_s': None, 'mean': None, 'std': {}, 'n': None}
        try:
            if row.get('t_start_s') and row.get('t_end_s'):
                w['t_start_s'], w['t_end_s'] = float(row['t_start_s']), float(row['t_end_s'])
            elif all(row.get(k) for k in ACCEL + GYRO):
                w['mean'] = {k: float(row[k]) for k in ACCEL + GYRO}
                w['n'] = int(float(row['n'])) if row.get('n') else None
            else:
                raise ImuCalError(f'row {i}: give t_start_s and t_end_s, or mean counts ax..gz')
        except ValueError as error:
            if isinstance(error, ImuCalError):
                raise
            raise ImuCalError(f'row {i}: {error}') from None
        out.append(w)
    if not out:
        raise ImuCalError('window table has no rows')
    return out


def _check(name, result, value, limit, detail):
    return {'name': name, 'result': result, 'value': value, 'limit': limit, 'detail': detail}


def fit_six_position(windows, accel_range_g, gyro_range_dps, declared_mg=None, declared_mdps=None,
                     residual_limit=DEFAULT_RESIDUAL_LIMIT_G, scale_limit=DEFAULT_SCALE_LIMIT,
                     gyro_spread_limit=DEFAULT_GYRO_SPREAD_DPS, extra_checks=()):
    """windows: dicts with orientation, mean {ax..gz} (counts), optional std and n. Returns a result dict."""
    cpg_nom, dps_lsb = nominal_scales(accel_range_g, gyro_range_dps, declared_mg, declared_mdps)
    checks = list(extra_checks)
    usable = [w for w in windows if w.get('mean')]
    by = {}
    for w in usable:
        by.setdefault(w['orientation'], []).append(w)
    missing = [o for o in ORIENTATIONS if o not in by]
    if missing:
        raise ImuCalError(f'missing static window(s) for orientation {", ".join(missing)}')

    def combined(o):
        ws = by[o]
        weights = [w.get('n') or 1 for w in ws]
        total = sum(weights)
        return {k: sum(w['mean'][k] * n for w, n in zip(ws, weights)) / total for k in ACCEL + GYRO}

    means = {o: combined(o) for o in ORIENTATIONS}
    # Orientation sanity with the nominal scale: the named axis must dominate with the named sign
    for o in ORIENTATIONS:
        axis = AXES.index(o[1])
        sign = 1 if o[0] == '+' else -1
        nominal = [means[o][k] / cpg_nom for k in ACCEL]
        if sign * nominal[axis] < 0.7 or any(abs(v) > 0.5 for j, v in enumerate(nominal) if j != axis):
            raise ImuCalError(f'window {o}: nominal reading ({", ".join(f"{v:+.3f}" for v in nominal)}) g does not '
                              f'show axis {o[1]} {"up" if sign > 0 else "down"}; check the orientation labels')
    bias, cpg, scale_err = {}, {}, {}
    for j, axis in enumerate(AXES):
        u = means['+' + axis][ACCEL[j]]
        d = means['-' + axis][ACCEL[j]]
        bias[axis] = (u + d) / 2
        cpg[axis] = (u - d) / 2
        scale_err[axis] = cpg[axis] / cpg_nom - 1
    for axis in AXES:
        e = scale_err[axis]
        checks.append(_check(f'scale_{axis}', 'PASS' if abs(e) <= scale_limit else 'FAIL', e, scale_limit,
                             f'axis {axis}: {cpg[axis]:.2f} counts/g vs nominal {cpg_nom:.2f} ({e * 100:+.3f}%)'))
    per_window = []
    worst = 0.0
    for w in usable:
        cal = [(w['mean'][ACCEL[j]] - bias[a]) / cpg[a] for j, a in enumerate(AXES)]
        mag = math.sqrt(sum(c * c for c in cal))
        axis = AXES.index(w['orientation'][1])
        off = [cal[j] for j in range(3) if j != axis]
        per_window.append({'index': w.get('index'), 'orientation': w['orientation'], 'calibrated_g': cal,
                           'magnitude_minus_1g': mag - 1.0, 'off_axis_g': off})
        worst = max(worst, abs(mag - 1.0))
        std = w.get('std') or {}
        noisy = [k for k in ACCEL if std.get(k) is not None and std[k] / cpg_nom > STATIC_STD_LIMIT_G]
        if noisy:
            checks.append(_check('static', 'WARN', max(std[k] / cpg_nom for k in noisy), STATIC_STD_LIMIT_G,
                                 f"window {w['orientation']}: accel std above {STATIC_STD_LIMIT_G} g on "
                                 f'{", ".join(noisy)} (was the IMU still?)'))
    checks.append(_check('residual_1g', 'PASS' if worst <= residual_limit else 'FAIL', worst, residual_limit,
                         f'max ||a| - 1 g| over {len(usable)} windows = {worst:.5f} g (limit {residual_limit} g)'))
    # Gyro bias from every static window
    weights = [w.get('n') or 1 for w in usable]
    total = sum(weights)
    gbias = {a: sum(w['mean'][GYRO[j]] * n for w, n in zip(usable, weights)) / total for j, a in enumerate(AXES)}
    spread = {a: (max(w['mean'][GYRO[j]] for w in usable) - min(w['mean'][GYRO[j]] for w in usable)) * dps_lsb
              for j, a in enumerate(AXES)}
    worst_spread = max(spread.values())
    checks.append(_check('gyro_bias_spread', 'PASS' if worst_spread <= gyro_spread_limit else 'FAIL', worst_spread,
                         gyro_spread_limit, f'gyro bias spread between static windows: max {worst_spread:.4f} deg/s '
                         f'(limit {gyro_spread_limit}); bias {", ".join(f"{a} {gbias[a] * dps_lsb:+.4f}" for a in AXES)} '
                         'deg/s'))
    status = 'FAIL' if any(c['result'] == 'FAIL' for c in checks) else 'PASS'
    model = {'type': 'six_position', 'accel_bias_counts': bias, 'accel_counts_per_g': cpg,
             'accel_nominal_counts_per_g': cpg_nom, 'accel_scale_error': scale_err,
             'gyro_bias_counts': gbias, 'gyro_dps_per_lsb': dps_lsb, 'gyro_scale': 'nominal datasheet sensitivity',
             'equation': 'a_g = (counts - accel_bias_counts) / accel_counts_per_g; '
                         'w_dps = (counts - gyro_bias_counts) * gyro_dps_per_lsb',
             'accel_range_g': accel_range_g, 'gyro_range_dps': gyro_range_dps}
    stats = {'windows': len(usable), 'max_abs_magnitude_residual_g': worst, 'residual_limit_g': residual_limit,
             'per_window': per_window, 'gyro_bias_dps': {a: gbias[a] * dps_lsb for a in AXES},
             'gyro_bias_spread_dps': spread, 'scale_limit': scale_limit}
    return {'model': model, 'fit_statistics': stats, 'checks': checks, 'status': status, 'means': means}


def calibrate(table, source, out=None, session_path=None, accel_range_g=None, gyro_range_dps=None, provenance=None,
              residual_limit=DEFAULT_RESIDUAL_LIMIT_G, scale_limit=DEFAULT_SCALE_LIMIT,
              gyro_spread_limit=DEFAULT_GYRO_SPREAD_DPS, operator_note=''):
    if source not in calfile.IMU_CHANNELS:
        raise ImuCalError(f'source must be one of {calfile.IMU_CHANNELS}')
    windows = read_windows(table)
    facts = decl = None
    checks = []
    need = [w for w in windows if w['mean'] is None]
    if need:
        if session_path is None:
            raise ImuCalError('the table has time windows but no --session was given')
        facts, decl, results = session.extract_windows(session_path, source,
                                                       [(w['t_start_s'], w['t_end_s']) for w in need])
        for w, r in zip(need, results):
            w['n'], w['segments'], w['missing_in_window'] = r['n'], r['segments'], r['missing_in_window']
            if r['n'] < MIN_WINDOW_SAMPLES:
                checks.append(_check('window_samples', 'FAIL', r['n'], MIN_WINDOW_SAMPLES,
                                     f"window {w['orientation']} holds {r['n']} samples"))
                continue
            w['mean'], w['std'] = r['mean'], r['std']
            if r['missing_in_window']:
                checks.append(_check('window_gaps', 'WARN', r['missing_in_window'], 0,
                                     f"window {w['orientation']}: {r['missing_in_window']} samples missing"))
        accel_range_g = accel_range_g or decl.get('accel_range_g')
        gyro_range_dps = gyro_range_dps or decl.get('gyro_range_dps')
        if accel_range_g != decl.get('accel_range_g') or gyro_range_dps != decl.get('gyro_range_dps'):
            raise ImuCalError('given ranges disagree with the session header')
        src_prov = facts['source_provenance'].get(source)
        if provenance and provenance != src_prov:
            raise ImuCalError(f'--provenance {provenance} contradicts the session ({source} is {src_prov})')
        provenance = src_prov if src_prov in calfile.PROVENANCES else 'UNSPECIFIED'
    if accel_range_g is None or gyro_range_dps is None:
        raise ImuCalError('accelerometer and gyro ranges are needed (from the session header or the options)')
    result = fit_six_position(windows, accel_range_g, gyro_range_dps,
                              decl.get('accel_mg_per_lsb') if decl else None,
                              decl.get('gyro_mdps_per_lsb') if decl else None,
                              residual_limit, scale_limit, gyro_spread_limit, checks)
    doc = calfile.base_document(source, provenance or 'UNSPECIFIED', TOOL_NAME, operator_note)
    doc['status'] = result['status']
    doc['model'] = result['model']
    doc['units'] = {'input': 'counts', 'accel': 'g', 'gyro': 'deg/s'}
    doc['sensor_config'] = ({k: decl.get(k) for k in ('part', 'bus', 'address', 'rate_hz', 'accel_range_g',
                                                       'gyro_range_dps', 'accel_mg_per_lsb', 'gyro_mdps_per_lsb')}
                            if decl else {'accel_range_g': accel_range_g, 'gyro_range_dps': gyro_range_dps})
    stats = {w['index']: w for w in result['fit_statistics']['per_window']}
    doc['applied_loads'] = [{'index': w['index'], 'orientation': w['orientation'], 't_start_s': w['t_start_s'],
                             't_end_s': w['t_end_s'], 'n': w['n'], 'mean_counts': w['mean'], 'std_counts': w['std'],
                             'segments': w.get('segments', []),
                             'calibrated_g': stats.get(w['index'], {}).get('calibrated_g'),
                             'magnitude_minus_1g': stats.get(w['index'], {}).get('magnitude_minus_1g')}
                            for w in windows]
    source_info = {'table': str(table) if isinstance(table, (str, Path)) and '\n' not in str(table) else None,
                   'session_id': None, 'session_path': None, 'segments': [], 'session_provenance': None}
    if facts:
        gen = facts.get('generator') or {}
        source_info.update(session_id=facts['session_id'], session_number=facts['session_number'],
                           session_path=facts['path'], session_provenance=facts['provenance'],
                           segments=sorted({s for w in windows for s in w.get('segments', [])}),
                           source_provenance=facts['source_provenance'].get(source), firmware=facts['firmware'],
                           generator={k: gen.get(k) for k in ('tool', 'version', 'profile', 'seed', 'label')}
                           if gen else None,
                           time_basis='session seconds since the first readable segment opened')
    doc['source'] = source_info
    doc['fit_statistics'] = result['fit_statistics']
    doc['checks'] = result['checks']
    if out:
        calfile.save(doc, out)
    return doc


def summary(doc):
    m = doc['model']
    lines = [f"Six-position IMU calibration {doc['id']} ({doc['channel']}, provenance {doc['provenance']}"
             f"{', SYNTHETIC DATA' if doc['provenance'] == 'SYNTHETIC' else ''})",
             f"Nominal {m['accel_nominal_counts_per_g']:.3f} counts/g (+-{m['accel_range_g']} g), gyro "
             f"{m['gyro_dps_per_lsb']} dps/LSB (+-{m['gyro_range_dps']} dps)"]
    for a in AXES:
        lines.append(f"  {a}: accel bias {m['accel_bias_counts'][a]:+.2f} counts, {m['accel_counts_per_g'][a]:.3f} "
                     f"counts/g (scale error {m['accel_scale_error'][a] * 100:+.3f}%), gyro bias "
                     f"{m['gyro_bias_counts'][a]:+.3f} counts")
    for c in doc['checks']:
        lines.append(f"  {c['result']:<4} {c['name']}: {c['detail']}")
    lines.append(f"RESULT: {doc['status']}")
    return '\n'.join(lines)


def main(argv=None):
    ap = argparse.ArgumentParser(description='Six-position IMU calibration (accel bias and scale, gyro bias).')
    ap.add_argument('table', help='CSV window table')
    ap.add_argument('--source', required=True, choices=calfile.IMU_CHANNELS)
    ap.add_argument('--out', required=True)
    ap.add_argument('--session', help='ODL1 session folder or segment for rows given as time windows')
    ap.add_argument('--accel-range-g', type=int, help='only for tables of mean counts without a session')
    ap.add_argument('--gyro-range-dps', type=int, help='only for tables of mean counts without a session')
    ap.add_argument('--provenance', choices=calfile.PROVENANCES)
    ap.add_argument('--residual-limit', type=float, default=DEFAULT_RESIDUAL_LIMIT_G, help='g (default 0.01)')
    ap.add_argument('--scale-limit', type=float, default=DEFAULT_SCALE_LIMIT, help='relative (default 0.05)')
    ap.add_argument('--gyro-spread-limit', type=float, default=DEFAULT_GYRO_SPREAD_DPS, help='deg/s (default 0.5)')
    ap.add_argument('--note', default='')
    ap.add_argument('--json', action='store_true')
    args = ap.parse_args(argv)
    try:
        doc = calibrate(args.table, args.source, args.out, args.session, args.accel_range_g, args.gyro_range_dps,
                        args.provenance, args.residual_limit, args.scale_limit, args.gyro_spread_limit, args.note)
    except (OSError, ValueError) as error:
        print(f'imu6: error: {error}', file=sys.stderr)
        return 2
    print(json.dumps(doc, indent=2) if args.json else summary(doc))
    print(f'Wrote {args.out}')
    return 0 if doc['status'] == 'PASS' else 1


if __name__ == '__main__':
    raise SystemExit(main())
