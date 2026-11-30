"""W4 tests: calibration and correction tools (tools/daqcal). All data here is SYNTHETIC."""
import contextlib
import csv
import io
import json
import math
import random
import shutil
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from tools.daqcal import apply as daqapply  # noqa: E402
from tools.daqcal import calfile, convert, fit, imu6, inertial, loadcell, validate  # noqa: E402
from tools.daqlog import virtual_logger  # noqa: E402

CAL_DIR = ROOT / 'hardware' / 'calibration'
TEMPLATES = sorted(CAL_DIR.glob('*.TEMPLATE.json'))


def quiet(fn, *args, **kwargs):
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        status = fn(*args, **kwargs)
    return status, out.getvalue(), err.getvalue()


def table_csv(points, counts_fmt='{:.3f}'):
    """points: (load, unit, direction, cycle, mean_counts, holdout)."""
    lines = ['# SYNTHETIC test table', 'load,unit,direction,cycle,mean_counts,holdout']
    for load, unit, d, c, counts, hold in points:
        lines.append(f'{load},{unit},{d},{c},{counts_fmt.format(counts)},{int(hold)}')
    return '\n'.join(lines) + '\n'


def protocol(levels, cycles=2):
    seq = []
    for c in range(1, cycles + 1):
        seq += [(lv, 'up', c) for lv in levels]
        seq += [(lv, 'down', c) for lv in reversed(levels[:-1])]
    return seq


def measured_geometry(**over):
    g = json.loads((CAL_DIR / 'fixture_geometry.TEMPLATE.json').read_text(encoding='utf-8'))
    g.update(status='MEASURED', id='SYNTHETIC-geometry', date='2026-11-15T00:00:00Z',
             supported_mass_kg=virtual_logger.FLIGHT_SUPPORTED_MASS_KG,
             frame_imu_axis=virtual_logger.FLIGHT_INERTIAL_AXIS[0], frame_imu_sign=virtual_logger.FLIGHT_INERTIAL_AXIS[1],
             axial_calibration_zero='unloaded', lever_arm_m=virtual_logger.DEADWEIGHT_LEVER_ARM_M)
    g.update(over)
    return g


class FitTests(unittest.TestCase):
    def test_polyfit_recovers_linear_and_quadratic_with_noise(self):
        rng = random.Random(4)
        x = [rng.uniform(-3e6, 5e6) for _ in range(40)]
        lin = (3.2, 6.6667e-5)
        y = [lin[0] + lin[1] * v + rng.gauss(0, 0.002) for v in x]
        r = fit.polyfit(x, y, 1)
        self.assertAlmostEqual(r['coefficients'][0], lin[0], delta=0.003)
        self.assertAlmostEqual(r['coefficients'][1] / lin[1], 1.0, delta=2e-5)
        self.assertLess(r['rms_residual'], 0.003)
        self.assertAlmostEqual(r['coefficients'][1], lin[1], delta=4 * r['coefficient_stderr'][1])
        quad = (-0.5, 4.5e-6, 1.2e-13)
        y = [quad[0] + quad[1] * v + quad[2] * v * v + rng.gauss(0, 1e-4) for v in x]
        r = fit.polyfit(x, y, 2)
        for got, want, se in zip(r['coefficients'], quad, r['coefficient_stderr']):
            self.assertAlmostEqual(got, want, delta=max(4 * se, abs(want) * 1e-9))
        self.assertAlmostEqual(r['coefficients'][2] / quad[2], 1.0, delta=0.01)

    def test_rank_deficient_and_short_inputs_raise(self):
        with self.assertRaises(fit.FitError):
            fit.polyfit([1.0, 1.0, 1.0], [1.0, 2.0, 3.0], 1)
        with self.assertRaises(fit.FitError):
            fit.polyfit([1.0, 2.0], [1.0, 2.0], 2)


class LoadCellTableTests(unittest.TestCase):
    OFFSET, K = -48000.0, 15000.0          # counts = OFFSET + K * N

    def points(self, levels=(0, 2, 5, 10, 20, 30), noise=3.0, hysteresis=0.0, seed=1, holdout=None):
        rng = random.Random(seed)
        pts = []
        for load, d, c in protocol(list(levels)):
            value = load + (hysteresis if d == 'down' and 0 < load < max(levels) else 0.0)
            counts = self.OFFSET + self.K * value + rng.gauss(0, noise)
            pts.append((load, 'N', d, c, counts, holdout == (load, d, c)))
        return pts

    def run_table(self, pts, **kw):
        kw.setdefault('provenance', 'SYNTHETIC')
        return loadcell.calibrate(table_csv(pts), 'axial_adc', **kw)

    def test_linear_coefficients_recovered_and_pass(self):
        doc = self.run_table(self.points(holdout=(10, 'up', 2)))
        c0, c1 = doc['model']['coefficients']
        self.assertAlmostEqual(c1 * self.K, 1.0, delta=1e-4)
        self.assertAlmostEqual(c0, -self.OFFSET / self.K, delta=0.002)
        self.assertEqual(doc['status'], 'PASS')
        st = doc['fit_statistics']
        self.assertEqual(st['n_holdout'], 1)
        self.assertEqual(st['holdout_selection'], 'table')
        self.assertLess(st['max_abs_residual'], 0.002)
        self.assertEqual(calfile.validate(doc), [])

    def test_hysteresis_and_repeatability_reported(self):
        doc = self.run_table(self.points(hysteresis=0.2, noise=0.5))
        st = doc['fit_statistics']
        mids = [h for h in st['hysteresis'] if 0 < h['applied'] < 30]
        self.assertEqual(len(mids), 4)
        for h in mids:
            self.assertAlmostEqual(h['down_minus_up'], 0.2, delta=0.003)
        ends = [h for h in st['hysteresis'] if h['applied'] == 0]
        self.assertAlmostEqual(ends[0]['down_minus_up'], 0.0, delta=0.003)
        self.assertAlmostEqual(st['hysteresis_max_abs'], 0.2, delta=0.003)
        self.assertLess(st['repeatability_max_range'], 0.003)
        hyst = next(c for c in doc['checks'] if c['name'] == 'hysteresis')
        self.assertEqual(hyst['result'], 'INFO')
        doc = self.run_table(self.points(hysteresis=0.2, noise=0.5), hysteresis_limit=0.1)
        self.assertEqual(next(c for c in doc['checks'] if c['name'] == 'hysteresis')['result'], 'FAIL')
        self.assertEqual(doc['status'], 'FAIL')

    def test_holdout_is_excluded_predicted_and_judged(self):
        pts = self.points(holdout=(5, 'up', 2), noise=0.5)
        doc = self.run_table(pts)
        row = next(p for p in doc['applied_loads'] if p['holdout'])
        self.assertFalse(row['used_in_fit'])
        self.assertEqual((row['load'], row['direction'], row['cycle']), (5.0, 'up', 2))
        hold = doc['fit_statistics']['holdout'][0]
        self.assertAlmostEqual(hold['error'], row['predicted'] - 5.0, places=12)
        self.assertLess(hold['relative_error'], 0.001)
        self.assertEqual(hold['basis'], 'applied')
        # The same point recorded 3 % heavy: it is not in the fit, so only the hold-out check catches it
        bad = [(5.15 if (p[0], p[2], p[3]) == (5, 'up', 2) else p[0],) + p[1:] for p in pts]
        doc = self.run_table(bad)
        check = next(c for c in doc['checks'] if c['name'] == 'holdout')
        self.assertEqual(check['result'], 'FAIL')
        self.assertAlmostEqual(check['value'], 0.15 / 5.15, delta=0.002)
        self.assertEqual(next(c for c in doc['checks'] if c['name'] == 'residual')['result'], 'PASS')
        self.assertEqual(doc['status'], 'FAIL')

    def test_automatic_holdout_and_residual_limit(self):
        doc = self.run_table(self.points())
        st = doc['fit_statistics']
        self.assertEqual(st['holdout_selection'], 'auto')
        self.assertEqual(st['n_holdout'], 1)
        self.assertIn(st['holdout'][0]['applied'], (10.0, 20.0))
        doc = self.run_table(self.points(), auto_holdout=False)
        self.assertEqual(next(c for c in doc['checks'] if c['name'] == 'holdout')['result'], 'FAIL')
        noisy = self.points(noise=0.8 * self.K)
        doc = self.run_table(noisy)
        self.assertEqual(next(c for c in doc['checks'] if c['name'] == 'residual')['result'], 'FAIL')

    def test_torque_lever_arm_conversion_and_refusal(self):
        k, off = 220000.0, 21000.0
        rng = random.Random(9)
        rows = [(m, 'kg', d, c, off + k * m * 9.80665 * 0.1 + rng.gauss(0, 2), False)
                for m, d, c in protocol([0, 0.1, 0.2, 0.5, 0.8, 1.0])]
        doc = loadcell.calibrate(table_csv(rows), 'torque_adc', lever_arm_m=0.1, provenance='SYNTHETIC')
        self.assertAlmostEqual(doc['model']['coefficients'][1] * k, 1.0, delta=1e-4)
        self.assertEqual(doc['units']['output'], 'N m')
        self.assertAlmostEqual(doc['applied_loads'][1]['applied'], 0.1 * 9.80665 * 0.1, places=12)
        self.assertEqual(doc['status'], 'PASS')
        with self.assertRaisesRegex(loadcell.LoadCellError, 'lever arm'):
            loadcell.calibrate(table_csv(rows), 'torque_adc', provenance='SYNTHETIC')
        direct = [(round(m * 9.80665 * 0.1, 9), 'N m') + r[2:] for (m, *_), r in zip(rows, rows)]
        doc2 = loadcell.calibrate(table_csv(direct), 'torque_adc', provenance='SYNTHETIC')
        self.assertAlmostEqual(doc2['model']['coefficients'][1], doc['model']['coefficients'][1], delta=1e-12)

    def test_quadratic_fit_recovers_curvature(self):
        true = (-0.1, 4.5e-6, 2e-13)          # torque N m = c0 + c1 x + c2 x^2, x in counts

        def counts_for(t):
            c0, c1, c2 = true
            return (-c1 + math.sqrt(c1 * c1 - 4 * c2 * (c0 - t))) / (2 * c2)

        rng = random.Random(2)
        rows = [(t, 'N m', d, c, counts_for(t) + rng.gauss(0, 1.0), False)
                for t, d, c in protocol([0, 0.1, 0.25, 0.5, 0.75, 1.0])]
        lin = loadcell.calibrate(table_csv(rows, '{:.4f}'), 'torque_adc', provenance='SYNTHETIC')
        quad = loadcell.calibrate(table_csv(rows, '{:.4f}'), 'torque_adc', degree=2, provenance='SYNTHETIC')
        self.assertGreater(lin['fit_statistics']['rms_residual'], 20 * quad['fit_statistics']['rms_residual'])
        self.assertEqual(quad['model']['degree'], 2)
        got = quad['model']['coefficients']
        self.assertEqual(len(got), 3)
        self.assertAlmostEqual(got[0], true[0], delta=2e-5)
        self.assertAlmostEqual(got[1] / true[1], 1.0, delta=1e-3)
        self.assertAlmostEqual(got[2] / true[2], 1.0, delta=0.02)
        for t in (0.0, 0.33, 0.6, 1.0):
            self.assertAlmostEqual(fit.polyval(got, counts_for(t)), t, delta=2e-5)

    def test_cli_writes_file_and_exit_status(self):
        with tempfile.TemporaryDirectory() as tmp:
            table = Path(tmp) / 'table.csv'
            table.write_text(table_csv(self.points()), encoding='utf-8')
            out = Path(tmp) / 'cal.json'
            status, text, _ = quiet(loadcell.main, [str(table), '--channel', 'axial_adc', '--out', str(out),
                                                    '--provenance', 'SYNTHETIC'])
            self.assertEqual(status, 0, text)
            self.assertIn('RESULT: PASS', text)
            self.assertEqual(calfile.load(out)['status'], 'PASS')
            status, text, _ = quiet(loadcell.main, [str(table), '--channel', 'axial_adc', '--out', str(out),
                                                    '--residual-limit', '1e-9'])
            self.assertEqual(status, 1)
            self.assertEqual(calfile.load(out)['status'], 'FAIL')


class SixPositionTableTests(unittest.TestCase):
    BIAS = {'x': 40.0, 'y': -25.0, 'z': 60.0}
    SCALE = {'x': 0.008, 'y': -0.005, 'z': 0.012}
    GYRO = {'x': 4.0, 'y': 0.0, 'z': -2.0}

    def windows(self, noise=0.3, seed=3):
        rng = random.Random(seed)
        nominal = 1000 / 0.122
        out = []
        for o in imu6.ORIENTATIONS:
            vec = {'x': 0.0, 'y': 0.0, 'z': 0.0}
            vec[o[1]] = 1.0 if o[0] == '+' else -1.0
            mean = {f'a{a}': self.BIAS[a] + nominal * (1 + self.SCALE[a]) * vec[a] + rng.gauss(0, noise) for a in 'xyz'}
            mean.update({f'g{a}': self.GYRO[a] + rng.gauss(0, 0.05) for a in 'xyz'})
            out.append({'index': len(out) + 1, 'orientation': o, 'mean': mean, 'std': {}, 'n': 800})
        return out

    def test_recovers_injected_bias_and_scale(self):
        r = imu6.fit_six_position(self.windows(), 4, 500, 0.122, 17.5)
        m = r['model']
        for a in 'xyz':
            self.assertAlmostEqual(m['accel_bias_counts'][a], self.BIAS[a], delta=1.0)
            self.assertAlmostEqual(m['accel_scale_error'][a], self.SCALE[a], delta=1e-4)
            self.assertAlmostEqual(m['gyro_bias_counts'][a], self.GYRO[a], delta=0.1)
        self.assertEqual(r['status'], 'PASS')
        self.assertLess(r['fit_statistics']['max_abs_magnitude_residual_g'], 1e-4)

    def test_mislabelled_orientation_and_missing_window_refused(self):
        w = self.windows()
        w[0]['orientation'], w[1]['orientation'] = w[1]['orientation'], w[0]['orientation']
        with self.assertRaisesRegex(imu6.ImuCalError, 'orientation'):
            imu6.fit_six_position(w, 4, 500)
        with self.assertRaisesRegex(imu6.ImuCalError, 'missing'):
            imu6.fit_six_position(self.windows()[:5], 4, 500)
        with self.assertRaisesRegex(imu6.ImuCalError, 'disagrees'):
            imu6.fit_six_position(self.windows(), 4, 500, declared_mg=0.244)

    def test_residual_flags_cross_axis_error(self):
        w = self.windows(noise=0.0)
        nominal = 1000 / 0.122
        for win in w:
            if win['orientation'] in ('+x', '-x'):
                sign = 1 if win['orientation'][0] == '+' else -1
                win['mean']['ay'] += 0.2 * nominal * sign     # 0.2 g cross-axis leak into y
        r = imu6.fit_six_position(w, 4, 500)
        self.assertAlmostEqual(r['fit_statistics']['max_abs_magnitude_residual_g'], math.hypot(1, 0.2 / 0.995) - 1,
                               delta=2e-3)
        self.assertEqual(r['status'], 'FAIL')


class InertialCoreTests(unittest.TestCase):
    def test_removes_synthetic_m_times_a_term(self):
        mass, g0 = 0.42, 9.80665
        imu_t = [i * 1e6 / 416 for i in range(416 * 6)]
        acc = [1.0 + 0.8 * math.sin(2 * math.pi * 1.3 * t / 1e6) for t in imu_t]     # g, gravity included
        cell_t = [500 + i * 1e6 / 320 for i in range(320 * 5)]

        def drill(t):
            return 12.0 * min(1.0, max(0.0, (t / 1e6 - 1.0) / 2.0))

        force = [drill(t) + mass * g0 * (1.0 + 0.8 * math.sin(2 * math.pi * 1.3 * t / 1e6)) for t in cell_t]
        a_axis, term, drilling = inertial.correct(cell_t, force, imu_t, acc, mass, g0, 3e6 / 416)
        self.assertTrue(all(d is not None for d in drilling))
        worst = max(abs(d - drill(t)) for d, t in zip(drilling, cell_t))
        self.assertLess(worst, 2e-3)
        uncorrected = max(abs(f - drill(t)) for f, t in zip(force, cell_t))
        self.assertGreater(uncorrected, 7.0)
        _, _, flipped = inertial.correct(cell_t, force, imu_t, [-a for a in acc], mass, g0, 3e6 / 416, sign=-1)
        self.assertAlmostEqual(flipped[100], drilling[100], places=9)

    def test_gaps_and_out_of_range_give_no_value(self):
        imu_t = [0.0, 1000.0, 2000.0, 9000.0, 10000.0]
        vals = [1.0, 2.0, 3.0, 4.0, 5.0]
        got = inertial.interpolate([-5.0, 500.0, 1500.0, 5000.0, 9500.0, 10001.0], imu_t, vals, 2500.0)
        self.assertEqual(got, [None, 1.5, 2.5, None, 4.5, None])

    def test_null_geometry_refused_by_name(self):
        template = CAL_DIR / 'fixture_geometry.TEMPLATE.json'
        with self.assertRaises(inertial.InertialError) as ctx:
            inertial.load_inputs({}, {}, template)
        msg = str(ctx.exception)
        for name in calfile.DRILLING_FORCE_REQUIRES:
            self.assertIn(name, msg)
        partial = measured_geometry(supported_mass_kg=None, frame_imu_sign=None)
        with self.assertRaises(inertial.InertialError) as ctx:
            inertial.load_inputs({}, {}, partial)
        self.assertIn('supported_mass_kg', str(ctx.exception))
        self.assertIn('frame_imu_sign', str(ctx.exception))
        self.assertNotIn('frame_imu_axis', str(ctx.exception))
        with self.assertRaisesRegex(inertial.InertialError, 'status'):
            inertial.load_inputs({}, {}, measured_geometry(status='TEMPLATE'))
        bad = measured_geometry(axial_calibration_zero='tared_with_sled')
        with self.assertRaisesRegex(inertial.InertialError, 'axial_calibration_zero'):
            inertial.load_inputs({}, {}, bad)


class CalFileTests(unittest.TestCase):
    def test_templates_validate_and_are_never_applied(self):
        self.assertEqual(len(TEMPLATES), 5)
        for path in TEMPLATES:
            with self.subTest(path=path.name):
                kind, status, problems, _notes = validate.check_file(path)
                self.assertEqual(problems, [])
                self.assertEqual(status, 'TEMPLATE')
                doc = json.loads(path.read_text(encoding='utf-8'))
                self.assertIn('TEMPLATE', doc['template_note'])
                if kind == 'calibration':
                    with self.assertRaisesRegex(calfile.CalFileError, 'TEMPLATE'):
                        calfile.usable(calfile.load(path))
        status, text, _ = quiet(validate.main, [str(p) for p in TEMPLATES])
        self.assertEqual(status, 0, text)

    def test_round_trip_and_validation_errors(self):
        doc = loadcell.calibrate(table_csv(LoadCellTableTests().points()), 'axial_adc', provenance='SYNTHETIC',
                                 operator_note='SYNTHETIC round trip')
        with tempfile.TemporaryDirectory() as tmp:
            path = calfile.save(doc, Path(tmp) / 'axial.json')
            back = calfile.load(path)
        self.assertEqual(back, json.loads(json.dumps(doc)))
        self.assertTrue(back['id'].startswith('SYNTHETIC-axial_adc-'))
        for key in calfile.REQUIRED_KEYS:
            self.assertIn(key, back)
        broken = json.loads(json.dumps(doc))
        broken['model']['coefficients'] = [1.0]
        self.assertTrue(any('coefficients' in e for e in calfile.validate(broken)))
        broken = json.loads(json.dumps(doc))
        del broken['source']
        self.assertIn('missing key source', calfile.validate(broken))
        broken = json.loads(json.dumps(doc))
        broken['channel'] = 'power'
        self.assertTrue(calfile.validate(broken))
        broken = json.loads(json.dumps(doc))
        broken['model']['coefficients'][1] = None
        self.assertTrue(any('null' in e for e in calfile.validate(broken)))
        with self.assertRaises(calfile.CalFileError):
            calfile.save(broken, Path(tempfile.gettempdir()) / 'never_written.json')

    def test_applicability_rules(self):
        doc = loadcell.calibrate(table_csv(LoadCellTableTests().points()), 'axial_adc', provenance='SYNTHETIC')
        doc['sensor_config'] = {'gain': 128}
        real = {'sources': {'axial_adc': {'provenance': 'REAL', 'gain': 128}}}
        with self.assertRaisesRegex(convert.ConvertError, 'SYNTHETIC calibration'):
            convert.check_applicable(doc, real)
        self.assertTrue(convert.check_applicable(doc, real, allow_synthetic=True))
        with self.assertRaisesRegex(convert.ConvertError, 'gain'):
            convert.check_applicable(doc, {'sources': {'axial_adc': {'provenance': 'SYNTHETIC', 'gain': 64}}})
        with self.assertRaisesRegex(convert.ConvertError, 'ABSENT'):
            convert.check_applicable(doc, {'sources': {'axial_adc': {'provenance': 'ABSENT'}}})
        doc['status'] = 'FAIL'
        with self.assertRaisesRegex(convert.ConvertError, 'FAIL'):
            convert.check_applicable(doc, {'sources': {'axial_adc': {'provenance': 'SYNTHETIC', 'gain': 128}}})


class SessionPipelineTests(unittest.TestCase):
    """End to end on SYNTHETIC ODL1 sessions from the virtual logger."""

    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        base = Path(cls.tmp.name)
        cls.base = base
        cls.dw = virtual_logger.write_session(base / 'dw', profile='deadweight', seed=11, segment_seconds=40)
        virtual_logger.write_plan('deadweight', base / 'plan', seed=11)
        cls.six = virtual_logger.write_session(base / 'six', profile='six_position', seed=12)
        virtual_logger.write_plan('six_position', base / 'plan', seed=12)
        cls.flight = virtual_logger.write_session(base / 'flight', 36, seed=13, segment_seconds=20)
        cls.axial = loadcell.calibrate(base / 'plan' / 'axial_adc_plan.csv', 'axial_adc', base / 'cal' / 'axial.json',
                                       session_path=cls.dw)
        cls.torque = loadcell.calibrate(base / 'plan' / 'torque_adc_plan.csv', 'torque_adc',
                                        base / 'cal' / 'torque.json', session_path=cls.dw,
                                        lever_arm_m=virtual_logger.DEADWEIGHT_LEVER_ARM_M)
        cls.frame = imu6.calibrate(base / 'plan' / 'imu_six_position_plan.csv', 'frame_imu', base / 'cal' / 'frame.json',
                                   session_path=cls.six)
        cls.geom_path = base / 'geometry.json'
        cls.geom_path.write_text(json.dumps(measured_geometry()), encoding='utf-8')

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def test_deadweight_session_recovers_injected_axial_model(self):
        model = virtual_logger.ADC_MODEL['axial_adc']
        doc = self.axial
        self.assertEqual(doc['status'], 'PASS')
        self.assertEqual(doc['provenance'], 'SYNTHETIC')
        self.assertEqual(doc['source']['session_id'][:8], self.dw.name.split('_')[1])
        self.assertTrue(doc['source']['segments'])
        self.assertEqual(doc['sensor_config']['gain'], 128)
        c0, c1 = doc['model']['coefficients']
        self.assertAlmostEqual(c1 * model['counts_per_unit'], 1.0, delta=1e-3)
        for load in (0.0, 15.0, 30.0):        # within half the injected 0.05 N hysteresis plus noise
            counts = model['offset_counts'] + model['counts_per_unit'] * load
            self.assertAlmostEqual(c0 + c1 * counts, load, delta=0.03)
        hyst = doc['fit_statistics']['hysteresis_max_abs']
        self.assertAlmostEqual(hyst, virtual_logger.DEADWEIGHT_HYSTERESIS_N, delta=0.012)
        rows = doc['applied_loads']
        self.assertEqual(len(rows), len(virtual_logger.DeadweightProfile.steps))
        self.assertTrue(all(r['n'] >= 600 for r in rows))
        self.assertEqual(sum(r['holdout'] for r in rows), 1)

    def test_deadweight_torque_quadratic_and_lever_arm(self):
        model = virtual_logger.ADC_MODEL['torque_adc']
        self.assertEqual(self.torque['status'], 'PASS')
        quad = loadcell.calibrate(self.base / 'plan' / 'torque_adc_plan.csv', 'torque_adc', session_path=self.dw,
                                  lever_arm_m=virtual_logger.DEADWEIGHT_LEVER_ARM_M, degree=2)
        self.assertLess(quad['fit_statistics']['rms_residual'], self.torque['fit_statistics']['rms_residual'] / 5)
        for t in (0.0, 0.5, 0.98):
            counts = model['offset_counts'] + model['counts_per_unit'] * t + model['quadratic_counts_per_unit2'] * t * t
            self.assertAlmostEqual(fit.polyval(quad['model']['coefficients'], counts), t, delta=2e-4)

    def test_six_position_session_recovers_injected_errors(self):
        doc = self.frame
        self.assertEqual(doc['status'], 'PASS')
        truth = virtual_logger.IMU_ERRORS['frame_imu']
        m = doc['model']
        for j, a in enumerate('xyz'):
            self.assertAlmostEqual(m['accel_bias_counts'][a], truth['accel_bias_counts'][j], delta=1.5)
            self.assertAlmostEqual(m['accel_scale_error'][a], truth['accel_scale_error'][j], delta=3e-4)
            self.assertAlmostEqual(m['gyro_bias_counts'][a], truth['gyro_bias_counts'][j], delta=0.4)
        self.assertEqual(doc['sensor_config']['accel_range_g'], 4)
        self.assertLess(doc['fit_statistics']['max_abs_magnitude_residual_g'], 1e-3)

    def test_apply_converts_and_inertial_correction_recovers_drilling_force(self):
        out = self.base / 'applied'
        cals = [self.base / 'cal' / n for n in ('axial.json', 'torque.json', 'frame.json')]
        info = daqapply.apply_session(self.flight, cals, out, geometry=self.geom_path)
        self.assertTrue(info['synthetic'])
        self.assertEqual(set(info['converted']), {'axial_adc', 'torque_adc', 'frame_imu'})
        self.assertEqual(info['not_converted_no_calibration'], ['drill_imu'])
        with open(out / 'axial_adc_calibrated.csv', newline='', encoding='utf-8') as f:
            rows = list(csv.DictReader(f))
        self.assertEqual(list(rows[0])[5:], ['raw_counts', 'force_n', 'calibration_id'])
        self.assertEqual({r['calibration_id'] for r in rows}, {self.axial['id']})
        self.assertEqual({r['provenance'] for r in rows}, {'SYNTHETIC'})
        with open(out / 'drilling_force.csv', newline='', encoding='utf-8') as f:
            df = list(csv.DictReader(f))
        # only a cell sample before the first or after the last frame IMU sample may lack an IMU value
        self.assertLessEqual(info['drilling_force']['unaligned_rows'], 2)
        inner = [r for r in df if 0.01 < float(r['session_t_s']) < 35.99]
        self.assertTrue(all(r['drilling_force_n'] != '' for r in inner))

        def mean(col, t0, t1):
            vals = [float(r[col]) for r in df if t0 <= float(r['session_t_s']) < t1]
            return sum(vals) / len(vals)

        # at rest (1 g) and in a 1.8 g pull-up the cell carries the sled; drilling force must read about 0
        weight_1g = virtual_logger.FLIGHT_SUPPORTED_MASS_KG * virtual_logger.G0
        self.assertAlmostEqual(mean('cell_force_n', 1, 4), weight_1g, delta=0.05)
        self.assertAlmostEqual(mean('drilling_force_n', 1, 4), 0.0, delta=0.05)
        self.assertAlmostEqual(mean('cell_force_n', 8, 20), 1.8 * weight_1g, delta=0.08)
        self.assertAlmostEqual(mean('drilling_force_n', 8, 20), 0.0, delta=0.05)
        # drilling plateau in micro-g (session time 32 s onward): 25 N injected, 1.5 N 5 Hz ripple averages out
        self.assertAlmostEqual(mean('drilling_force_n', 33, 35), 25.0, delta=0.1)

    def test_apply_refuses_uncalibrated_channel_and_templates(self):
        cal = self.base / 'cal' / 'axial.json'
        with self.assertRaisesRegex(daqapply.ApplyError, 'no calibration file for torque_adc'):
            daqapply.apply_session(self.flight, [cal], self.base / 'r1', channels=['axial_adc', 'torque_adc'])
        self.assertFalse((self.base / 'r1').exists())
        with self.assertRaisesRegex(daqapply.ApplyError, 'TEMPLATE'):
            daqapply.apply_session(self.flight, [CAL_DIR / 'axial_adc.TEMPLATE.json'], self.base / 'r2')
        with self.assertRaisesRegex(daqapply.ApplyError, 'supported_mass_kg'):
            daqapply.apply_session(self.flight, [cal, self.base / 'cal' / 'frame.json'], self.base / 'r3',
                                   geometry=CAL_DIR / 'fixture_geometry.TEMPLATE.json')
        self.assertFalse((self.base / 'r3').exists())
        with self.assertRaisesRegex(daqapply.ApplyError, 'frame_imu calibration'):
            daqapply.apply_session(self.flight, [cal], self.base / 'r4', geometry=self.geom_path)
        status, _out, err = quiet(daqapply.main, [str(self.flight), '--cal', str(cal), '--out', str(self.base / 'r5'),
                                                  '--channel', 'drill_imu'])
        self.assertEqual(status, 2)
        self.assertIn('drill_imu', err)
        status, _out, err = quiet(inertial.main, [str(self.flight), '--axial-cal', str(cal), '--imu-cal',
                                                  str(self.base / 'cal' / 'frame.json'), '--geometry',
                                                  str(CAL_DIR / 'fixture_geometry.TEMPLATE.json'), '--out',
                                                  str(self.base / 'r6' / 'df.csv')])
        self.assertEqual(status, 2)
        self.assertIn('frame_imu_axis', err)
        self.assertFalse((self.base / 'r6').exists())

    def test_imu_calibration_applies_to_its_range_only(self):
        drill_cal = json.loads(json.dumps(self.frame))
        drill_cal['channel'] = 'drill_imu'
        path = self.base / 'cal' / 'wrong_range.json'
        calfile.save(drill_cal, path)
        with self.assertRaisesRegex(daqapply.ApplyError, 'accel_range_g'):
            daqapply.apply_session(self.flight, [path], self.base / 'r7')
        shutil.rmtree(self.base / 'r7', ignore_errors=True)


if __name__ == '__main__':
    unittest.main()
