"""Stage results: a list of checks, each PASS, WARN, FAIL, INFO or SKIP, with a plain-English reason
and the next step. Printed as a short table and saved as a small JSON file outside the repository."""
import json
import time
from datetime import datetime, timezone
from pathlib import Path

from tools.app.paths import resource_root

# Results are never written inside this folder: the repo, or the unpacked bundle of OrbitalDAQ.exe
# (a temporary folder deleted when the app exits).
ROOT = resource_root()
PASS, WARN, FAIL, INFO, SKIP = 'PASS', 'WARN', 'FAIL', 'INFO', 'SKIP'
TOOL_VERSION = 'w5-1'


class Check:
    __slots__ = ('name', 'status', 'detail', 'why', 'next', 'data')

    def __init__(self, name, status, detail, why=None, next_step=None, data=None):
        self.name = name
        self.status = status
        self.detail = detail
        self.why = why
        self.next = next_step
        self.data = data

    def to_dict(self):
        out = {'name': self.name, 'status': self.status, 'detail': self.detail}
        if self.why:
            out['why'] = self.why
        if self.next:
            out['next'] = self.next
        if self.data is not None:
            out['data'] = self.data
        return out


class StageResult:
    def __init__(self, stage, title, target=None):
        self.stage = stage
        self.title = title
        self.target = target
        self.checks = []
        self.synthetic = False
        self.rehearsal = False
        self.notes = []
        self.next_on_pass = None
        self.facts = {}
        self.started = time.time()

    def add(self, name, status, detail, why=None, next_step=None, data=None):
        check = Check(name, status, detail, why, next_step, data)
        self.checks.append(check)
        return check

    def ok(self, name, detail, data=None):
        return self.add(name, PASS, detail, data=data)

    def fail(self, name, detail, why, next_step, data=None):
        return self.add(name, FAIL, detail, why, next_step, data)

    def warn(self, name, detail, why=None, next_step=None, data=None):
        return self.add(name, WARN, detail, why, next_step, data)

    def info(self, name, detail, data=None):
        return self.add(name, INFO, detail, data=data)

    @property
    def failed(self):
        return [c for c in self.checks if c.status == FAIL]

    @property
    def warnings(self):
        return [c for c in self.checks if c.status == WARN]

    @property
    def passed(self):
        return not self.failed

    def next_step(self):
        if self.failed:
            return self.failed[0].next or 'Fix the first FAIL above, then run this stage again.'
        return self.next_on_pass or 'Stage passed.'

    def to_dict(self):
        return {
            'tool': 'tools/bringup', 'tool_version': TOOL_VERSION, 'stage': self.stage, 'title': self.title,
            'target': self.target, 'created_utc': datetime.now(timezone.utc).isoformat(timespec='seconds'),
            'result': 'PASS' if self.passed else 'FAIL', 'synthetic': self.synthetic, 'rehearsal': self.rehearsal,
            'label': 'SYNTHETIC REHEARSAL: not hardware evidence' if (self.synthetic or self.rehearsal) else None,
            'failed': len(self.failed), 'warnings': len(self.warnings), 'next_step': self.next_step(),
            'notes': self.notes, 'facts': self.facts, 'checks': [c.to_dict() for c in self.checks],
        }

    def render(self):
        lines = [f'{self.stage.upper()}: {self.title}' + (f'  ({self.target})' if self.target else '')]
        if self.synthetic or self.rehearsal:
            lines.append('  *** SYNTHETIC REHEARSAL: this data was not measured by hardware ***')
        width = max([len(c.name) for c in self.checks] + [10])
        for c in self.checks:
            lines.append(f'  {c.status:<4}  {c.name:<{width}}  {c.detail}')
            if c.status in (FAIL, WARN):
                if c.why:
                    lines.append(f'  {"":<4}  {"":<{width}}  Probably: {c.why}')
                if c.next:
                    lines.append(f'  {"":<4}  {"":<{width}}  Next: {c.next}')
        for note in self.notes:
            lines.append(f'  Note: {note}')
        verdict = 'PASS' if self.passed else 'FAIL'
        lines.append(f'RESULT: {verdict} ({len(self.failed)} failed, {len(self.warnings)} warnings)')
        lines.append(f'NEXT STEP: {self.next_step()}')
        return '\n'.join(lines)


def _inside_repo(path):
    try:
        Path(path).resolve().relative_to(ROOT.resolve())
        return True
    except ValueError:
        return False


def default_result_dir(session_dir=None):
    """Session stages save next to the session (in a bringup folder); others under the home folder."""
    if session_dir is not None:
        candidate = Path(session_dir) / 'bringup'
        if not _inside_repo(candidate):
            return candidate
    return Path.home() / 'OrbitalDAQ-bringup'


def save(result, out=None, session_dir=None):
    """Write the JSON result. out may be a .json file path or a folder. Never writes inside the repo."""
    stamp = datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%SZ')
    name = f'{result.stage}_{stamp}.json'
    if out:
        out = Path(out)
        path = out if out.suffix.lower() == '.json' else out / name
    else:
        path = default_result_dir(session_dir) / name
    if _inside_repo(path):
        raise ValueError(f'refusing to write results inside the repository ({path}); pass --out with a folder '
                         'outside it')
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(result.to_dict(), indent=2, default=str), encoding='utf-8')
    return path
