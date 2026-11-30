"""Command line for the bring-up kit: python -m tools.bringup <stage> ... (see tools/bringup/__init__.py)."""
import argparse
import sys
from pathlib import Path

if __package__ in (None, ''):
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
    __package__ = 'tools.bringup'

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from . import live, report, stages  # noqa: E402

EXPECT = {'stage-b': ['frame_imu'], 'stage-c': ['axial_adc', 'torque_adc'], 'stage-d': ['drill_imu'],
          'stage-e': ['power', 'rpm']}
PUSH_CHANNELS = {'axial': ['axial_counts'], 'torque': ['torque_counts'], 'both': ['axial_counts', 'torque_counts']}
CELL_DEVICES = {'axial': ('axial_adc',), 'torque': ('torque_adc',), 'both': ('axial_adc', 'torque_adc')}


def build_parser():
    ap = argparse.ArgumentParser(prog='python -m tools.bringup',
                                 description='Teensy logger bring-up: one command per stage, PASS or FAIL with the '
                                             'reason and the next step. Never flashes or writes to the board.')
    sub = ap.add_subparsers(dest='stage', required=True)

    def common(p, session=True):
        p.add_argument('--out', help='where to save the JSON result (a folder or a .json file, outside the repo)')
        p.add_argument('--rehearsal', action='store_true',
                       help='accept SYNTHETIC laptop rehearsal data (for practice and tests only)')
        if session:
            p.add_argument('--session', help='session folder copied off the SD card (S#####_xxxxxxxx)')
            p.add_argument('--rate-tolerance', type=float, default=0.02,
                           help='allowed sample-rate error for sensors (default 0.02 = 2%%)')
            p.add_argument('--port', help='also check the live USB stream on this port (read-only)')
            p.add_argument('--seconds', type=float, default=10.0, help='live listening time (default 10)')

    p = sub.add_parser('ports', help='list serial ports and flag the Teensy (never opens a port)')
    common(p, session=False)
    p = sub.add_parser('listen', help='open the port read-only and check the orbital-daq/2 stream')
    common(p, session=False)
    p.add_argument('--port', required=True)
    p.add_argument('--seconds', type=float, default=20.0)
    p.add_argument('--expect', default='', help='comma list of devices that must be present, e.g. frame_imu')
    p = sub.add_parser('stage-a', help='bare Teensy and SD card, SYNTH build: 30 min clean log, stall, power cuts')
    common(p)
    p.add_argument('--stall', action='store_true', help='session from the stall_synth build: expect 250 ms SD stalls')
    p.add_argument('--power-cuts', type=int, help='SESSION is the folder holding all sessions of an N-cut test')
    p.add_argument('--min-minutes', type=float, default=30.0, help='required logging time (default 30)')
    p = sub.add_parser('stage-b', help='frame IMU on Wire')
    common(p)
    p = sub.add_parser('stage-c', help='both load cells (NAU7802 on Wire1 and Wire2), with a push test')
    common(p)
    p.add_argument('--cell', choices=['axial', 'torque', 'both'], default='both')
    p.add_argument('--no-push', action='store_true', help='skip the push-response check')
    p.add_argument('--capacity-n', type=float, help='load-cell rated capacity in N, for a noise estimate in N')
    p.add_argument('--mv-per-v', type=float, default=2.0, help='cell rated output (default nominal 2 mV/V)')
    p = sub.add_parser('stage-d', help='drill IMU on Wire1 (default build), or on SPI with the drill_spi build')
    common(p)
    p = sub.add_parser('stage-e', help='power sensor and RPM/Hall input path (motor OFF)')
    common(p)
    p.add_argument('--expect-hall', action='store_true', help='a magnet was waved past the Hall sensor')
    return ap


def run(args, transport_factory=None, say=print):
    stage = args.stage
    if stage == 'ports':
        return live.ports(), None
    if stage == 'listen':
        expect = [d.strip() for d in args.expect.split(',') if d.strip()]
        return live.listen(args.port, args.seconds, expect, args.rehearsal, transport_factory), None
    if not args.session and not args.port:
        raise ValueError('give --session (a folder copied off the SD card) and/or --port')
    res = None
    if args.session:
        path = Path(args.session)
        if not path.exists():
            raise ValueError(f'session folder not found: {path}')
        if stage == 'stage-a':
            res = stages.stage_a(path, args.rehearsal, args.stall, args.power_cuts, args.min_minutes)
        elif stage == 'stage-b':
            res = stages.stage_b(path, args.rehearsal, args.rate_tolerance)
        elif stage == 'stage-c':
            cells = CELL_DEVICES[args.cell]
            res = stages.stage_c(path, args.rehearsal, args.rate_tolerance, cells, not args.no_push, args.capacity_n,
                                 args.mv_per_v)
        elif stage == 'stage-d':
            res = stages.stage_d(path, args.rehearsal, args.rate_tolerance)
        elif stage == 'stage-e':
            res = stages.stage_e(path, args.rehearsal, args.rate_tolerance, args.expect_hall)
    if args.port:
        if res is None:
            res = report.StageResult(stage, f'{stage} live check', f'port {args.port}')
            res.next_on_pass = stages.STAGE_NEXT.get(stage)
        expect = EXPECT.get(stage, [])
        try:
            session = live.LiveSession(args.port, transport_factory)
        except Exception as error:
            res.fail('Live: open port', f'could not open {args.port}: {error}', 'wrong port or the port is busy',
                     'Close other serial programs and run ports to get the right name.')
            return res, (Path(args.session) if args.session else None)
        cells = []
        if stage == 'stage-c' and not args.no_push:
            cells = PUSH_CHANNELS[args.cell]
        try:
            live.run_live(res, session, stage, args.seconds, expect, args.rehearsal, cells, say)
        finally:
            session.close()
    return res, (Path(args.session) if args.session else None)


def main(argv=None, transport_factory=None):
    ap = build_parser()
    args = ap.parse_args(argv)
    try:
        res, session_dir = run(args, transport_factory)
    except (OSError, ValueError) as error:
        print(f'bringup: error: {error}', file=sys.stderr)
        return 2
    print(res.render())
    try:
        path = report.save(res, args.out, session_dir)
        print(f'Saved: {path}')
    except (OSError, ValueError) as error:
        print(f'bringup: result not saved: {error}', file=sys.stderr)
    return 0 if res.passed else 1


if __name__ == '__main__':
    raise SystemExit(main())
