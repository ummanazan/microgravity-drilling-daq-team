"""Refresh the SHA-256 hashes in a requirements lock file from PyPI. Standard library only.

There is one lock per operating system, each the full, pinned Python environment that setup installs
into .venv (tools/setup_workspace.py picks the one for this computer):
  requirements-lock.txt         Windows: the server, the desktop window (pywebview with its .NET bridge
                                pythonnet) and the .exe build (pyinstaller)
  requirements-lock-macos.txt   macOS: the server and the desktop window (pywebview with its pyobjc
                                Cocoa/WebKit bridge); no .exe build
Each line is `name==version` followed by one `--hash=sha256:...` per file PyPI publishes for that
exact version that the lock's operating system can use with Python 3.13, so pip installs only files
whose contents match (pip runs with --require-hashes).

To change a version: edit the `name==version` line, run this tool, then run setup (Setup.cmd or
Setup.command) and the doctor. The tool reads only the names and versions already in the file and asks
PyPI's JSON API (https://pypi.org/pypi/<name>/<version>/json) for the file hashes. It downloads no
packages and installs nothing. To add a package, resolve the real dependency set on that operating
system first (for example `pip install --dry-run --report report.json ...` in a throwaway venv).

Usage: python tools/lock_requirements.py [--platform windows|macos] [--check]
  --platform  which lock to refresh (default windows: requirements-lock.txt)
  --check     fetch the hashes and report whether the file is up to date, without writing it
"""
import argparse
import json
import re
import sys
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
LOCKS = {'windows': ROOT / 'requirements-lock.txt', 'macos': ROOT / 'requirements-lock-macos.txt'}
LOCK = LOCKS['windows']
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


def platform_file(filename, platform='windows'):
    """True for files pip may pick on `platform` ('windows' or 'macos') with Python 3.13: the source
    archive, pure-Python wheels, and that system's wheels for Python 3 / CPython 3.13 (Linux wheels and the
    other system's wheels are left out). macOS keeps every macosx wheel (arm64, x86_64 and universal2), so
    the lock works on Apple silicon and Intel Macs."""
    if not filename.endswith('.whl'):
        return True
    parts = filename[:-4].split('-')
    if len(parts) < 5:
        return False
    python, wheel_platform = parts[-3], parts[-1]
    pythons = python.split('.')
    prefix = {'windows': 'win', 'macos': 'macosx'}[platform]
    return (wheel_platform == 'any' or wheel_platform.startswith(prefix)) and any(t in ('py3', 'cp313') for t in pythons)


def windows_file(filename):
    """platform_file() for the Windows lock (requirements-lock.txt)."""
    return platform_file(filename, 'windows')


def macos_file(filename):
    """platform_file() for the macOS lock (requirements-lock-macos.txt)."""
    return platform_file(filename, 'macos')


def fetch_hashes(name, version, fetch=None, platform='windows'):
    """Sorted sha256 digests of the files PyPI lists for name==version that `platform` with Python 3.13 can use."""
    url = f'https://pypi.org/pypi/{name}/{version}/json'
    if fetch is None:
        def fetch(address):
            with urllib.request.urlopen(urllib.request.Request(address, headers=HEADERS), timeout=60) as response:
                return response.read()
    data = json.loads(fetch(url))
    digests = sorted({row['digests']['sha256'] for row in data.get('urls', [])
                      if row.get('digests', {}).get('sha256') and platform_file(row.get('filename', ''), platform)})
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


def main(argv=None, fetch=None, lock=None, say=print):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument('--platform', choices=sorted(LOCKS), default='windows',
                        help='which lock file to refresh (default windows: requirements-lock.txt)')
    parser.add_argument('--check', action='store_true', help='report only, do not write the file')
    args = parser.parse_args(argv)
    lock = Path(lock or LOCKS[args.platform])
    text = lock.read_text(encoding='utf-8')
    pins = parse_lock(text)
    hashes = {(n, v): fetch_hashes(n, v, fetch, args.platform) for n, v in pins}
    new = render(header_lines(text), pins, hashes)
    for name, version in pins:
        say(f'{name}=={version}: {len(hashes[(name, version)])} file hash(es)')
    if new == text:
        say(f'{lock.name}: up to date ({len(pins)} packages)')
        return 0
    if args.check:
        say(f'{lock.name}: hashes differ from PyPI; run without --check to rewrite')
        return 1
    lock.write_text(new, encoding='utf-8', newline='\n')   # LF on every system, like the checked-in files
    say(f'{lock.name}: rewritten ({len(pins)} packages)')
    return 0


if __name__ == '__main__':
    sys.exit(main())
