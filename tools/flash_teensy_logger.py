"""Flash the orbital DAQ logger onto the Teensy 4.1, using the Teensy core's own uploader.

WRITTEN BUT NOT RUN by its author: it is for a team member to run with the board in hand (team rule,
2026-11-15: USB power only, no motor driver connected). Without --i-have-the-board it only
prints the plan and executes nothing (not even a compile).

Runs on Windows and macOS (Apple silicon or Intel) with the toolchain tools/setup_firmware_tools.py put
in .tools/arduino; anywhere else it refuses and runs nothing.

What it does, in order:
  1. Picks the HEX for --variant (synth, stall_synth, default, drill_spi). It reuses the artifact
     recorded in docs/firmware-logger-build.json when the firmware sources still match the receipt
     and the file's SHA-256 matches; otherwise it rebuilds that variant with
     tools/compile_teensy_logger.py (loader hook disabled, nothing uploaded during the build).
     Or, with --hex FILE instead of --variant, it takes a HEX built elsewhere (for example another
     build of the compile tool): it checks the Intel HEX records, prints the file's SHA-256 and, with
     --hex-sha256, refuses unless the file has exactly that hash. Nothing is rebuilt then.
  2. Shows the exact HEX path, size and SHA-256, and the exact upload command.
  3. Refuses unless --i-have-the-board is given and you answer the two safety questions (powered by
     USB only; no motor driver connected).
  4. Copies the HEX into a fresh staging folder, checks its hash again, and runs the installed Teensy
     core's upload recipe: platform.txt tools.teensyloader.upload.pattern, i.e.
     teensy_post_compile -file=<name> -path=<staging> -tools=<teensy-tools> -board=TEENSY41 -reboot
     [-port=<port> -portlabel=<port> -portprotocol=serial]. This is the same command the Arduino IDE
     and arduino-cli upload run for a Teensy: teensy_post_compile hands the HEX to the Teensy Loader
     (teensy.exe on Windows, Teensy.app on macOS), which asks the board to reboot into its bootloader
     and programs it. If the board does not reboot by itself, press the white button on the Teensy once.

Usage (from the repo folder), Windows:
  .venv\\Scripts\\python.exe tools\\flash_teensy_logger.py --variant synth              (plan only)
  .venv\\Scripts\\python.exe tools\\flash_teensy_logger.py --variant synth --i-have-the-board [--port COM5]
macOS (Terminal):
  .venv/bin/python tools/flash_teensy_logger.py --variant synth                         (plan only)
  .venv/bin/python tools/flash_teensy_logger.py --variant synth --i-have-the-board [--port /dev/cu.usbmodem...]
A HEX built elsewhere (either system):
  ... tools/flash_teensy_logger.py --hex path/to/file.hex [--hex-sha256 <64 hex digits>] [--i-have-the-board]
"""
import argparse
import hashlib
import json
import os
import shlex
import shutil
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
TOOLS = ROOT / '.tools' / 'arduino'
RECEIPT = ROOT / 'docs' / 'firmware-logger-build.json'
FIRMWARE = ROOT / 'firmware' / 'orbital_daq_logger'
PROJECT_NAME = 'orbital_daq_logger.ino'
BOARD_KEY = 'teensy41'
VARIANT_DEFINES = {
    'default': [],
    'synth': ['ORBITAL_SYNTH=1'],
    'stall_synth': ['ORBITAL_SYNTH=1', 'ORBITAL_STALL_TEST=1'],
    'drill_spi': ['ORBITAL_DRILL_IMU_SPI=1'],
}
VARIANT_PURPOSE = {
    'synth': 'Stage A: bare Teensy plus SD card, every source SYNTHETIC',
    'stall_synth': 'Stage A stall test: SYNTHETIC sources, SD writer stalls 250 ms every 10 s',
    'default': 'Stages B to E: real sensors by status polling, no solder; drill IMU on Wire1 at 833 Hz',
    'drill_spi': 'after soldering only: drill IMU on SPI at 1666 Hz (still polled, no INT1 wire)',
}
FLASH_BYTES = 8126464
EXIT_REFUSED = 3
SUPPORTED = ('win32', 'darwin')     # where tools/setup_firmware_tools.py pins a toolchain


class FlashError(RuntimeError):
    pass


def sha256(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def _props(path):
    out = {}
    for line in Path(path).read_text(encoding='utf-8', errors='replace').splitlines():
        line = line.strip()
        if line and not line.startswith('#') and '=' in line:
            k, v = line.split('=', 1)
            out[k.strip()] = v.strip()
    return out


def core_paths(tools=TOOLS):
    """Locate the installed Teensy core and its uploader. Reads files only."""
    receipt = json.loads((tools / 'toolchain-receipt.json').read_text(encoding='utf-8'))
    version = receipt['teensy_core_version']
    teensy = tools / 'data' / 'packages' / 'teensy'
    platform_dir = teensy / 'hardware' / 'avr' / version
    platform = _props(platform_dir / 'platform.txt')
    boards = _props(platform_dir / 'boards.txt')
    tools_dir = teensy / 'tools' / 'teensy-tools' / version
    if not tools_dir.is_dir():
        found = sorted(p for p in (teensy / 'tools' / 'teensy-tools').iterdir() if p.is_dir())
        if len(found) != 1:
            raise FlashError(f'cannot find the teensy-tools folder for core {version}')
        tools_dir = found[0]
    pattern = platform.get('tools.teensyloader.upload.pattern')
    if not pattern or 'teensy_post_compile' not in pattern:
        raise FlashError('the core upload recipe changed (tools.teensyloader.upload.pattern); review before flashing')
    if platform.get('tools.teensyloader.cmd.path') != '{runtime.tools.teensy-tools.path}':
        raise FlashError('the core uploader path changed (tools.teensyloader.cmd.path); review before flashing')
    if boards.get(f'{BOARD_KEY}.upload.tool') != 'teensyloader':
        raise FlashError('teensy41.upload.tool is not teensyloader; review before flashing')
    return {'core_version': version, 'platform_dir': platform_dir, 'tools_dir': tools_dir, 'pattern': pattern,
            'board': boards[f'{BOARD_KEY}.build.board'], 'tools_root': tools}


def upload_command(core, staging, port=None):
    """Expand the core's upload pattern. The serial port arguments are dropped when no port is given."""
    tools_dir = core['tools_dir']
    values = {'cmd.path': str(tools_dir).replace('\\', '/'), 'build.project_name': PROJECT_NAME,
              'build.path': str(staging).replace('\\', '/'), 'build.board': core['board'],
              'serial.port': port or '', 'serial.port.label': port or '', 'serial.port.protocol': 'serial'}
    cmd = []
    for token in shlex.split(core['pattern'], posix=True):
        if not port and '{serial.port' in token:
            continue
        for key, value in values.items():
            token = token.replace('{' + key + '}', value)
        if '{' in token:
            raise FlashError(f'unexpanded upload pattern token {token!r}')
        cmd.append(token)
    exe = Path(cmd[0])
    if not exe.exists() and exe.with_suffix('.exe').exists():
        exe = exe.with_suffix('.exe')
    exe = exe.resolve()
    if not exe.is_relative_to(Path(core['tools_root']).resolve()):
        raise FlashError(f'uploader {exe} is outside the project toolchain')
    cmd[0] = str(exe)
    return cmd


def verify_hex(path):
    """Intel HEX sanity: every record checksum valid, ends with an EOF record. Returns data byte count."""
    data_bytes = 0
    eof = False
    for n, line in enumerate(Path(path).read_text(encoding='ascii').splitlines(), 1):
        line = line.strip()
        if not line:
            continue
        if not line.startswith(':'):
            raise FlashError(f'{path}: line {n} is not an Intel HEX record')
        raw = bytes.fromhex(line[1:])
        if len(raw) < 5 or len(raw) != raw[0] + 5 or sum(raw) & 0xFF:
            raise FlashError(f'{path}: line {n} has a bad length or checksum')
        if raw[3] == 0x00:
            data_bytes += raw[0]
        elif raw[3] == 0x01:
            eof = True
            break
    if not eof:
        raise FlashError(f'{path}: no end-of-file record (truncated HEX)')
    if data_bytes > FLASH_BYTES:
        raise FlashError(f'{path}: {data_bytes} bytes exceed the Teensy 4.1 flash ({FLASH_BYTES})')
    return data_bytes


def find_artifact(variant, receipt_path=RECEIPT, root=ROOT, firmware_dir=FIRMWARE):
    """Return ({path, sha256, bytes}, None) for a verified artifact, or (None, reason)."""
    try:
        receipt = json.loads(Path(receipt_path).read_text(encoding='utf-8'))
    except (OSError, ValueError) as error:
        return None, f'no readable build receipt ({error})'
    current = {p.name: sha256(p) for p in sorted(Path(firmware_dir).iterdir()) if p.is_file()}
    recorded = {Path(f['path'].replace('\\', '/')).name: f['sha256'] for f in receipt.get('source_files', [])}
    if recorded != current:
        return None, 'the firmware sources changed since the recorded build'
    for b in receipt.get('builds', []):
        if b.get('variant') == variant and not b.get('wextra') and b.get('returncode') == 0:
            if b.get('warnings_own_files'):
                return None, 'the recorded build had warnings in the firmware files'
            for a in b.get('artifacts') or []:
                if a['path'].endswith('.hex'):
                    path = Path(root) / a['path'].replace('\\', '/')
                    if not path.is_file():
                        return None, f'recorded HEX {path} is missing'
                    digest = sha256(path)
                    if digest != a['sha256']:
                        return None, f'HEX {path} does not match the recorded SHA-256'
                    return {'path': path, 'sha256': digest, 'bytes': path.stat().st_size}, None
    return None, f'no successful {variant} build in the receipt'


def build_variant(variant):
    """Compile one variant with tools/compile_teensy_logger.py (loader hook disabled). Returns artifact dict."""
    sys.path.insert(0, str(ROOT / 'tools'))
    import compile_teensy_logger as ctl
    _receipt, exe, config, env = ctl.toolchain()
    result = ctl.build_variant(variant, ctl.VARIANTS[variant], exe, config, env, wextra=False)
    if result['returncode'] != 0:
        raise FlashError(f'compile failed for {variant}:\n' + result.get('error_tail', ''))
    if result['warnings_own_files']:
        raise FlashError(f'compile produced warnings in the firmware files: {result["warnings_own_files"][:3]}')
    hexes = [a for a in result['artifacts'] if a['path'].endswith('.hex')]
    path = ROOT / hexes[0]['path']
    return {'path': path, 'sha256': sha256(path), 'bytes': path.stat().st_size, 'built_now': True}


def _here():
    """(python, setup, example port) as help text writes them on this system."""
    if sys.platform == 'win32':
        return '.venv\\Scripts\\python.exe', 'Setup.cmd', 'COM5'
    return '.venv/bin/python', 'Setup.command', '/dev/cu.usbmodem123456701'


def _confirm(input_fn, say):
    say('')
    say('SAFETY (team rule, 2026-11-15): flashing is approved only on USB power with no motor driver.')
    # Sensors powered FROM the Teensy's 3.3V pin are fine; the question is about power flowing INTO the Teensy.
    a = input_fn('Is the USB cable the ONLY power source? (No battery, bench supply or adapter wired to VIN, 5V '
                 'or 3.3V. Sensors that take power from the Teensy\'s 3.3V pin are fine.) Type yes: ').strip().lower()
    b = input_fn('Is any motor driver (or step/dir/enable wire) connected to the Teensy? Type no: ').strip().lower()
    return a == 'yes' and b == 'no'


def main(argv=None, runner=subprocess.run, input_fn=input, builder=build_variant, say=print, tools=TOOLS,
         receipt_path=RECEIPT, root=ROOT, firmware_dir=FIRMWARE):
    ap = argparse.ArgumentParser(description='Flash the orbital DAQ logger with the Teensy core uploader.')
    which = ap.add_mutually_exclusive_group(required=True)
    which.add_argument('--variant', choices=sorted(VARIANT_DEFINES))
    which.add_argument('--hex', help='flash this prebuilt Intel HEX file instead of a recorded variant build')
    ap.add_argument('--hex-sha256', help='with --hex: refuse unless the file has exactly this SHA-256')
    ap.add_argument('--port', help='Teensy serial port (COM5 on Windows, /dev/cu.usbmodem... on a Mac) if it already '
                                   'runs USB serial firmware; optional')
    ap.add_argument('--rebuild', action='store_true', help='compile the variant even if a verified HEX exists')
    ap.add_argument('--i-have-the-board', action='store_true',
                    help='the Teensy is in hand on USB power with no motor driver; without this nothing runs')
    ap.add_argument('--out', help='folder for the flash record JSON (default: your home OrbitalDAQ-bringup folder)')
    args = ap.parse_args(argv)

    if sys.platform not in SUPPORTED:
        # tools/setup_firmware_tools.py pins the arduino-cli and Teensy core builds for Windows and macOS only.
        say(f'REFUSED: compiling and flashing the Teensy are set up on Windows and macOS only (this is '
            f'{sys.platform}). Nothing was compiled, copied or uploaded.')
        say('Flash on the Windows PC or the Mac, then use this computer for the checks, live view and downloads.')
        return EXIT_REFUSED
    python, setup_name, example = _here()
    if args.hex_sha256 and not args.hex:
        say('flash: --hex-sha256 goes with --hex')
        return 2
    if args.hex and args.rebuild:
        say('flash: --rebuild goes with --variant (a --hex file is flashed as it is)')
        return 2
    try:
        core = core_paths(tools)
    except (OSError, KeyError, ValueError, FlashError) as error:
        say(f'flash: cannot use the Teensy core: {error}')
        say(f'       Set up the firmware tools first: {setup_name} --firmware (or {python} '
            'tools/setup_firmware_tools.py), then run this again.')
        return 2
    label = args.variant or 'hex'
    if args.hex:
        path = Path(args.hex).expanduser().resolve()
        try:
            data = verify_hex(path)
            artifact = {'path': path, 'sha256': sha256(path), 'bytes': path.stat().st_size}
        except (OSError, ValueError, FlashError) as error:
            say(f'flash: {error}')
            return 2
        say('Build:   prebuilt HEX given with --hex (not checked against docs/firmware-logger-build.json)')
        say(f"HEX:     {artifact['path']}")
        say(f"Size:    {artifact['bytes']} bytes on disk, {data} bytes of program data")
        if args.hex_sha256:
            if artifact['sha256'] != args.hex_sha256.strip().lower():
                say(f"SHA-256: {artifact['sha256']}")
                say(f'REFUSED: the file does not have the SHA-256 given with --hex-sha256 ({args.hex_sha256}). '
                    'Nothing was copied or uploaded.')
                return EXIT_REFUSED
            say(f"SHA-256: {artifact['sha256']} (matches --hex-sha256)")
        else:
            say(f"SHA-256: {artifact['sha256']} (compare it with the SHA-256 printed where this HEX was built)")
    else:
        artifact, reason = (None, 'rebuild requested') if args.rebuild else find_artifact(args.variant, receipt_path,
                                                                                         root, firmware_dir)
        say(f'Variant: {args.variant} ({VARIANT_PURPOSE[args.variant]}); '
            f'defines {VARIANT_DEFINES[args.variant] or "none"}')
        if artifact:
            try:
                data = verify_hex(artifact['path'])
            except (OSError, FlashError) as error:
                say(f'flash: {error}')
                return 2
            say(f"HEX:     {artifact['path']}")
            say(f"Size:    {artifact['bytes']} bytes on disk, {data} bytes of program data")
            say(f"SHA-256: {artifact['sha256']} (matches docs/firmware-logger-build.json)")
        else:
            say(f'HEX:     will be rebuilt first ({reason}) with tools/compile_teensy_logger.py --variant {args.variant}')
    staging_hint = Path('<staging folder>')
    say('Upload:  ' + ' '.join(upload_command(core, staging_hint, args.port)))
    say(f"         (Teensy core {core['core_version']} upload recipe; teensy_post_compile starts the Teensy Loader, "
        'which reboots the board into its bootloader and programs it)')
    if sys.platform == 'darwin' and not args.port:
        say(f'         (no --port given: the loader finds the Teensy itself; a running logger shows as {example})')

    if not args.i_have_the_board:
        say('')
        say('REFUSED: --i-have-the-board was not given. Nothing was compiled, copied or uploaded.')
        say('Run again with --i-have-the-board once the Teensy is in hand, on USB power only, with no motor driver.')
        return EXIT_REFUSED
    if not _confirm(input_fn, say):
        say('REFUSED: the safety answers were not "yes" and "no". Nothing was uploaded.')
        return EXIT_REFUSED

    if artifact is None:
        say('Building...')
        try:
            artifact = builder(args.variant)
            data = verify_hex(artifact['path'])
        except (OSError, FlashError) as error:
            say(f'flash: {error}')
            return 2
        say(f"HEX:     {artifact['path']} ({artifact['bytes']} bytes, {data} program bytes)")
        say(f"SHA-256: {artifact['sha256']}")
    stamp = datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%SZ')
    out_dir = Path(args.out) if args.out else Path.home() / 'OrbitalDAQ-bringup'
    staging = out_dir / f'flash-{label}-{stamp}'
    k = 1
    while staging.exists():
        k += 1
        staging = out_dir / f'flash-{label}-{stamp}-{k}'
    staging.mkdir(parents=True, exist_ok=False)
    staged = staging / f'{PROJECT_NAME}.hex'
    shutil.copyfile(artifact['path'], staged)
    if sha256(staged) != artifact['sha256']:
        say('flash: the staged copy does not match the HEX hash; nothing uploaded')
        return 2
    cmd = upload_command(core, staging, args.port)
    say('Running: ' + ' '.join(cmd))
    try:
        run = runner(cmd, capture_output=True, text=True, timeout=180, cwd=str(staging))
        rc, out = run.returncode, (run.stdout or '') + (run.stderr or '')
    except (OSError, subprocess.TimeoutExpired) as error:
        rc, out = -1, str(error)
    say(out.strip()[-3000:] or '(no output)')
    record = {'tool': 'tools/flash_teensy_logger.py', 'utc': stamp, 'variant': args.variant,
              'defines': VARIANT_DEFINES[args.variant] if args.variant else None, 'prebuilt_hex': bool(args.hex),
              'platform': sys.platform, 'hex': str(artifact['path']), 'sha256': artifact['sha256'],
              'staged_hex': str(staged), 'command': cmd, 'returncode': rc, 'output_tail': out[-4000:],
              'core_version': core['core_version'],
              'uploader_sha256': sha256(cmd[0]) if Path(cmd[0]).is_file() else None,
              'safety_confirmed': {'usb_power_only': True, 'no_motor_driver': True}}
    (staging / 'flash_record.json').write_text(json.dumps(record, indent=2), encoding='utf-8')
    if rc == 0:
        say('FLASH: PASS (uploader exit 0). The Teensy reboots into the logger.')
        say(f'NEXT STEP: wait 5 s, then run: {python} -m tools.bringup ports')
        return 0
    say(f'FLASH: FAIL (uploader exit {rc}).')
    say('NEXT STEP: press the white button on the Teensy once and run the same command again. If the Teensy Loader '
        'window says it cannot find the board, try another data USB cable.')
    return 1


if __name__ == '__main__':
    os.chdir(ROOT)
    raise SystemExit(main())
