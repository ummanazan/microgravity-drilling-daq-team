"""Full no-hardware rehearsal of the DAQ pipeline and the bring-up kit. Everything is SYNTHETIC.

Steps (each a PASS/FAIL row):
  1. virtual_logger flight session (default 180 s, two segment rollovers), then logcheck
  2. daqcal: dead-weight fit (axial, torque) and six-position IMU fit on synthetic sessions
  3. daqcal apply with geometry on the flight session (inertially corrected drilling force)
  4. logcheck run export of the flight session, loaded by portable_daq.RunStore
  5. orbital-daq/2 fixture stream through SerialAcquisition in real time (with one bad CRC line)
  6. bring-up listen on a fixture stream, stages A (plain, stall, power cuts) and B to E on
     firmware-shaped bench sessions (--rehearsal), and the flash script in plan-only mode
  7. card commands (logger firmware 0.4.0) against tools/daqlink/fake_device: list, download a drill-IMU
     session through the app's own connection with damaged lines on the way, byte-compare, stage-d on the
     download, and send the sensor config
  8. motor package (logger built with ORBITAL_MOTOR=1), on the SYNTHETIC rig of tools/daqlink/motor_sim.py in
     simulated time: a full sequence with homing to DONE, then STOP mid-feed, a limit trip, a force-limit stop and
     a PC-loss stop, each latched with the drill off and the feed driver still holding

Usage: .venv\\Scripts\\python.exe tools\\rehearse.py [--quick] [--keep DIR] [--json]
Exit 0 when every row passes. Nothing touches a serial port, the board or the network.
"""
import argparse
import csv
import io
import json
import shutil
import sys
import tempfile
import time
import traceback
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
for p in (str(ROOT), str(ROOT / 'tools')):
    if p not in sys.path:
        sys.path.insert(0, p)

from tools.bringup import bench_session, fixture_usb, live, stages  # noqa: E402
from tools.daqcal import apply as daqapply, imu6, loadcell  # noqa: E402
from tools.daqlog import logcheck, virtual_logger  # noqa: E402


class Rehearsal:
    def __init__(self, base, quick=False, say=print):
        self.base = Path(base)
        self.quick = quick
        self.say = say
        self.rows = []
        self.ctx = {}

    def step(self, name, fn):
        t = time.monotonic()
        try:
            ok, detail = fn()
        except Exception as error:   # a crash is a FAIL row with its reason, never a silent stop
            ok, detail = False, f'{type(error).__name__}: {error}'
            self.ctx.setdefault('tracebacks', []).append(traceback.format_exc())
        row = {'step': name, 'result': 'PASS' if ok else 'FAIL', 'detail': detail,
               'seconds': round(time.monotonic() - t, 2)}
        self.rows.append(row)
        self.say(f"  {row['result']:<4}  {name:<34} {row['seconds']:>6.1f} s  {detail}")
        return ok

    # -- 1. flight session and logcheck
    def flight(self):
        dur = 40.0 if self.quick else 180.0
        seg = 20.0 if self.quick else 60.0
        path = virtual_logger.write_session(self.base / 'flight', dur, seed=21, segment_seconds=seg, session_number=3)
        self.ctx['flight'] = path
        n = len(list(path.glob('SEG*.odl')))
        return n >= 2, f'{path.name}: {dur:g} s, {n} segments (SYNTHETIC)'

    def logcheck(self):
        report = logcheck.check(self.ctx['flight'])
        fails = [f['code'] for f in report['findings'] if f['severity'] == 'FAIL']
        return report['pass'] and not fails, (f"{report['blocks']} blocks, {report['records']} records, "
                                              f"{len(report['findings'])} findings, clean close {report['clean_close']}")

    # -- 2. calibration
    def calibrate(self):
        b = self.base
        dw = virtual_logger.write_session(b / 'dw', profile='deadweight', seed=22, segment_seconds=40, session_number=1)
        six = virtual_logger.write_session(b / 'six', profile='six_position', seed=23, session_number=2)
        virtual_logger.write_plan('deadweight', b / 'plan', seed=22)
        virtual_logger.write_plan('six_position', b / 'plan', seed=23)
        docs = {
            'axial': loadcell.calibrate(b / 'plan' / 'axial_adc_plan.csv', 'axial_adc', b / 'cal' / 'axial.json',
                                        session_path=dw),
            'torque': loadcell.calibrate(b / 'plan' / 'torque_adc_plan.csv', 'torque_adc', b / 'cal' / 'torque.json',
                                         session_path=dw, lever_arm_m=virtual_logger.DEADWEIGHT_LEVER_ARM_M),
            'frame': imu6.calibrate(b / 'plan' / 'imu_six_position_plan.csv', 'frame_imu', b / 'cal' / 'frame.json',
                                    session_path=six),
            'drill': imu6.calibrate(b / 'plan' / 'imu_six_position_plan.csv', 'drill_imu', b / 'cal' / 'drill.json',
                                    session_path=six),
        }
        self.ctx['cals'] = [b / 'cal' / f'{k}.json' for k in docs]
        model = virtual_logger.ADC_MODEL['axial_adc']
        ratio = docs['axial']['model']['coefficients'][1] * model['counts_per_unit']
        statuses = {k: d['status'] for k, d in docs.items()}
        ok = all(s == 'PASS' for s in statuses.values()) and abs(ratio - 1) < 1e-3
        return ok, f'status {statuses}, axial scale ratio {ratio:.5f} (truth 1)'

    # -- 3. apply
    def apply(self):
        geom = json.loads((ROOT / 'hardware' / 'calibration' / 'fixture_geometry.TEMPLATE.json').read_text(encoding='utf-8'))
        geom.update(status='MEASURED', id='SYNTHETIC-rehearsal-geometry', date='2026-11-15T00:00:00Z',
                    supported_mass_kg=virtual_logger.FLIGHT_SUPPORTED_MASS_KG,
                    frame_imu_axis=virtual_logger.FLIGHT_INERTIAL_AXIS[0],
                    frame_imu_sign=virtual_logger.FLIGHT_INERTIAL_AXIS[1], axial_calibration_zero='unloaded',
                    lever_arm_m=virtual_logger.DEADWEIGHT_LEVER_ARM_M)
        gpath = self.base / 'geometry.json'
        gpath.write_text(json.dumps(geom), encoding='utf-8')
        out = self.base / 'applied'
        info = daqapply.apply_session(self.ctx['flight'], self.ctx['cals'], out, geometry=gpath)
        with open(out / 'drilling_force.csv', newline='', encoding='utf-8') as f:
            vals = [float(r['drilling_force_n']) for r in csv.DictReader(f)
                    if r['drilling_force_n'] and 33 <= float(r['session_t_s']) < 35]
        mean = sum(vals) / len(vals) if vals else float('nan')
        ok = set(info['converted']) == {'axial_adc', 'torque_adc', 'frame_imu', 'drill_imu'} and abs(mean - 25.0) < 0.2
        return ok, f"converted {sorted(info['converted'])}; drilling force 33 to 35 s = {mean:.3f} N (truth 25 N)"

    # -- 4. run export into the dashboard store
    def run_export(self):
        import portable_daq
        runs = self.base / 'runs'
        report = logcheck.check(self.ctx['flight'], run_export=(runs, 30.0, 10.0, 'microgravity'))
        run_id = report['run_export']['run_id']
        store = portable_daq.RunStore(runs)
        try:
            run = store.get(run_id)
            frames = len(run['frames'])
            prov = run['provenance']
            csv_rows = store.export_csv(run_id).count('\n') - 1
        finally:
            store.close()
        ok = frames > 100 and prov == 'SYNTHETIC' and csv_rows > frames
        return ok, f'run {run_id[:8]}: {frames} frames, provenance {prov}, {csv_rows} CSV rows'

    # -- 5. USB fixture through the host acquisition path
    def usb_stream(self):
        from daq_settings import Settings
        from portable_daq import RunStore
        from serial_acquisition import SerialAcquisition
        seconds = 2.0 if self.quick else 6.0
        fixture = fixture_usb.PacedFixture(int(seconds * 50), corrupt_at=40)
        store = RunStore(self.base / 'usb-runs')
        acq = SerialAcquisition(store, Settings(heartbeat_timeout=3.0),
                                port_provider=lambda: [{'device': 'FIXTURE', 'description': 'SYNTHETIC', 'vid': None,
                                                        'pid': None}],
                                transport_factory=fixture.factory)
        try:
            acq.command('connect', {'port': 'FIXTURE', 'confirm_safe_open': True})
            deadline = time.monotonic() + 5
            while acq.snapshot()['manifest'] is None:
                if time.monotonic() > deadline:
                    return False, 'no manifest from the fixture'
                time.sleep(0.01)
            acq.command('start_recording', {})
            run_id = acq.run_id
            deadline = time.monotonic() + seconds + 5
            while not fixture.done or acq.snapshot()['counters']['samples_received'] < fixture.sent_ok:
                if time.monotonic() > deadline:
                    break
                time.sleep(0.02)
            snap = acq.snapshot()
            acq.command('stop_recording', {})
            run = store.get(run_id)
        finally:
            acq.close()
            store.close()
        c = snap['counters']
        raw = (self.base / 'usb-runs' / run_id / 'raw.jsonl').read_text(encoding='utf-8').count('\n')
        ok = (c['samples_received'] == fixture.sent_ok and c['crc_rejects'] == 1 and c['packet_gaps'] == 1
              and c['invalid_frames'] == 0 and run['frame_count'] == raw and raw > 0)
        return ok, (f"sent {fixture.sent_ok} good + 1 bad-CRC line; received {c['samples_received']}, CRC rejects "
                    f"{c['crc_rejects']}, gaps {c['packet_gaps']}, recorded {raw} frames")

    # -- 6. bring-up kit
    def bringup_listen(self):
        fx = fixture_usb.SteppedFixture()
        res = live.listen('FIXTURE', 12.0, expect=['frame_imu', 'axial_adc'], rehearsal=True,
                          transport_factory=fx.factory, clock=fx.clock)
        return res.passed and res.synthetic, f"{len(res.checks)} checks, {res.facts.get('samples')} samples, " \
                                             f"{len(res.failed)} failed"

    def _stage(self, res):
        bad = [f'{c.name}: {c.detail}' for c in res.failed]
        return res.passed, (f'{len(res.checks)} checks, {len(res.warnings)} warnings' if res.passed else '; '.join(bad[:2]))

    def stage_a(self):
        p = bench_session.stage_a_set(self.base / 'stage-a', 60.0 if not self.quick else 20.0)
        return self._stage(stages.stage_a(p, rehearsal=True, min_minutes=0.3))

    def stage_a_stall(self):
        p = bench_session.stage_a_set(self.base / 'stage-a-stall', 25.0, build='stall_synth', stall=True)
        return self._stage(stages.stage_a(p, rehearsal=True, stall=True, min_minutes=0.4))

    def stage_a_cuts(self):
        parent = self.base / 'stage-a-cuts'
        for k in range(3):
            bench_session.stage_a_set(parent, 12.0, session_number=k + 1, clean_close=False, seed=k + 5)
        return self._stage(stages.stage_a(parent, rehearsal=True, power_cuts=2))

    def stage_b(self):
        p = bench_session.write_session(self.base / 'stage-b', 30.0, {'frame_imu': {}}, build='default')
        return self._stage(stages.stage_b(p, rehearsal=True))

    def stage_c(self):
        p = bench_session.write_session(self.base / 'stage-c', 30.0, {'axial_adc': {'push': (12, 15, 60000)},
                                                                      'torque_adc': {'push': (18, 21, -45000)}},
                                        build='default')
        return self._stage(stages.stage_c(p, rehearsal=True))

    def stage_d(self):
        p = bench_session.write_session(self.base / 'stage-d', 30.0, {'drill_imu': {}}, build='default')
        return self._stage(stages.stage_d(p, rehearsal=True))

    def stage_e(self):
        p = bench_session.write_session(self.base / 'stage-e', 30.0, {'power': {}}, build='default',
                                        hall_edges=(10, 11, 12, 13, 14))
        return self._stage(stages.stage_e(p, rehearsal=True, expect_hall=True))

    def flash_plan(self):
        import flash_teensy_logger as flash
        calls = []
        out = io.StringIO()
        rc = flash.main(['--variant', 'synth'], runner=lambda *a, **k: calls.append(a), say=lambda s: out.write(s + '\n'),
                        builder=lambda v: calls.append(('build', v)), input_fn=lambda prompt: calls.append(prompt))
        text = out.getvalue()
        ok = rc == flash.EXIT_REFUSED and not calls and 'REFUSED' in text
        if ok and sys.platform not in flash.SUPPORTED:    # no pinned toolchain here: refused outright
            return ok, 'refused (flashing is set up on Windows and macOS only); nothing compiled, copied or run'
        if (sys.platform == 'darwin' and rc == 2 and not calls
                and not (flash.TOOLS / 'toolchain-receipt.json').is_file()):
            # The firmware tools are optional on a Mac (Setup.command asks); without them there is no plan to show.
            return True, ('firmware tools not set up on this Mac (optional: Setup.command --firmware); '
                          'nothing compiled, copied or run')
        return ok, 'refused without --i-have-the-board; nothing compiled, copied or run' if ok else text[-300:]

    # -- 7. card commands (orbital-cmd/2, firmware 0.4.1) against the fake logger, through the app's connection path
    def card_commands(self):
        from daq_settings import Settings
        from portable_daq import RunStore
        from serial_acquisition import SerialAcquisition
        from tools import daqconfig
        from tools.daqlink.client import CardClient
        from tools.daqlink.download import download_session
        from tools.daqlink.fake_device import FakeLogger
        from tools.daqlink.link import AcquisitionLink
        card = self.base / 'card'
        session = bench_session.write_session(card / 'ODL', 30.0, {'drill_imu': {}}, build='default', session_number=10)
        current = bench_session.write_session(card / 'ODL', 2.0, {}, build='default', session_number=11)
        fake = FakeLogger(card, current_session=current.name, corrupt_every=13)
        store = RunStore(self.base / 'card-runs')
        acq = SerialAcquisition(store, Settings(heartbeat_timeout=3.0),
                                port_provider=lambda: [{'device': 'FAKE', 'description': 'SYNTHETIC', 'vid': None,
                                                        'pid': None}], transport_factory=fake.factory)
        try:
            acq.command('connect', {'port': 'FAKE', 'confirm_safe_open': True})
            deadline = time.monotonic() + 5
            while acq.commands() is None:
                if time.monotonic() > deadline:
                    return False, 'no hello with commands from the fake logger'
                time.sleep(0.01)
            client = CardClient(AcquisitionLink(acq))
            try:
                listing = client.sessions()
                report = download_session(client, session.name, self.base / 'downloads')
                project = json.loads((ROOT / 'projects' / 'microgravity.json').read_text(encoding='utf-8'))
                config = client.put_config(daqconfig.generate(project).encode('ascii'))
            finally:
                client.close()
            snap = acq.snapshot()
        finally:
            acq.close()
            store.close()
        got = Path(report['folder'])
        same = all((got / p.name).read_bytes() == p.read_bytes() for p in session.glob('SEG*.odl'))
        stage = stages.stage_d(got, rehearsal=True)
        current_flag = [s['current'] for s in listing['sessions'] if s['name'] == current.name] == [True]
        ok = (same and stage.passed and current_flag and config['status'] == 'ok' and config['used_at_next_boot']
              and snap['counters']['invalid_frames'] == 0)
        return ok, (f"{len(listing['sessions'])} sessions listed (current marked {current_flag}); downloaded "
                    f"{report['bytes']} B byte-identical {same} with {fake.data_lines} data lines (1 in 13 damaged); "
                    f"stage-d on the download {'PASS' if stage.passed else 'FAIL'}; config {config['status']}")

    # -- 8. motor package on the simulated rig (simulated time, about a second of wall time)
    def motor_package(self):
        from tools.daqlink import motor_proto as mp
        from tools.daqlink.motor_sim import MotorSim, SimRig

        class Run:
            def __init__(self, **rig):
                self.sim, self.t, self.rid = MotorSim(0, rig=SimRig(**rig)), 0, 0

            def cmd(self, op, **args):
                self.rid += 1
                self.sim.advance(self.t)
                return self.sim.handle(mp.parse_motor_request(mp.encode_request(self.rid, op, **args)[:-1]))

            def run(self, seconds, beat=True, until=()):
                for _ in range(int(seconds * 10)):
                    self.t += 100_000
                    if beat:
                        self.cmd('motor_hb')
                    self.sim.advance(self.t)
                    if self.sim.core.state in until:
                        break
                return self.sim.core.state

            def setup(self, **params):
                self.cmd('motor_hb')
                assert self.cmd('motor_arm')['status'] == 'ok'
                self.run(0.4)
                for name, value in params.items():
                    reply = self.cmd('motor_set', name=name, value=value)
                    assert reply['status'] == 'ok', (name, reply)

        held = lambda c: (not c.drill_on and not c.moving and c.feed_enabled)
        results = []
        full = Run(top_um=-4000, surface_um=6000)
        full.setup(home=1, start_um=8000, depth_um=12000, approach_ums=4000, feed_ums=400, retract_ums=4000,
                   dwell_ms=500, spinup_ms=500, force_limit=4000000)
        full.cmd('motor_start')
        seen = []
        for _ in range(900):
            full.run(0.1)
            if not seen or seen[-1] != full.sim.core.state:
                seen.append(full.sim.core.state)
            if full.sim.core.state in ('DONE', 'FAULT', 'STOPPED'):
                break
        ok_full = seen == ['HOMING', 'APPROACH', 'DRILL', 'DWELL', 'RETRACT', 'DONE'] and full.sim.core.pos == 0
        results.append(('sequence ' + '>'.join(seen), ok_full))
        stop = Run()
        stop.setup(home=0, depth_um=6000, feed_ums=300, spinup_ms=200, force_limit=4000000)
        stop.cmd('motor_start')
        stop.run(20, until=('DRILL',))
        stop.run(1.5)
        stop.cmd('motor_stop')
        results.append(('STOP mid-feed', stop.sim.core.state == 'STOPPED' and held(stop.sim.core)))
        limit = Run(bottom_um=2500, surface_um=90000)
        limit.setup()
        limit.cmd('motor_jog', dir='down', um=10000, ums=2000)
        limit.run(10, until=('FAULT',))
        results.append(('limit trip', (limit.sim.core.state, limit.sim.core.reason) == ('FAULT', 'limit_bottom')
                        and held(limit.sim.core)))
        force = Run(surface_um=1500)
        force.setup(home=0, depth_um=8000, feed_ums=800, drill=0, spinup_ms=0, force_limit=300000)
        force.cmd('motor_start')
        force.run(20, until=('FAULT', 'DONE'))
        results.append(('force limit', (force.sim.core.state, force.sim.core.reason) == ('FAULT', 'force')
                        and held(force.sim.core)))
        lost = Run(surface_um=90000)
        lost.setup()
        lost.cmd('motor_jog', dir='down', um=8000, ums=500)
        lost.run(1)
        lost.run(3, beat=False, until=('STOPPED',))
        results.append(('PC loss', (lost.sim.core.state, lost.sim.core.reason) == ('STOPPED', 'pc_lost')
                        and held(lost.sim.core)))
        ok = all(r for _, r in results)
        return ok, '; '.join(f"{name} {'ok' if r else 'FAILED'}" for name, r in results)

    def run(self):
        steps = [('virtual_logger flight session', self.flight), ('logcheck flight session', self.logcheck),
                 ('daqcal dead-weight and six-position', self.calibrate), ('daqcal apply + inertial', self.apply),
                 ('run export into RunStore', self.run_export), ('USB fixture via SerialAcquisition', self.usb_stream),
                 ('bringup listen (fixture)', self.bringup_listen), ('bringup stage-a', self.stage_a),
                 ('bringup stage-a --stall', self.stage_a_stall), ('bringup stage-a --power-cuts 2', self.stage_a_cuts),
                 ('bringup stage-b', self.stage_b), ('bringup stage-c', self.stage_c), ('bringup stage-d', self.stage_d),
                 ('bringup stage-e', self.stage_e), ('flash script plan-only', self.flash_plan),
                 ('card commands (fake logger)', self.card_commands),
                 ('motor package (simulated rig)', self.motor_package)]
        self.say('SYNTHETIC REHEARSAL (no hardware; every dataset is generated and labelled SYNTHETIC)')
        dependent = {'logcheck flight session', 'daqcal apply + inertial', 'run export into RunStore'}
        for name, fn in steps:
            if name in dependent and 'flight' not in self.ctx:
                self.rows.append({'step': name, 'result': 'FAIL', 'detail': 'skipped: flight session missing',
                                  'seconds': 0})
                continue
            if name == 'daqcal apply + inertial' and 'cals' not in self.ctx:
                self.rows.append({'step': name, 'result': 'FAIL', 'detail': 'skipped: calibration missing',
                                  'seconds': 0})
                continue
            self.step(name, fn)
        failed = [r for r in self.rows if r['result'] != 'PASS']
        self.say(f"REHEARSAL: {'PASS' if not failed else 'FAIL'} ({len(self.rows) - len(failed)}/{len(self.rows)} "
                 'steps passed)')
        return not failed


def main(argv=None, say=print):
    ap = argparse.ArgumentParser(description='SYNTHETIC end-to-end rehearsal (no hardware).')
    ap.add_argument('--quick', action='store_true', help='short sessions (used by the unit test)')
    ap.add_argument('--keep', help='keep the generated files in this folder (must not exist yet)')
    ap.add_argument('--json', action='store_true', help='also print the rows as JSON')
    args = ap.parse_args(argv)
    if args.keep:
        base = Path(args.keep)
        base.mkdir(parents=True, exist_ok=False)
        tmp = None
    else:
        tmp = tempfile.mkdtemp(prefix='orbital-rehearsal-')
        base = Path(tmp)
    try:
        r = Rehearsal(base, args.quick, say)
        ok = r.run()
        if args.json:
            say(json.dumps(r.rows, indent=2))
        for tb in r.ctx.get('tracebacks', []):
            say(tb)
    finally:
        if tmp:
            shutil.rmtree(tmp, ignore_errors=True)
    return 0 if ok else 1


if __name__ == '__main__':
    raise SystemExit(main())
