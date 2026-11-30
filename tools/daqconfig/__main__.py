"""Command line for DAQCONFIG.TXT (run from the repo folder with the project Python).

  .venv\\Scripts\\python.exe -m tools.daqconfig check F:\\DAQCONFIG.TXT [--build default|drill_spi|synth]
      Check a file exactly as the logger will at power-up and print the layout it would use.
  .venv\\Scripts\\python.exe -m tools.daqconfig generate microgravity [--out F:\\DAQCONFIG.TXT]
      Write the file for a project (projects/<id>.json, device_config block). Without --out it prints.
  .venv\\Scripts\\python.exe -m tools.daqconfig load microgravity
      Bus-load estimate of a project's layout (nominal and conservative).
  .venv\\Scripts\\python.exe -m tools.daqconfig vectors-header
      Regenerate firmware/orbital_daq_logger/daqconfig_vectors.h from tools/daqconfig/vectors.json.
"""
import argparse
import json
import sys
from pathlib import Path

from . import firmware_vectors, model

ROOT = Path(__file__).resolve().parents[2]


def _project(pid):
    path = ROOT / 'projects' / f'{pid}.json'
    if not path.is_file():
        raise SystemExit(f'no project file {path}')
    return json.loads(path.read_text(encoding='utf-8'))


def _describe(roles):
    for r, name in enumerate(model.ROLES):
        bus, address, rate = roles[r][:3]
        where = model.BUSES[bus] + ((' at 0x%02X' % address) if address else '')
        print(f'  {name:<11} {where:<16} ' + (f'{rate} Hz' if bus != model.NONE else 'switched off'))


def main(argv=None):
    parser = argparse.ArgumentParser(prog='python -m tools.daqconfig', description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest='command', required=True)
    p = sub.add_parser('check')
    p.add_argument('file')
    p.add_argument('--build', default='default', choices=model.BUILDS)
    p = sub.add_parser('generate')
    p.add_argument('project')
    p.add_argument('--out')
    p = sub.add_parser('load')
    p.add_argument('project')
    sub.add_parser('vectors-header')
    args = parser.parse_args(argv)

    if args.command == 'check':
        path = Path(args.file)
        state = 'PRESENT' if path.is_file() else 'NO_FILE'
        data = path.read_bytes()[:model.MAX_FILE_BYTES + 1] if state == 'PRESENT' else b''
        result = model.evaluate(state, data, args.build)
        print(f"{path}: {'used' if result['from_file'] else 'NOT used'} by the {args.build} build")
        if not result['from_file']:
            print('  reason: ' + result['reason_text'])
        for line in model.problem_lines(result['problems']):
            print('  problem: ' + line)
        if result['problem_count'] > len(result['problems']):
            print(f"  ... and {result['problem_count'] - len(result['problems'])} more problems")
        print('Layout the logger would use:')
        _describe(result['roles'])
        print('Estimated bus load (conservative): ' + ', '.join(
            f'{model.BUSES[b]} {t / 10:.1f}%' for b, t in enumerate(result['load_tenths'])))
        return 0 if result['from_file'] else 1
    if args.command == 'generate':
        text = model.generate(_project(args.project))
        if args.out:
            Path(args.out).write_text(text, encoding='ascii', newline='\n')
            print(f'wrote {args.out} ({len(text)} bytes). Copy it to the root of the microSD card.')
        else:
            sys.stdout.write(text)
        return 0
    if args.command == 'load':
        roles = model.from_project(_project(args.project))
        _describe(roles)
        for b in (model.WIRE0, model.WIRE1, model.WIRE2):
            nominal = model.load_tenths(model.bus_load_ns(roles, b, 2500, 0))
            conservative = model.load_tenths(model.bus_load_ns(roles, b))
            print(f'  {model.BUSES[b]}: {nominal / 10:.1f}% nominal, {conservative / 10:.1f}% conservative (limit 70%)')
        return 0
    path = firmware_vectors.write_header()
    print(f'wrote {path}')
    return 0


if __name__ == '__main__':
    sys.exit(main())
