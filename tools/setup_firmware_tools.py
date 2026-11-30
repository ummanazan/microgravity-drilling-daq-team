"""Project-local Arduino CLI and Teensy core, pinned to the versions the flashed firmware was built with.

Never installs drivers, never flashes, never opens a serial port, never changes global settings.
Everything lives in .tools/arduino inside the repo (ignored by Git), including arduino-cli's own
temporary files (.tools/arduino/tmp).

Pinned versions (docs/firmware-logger-build.json records the logger build with exactly these):
  arduino-cli  1.5.1   (Windows 64-bit zip, SHA-256 checked before the executable is used)
  Teensy core  1.62.0  (teensy:avr from PJRC's package index; arduino-cli checks every archive's
                        checksum from that index and reuses archives already in
                        .tools/arduino/downloads instead of downloading them again)

What it downloads on a first run: the arduino-cli zip (about 18 MB) and the Teensy core with its
compiler and tools (about 85 MB, about 1 GB once unpacked), plus the small package index files.
A second run with everything in place does nothing and needs no network.

Guards kept from the first version: an archive or executable whose hash differs is refused, an
existing executable or config that differs is never silently replaced, and the core is installed
with --skip-post-install so no driver or post-install script runs.

Usage: python tools/setup_firmware_tools.py [--cache-only] [--check]
  --cache-only  refuse to let arduino-cli download any Teensy archive that is not already in
                .tools/arduino/downloads (index files are still fetched)
  --check       only report whether the pinned toolchain is in place (exit 0 if it is)
Standard library only, so it runs with any Python 3.
"""
import argparse
import hashlib
import json
import os
import subprocess
import sys
import urllib.request
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
TOOLS = ROOT / '.tools' / 'arduino'

CLI_VERSION = '1.5.1'
CLI_TAG = 'v' + CLI_VERSION
CLI_ASSET = f'arduino-cli_{CLI_VERSION}_Windows_64bit.zip'
CLI_URL = f'https://github.com/arduino/arduino-cli/releases/download/{CLI_TAG}/{CLI_ASSET}'
CLI_RELEASE_PAGE = f'https://github.com/arduino/arduino-cli/releases/tag/{CLI_TAG}'
# From the release's official checksums file when the toolchain was first set up (2026-11-08).
CLI_ARCHIVE_SHA256 = 'fabe42e0eb04d00e776a66178299ff95a46c623dbc260f997e58fd514853dd40'
CLI_EXE_SHA256 = '1017de89179c3167e6b8a38ca6cc4091fa69a3cf97aafa7810f01423003f5571'
TEENSY_CORE = '1.62.0'
TEENSY_INDEX_URL = 'https://www.pjrc.com/teensy/package_teensy_index.json'
HEADERS = {'User-Agent': 'OrbitalDAQ-project-local-build'}
# Longest project folder path (characters) with which the Teensy compiler still finds its headers. The
# MinGW gcc of teensy-compile 15.2.1 is not long-path aware, so every path it opens must stay within 259
# characters, and it opens headers through its own unnormalized prefix, for example
# <repo>\.tools\arduino\data\packages\teensy\tools\teensy-compile\15.2.1\arm\bin\..\lib\gcc\arm-none-eabi\
# 15.2.1\..\..\..\..\arm-none-eabi\include\c++\15.2.1\arm-none-eabi\thumb\v7e-m+dp\hard\bits\c++allocator.h
# That tail is 203 characters (measured 2026-11-27 with gcc -M -fno-canonical-system-headers over all 157
# compiles of the logger), so the folder may be at most 259 - 203 = 56 characters. A 118-character clone
# failed with "type_traits: No such file or directory"; the 54-character folder on the main PC compiles.
MAX_ROOT_CHARS = 56


def root_path_ok(root=ROOT):
    """True when the project folder path is short enough for the Teensy compiler (MAX_ROOT_CHARS)."""
    return len(str(root)) <= MAX_ROOT_CHARS


class SetupError(RuntimeError):
    """A guard refused to continue; the message says why and what to do."""


def sha256(path):
    digest = hashlib.sha256()
    with Path(path).open('rb') as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b''):
            digest.update(chunk)
    return digest.hexdigest()


def layout(tools=TOOLS):
    """Every path the toolchain uses, all inside `tools`."""
    tools = Path(tools)
    return {
        'tools': tools, 'archive': tools / CLI_ASSET, 'cli_dir': tools / 'cli', 'exe': tools / 'cli' / 'arduino-cli.exe',
        'config': tools / 'arduino-cli.yaml', 'receipt': tools / 'toolchain-receipt.json', 'tmp': tools / 'tmp',
        'data': tools / 'data', 'downloads': tools / 'downloads', 'user': tools / 'user',
        'build_cache': tools / 'build-cache',
        'platform': tools / 'data' / 'packages' / 'teensy' / 'hardware' / 'avr' / TEENSY_CORE,
    }


def settings_for(tools=TOOLS):
    """The arduino-cli config (written as JSON, which is valid YAML), same shape as the first version."""
    paths = layout(tools)
    directories = {key: str(paths[key]) for key in ('data', 'downloads', 'user')}
    return {'board_manager': {'additional_urls': [TEENSY_INDEX_URL]},
            'directories': directories, 'build_cache': {'path': str(paths['build_cache'])}}


def arduino_env(tools=TOOLS, base=None):
    """Environment for arduino-cli: its directories and its temporary files stay inside `tools`."""
    paths = layout(tools)
    paths['tmp'].mkdir(parents=True, exist_ok=True)
    env = dict(os.environ if base is None else base)
    env.update({'TMPDIR': str(paths['tmp']), 'TEMP': str(paths['tmp']), 'TMP': str(paths['tmp']),
                'ARDUINO_DIRECTORIES_DATA': str(paths['data']), 'ARDUINO_DIRECTORIES_DOWNLOADS': str(paths['downloads']),
                'ARDUINO_DIRECTORIES_USER': str(paths['user']), 'ARDUINO_BUILD_CACHE_PATH': str(paths['build_cache'])})
    return env


def receipt_for(tools=TOOLS):
    paths = layout(tools)
    settings = settings_for(tools)
    return {'cli_tag': CLI_TAG, 'cli_asset': CLI_ASSET, 'cli_archive_sha256': CLI_ARCHIVE_SHA256,
            'cli_executable_sha256': CLI_EXE_SHA256, 'teensy_core_version': TEENSY_CORE,
            'config': str(paths['config']), 'directories': settings['directories'],
            'source_cli_release': CLI_RELEASE_PAGE, 'source_teensy_index': TEENSY_INDEX_URL,
            'drivers_installed': False, 'post_install_scripts_skipped': True,
            'firmware_flashed': False, 'global_configuration_changed': False}


def status(tools=TOOLS):
    """What is in place, without running anything: {'cli', 'config', 'core', 'receipt'} -> bool, plus 'ready'."""
    paths = layout(tools)
    state = {
        'cli': paths['exe'].is_file() and sha256(paths['exe']) == CLI_EXE_SHA256,
        'config': _read_json(paths['config']) == settings_for(tools),
        'core': (paths['platform'] / 'platform.txt').is_file(),
        'receipt': _read_json(paths['receipt']) == receipt_for(tools),
    }
    state['ready'] = all(state.values())
    return state


def _read_json(path):
    try:
        return json.loads(Path(path).read_text(encoding='utf-8'))
    except (OSError, ValueError):
        return None


def _fetch_to(url, target):
    """Download url to target (via a .part file, so a broken download never looks complete)."""
    part = target.with_name(target.name + '.part')
    request = urllib.request.Request(url, headers=HEADERS)
    with urllib.request.urlopen(request, timeout=90) as response, part.open('wb') as out:
        while chunk := response.read(1024 * 1024):
            out.write(chunk)
    os.replace(part, target)


def ensure_cli(tools=TOOLS, fetch_to=_fetch_to, say=print):
    """arduino-cli.exe 1.5.1 in .tools/arduino/cli. Returns True if anything changed."""
    paths = layout(tools)
    paths['tools'].mkdir(parents=True, exist_ok=True)
    if paths['exe'].is_file():
        if sha256(paths['exe']) != CLI_EXE_SHA256:
            raise SetupError(f"{paths['exe']} is not arduino-cli {CLI_VERSION} (hash differs); no silent replacement. "
                             'Move it away yourself if you want this script to put the pinned one there.')
        say(f'arduino-cli {CLI_VERSION}: already in place')
        return False
    archive = paths['archive']
    if not archive.is_file():
        say(f'arduino-cli {CLI_VERSION}: downloading {CLI_URL} (about 18 MB)')
        fetch_to(CLI_URL, archive)
    if sha256(archive) != CLI_ARCHIVE_SHA256:
        raise SetupError(f'{archive} does not match the pinned SHA-256 {CLI_ARCHIVE_SHA256}; refusing to use it. '
                         'Delete that file and run again to download a fresh copy.')
    with zipfile.ZipFile(archive) as bundle:
        member = next(n for n in bundle.namelist() if Path(n).name == 'arduino-cli.exe')
        data = bundle.read(member)
    if hashlib.sha256(data).hexdigest() != CLI_EXE_SHA256:
        raise SetupError('arduino-cli.exe inside the verified zip has an unexpected hash; refusing to use it')
    paths['cli_dir'].mkdir(parents=True, exist_ok=True)
    paths['exe'].write_bytes(data)
    say(f'arduino-cli {CLI_VERSION}: unpacked to {paths["exe"]}')
    return True


def ensure_config(tools=TOOLS, say=print):
    """Write .tools/arduino/arduino-cli.yaml, or check the existing one. Returns True if it was written."""
    paths = layout(tools)
    settings = settings_for(tools)
    for key in ('data', 'downloads', 'user'):
        paths[key].mkdir(parents=True, exist_ok=True)
    if paths['config'].exists():
        existing = _read_json(paths['config'])
        if existing != settings:
            raise SetupError(f"{paths['config']} differs from the expected project config (it may point at the folder "
                             'this project was copied from); no silent replacement. Delete that one file and run again.')
        say('arduino-cli config: already in place')
        return False
    paths['config'].write_text(json.dumps(settings, indent=2), encoding='utf-8')
    say(f"arduino-cli config: written to {paths['config']}")
    return True


def platform_archives(index, version=TEENSY_CORE, host=('x86_64-mingw32', 'i686-mingw32')):
    """[(archiveFileName, size, checksum)] for the Teensy platform `version` and its Windows tools
    (the first host in `host` that a tool offers, as arduino-cli picks on 64-bit Windows), from PJRC's
    package index (dict). Raises SetupError if the index does not list that version."""
    package = next((p for p in index.get('packages', []) if p.get('name') == 'teensy'), None)
    if package is None:
        raise SetupError('the PJRC index has no teensy package')
    platform = next((p for p in package.get('platforms', [])
                     if p.get('architecture') == 'avr' and p.get('version') == version), None)
    if platform is None:
        raise SetupError(f'the PJRC index does not list Teensy core {version}')
    archives = [(platform['archiveFileName'], int(platform['size']), platform['checksum'])]
    tools = {(t['name'], t['version']): t for t in package.get('tools', [])}
    deps = [d for key in ('toolsDependencies', 'discoveryDependencies', 'monitorDependencies')
            for d in platform.get(key, [])]
    for dep in deps:
        if dep.get('packager', 'teensy') != 'teensy' or 'version' not in dep:
            continue
        tool = tools.get((dep['name'], dep['version']))
        if tool is None:
            raise SetupError(f"the PJRC index lists no tool {dep['name']} {dep['version']}")
        systems = {s.get('host'): s for s in tool.get('systems', [])}
        system = next((systems[h] for h in host if h in systems), None)
        if system is None:
            raise SetupError(f"tool {dep['name']} {dep['version']} has no Windows build in the PJRC index")
        archives.append((system['archiveFileName'], int(system['size']), system['checksum']))
    return archives


def missing_archives(archives, downloads):
    """Archives (from platform_archives) not present in downloads/packages with the right size and checksum."""
    missing = []
    for name, size, checksum in archives:
        path = Path(downloads) / 'packages' / name
        algorithm, _, expected = checksum.partition(':')
        ok = path.is_file() and path.stat().st_size == size
        if ok and algorithm.upper().replace('-', '') == 'SHA256':
            ok = sha256(path) == expected.lower()
        if not ok:
            missing.append(name)
    return missing


def ensure_core(tools=TOOLS, run=subprocess.run, cache_only=False, say=print):
    """Teensy core 1.62.0 installed with --skip-post-install. Returns True if it was installed now."""
    paths = layout(tools)
    if (paths['platform'] / 'platform.txt').is_file():
        say(f'Teensy core {TEENSY_CORE}: already installed')
        return False
    env = arduino_env(tools)
    base = [str(paths['exe']), '--config-file', str(paths['config'])]

    def cli(args, capture=False):
        say('Running: arduino-cli ' + ' '.join(args))
        result = run(base + args, env=env, text=True, capture_output=capture, timeout=1800)
        if result.returncode:
            detail = ((result.stdout or '') + (result.stderr or '')).strip() if capture else ''
            raise SetupError(f"arduino-cli {' '.join(args)} failed (exit {result.returncode}) {detail}".strip())
        return result.stdout if capture else ''

    version = cli(['version'], capture=True)
    if CLI_VERSION not in version:
        raise SetupError(f'arduino-cli reports {version.strip()!r}, expected {CLI_VERSION}')
    if '--skip-post-install' not in cli(['core', 'install', '--help'], capture=True):
        raise SetupError('this arduino-cli cannot skip driver/post-install scripts; refusing to install the core')
    cli(['core', 'update-index'])
    index = _read_json(paths['data'] / 'package_teensy_index.json')
    if index is None:
        raise SetupError('arduino-cli did not save the PJRC package index (package_teensy_index.json)')
    archives = platform_archives(index)
    missing = missing_archives(archives, paths['downloads'])
    total = sum(size for name, size, _ in archives if name in missing)
    if missing and cache_only:
        raise SetupError(f'--cache-only: {len(missing)} Teensy archive(s) are not in {paths["downloads"]}: '
                         + ', '.join(missing))
    if missing:
        say(f'Teensy core {TEENSY_CORE}: downloading {len(missing)} archive(s), about {total / 1e6:.0f} MB')
    else:
        say(f'Teensy core {TEENSY_CORE}: all {len(archives)} archives already downloaded (checksums match)')
    cli(['core', 'install', '--skip-post-install', f'teensy:avr@{TEENSY_CORE}'])
    if not (paths['platform'] / 'platform.txt').is_file():
        raise SetupError(f'Teensy core {TEENSY_CORE} is still missing after the install')
    cli(['core', 'list'])
    return True


def ensure_receipt(tools=TOOLS, say=print):
    paths = layout(tools)
    receipt = receipt_for(tools)
    if _read_json(paths['receipt']) == receipt:
        return False
    paths['receipt'].write_text(json.dumps(receipt, indent=2), encoding='utf-8')
    say(f"receipt: {paths['receipt']}")
    return True


def setup(tools=TOOLS, cache_only=False, run=subprocess.run, fetch_to=_fetch_to, say=print):
    """Bring the pinned toolchain into place. Returns True if anything changed."""
    if status(tools)['ready']:
        say(f'Firmware tools: arduino-cli {CLI_VERSION} and Teensy core {TEENSY_CORE} already set up; nothing to do')
        return False
    root = Path(tools).parent.parent
    if not root_path_ok(root):
        raise SetupError(f'the project folder path is {len(str(root))} characters ({root}); the Teensy compiler cannot '
                         f'read its own header files when it is longer than {MAX_ROOT_CHARS} (Windows path limit). '
                         'Clone the project into a shorter folder, for example C:\\dev\\microgravity-drilling-daq, and '
                         'run Setup.cmd there, or move this folder there and run Setup.cmd --recreate-venv --firmware '
                         '(a .venv cannot be moved). Nothing was downloaded.')
    changed = ensure_cli(tools, fetch_to, say)
    changed |= ensure_config(tools, say)
    changed |= ensure_core(tools, run, cache_only, say)
    changed |= ensure_receipt(tools, say)
    say(f'Firmware tools: arduino-cli {CLI_VERSION} and Teensy core {TEENSY_CORE} ready in {layout(tools)["tools"]}')
    return changed


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument('--cache-only', action='store_true',
                        help='refuse to download Teensy archives that are not already in .tools/arduino/downloads')
    parser.add_argument('--check', action='store_true', help='only report whether the toolchain is in place')
    args = parser.parse_args(argv)
    if args.check:
        state = status()
        print(json.dumps(state, indent=2))
        return 0 if state['ready'] else 1
    try:
        setup(cache_only=args.cache_only)
    except SetupError as error:
        print(f'Firmware tools: STOPPED: {error}', file=sys.stderr)
        return 1
    return 0


if __name__ == '__main__':
    sys.exit(main())
