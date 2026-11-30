"""Refresh the SHA-256 hashes in requirements-lock.txt from PyPI. Standard library only.

requirements-lock.txt is the full, pinned Python environment that Setup.cmd installs into .venv
(the server, the desktop window and the .exe build). Each line is `name==version` followed by one
`--hash=sha256:...` per file PyPI publishes for that exact version, so pip installs only files
whose contents match (pip runs with --require-hashes).

To change a version: edit the `name==version` line, run this tool, then run Setup.cmd and
`python -m tools.doctor`. The tool reads only the names and versions already in the file and asks
PyPI's JSON API (https://pypi.org/pypi/<name>/<version>/json) for the file hashes. It downloads no
packages and installs nothing.

Usage: python tools/lock_requirements.py [--check]
  --check   fetch the hashes and report whether the file is up to date, without writing it
"""
import argparse
import json
import re
import sys
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
LOCK = ROOT / 'requirements-lock.txt'
PIN_RE = re.compile(r'^([A-Za-z0-9][A-Za-z0-9._-]*)==([^\s;\\]+)')
HEADERS = {'User-Agent': 'OrbitalDAQ-lock-refresh'}


def parse_lock(text):
    """[(name, version)] in file order, from lines that start with name==version."""
    pins = []
    for line in text.splitlines():
        match = PIN_RE.match(line.strip())
        if match:
            pins.append((match.group(1), match.group(2)))
    return pins


def header_lines(text):
    """The comment block at the top of the file (kept as is when the file is rewritten)."""
    lines = []
    for line in text.splitlines():
        if line.startswith('#') or not line.strip():
            lines.append(line)
        else:
            break
    while lines and not lines[-1].strip():
        lines.pop()
    return lines


def windows_file(filename):
    """True for files pip may pick on Windows with Python 3.13: the source archive, pure-Python wheels and
    Windows wheels for Python 3 / CPython 3.13 (the app is Windows-only, so Linux and macOS wheels are left out)."""
    if not filename.endswith('.whl'):
        return True
    parts = filename[:-4].split('-')
    if len(parts) < 5:
        return False
    python, platform = parts[-3], parts[-1]
    pythons = python.split('.')
    return (platform == 'any' or platform.startswith('win')) and any(t in ('py3', 'cp313') for t in pythons)


def fetch_hashes(name, version, fetch=None):
    """Sorted sha256 digests of the files PyPI lists for name==version that Windows/Python 3.13 can use."""
    url = f'https://pypi.org/pypi/{name}/{version}/json'
    if fetch is None:
        def fetch(address):
            with urllib.request.urlopen(urllib.request.Request(address, headers=HEADERS), timeout=60) as response:
                return response.read()
    data = json.loads(fetch(url))
    digests = sorted({row['digests']['sha256'] for row in data.get('urls', [])
                      if row.get('digests', {}).get('sha256') and windows_file(row.get('filename', ''))})
    if not digests:
        raise ValueError(f'PyPI lists no files for {name}=={version}')
    return digests


def render(header, pins, hashes):
    out = list(header) + ['']
    for name, version in pins:
        digests = hashes[(name, version)]
        out.append(f'{name}=={version} \\')
        out.extend(f'    --hash=sha256:{d}' + (' \\' if i < len(digests) - 1 else '') for i, d in enumerate(digests))
    return '\n'.join(out) + '\n'


def main(argv=None, fetch=None, lock=LOCK, say=print):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument('--check', action='store_true', help='report only, do not write the file')
    args = parser.parse_args(argv)
    text = lock.read_text(encoding='utf-8')
    pins = parse_lock(text)
    hashes = {(n, v): fetch_hashes(n, v, fetch) for n, v in pins}
    new = render(header_lines(text), pins, hashes)
    for name, version in pins:
        say(f'{name}=={version}: {len(hashes[(name, version)])} file hash(es)')
    if new == text:
        say(f'{lock.name}: up to date ({len(pins)} packages)')
        return 0
    if args.check:
        say(f'{lock.name}: hashes differ from PyPI; run without --check to rewrite')
        return 1
    lock.write_text(new, encoding='utf-8')
    say(f'{lock.name}: rewritten ({len(pins)} packages)')
    return 0


if __name__ == '__main__':
    sys.exit(main())
