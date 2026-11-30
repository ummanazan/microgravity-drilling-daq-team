"""Dead-weight calibration of the axial or torque load cell (counts to N or N m).

Input is a CSV table, one row per applied load (docs/CALIBRATION.md, "Load table"):
  load, unit, direction, cycle, mean_counts, std_counts, n, t_start_s, t_end_s, holdout, note
Each row gives either mean_counts or a session-time window (t_start_s, t_end_s) inside the
ODL1 session passed with --session; the tool then takes the mean and standard deviation of the
raw counts in that window. Lines starting with # are comments.

The fit is physical value = c0 + c1 * counts (+ c2 * counts^2 with --degree 2). Reported:
residuals, hysteresis (unloading minus loading at the same load), repeatability (spread over
cycles at the same load and direction), a hold-out check (points marked holdout, or one
mid-range point chosen automatically, are left out of the fit and predicted) and a
leave-one-out check.

Usage (from the project root):
  .venv/Scripts/python.exe -m tools.daqcal.loadcell TABLE.csv --channel axial_adc --out CAL.json
      [--session SESSION_DIR] [--load-unit N|kg|"N m"] [--lever-arm-m M | --geometry GEOM.json]
      [--g0 9.80665] [--degree 1|2] [--residual-limit X] [--holdout-limit 0.01] [--no-auto-holdout]
      [--hysteresis-limit X] [--repeatability-limit X] [--provenance REAL|SYNTHETIC|UNSPECIFIED]
      [--note TEXT] [--json]
Exit status: 0 all checks PASS, 1 a check FAILED (the file is still written, status FAIL), 2 error.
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

from . import calfile, fit, session  # noqa: E402

TOOL_NAME = 'tools/daqcal/loadcell.py'
DEFAULT_RESIDUAL_LIMIT = {'axial_adc': 0.5, 'torque_adc': 0.02}   # N, N m (W4 work-package limits)
DEFAULT_HOLDOUT_LIMIT = 0.01                                     # 1 %
NEAR_ZERO_FRACTION = 0.05     # hold-out at |load| < 5 % of span is judged against the span
MIN_WINDOW_SAMPLES = 10
UNIT_ALIASES = {'n': 'N', 'newton': 'N', 'newtons': 'N', 'kg': 'kg', 'n m': 'N m', 'nm': 'N m', 'n*m': 'N m',
                'n.m': 'N m', 'n-m': 'N m'}
UP_WORDS = {'up', 'u', 'load', 'loading', '+'}
DOWN_WORDS = {'down', 'd', 'unload', 'unloading', '-'}
TRUE_WORDS = {'1', 'true', 'yes', 'y', 'x'}


class LoadCellError(ValueError):
    pass


def read_table(path_or_text):
    """Read a load table (path or CSV text). Returns a list of dicts with lower-case keys."""
    if isinstance(path_or_text, Path) or (isinstance(path_or_text, str) and '\n' not in path_or_text):
        text = Path(path_or_text).read_text(encoding='utf-8-sig')
    else:
        text = str(path_or_text)
    lines = [ln for ln in text.splitlines() if ln.strip() and not ln.lstrip().startswith('#')]
    reader = csv.DictReader(io.StringIO('\n'.join(lines)))
    rows = []
    for row in reader:
        rows.append({(k or '').strip().lower(): (v or '').strip() for k, v in row.items()})
    if not rows:
        raise LoadCellError('load table has no rows')
    if 'load' not in rows[0]:
        raise LoadCellError('load table needs a "load" column')
    return rows


def _float(row, key, line):
    v = row.get(key, '')
    if v == '':
        return None
    try:
        out = float(v)
    except ValueError:
        raise LoadCellError(f'row {line}: {key} {v!r} is not a number') from None
    if not math.isfinite(out):
        raise LoadCellError(f'row {line}: {key} must be finite')
    return out


def normalise_unit(unit):
    key = ' '.join(unit.strip().lower().replace('\u00b7', ' ').split())
    if key not in UNIT_ALIASES:
        raise LoadCellError(f'unknown load unit {unit!r} (use N, kg or N m)')
    return UNIT_ALIASES[key]


def to_physical(load, unit, channel, lever_arm_m=None, g0=calfile.G0):
    """Convert an applied load to the channel unit (N for axial, N m for torque)."""
    if unit == 'kg':
        force = load * g0
    elif unit == 'N':
        force = load
    else:
        force = None
    if channel == 'axial_adc':
        if force is None:
            raise LoadCellError(f'axial loads must be in N or kg, not {unit}')
        return force
    if unit == 'N m':
        return load
    if lever_arm_m is None:
        raise LoadCellError('torque loads given as N or kg need a lever arm: --lever-arm-m or a geometry file '
                            'with lever_arm_m (refusing to guess)')
    return force * lever_arm_m


def parse_points(rows, channel, load_unit=None, lever_arm_m=None, g0=calfile.G0):
    points = []
    for i, row in enumerate(rows, start=1):
        load = _float(row, 'load', i)
        if load is None:
            raise LoadCellError(f'row {i}: load is empty')
        unit = normalise_unit(row.get('unit') or load_unit or '') if (row.get('unit') or load_unit) else None
        if unit is None:
            raise LoadCellError(f'row {i}: no unit (add a unit column or pass --load-unit)')
        word = row.get('direction', '').lower()
        direction = 'up' if word in UP_WORDS else 'down' if word in DOWN_WORDS else None
        if word and direction is None:
            raise LoadCellError(f'row {i}: direction {word!r} must be up or down')
        cycle = row.get('cycle', '')
        try:
            cycle = int(cycle) if cycle else 1
        except ValueError:
            raise LoadCellError(f'row {i}: cycle {cycle!r} is not an integer') from None
        p = {'index': i, 'load': load, 'unit': unit, 'applied': to_physical(load, unit, channel, lever_arm_m, g0),
             'direction': direction, 'cycle': cycle, 'holdout': row.get('holdout', '').lower() in TRUE_WORDS,
             'note': row.get('note', ''), 'mean_counts': _float(row, 'mean_counts', i),
             'std_counts': _float(row, 'std_counts', i), 'n': None,
             't_start_s': _float(row, 't_start_s', i), 't_end_s': _float(row, 't_end_s', i), 'segments': []}
        n = _float(row, 'n', i)
        p['n'] = int(n) if n is not None else None
        if p['mean_counts'] is None and (p['t_start_s'] is None or p['t_end_s'] is None):
            raise LoadCellError(f'row {i}: give mean_counts or both t_start_s and t_end_s')
        points.append(p)
    return points


def fill_from_session(points, session_path, channel):
    """Replace window rows by the mean and std of the counts in each window. Returns (facts, decl, checks)."""
    need = [p for p in points if p['mean_counts'] is None]
    if not need:
        return None, None, []
    if session_path is None:
        raise LoadCellError('the table has time windows but no --session was given')
    facts, decl, results = session.extract_windows(session_path, channel, [(p['t_start_s'], p['t_end_s'])
                                                                         for p in need])
    checks = []
    for p, r in zip(need, results):
        p['n'] = r['n']
        p['segments'] = r['segments']
        p['excluded_samples'] = r['excluded_samples']
        p['missing_in_window'] = r['missing_in_window']
        if r['n'] < MIN_WINDOW_SAMPLES:
            checks.append(_check('window_samples', 'FAIL', r['n'], MIN_WINDOW_SAMPLES,
                                 f"row {p['index']}: window {r['t_start_s']}..{r['t_end_s']} s holds {r['n']} "
                                 f'samples (need {MIN_WINDOW_SAMPLES})'))
            continue
        p['mean_counts'] = r['mean']['count']
        p['std_counts'] = r['std']['count']
        if r['missing_in_window']:
            checks.append(_check('window_gaps', 'WARN', r['missing_in_window'], 0,
                                 f"row {p['index']}: {r['missing_in_window']} samples missing (counter gaps) "
                                 'inside the window'))
        if r['expected_n'] and r['n'] + r['excluded_samples'] < 0.9 * r['expected_n']:
            checks.append(_check('window_coverage', 'WARN', r['n'], r['expected_n'],
                                 f"row {p['index']}: {r['n']} samples, configured rate implies {r['expected_n']}"))
    return facts, decl, checks


def _check(name, result, value, limit, detail):
    return {'name': name, 'result': result, 'value': value, 'limit': limit, 'detail': detail}


def _levels(points, span):
    """Group points by applied value. Returns list of (value, [points])."""
    tol = 1e-6 * max(1.0, span)
    groups = []
    for p in sorted(points, key=lambda q: q['applied']):
        if groups and abs(p['applied'] - groups[-1][0]) <= tol:
            groups[-1][1].append(p)
        else:
            groups.append((p['applied'], [p]))
    return groups


def _auto_holdout(points, degree):
    usable = [p for p in points if p['mean_counts'] is not None]
    if len(usable) < degree + 4:
        return None
    lo = min(p['applied'] for p in usable)
    hi = max(p['applied'] for p in usable)
    groups = [g for g in _levels(usable, hi - lo) if lo < g[0] < hi]
    if not groups:
        return None
    mid = (lo + hi) / 2
    value, members = min(groups, key=lambda g: (abs(g[0] - mid), g[0]))
    members = sorted(members, key=lambda p: (p['direction'] == 'up', p['cycle'], -p['index']))
    return members[-1]


def fit_loadcell(points, channel, degree=1, residual_limit=None, holdout_limit=DEFAULT_HOLDOUT_LIMIT,
                 auto_holdout=True, hysteresis_limit=None, repeatability_limit=None, extra_checks=()):
    """Fit and assess. points: dicts with applied, mean_counts, direction, cycle, holdout, index.

    Returns a result dict: model, fit_statistics, checks, status, points (annotated).
    """
    if channel not in calfile.LOADCELL_CHANNELS:
        raise LoadCellError(f'channel must be one of {calfile.LOADCELL_CHANNELS}')
    if degree not in (1, 2):
        raise LoadCellError('degree must be 1 or 2')
    unit = calfile.CHANNEL_UNITS[channel]
    if residual_limit is None:
        residual_limit = DEFAULT_RESIDUAL_LIMIT[channel]
    checks = list(extra_checks)
    pts = [dict(p) for p in points if p.get('mean_counts') is not None]
    selection = 'table'
    if not any(p['holdout'] for p in pts) and auto_holdout:
        chosen = _auto_holdout(pts, degree)
        if chosen is not None:
            for p in pts:
                if p['index'] == chosen['index']:
                    p['holdout'] = True
            selection = 'auto'
    fit_pts = [p for p in pts if not p['holdout']]
    hold_pts = [p for p in pts if p['holdout']]
    need = degree + 2
    if len(fit_pts) < need:
        raise LoadCellError(f'{len(fit_pts)} fit points; a degree-{degree} fit with residual statistics needs at '
                            f'least {need}')
    result = fit.polyfit([p['mean_counts'] for p in fit_pts], [p['applied'] for p in fit_pts], degree)
    coeffs = result['coefficients']
    for p in pts:
        p['predicted'] = fit.polyval(coeffs, p['mean_counts'])
        p['error'] = p['predicted'] - p['applied']
        p['used_in_fit'] = not p['holdout']
    applied = [p['applied'] for p in pts]
    span = max(applied) - min(applied)
    levels = _levels(pts, span)

    # Protocol shape (the dead-weight procedure: >= 5 loads, up then down, repeated)
    n_levels = len(levels)
    checks.append(_check('protocol_levels', 'PASS' if n_levels >= 5 else 'WARN', n_levels, 5,
                         f'{n_levels} distinct loads (procedure asks for 5 or more)'))
    has_down = any(p['direction'] == 'down' for p in pts)
    checks.append(_check('protocol_unloading', 'PASS' if has_down else 'WARN', has_down, True,
                         'unloading points present' if has_down else 'no unloading (down) points: hysteresis unknown'))
    cycles = sorted({p['cycle'] for p in pts})
    checks.append(_check('protocol_repeats', 'PASS' if len(cycles) >= 2 else 'WARN', len(cycles), 2,
                         f'{len(cycles)} cycle(s) (procedure asks for repeats)'))

    # Residuals of the fitted points
    max_res = result['max_abs_residual']
    checks.append(_check('residual', 'PASS' if max_res <= residual_limit else 'FAIL', max_res, residual_limit,
                         f'max |fit - applied| over {len(fit_pts)} fitted points = {max_res:.6g} {unit} '
                         f'(limit {residual_limit} {unit})'))

    # Hold-out
    holdout = []
    for p in hold_pts:
        if abs(p['applied']) >= NEAR_ZERO_FRACTION * span and p['applied'] != 0:
            basis, denom = 'applied', abs(p['applied'])
        else:
            basis, denom = 'span', span
        rel = abs(p['error']) / denom if denom else math.inf
        holdout.append({'index': p['index'], 'applied': p['applied'], 'predicted': p['predicted'],
                        'error': p['error'], 'relative_error': rel, 'basis': basis})
        checks.append(_check('holdout', 'PASS' if rel <= holdout_limit else 'FAIL', rel, holdout_limit,
                             f"row {p['index']} ({p['applied']:.6g} {unit}, {selection}) predicted "
                             f"{p['predicted']:.6g}: error {p['error']:+.4g} {unit} = {rel * 100:.3f}% of the "
                             f'{basis} (limit {holdout_limit * 100:g}%)'))
    if not hold_pts:
        checks.append(_check('holdout', 'FAIL', None, holdout_limit,
                             'no hold-out point (mark one in the table, or give enough points for an automatic one)'))

    # Leave-one-out over the fitted points (information)
    loo = []
    if len(fit_pts) - 1 >= degree + 1:
        for i, p in enumerate(fit_pts):
            rest = fit_pts[:i] + fit_pts[i + 1:]
            try:
                r = fit.polyfit([q['mean_counts'] for q in rest], [q['applied'] for q in rest], degree)
            except fit.FitError:
                continue
            loo.append({'index': p['index'], 'error': fit.polyval(r['coefficients'], p['mean_counts']) - p['applied']})
    loo_max = max((abs(x['error']) for x in loo), default=None)

    # Hysteresis: mean output while unloading minus while loading, same applied load
    hysteresis = []
    for value, members in levels:
        up = [p['predicted'] for p in members if p['direction'] == 'up']
        down = [p['predicted'] for p in members if p['direction'] == 'down']
        if up and down:
            hysteresis.append({'applied': value, 'down_minus_up': sum(down) / len(down) - sum(up) / len(up),
                               'n_up': len(up), 'n_down': len(down)})
    hyst_max = max((abs(h['down_minus_up']) for h in hysteresis), default=None)
    if hyst_max is not None:
        res = 'INFO' if hysteresis_limit is None else ('PASS' if hyst_max <= hysteresis_limit else 'FAIL')
        checks.append(_check('hysteresis', res, hyst_max, hysteresis_limit,
                             f'max |unloading - loading| = {hyst_max:.6g} {unit} '
                             f'({hyst_max / span * 100 if span else 0:.4f}% of span)'))

    # Repeatability: spread of the output over cycles, same load and direction
    repeat = []
    for value, members in levels:
        for d in ('up', 'down', None):
            vals = [p['predicted'] for p in members if p['direction'] == d]
            if len(vals) >= 2:
                repeat.append({'applied': value, 'direction': d, 'range': max(vals) - min(vals), 'n': len(vals),
                               'std': fit.mean_std(vals)[1]})
    rep_max = max((r['range'] for r in repeat), default=None)
    if rep_max is not None:
        res = 'INFO' if repeatability_limit is None else ('PASS' if rep_max <= repeatability_limit else 'FAIL')
        checks.append(_check('repeatability', res, rep_max, repeatability_limit,
                             f'max spread over cycles at one load and direction = {rep_max:.6g} {unit}'))

    status = 'FAIL' if any(c['result'] == 'FAIL' for c in checks) else 'PASS'
    model = {'type': 'polynomial', 'degree': degree, 'input': 'raw_counts', 'output_unit': unit,
             'coefficients': coeffs, 'coefficient_stderr': result['coefficient_stderr'],
             'equation': 'value = c0 + c1 * counts' + (' + c2 * counts^2' if degree == 2 else ''),
             'valid_counts_range': result['x_range']}
    stats = {'n_fit': len(fit_pts), 'n_holdout': len(hold_pts), 'holdout_selection': selection if hold_pts else None,
             'dof': result['dof'], 'rms_residual': result['rms_residual'], 'max_abs_residual': max_res,
             'residual_std_error': result['residual_std_error'], 'residual_limit': residual_limit,
             'unit': unit, 'span': span, 'holdout': holdout, 'holdout_limit': holdout_limit,
             'leave_one_out_max_abs_error': loo_max, 'leave_one_out': loo,
             'hysteresis': hysteresis, 'hysteresis_max_abs': hyst_max,
             'repeatability': repeat, 'repeatability_max_range': rep_max}
    return {'channel': channel, 'model': model, 'fit_statistics': stats, 'checks': checks, 'status': status,
            'points': pts}


def build_document(result, provenance, facts=None, decl=None, table_path=None, lever_arm_m=None, g0=calfile.G0,
                   operator_note=''):
    channel = result['channel']
    doc = calfile.base_document(channel, provenance, TOOL_NAME, operator_note)
    doc['status'] = result['status']
    doc['model'] = result['model']
    doc['units'] = {'input': 'counts', 'output': calfile.CHANNEL_UNITS[channel]}
    if decl:
        doc['sensor_config'] = {k: decl.get(k) for k in ('part', 'bus', 'address', 'gain', 'rate_hz')}
    keys = ('index', 'load', 'unit', 'applied', 'direction', 'cycle', 'holdout', 'used_in_fit', 'mean_counts',
            'std_counts', 'n', 't_start_s', 't_end_s', 'segments', 'predicted', 'error', 'note')
    doc['applied_loads'] = [{k: p.get(k) for k in keys} for p in result['points']]
    doc['load_conversion'] = {'g0_m_s2': g0, 'lever_arm_m': lever_arm_m}
    source = {'table': str(table_path) if table_path else None, 'session_id': None, 'session_path': None,
              'segments': [], 'session_provenance': None}
    if facts:
        segs = sorted({s for p in result['points'] for s in (p.get('segments') or [])})
        gen = facts.get('generator') or {}
        source.update(session_id=facts['session_id'], session_number=facts['session_number'],
                      session_path=facts['path'], segments=segs, session_provenance=facts['provenance'],
                      source_provenance=facts['source_provenance'].get(channel), firmware=facts['firmware'],
                      generator={k: gen.get(k) for k in ('tool', 'version', 'profile', 'seed', 'label')} if gen else None,
                      time_basis='session seconds since the first readable segment opened')
    doc['source'] = source
    doc['fit_statistics'] = result['fit_statistics']
    doc['checks'] = result['checks']
    return doc


def calibrate(table, channel, out=None, session_path=None, load_unit=None, lever_arm_m=None, geometry=None,
              g0=None, degree=1, residual_limit=None, holdout_limit=DEFAULT_HOLDOUT_LIMIT, auto_holdout=True,
              hysteresis_limit=None, repeatability_limit=None, provenance=None, operator_note=''):
    """Full pipeline used by the CLI and tests. Returns the calibration document (written to out if given)."""
    geom = calfile.load_geometry(geometry) if geometry else None
    if g0 is None:
        g0 = geom['g0_m_s2'] if geom else calfile.G0
    if lever_arm_m is None and geom is not None and channel == 'torque_adc':
        lever_arm_m = geom.get('lever_arm_m')
    if lever_arm_m is not None and (not math.isfinite(lever_arm_m) or lever_arm_m <= 0):
        raise LoadCellError('lever arm must be a positive number of metres')
    rows = read_table(table)
    points = parse_points(rows, channel, load_unit, lever_arm_m, g0)
    if channel == 'torque_adc' and lever_arm_m is None and any(p['unit'] != 'N m' for p in points):
        raise LoadCellError('torque loads need a lever arm')
    facts, decl, checks = fill_from_session(points, session_path, channel)
    if facts:
        src_prov = facts['source_provenance'].get(channel)
        if provenance and provenance != src_prov:
            raise LoadCellError(f'--provenance {provenance} contradicts the session ({channel} is {src_prov})')
        provenance = src_prov if src_prov in calfile.PROVENANCES else 'UNSPECIFIED'
    provenance = provenance or 'UNSPECIFIED'
    result = fit_loadcell(points, channel, degree, residual_limit, holdout_limit, auto_holdout, hysteresis_limit,
                          repeatability_limit, checks)
    is_path = isinstance(table, Path) or (isinstance(table, str) and '\n' not in table)
    doc = build_document(result, provenance, facts, decl, table if is_path else None, lever_arm_m, g0,
                         operator_note)
    if out:
        calfile.save(doc, out)
    return doc


def summary(doc):
    st = doc['fit_statistics']
    unit = st['unit']
    lines = [f"Load-cell calibration {doc['id']} ({doc['channel']}, provenance {doc['provenance']}"
             f"{', SYNTHETIC DATA' if doc['provenance'] == 'SYNTHETIC' else ''})",
             f"Model: {doc['model']['equation']}"]
    for i, (c, e) in enumerate(zip(doc['model']['coefficients'], doc['model']['coefficient_stderr'] or
                                   [None] * len(doc['model']['coefficients']))):
        lines.append(f'  c{i} = {c:.9g}' + (f' (std error {e:.3g})' if e is not None else ''))
    lines.append(f"Points: {st['n_fit']} fitted, {st['n_holdout']} held out ({st['holdout_selection']}); "
                 f"RMS residual {st['rms_residual']:.4g} {unit}, max {st['max_abs_residual']:.4g} {unit}")
    if st['leave_one_out_max_abs_error'] is not None:
        lines.append(f"Leave-one-out max |error| {st['leave_one_out_max_abs_error']:.4g} {unit}")
    for c in doc['checks']:
        lines.append(f"  {c['result']:<4} {c['name']}: {c['detail']}")
    lines.append(f"RESULT: {doc['status']}")
    return '\n'.join(lines)


def main(argv=None):
    ap = argparse.ArgumentParser(description='Dead-weight load-cell calibration (counts to N or N m).')
    ap.add_argument('table', help='CSV load table')
    ap.add_argument('--channel', required=True, choices=calfile.LOADCELL_CHANNELS)
    ap.add_argument('--out', required=True, help='calibration JSON file to write')
    ap.add_argument('--session', help='ODL1 session folder or segment for rows given as time windows')
    ap.add_argument('--load-unit', help='unit for rows without a unit column: N, kg or "N m"')
    ap.add_argument('--lever-arm-m', type=float, help='torque lever arm in metres (loads given as N or kg)')
    ap.add_argument('--geometry', help='fixture geometry JSON (lever_arm_m, g0_m_s2)')
    ap.add_argument('--g0', type=float, help='local gravity for kg loads, m/s^2 (default geometry or 9.80665)')
    ap.add_argument('--degree', type=int, default=1, choices=(1, 2))
    ap.add_argument('--residual-limit', type=float, help='max |residual| (default 0.5 N axial, 0.02 N m torque)')
    ap.add_argument('--holdout-limit', type=float, default=DEFAULT_HOLDOUT_LIMIT, help='relative (default 0.01)')
    ap.add_argument('--no-auto-holdout', action='store_true', help='do not choose a hold-out point automatically')
    ap.add_argument('--hysteresis-limit', type=float, help='optional limit, channel unit')
    ap.add_argument('--repeatability-limit', type=float, help='optional limit, channel unit')
    ap.add_argument('--provenance', choices=calfile.PROVENANCES, help='for tables without --session')
    ap.add_argument('--note', default='', help='operator note stored in the file')
    ap.add_argument('--json', action='store_true', help='print the calibration document')
    args = ap.parse_args(argv)
    try:
        doc = calibrate(args.table, args.channel, args.out, args.session, args.load_unit, args.lever_arm_m,
                        args.geometry, args.g0, args.degree, args.residual_limit, args.holdout_limit,
                        not args.no_auto_holdout, args.hysteresis_limit, args.repeatability_limit, args.provenance,
                        args.note)
    except (OSError, ValueError) as error:
        print(f'loadcell: error: {error}', file=sys.stderr)
        return 2
    print(json.dumps(doc, indent=2) if args.json else summary(doc))
    print(f'Wrote {args.out}')
    return 0 if doc['status'] == 'PASS' else 1


if __name__ == '__main__':
    raise SystemExit(main())
