"""Project-local Arduino CLI and Teensy core, pinned to the versions the flashed firmware was built with.

Never installs drivers, never flashes, never opens a serial port, never changes global settings.
Everything lives in .tools/arduino inside the repo (ignored by Git), including arduino-cli's own
temporary files (.tools/arduino/tmp).

Pinned versions (docs/firmware-logger-build.json records the logger build with exactly these):
  arduino-cli  1.5.1   (official release archive for this system, SHA-256 checked before the
                        executable is used: the Windows 64-bit zip, or on macOS the ARM64 tar.gz on
                        Apple silicon and the 64bit (Intel) tar.gz on an Intel Mac)
  Teensy core  1.62.0  (teensy:avr from PJRC's package index; arduino-cli checks every archive's
                        checksum from that index and reuses archives already in
                        .tools/arduino/downloads instead of downloading them again)

Systems: Windows 64-bit and macOS (Apple silicon or Intel), same versions everywhere; only the host
builds differ. PJRC's index lists native arm64-apple-darwin and x86_64-apple-darwin builds of
teensy-compile 15.2.1, and one archive (teensy-tools-1.62.0-macos.tar.zst) for both Mac hosts of
teensy-tools 1.62.0. Linux is not set up.

What it downloads on a first run: the arduino-cli archive (about 17 to 19 MB) and the Teensy core with
its compiler and tools (about 80 MB, about 1 GB once unpacked), plus the small package index files.
A second run with everything in place does nothing and needs no network.

macOS notes: the executable bit is set on arduino-cli when it is unpacked (arduino-cli keeps the file
modes of the Teensy archives itself). Nothing here sets the com.apple.quarantine attribute (browsers
and similar apps do; Python's downloads and arduino-cli's do not), so Gatekeeper does not stop these
tools. If the attribute is found anyway (for example on a .tools folder copied out of a browser
download), setup stops and prints the one command that removes it, for you to run. After the core
install it reports which CPU architectures the Teensy loader tools contain (an Apple-silicon Mac runs
x86_64-only tools through Rosetta 2).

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
import platform as _platform
import ssl
import subprocess
import sys
import tarfile
import urllib.request
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
TOOLS = ROOT / '.tools' / 'arduino'

CLI_VERSION = '1.5.1'
CLI_TAG = 'v' + CLI_VERSION
CLI_DOWNLOAD = f'https://github.com/arduino/arduino-cli/releases/download/{CLI_TAG}/'
# Windows 64-bit. These stay module constants (the Windows receipt and the tests use them). From the
# release's official checksums file when the toolchain was first set up (2026-11-08).
CLI_ASSET = f'arduino-cli_{CLI_VERSION}_Windows_64bit.zip'
CLI_URL = CLI_DOWNLOAD + CLI_ASSET
CLI_RELEASE_PAGE = f'https://github.com/arduino/arduino-cli/releases/tag/{CLI_TAG}'
CLI_ARCHIVE_SHA256 = 'fabe42e0eb04d00e776a66178299ff95a46c623dbc260f997e58fd514853dd40'
CLI_EXE_SHA256 = '1017de89179c3167e6b8a38ca6cc4091fa69a3cf97aafa7810f01423003f5571'
# macOS. Archive SHA-256 from the release's official checksums file (1.5.1-checksums.txt), read 2026-12-01
# and identical to the asset digests in GitHub's release API (sizes 17370016 and 19355892 bytes). The
# executable inside has no separate constant: its expected hash is the hash of that member of the verified
# archive, which stays in .tools/arduino, so it is exactly as pinned as the archive.
MAC_CLI_BUILDS = {
    'macos-arm64': {'asset': f'arduino-cli_{CLI_VERSION}_macOS_ARM64.tar.gz',
                    'archive_sha256': 'cb952e8c1621c95ef5f1d17831c945e3d0ec5973f89c557a7ec8feb9c4f7d4c9',
                    'teensy_hosts': ('arm64-apple-darwin', 'x86_64-apple-darwin'), 'mb': 17},
    'macos-x64': {'asset': f'arduino-cli_{CLI_VERSION}_macOS_64bit.tar.gz',
                  'archive_sha256': 'c982e940027996bea9901050e95fae99c59c1dcfee54beedecaf28141e7bf2e7',
                  'teensy_hosts': ('x86_64-apple-darwin',), 'mb': 19},
}
WINDOWS_TEENSY_HOSTS = ('x86_64-mingw32', 'i686-mingw32')
QUARANTINE = 'com.apple.quarantine'
TEENSY_CORE = '1.62.0'
TEENSY_INDEX_URL = 'https://www.pjrc.com/teensy/package_teensy_index.json'
HEADERS = {'User-Agent': 'OrbitalDAQ-project-local-build'}
MAC_CERT_FILE = '/etc/ssl/cert.pem'   # the certificate bundle macOS ships (used only after a certificate failure)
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
    """True when the project folder path is short enough for the Teensy compiler (MAX_ROOT_CHARS).
    The limit is a Windows one: callers apply it only where path_limit_applies()."""
    return len(str(root)) <= MAX_ROOT_CHARS


class SetupError(RuntimeError):
    """A guard refused to continue; the message says why and what to do. `fix`, when given, is the one thing
    to do about it (printed on a `fix:` line under the FAIL line)."""

    def __init__(self, message, fix=None):
        super().__init__(message)
        self.fix = fix


def host_key(platform=None, machine=None):
    """'windows-x64', 'macos-arm64' or 'macos-x64' for this system (or the one named); None where no
    toolchain is pinned (Linux). Apple silicon reports arm64; a Python running under Rosetta reports
    x86_64 and gets the Intel build, which runs there too."""
    platform = sys.platform if platform is None else platform
    if platform == 'win32':
        return 'windows-x64'
    if platform == 'darwin':
        machine = (machine or _platform.machine() or '').lower()
        return 'macos-arm64' if machine in ('arm64', 'aarch64') else 'macos-x64'
    return None


HOST = host_key()


def is_mac(host=None):
    return str(host or HOST or '').startswith('macos')


def path_limit_applies(host=None):
    """The MAX_ROOT_CHARS folder limit comes from the Windows compiler (MinGW gcc, not long-path aware)."""
    return (host or HOST) == 'windows-x64'


def cli_build(host=None):
    """The pinned arduino-cli archive for `host` (default: this system): {host, asset, url, archive_sha256,
    exe, exe_sha256 (None on macOS: taken from the verified archive), teensy_hosts, mb}. The Windows entry
    reads the module constants at call time."""
    host = host or HOST
    if host == 'windows-x64':
        return {'host': host, 'asset': CLI_ASSET, 'url': CLI_DOWNLOAD + CLI_ASSET,
                'archive_sha256': CLI_ARCHIVE_SHA256, 'exe': 'arduino-cli.exe', 'exe_sha256': CLI_EXE_SHA256,
                'teensy_hosts': WINDOWS_TEENSY_HOSTS, 'mb': 18}
    if host in MAC_CLI_BUILDS:
        build = dict(MAC_CLI_BUILDS[host])
        build.update({'host': host, 'url': CLI_DOWNLOAD + build['asset'], 'exe': 'arduino-cli', 'exe_sha256': None})
        return build
    raise SetupError(f'no pinned firmware toolchain for {sys.platform if host is None else host}: compiling and '
                     'flashing are set up on Windows and macOS only')


def sha256(path):
    digest = hashlib.sha256()
    with Path(path).open('rb') as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b''):
            digest.update(chunk)
    return digest.hexdigest()


def layout(tools=TOOLS, host=None):
    """Every path the toolchain uses, all inside `tools` (archive and executable names for `host`)."""
    tools = Path(tools)
    build = cli_build(host)
    return {
        'tools': tools, 'archive': tools / build['asset'], 'cli_dir': tools / 'cli', 'exe': tools / 'cli' / build['exe'],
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


def _archive_member(archive, name):
    """Bytes of the regular file `name` (at any depth) inside a .zip or .tar.gz release archive."""
    if str(archive).endswith('.zip'):
        with zipfile.ZipFile(archive) as bundle:
            member = next((n for n in bundle.namelist() if Path(n).name == name), None)
            if member is None:
                raise SetupError(f'{archive} has no {name}')
            return bundle.read(member)
    with tarfile.open(archive, 'r:gz') as bundle:
        member = next((m for m in bundle.getmembers() if m.isfile() and Path(m.name).name == name), None)
        if member is None:
            raise SetupError(f'{archive} has no {name}')
        return bundle.extractfile(member).read()


def expected_exe_sha256(tools=TOOLS, host=None):
    """The SHA-256 the unpacked arduino-cli must have: the pinned constant (Windows), or on macOS the hash of
    the executable inside the archive in .tools/arduino, once that archive matches its pinned SHA-256.
    None when it cannot be known (macOS archive missing or not matching)."""
    build = cli_build(host)
    if build['exe_sha256']:
        return build['exe_sha256']
    archive = layout(tools, host)['archive']
    try:
        if not archive.is_file() or sha256(archive) != build['archive_sha256']:
            return None
        return hashlib.sha256(_archive_member(archive, build['exe'])).hexdigest()
    except (OSError, tarfile.TarError, zipfile.BadZipFile, SetupError):
        return None


def receipt_for(tools=TOOLS, host=None, exe_sha256=None):
    paths = layout(tools, host)
    settings = settings_for(tools)
    build = cli_build(host)
    receipt = {'cli_tag': CLI_TAG, 'cli_asset': build['asset'], 'cli_archive_sha256': build['archive_sha256'],
               'cli_executable_sha256': exe_sha256 or expected_exe_sha256(tools, host),
               'teensy_core_version': TEENSY_CORE,
               'config': str(paths['config']), 'directories': settings['directories'],
               'source_cli_release': CLI_RELEASE_PAGE, 'source_teensy_index': TEENSY_INDEX_URL,
               'drivers_installed': False, 'post_install_scripts_skipped': True,
               'firmware_flashed': False, 'global_configuration_changed': False}
    if is_mac(build['host']):
        receipt['host'] = build['host']
        receipt['source_cli_checksums'] = f'{CLI_DOWNLOAD}{CLI_VERSION}-checksums.txt'
    return receipt


def status(tools=TOOLS, host=None):
    """What is in place, without running anything: {'cli', 'config', 'core', 'receipt'} -> bool, plus 'ready'."""
    paths = layout(tools, host)
    want = expected_exe_sha256(tools, host)
    state = {
        'cli': bool(want) and paths['exe'].is_file() and sha256(paths['exe']) == want,
        'config': _read_json(paths['config']) == settings_for(tools),
        'core': (paths['platform'] / 'platform.txt').is_file(),
        'receipt': _read_json(paths['receipt']) == receipt_for(tools, host, want),
    }
    state['ready'] = all(state.values())
    return state


def _read_json(path):
    try:
        return json.loads(Path(path).read_text(encoding='utf-8'))
    except (OSError, ValueError):
        return None


def _download(url, target, context=None):
    """Download url to target (via a .part file, so a broken download never looks complete). context: an
    ssl.SSLContext for the HTTPS connection, or None for Python's default."""
    part = target.with_name(target.name + '.part')
    request = urllib.request.Request(url, headers=HEADERS)
    with urllib.request.urlopen(request, timeout=90, context=context) as response, part.open('wb') as out:
        while chunk := response.read(1024 * 1024):
            out.write(chunk)
    os.replace(part, target)


def is_certificate_error(error):
    """True when a download failed because Python could not verify the server's HTTPS certificate
    (urllib wraps ssl.SSLCertVerificationError in URLError.reason)."""
    reason = getattr(error, 'reason', error)
    return isinstance(reason, ssl.SSLCertVerificationError) or 'CERTIFICATE_VERIFY_FAILED' in str(error)


def certificate_fix(platform=None, retried=False):
    """The fix line for a download whose HTTPS certificate could not be checked."""
    if (platform or sys.platform) == 'darwin':
        tried = (f'setup already retried with the macOS certificates in {MAC_CERT_FILE}, so ' if retried else '')
        return (f'{tried}run "Install Certificates.command" once (Finder: Applications > Python 3.13; it adds '
                'the certifi certificates to python.org\'s Python), then ./Setup.command --firmware again. The '
                'workaround that worked on 2026-12-02: SSL_CERT_FILE=/etc/ssl/cert.pem ./Setup.command --firmware. '
                'On a network that inspects HTTPS (some school or company networks) try another network')
    return ('the download server\'s HTTPS certificate could not be checked: the usual causes are a network that '
            'inspects HTTPS (some school or company networks) or a wrong system clock. Try another network or fix '
            'the clock, then run Setup.cmd --firmware again')


def _fetch_to(url, target, download=_download, platform=None, cert_file=MAC_CERT_FILE, say=print):
    """Download url to target. python.org's macOS Python has no certificates of its own until its "Install
    Certificates" command runs, so there the download stops with CERTIFICATE_VERIFY_FAILED (seen on a real Mac,
    2026-12-02). On macOS a certificate failure is retried once with the bundle macOS ships (cert_file). That
    does not weaken anything: the caller accepts the file only if its SHA-256 matches the pin (ensure_cli), so
    the certificate store only decides whether the download can start, never which bytes are used."""
    try:
        download(url, target)
        return
    except OSError as error:                    # urllib.error.URLError and ssl.SSLError are OSErrors
        if not is_certificate_error(error):
            raise
    mac = (platform or sys.platform) == 'darwin'
    if mac and Path(cert_file).is_file():
        say(f'download: Python could not check the HTTPS certificate with its own certificates; retrying once '
            f'with the macOS certificates in {cert_file} (the file is still checked against its pinned SHA-256)')
        try:
            download(url, target, ssl.create_default_context(cafile=str(cert_file)))
            return
        except OSError as error:
            if not is_certificate_error(error) and not isinstance(error, ssl.SSLError):
                raise
            raise SetupError(f'downloading {url} failed: the HTTPS certificate could not be checked, not even with '
                             f'{cert_file} ({error})', fix=certificate_fix('darwin', retried=True)) from None
    raise SetupError(f'downloading {url} failed: Python could not check the server\'s HTTPS certificate '
                     '(CERTIFICATE_VERIFY_FAILED)', fix=certificate_fix(platform)) from None


def ensure_cli(tools=TOOLS, fetch_to=_fetch_to, say=print, host=None):
    """arduino-cli 1.5.1 in .tools/arduino/cli (arduino-cli.exe on Windows, arduino-cli with its executable
    bit on macOS). Returns True if anything changed."""
    build = cli_build(host)
    paths = layout(tools, host)
    paths['tools'].mkdir(parents=True, exist_ok=True)
    if paths['exe'].is_file() and build['exe_sha256']:      # Windows: the executable has its own pin
        if sha256(paths['exe']) != build['exe_sha256']:
            raise SetupError(f"{paths['exe']} is not arduino-cli {CLI_VERSION} (hash differs); no silent replacement. "
                             'Move it away yourself if you want this script to put the pinned one there.')
        say(f'arduino-cli {CLI_VERSION}: already in place')
        return False
    archive = paths['archive']
    if not archive.is_file():
        say(f"arduino-cli {CLI_VERSION}: downloading {build['url']} (about {build['mb']} MB)")
        fetch_to(build['url'], archive)
    if sha256(archive) != build['archive_sha256']:
        raise SetupError(f"{archive} does not match the pinned SHA-256 {build['archive_sha256']}; refusing to use it. "
                         'Delete that file and run again to download a fresh copy.')
    data = _archive_member(archive, build['exe'])
    want = build['exe_sha256'] or hashlib.sha256(data).hexdigest()
    if paths['exe'].is_file():                                # macOS: compare with the verified archive's copy
        if sha256(paths['exe']) != want:
            raise SetupError(f"{paths['exe']} is not arduino-cli {CLI_VERSION} (hash differs); no silent replacement. "
                             'Move it away yourself if you want this script to put the pinned one there.')
        say(f'arduino-cli {CLI_VERSION}: already in place')
        return False
    if hashlib.sha256(data).hexdigest() != want:
        raise SetupError(f"{build['exe']} inside the verified archive has an unexpected hash; refusing to use it")
    paths['cli_dir'].mkdir(parents=True, exist_ok=True)
    paths['exe'].write_bytes(data)
    if is_mac(build['host']):
        os.chmod(paths['exe'], 0o755)          # rwxr-xr-x: a file Python writes is not executable by default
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


def platform_archives(index, version=TEENSY_CORE, host=WINDOWS_TEENSY_HOSTS):
    """[(archiveFileName, size, checksum)] for the Teensy platform `version` and its tools for one system
    (the first host in `host` that a tool offers, as arduino-cli picks: x86_64-mingw32 then i686-mingw32
    on 64-bit Windows, arm64-apple-darwin then x86_64-apple-darwin on Apple silicon), from PJRC's package
    index (dict). Raises SetupError if the index does not list that version."""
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
            raise SetupError(f"tool {dep['name']} {dep['version']} has no build for {' or '.join(host)} "
                             'in the PJRC index')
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


def ensure_core(tools=TOOLS, run=subprocess.run, cache_only=False, say=print, host=None):
    """Teensy core 1.62.0 installed with --skip-post-install. Returns True if it was installed now."""
    paths = layout(tools, host)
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
    archives = platform_archives(index, host=cli_build(host)['teensy_hosts'])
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


def teensy_tools_dir(tools=TOOLS):
    return Path(tools) / 'data' / 'packages' / 'teensy' / 'tools' / 'teensy-tools' / TEENSY_CORE


def quarantined(paths, run=subprocess.run):
    """Those of `paths` that exist and carry macOS's com.apple.quarantine attribute (`xattr -p` exits 0
    when it is there). Reads only."""
    found = []
    for path in paths:
        if not Path(path).exists():
            continue
        try:
            result = run(['/usr/bin/xattr', '-p', QUARANTINE, str(path)], capture_output=True, text=True, timeout=30)
        except (OSError, subprocess.SubprocessError):
            continue
        if result.returncode == 0:
            found.append(Path(path))
    return found


def check_quarantine(tools=TOOLS, run=subprocess.run, host=None):
    """macOS: stop if the toolchain carries the quarantine attribute (Gatekeeper would block or question each
    tool on first use). Setup never removes it by itself; the message gives the one command."""
    found = quarantined([layout(tools, host)['exe'], teensy_tools_dir(tools) / 'teensy_post_compile'], run)
    if found:
        raise SetupError(f"{', '.join(str(p) for p in found)} carries the macOS quarantine attribute "
                         f'({QUARANTINE}), so Gatekeeper would block it. The files were checked against their '
                         'pinned SHA-256 or the PJRC index checksum. To clear the attribute in this folder only, '
                         f'run: xattr -dr {QUARANTINE} "{Path(tools)}"  and then Setup.command --firmware again.')


def binary_architectures(path, run=subprocess.run):
    """CPU architectures in a macOS executable according to /usr/bin/file (e.g. ['arm64', 'x86_64']);
    [] when unknown."""
    try:
        result = run(['/usr/bin/file', '-b', str(path)], capture_output=True, text=True, timeout=30)
    except (OSError, subprocess.SubprocessError):
        return []
    text = result.stdout or ''
    return [arch for arch in ('arm64', 'x86_64') if arch in text]


def rosetta_available(run=subprocess.run):
    """True when this Mac runs x86_64 code (Rosetta 2 installed, or an Intel Mac)."""
    try:
        return run(['/usr/bin/arch', '-x86_64', '/usr/bin/true'], capture_output=True, timeout=30).returncode == 0
    except (OSError, subprocess.SubprocessError):
        return False


def loader_architecture(tools=TOOLS, run=subprocess.run, host=None):
    """(ok, text) about the CPU architectures of the Teensy loader tools (teensy_post_compile) on this Mac.
    ok is False only on Apple silicon when they have no arm64 code and Rosetta 2 is missing."""
    host = host or HOST
    archs = binary_architectures(teensy_tools_dir(tools) / 'teensy_post_compile', run)
    if not archs:
        return True, 'loader tools: architecture not read'
    text = 'loader tools: ' + ' + '.join(archs)
    if 'arm64' in archs or host != 'macos-arm64':
        return True, text + ' (native on this Mac)'
    if rosetta_available(run):
        return True, text + ' (runs through Rosetta 2 on this Apple-silicon Mac)'
    return False, text + (' only, and Rosetta 2 is not installed, so the Teensy loader cannot run on this '
                          'Apple-silicon Mac. Installing Rosetta is your call: softwareupdate --install-rosetta')


def ensure_receipt(tools=TOOLS, say=print, host=None):
    paths = layout(tools, host)
    receipt = receipt_for(tools, host)
    if _read_json(paths['receipt']) == receipt:
        return False
    paths['receipt'].write_text(json.dumps(receipt, indent=2), encoding='utf-8')
    say(f"receipt: {paths['receipt']}")
    return True


def setup(tools=TOOLS, cache_only=False, run=subprocess.run, fetch_to=_fetch_to, say=print, host=None):
    """Bring the pinned toolchain into place. Returns True if anything changed."""
    build = cli_build(host)
    if status(tools, host)['ready']:
        say(f'Firmware tools: arduino-cli {CLI_VERSION} and Teensy core {TEENSY_CORE} already set up; nothing to do')
        return False
    root = Path(tools).parent.parent
    if path_limit_applies(build['host']) and not root_path_ok(root):
        raise SetupError(f'the project folder path is {len(str(root))} characters ({root}); the Teensy compiler cannot '
                         f'read its own header files when it is longer than {MAX_ROOT_CHARS} (Windows path limit). '
                         'Clone the project into a shorter folder, for example C:\\dev\\microgravity-drilling-daq, and '
                         'run Setup.cmd there, or move this folder there and run Setup.cmd --recreate-venv --firmware '
                         '(a .venv cannot be moved). Nothing was downloaded.')
    mac = is_mac(build['host'])
    changed = ensure_cli(tools, fetch_to, say, host)
    if mac:
        check_quarantine(tools, run, host)
    changed |= ensure_config(tools, say)
    changed |= ensure_core(tools, run, cache_only, say, host)
    if mac:
        check_quarantine(tools, run, host)
        ok, text = loader_architecture(tools, run, host)
        say(f'Teensy core {TEENSY_CORE}: {text}')
        if not ok:
            raise SetupError(text)
    changed |= ensure_receipt(tools, say, host)
    say(f'Firmware tools: arduino-cli {CLI_VERSION} and Teensy core {TEENSY_CORE} ready in '
        f'{layout(tools, host)["tools"]}')
    return changed


def fix_hint(error, setup_name=None):
    """The fix: line for a failed firmware-tools setup: the error's own fix, else a general one."""
    fix = getattr(error, 'fix', None)
    if fix:
        return fix
    name = setup_name or ('Setup.cmd' if sys.platform == 'win32' else './Setup.command')
    return (f'read the FAIL line, fix what it names, then run {name} --firmware again. The app, the checks and '
            'the downloads work without these tools; they are needed only to compile or flash the Teensy')


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument('--cache-only', action='store_true',
                        help='refuse to download Teensy archives that are not already in .tools/arduino/downloads')
    parser.add_argument('--check', action='store_true', help='only report whether the toolchain is in place')
    args = parser.parse_args(argv)
    if args.check:
        try:
            state = status()
        except SetupError as error:
            print(f'Firmware tools: {error}', file=sys.stderr)
            return 1
        print(json.dumps(state, indent=2))
        return 0 if state['ready'] else 1
    try:
        setup(cache_only=args.cache_only)
    except (SetupError, OSError, tarfile.TarError, zipfile.BadZipFile) as error:
        print(f'Firmware tools: FAIL: {error}', file=sys.stderr)
        print(f'      fix: {fix_hint(error)}', file=sys.stderr)
        return 1
    return 0


if __name__ == '__main__':
    sys.exit(main())
