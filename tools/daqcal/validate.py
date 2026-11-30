"""Validate calibration and fixture-geometry files (docs/CALIBRATION.md, "File formats").

Usage (from the project root):
  .venv/Scripts/python.exe -m tools.daqcal.validate FILE.json [FILE.json ...]
Prints each file's kind, status and problems; for geometry files also the null values that
block drilling_force and torque lever-arm conversion. Exit 0 when every file is valid
(TEMPLATE files are valid templates but are never applied), 1 otherwise.
"""
import json
import sys
from pathlib import Path

if __package__ in (None, ''):
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
    __package__ = 'tools.daqcal'

from . import calfile  # noqa: E402


def check_file(path):
    """Return (kind, status, problems, notes)."""
    try:
        doc = json.loads(Path(path).read_text(encoding='utf-8'))
    except (OSError, ValueError) as error:
        return 'unreadable', None, [str(error)], []
    schema = doc.get('schema') if isinstance(doc, dict) else None
    if schema == calfile.CAL_SCHEMA:
        notes = []
        if doc.get('status') == 'TEMPLATE':
            notes.append('TEMPLATE: not a calibration, never applied')
        return 'calibration', doc.get('status'), calfile.validate(doc), notes
    if schema == calfile.GEOMETRY_SCHEMA:
        problems = calfile.validate_geometry(doc)
        notes = []
        if not problems:
            gaps = calfile.missing(doc, calfile.DRILLING_FORCE_REQUIRES)
            if gaps:
                notes.append('drilling_force blocked: null ' + ', '.join(gaps))
            if doc.get('status') != 'MEASURED':
                notes.append(f"status {doc.get('status')}: drilling_force needs status MEASURED")
            if calfile.missing(doc, calfile.TORQUE_LEVER_REQUIRES):
                notes.append('lever_arm_m null: torque loads given as masses need --lever-arm-m')
        return 'geometry', doc.get('status'), problems, notes
    return 'unknown', None, [f'schema must be {calfile.CAL_SCHEMA!r} or {calfile.GEOMETRY_SCHEMA!r}'], []


def main(argv=None):
    paths = sys.argv[1:] if argv is None else argv
    if not paths:
        print('usage: python -m tools.daqcal.validate FILE.json [FILE.json ...]', file=sys.stderr)
        return 2
    ok = True
    for p in paths:
        kind, status, problems, notes = check_file(p)
        state = 'INVALID' if problems else 'valid'
        print(f'{p}: {kind}, status {status}, {state}')
        for x in problems:
            print(f'  problem: {x}')
        for x in notes:
            print(f'  note: {x}')
        ok &= not problems
    return 0 if ok else 1


if __name__ == '__main__':
    raise SystemExit(main())
