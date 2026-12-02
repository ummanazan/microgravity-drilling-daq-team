"""Compile the Teensy 4.1 orbital DAQ logger (every build variant) with loader notification disabled.

Never uploads, never runs teensy_loader_cli or teensy_reboot, never opens a serial port. Same guard
pattern as tools/compile_teensy_probe.py: the toolchain executable hash is checked against the
receipt, every directory stays inside .tools/arduino, the platform's post-build Loader hook is
blanked and the expanded properties are inspected before anything runs.

Outputs: .tools/arduino/build/orbital_daq_logger-<variant>[-wextra] and
.tools/arduino/artifacts/orbital_daq_logger-<variant>, plus the receipt docs/firmware-logger-build.json.
--out-root DIR puts the build folders, artifacts and the arduino-cli build cache under DIR instead
(for a second checkout that borrows the toolchain read-only and must not overwrite its HEX files).

Variants: default (real sensors, status polling, drill IMU on Wire1 at 833 Hz), synth, stall_synth,
drill_spi (drill IMU on SPI at 1666 Hz, after soldering), motor (default plus the motor package, limit switches
wired), motor_nolimits (the motor package without limit switches, for a first jog on the bench) and motor_estop
(the motor build plus the hardware E-stop sense input on pin 27, once the E-stop is wired).

Runs on Windows and macOS with the toolchain tools/setup_firmware_tools.py put in .tools/arduino
(arduino-cli.exe on Windows, arduino-cli on macOS; the same versions on both).

Usage: .venv/Scripts/python.exe tools/compile_teensy_logger.py [--skip-wextra] [--variant NAME ...] [--out-root DIR]
       (on macOS: .venv/bin/python tools/compile_teensy_logger.py ...)
"""
import argparse
import hashlib
import json
import os
import re
import subprocess
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
TOOLS = ROOT / '.tools' / 'arduino'
SKETCH = ROOT / 'firmware' / 'orbital_daq_logger'
RECEIPT_OUT = ROOT / 'docs' / 'firmware-logger-build.json'
FQBN = 'teensy:avr:teensy41:usb=serial,speed=600,opt=o2std,keys=en-us'
HOOK = 'recipe.hooks.postbuild.1.pattern'
LOADER_TOKENS = ('teensy_post_compile', 'teensy_reboot', 'teensy_loader_cli')
VARIANTS = {
    'default': [],
    'synth': ['ORBITAL_SYNTH=1'],
    'stall_synth': ['ORBITAL_SYNTH=1', 'ORBITAL_STALL_TEST=1'],
    'drill_spi': ['ORBITAL_DRILL_IMU_SPI=1'],
    # Motor package (firmware/orbital_daq_logger/motor_config.h). Compile only: tools/flash_teensy_logger.py does
    # not offer them, because flashing motor outputs needs a separate approval (team rule 2026-11-15 item 7).
    'motor': ['ORBITAL_MOTOR=1'],
    'motor_nolimits': ['ORBITAL_MOTOR=1', 'ORBITAL_MOTOR_LIMITS=0'],
    # The motor build plus the E-stop sense input on pin 27 (stage M0 E-stop fitted: NC contact to GND, HIGH =
    # pressed or broken wire). Build this one only once the E-stop is wired: without it pin 27 reads as pressed.
    'motor_estop': ['ORBITAL_MOTOR=1', 'ORBITAL_MOTOR_ESTOP=1'],
}
WARNING_RE = re.compile(r'^(?P<path>.*?):(?P<line>\d+):(?:(?P<col>\d+):)?\s*warning:\s*(?P<msg>.*)$')
RAM1_BYTES = 512 * 1024
RAM2_BYTES = 512 * 1024
FLASH_BYTES = 8126464   # Teensy 4.1 program flash (boards.txt upload.maximum_size)


def sha256(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def _rel(path):
    """Path relative to the repo when it is inside it, else absolute (receipt display only)."""
    path = Path(path)
    try:
        return str(path.relative_to(ROOT))
    except ValueError:
        return path.as_posix()


def _rel_text(text):
    """A command-line argument or compiler path with the repo folder removed when it starts with it, so the
    receipt holds repo-relative paths and no machine-specific folder (receipt display only)."""
    for root in (str(ROOT), ROOT.as_posix()):
        prefix = root.rstrip('\\/')
        if text[:len(prefix)].lower() == prefix.lower() and text[len(prefix):len(prefix) + 1] in ('\\', '/'):
            return text[len(prefix) + 1:]
    return text


def cli_name(platform=None):
    """The arduino-cli executable's file name: arduino-cli.exe on Windows, arduino-cli on macOS."""
    return 'arduino-cli.exe' if (platform or sys.platform) == 'win32' else 'arduino-cli'


def toolchain(out_root=None):
    receipt = json.loads((TOOLS / 'toolchain-receipt.json').read_text(encoding='utf-8'))
    exe = TOOLS / 'cli' / cli_name()
    assert sha256(exe) == receipt['cli_executable_sha256'], 'arduino-cli hash does not match the receipt'
    config = TOOLS / 'arduino-cli.yaml'
    settings = json.loads(config.read_text(encoding='utf-8'))
    assert all(Path(p).resolve().is_relative_to(TOOLS.resolve()) for p in settings['directories'].values())
    assert Path(settings['build_cache']['path']).resolve().is_relative_to(TOOLS.resolve())
    platform = TOOLS / 'data' / 'packages' / 'teensy' / 'hardware' / 'avr' / receipt['teensy_core_version']
    props = dict(line.split('=', 1) for line in (platform / 'platform.txt').read_text().splitlines()
                 if line and not line.startswith('#') and '=' in line)
    assert 'teensy_post_compile' in props[HOOK], 'Review changed platform hooks before compiling'
    scratch = TOOLS / 'tmp'   # arduino-cli temporary files stay inside the repo's .tools/arduino
    scratch.mkdir(parents=True, exist_ok=True)
    env = os.environ.copy()
    env.update({'TMPDIR': str(scratch), 'TMP': str(scratch), 'TEMP': str(scratch),
                'ARDUINO_DIRECTORIES_DATA': settings['directories']['data'],
                'ARDUINO_DIRECTORIES_DOWNLOADS': settings['directories']['downloads'],
                'ARDUINO_DIRECTORIES_USER': settings['directories']['user'],
                'ARDUINO_BUILD_CACHE_PATH': settings['build_cache']['path']})
    if out_root is not None:
        env['ARDUINO_BUILD_CACHE_PATH'] = str(Path(out_root) / 'build-cache')
    return receipt, exe, config, env


def command(exe, config, build, artifacts, props, clean=True):
    cmd = [str(exe), '--config-file', str(config), 'compile', '--fqbn', FQBN, '--build-path', str(build)]
    if artifacts is not None:
        cmd += ['--output-dir', str(artifacts)]
    if clean:
        cmd.append('--clean')
    cmd += ['--build-property', HOOK + '=']
    for p in props:
        cmd += ['--build-property', p]
    return cmd + [str(SKETCH)]


def expanded_properties(cmd, env):
    dry = subprocess.run(cmd[:-1] + ['--show-properties=expanded', cmd[-1]], env=env, capture_output=True,
                         text=True, timeout=120)
    if dry.returncode:
        raise RuntimeError(dry.stdout + dry.stderr)
    return dict(line.split('=', 1) for line in dry.stdout.splitlines() if '=' in line)


def assert_no_loader(expanded):
    assert HOOK in expanded and not expanded[HOOK].strip(), 'Loader-notification hook was not disabled'
    for key, value in expanded.items():
        if key.startswith('recipe.hooks.') and key.endswith('.pattern'):
            assert not any(t in value for t in LOADER_TOKENS), (key, value)


def classify_warnings(text):
    own, other = [], []
    for line in text.splitlines():
        m = WARNING_RE.match(line.strip())
        if not m:
            continue
        path = m.group('path').replace('\\', '/')
        entry = {'file': _rel_text(path), 'line': int(m.group('line')), 'message': m.group('msg')}
        if '/sketch/' in path or '/orbital_daq_logger/' in path:
            own.append(entry)
        else:
            other.append(entry)
    return own, other


def memory_usage(expanded, elf, env):
    size_tool = Path(expanded['compiler.path'] + expanded.get('build.toolchain', '') + expanded['build.command.size'])
    if not size_tool.exists() and size_tool.with_suffix('.exe').exists():
        size_tool = size_tool.with_suffix('.exe')
    out = subprocess.run([str(size_tool), '-A', str(elf)], env=env, capture_output=True, text=True, timeout=60)
    sections = {}
    for line in out.stdout.splitlines():
        parts = line.split()
        if len(parts) >= 3 and parts[0].startswith('.') and parts[1].isdigit():
            sections[parts[0]] = int(parts[1])
    get = sections.get
    itcm = get('.text.itcm', 0) + get('.ARM.exidx', 0)
    itcm_banks = -(-itcm // 32768) * 32768
    dtcm = get('.data', 0) + get('.bss', 0)
    ram2 = get('.bss.dma', 0)
    flash = sum(get(s, 0) for s in ('.text.headers', '.text.code', '.text.progmem', '.text.itcm', '.ARM.exidx',
                                     '.data', '.text.csf'))
    return {
        'sections': sections,
        'flash_bytes': flash, 'flash_percent': round(100.0 * flash / FLASH_BYTES, 2),
        'ram1_itcm_code_bytes': itcm, 'ram1_itcm_reserved_bytes': itcm_banks,
        'ram1_dtcm_variables_bytes': dtcm, 'ram1_free_for_stack_bytes': RAM1_BYTES - itcm_banks - dtcm,
        'ram2_dmamem_bytes': ram2, 'ram2_free_for_heap_bytes': RAM2_BYTES - ram2,
        'method': 'arm-none-eabi-size -A on the ELF; RAM1 = ITCM (rounded to 32 kB banks) + DTCM (.data + .bss), '
                  'RAM2 = .bss.dma (DMAMEM), flash = load images of code, ITCM code and initialised data',
    }


def build_variant(name, defines, exe, config, env, wextra, out_root=None):
    suffix = '-wextra' if wextra else ''
    base_dir = Path(out_root) if out_root is not None else TOOLS
    build = base_dir / 'build' / f'orbital_daq_logger-{name}{suffix}'
    artifacts = None if wextra else base_dir / 'artifacts' / f'orbital_daq_logger-{name}'
    build.mkdir(parents=True, exist_ok=True)
    if artifacts is not None:
        artifacts.mkdir(parents=True, exist_ok=True)
    probe = command(exe, config, build, artifacts, [], clean=False)
    base = expanded_properties(probe, env)
    defs = base['build.flags.defs'] + ''.join(f' -D{d}' for d in defines)
    props = [f'build.flags.defs={defs}']
    if wextra:
        props.append(f"build.flags.common={base['build.flags.common']} -Wextra")
    cmd = command(exe, config, build, artifacts, props)
    expanded = expanded_properties(cmd, env)
    assert_no_loader(expanded)
    for d in defines:
        assert f'-D{d}' in expanded['build.flags.defs'], d
    started = time.time()
    run = subprocess.run(cmd, env=env, capture_output=True, text=True, timeout=900)
    log_dir = artifacts if artifacts is not None else build
    output = run.stdout + run.stderr
    (log_dir / 'compile-output.txt').write_text(output, encoding='utf-8')
    own, other = classify_warnings(output)
    result = {'variant': name, 'defines': defines, 'wextra': wextra, 'returncode': run.returncode,
              'seconds': round(time.time() - started, 1), 'build_path': _rel(build),
              'compile_log': _rel(log_dir / 'compile-output.txt'),
              'warnings_own_files': own, 'warnings_core_and_libraries': len(other),
              'warnings_core_and_libraries_sample': other[:10], 'command': [_rel_text(c) for c in cmd]}
    if run.returncode:
        result['error_tail'] = output[-4000:]
        return result
    elf = build / 'orbital_daq_logger.ino.elf'
    result['memory'] = memory_usage(expanded, elf, env)
    # The platform's advanced size recipe (teensy_size --json, reads the ELF only) prints this block.
    report = re.search(r'Memory Usage on Teensy 4\.1:\s*\n((?:\s+\S.*\n?){1,3})', output)
    result['teensy_size_report'] = [ln.strip() for ln in report.group(1).splitlines()] if report else None
    if artifacts is not None:
        files = sorted(p for p in artifacts.iterdir() if p.suffix in {'.hex', '.elf', '.ehex'})
        assert any(p.suffix == '.hex' and p.stat().st_size for p in files), 'No HEX artifact was produced'
        result['artifacts'] = [{'path': _rel(p), 'bytes': p.stat().st_size, 'sha256': sha256(p)} for p in files]
        result['libraries'] = re.findall(r'^(\S+)\s+(\d[\w.\-]*)\s+(\S+)$',
                                         output.split('Used library', 1)[-1], re.M) if 'Used library' in output else []
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument('--variant', action='append', choices=sorted(VARIANTS))
    parser.add_argument('--skip-wextra', action='store_true')
    parser.add_argument('--out-root', help='put build folders, artifacts and the build cache here instead of .tools/arduino')
    args = parser.parse_args()
    out_root = Path(args.out_root).resolve() if args.out_root else None
    receipt, exe, config, env = toolchain(out_root)
    names = args.variant or list(VARIANTS)
    results = []
    for name in names:
        results.append(build_variant(name, VARIANTS[name], exe, config, env, wextra=False, out_root=out_root))
        print(f"{name}: rc={results[-1]['returncode']} own warnings={len(results[-1]['warnings_own_files'])} "
              f"other warnings={results[-1]['warnings_core_and_libraries']}", flush=True)
        if not args.skip_wextra:
            results.append(build_variant(name, VARIANTS[name], exe, config, env, wextra=True, out_root=out_root))
            print(f"{name} -Wextra: rc={results[-1]['returncode']} own warnings="
                  f"{len(results[-1]['warnings_own_files'])}", flush=True)
    ok = all(r['returncode'] == 0 for r in results)
    clean = all(not r['warnings_own_files'] for r in results)
    receipt_out = {
        'status': 'compiled' if ok else 'failed',
        'generated_utc': datetime.now(timezone.utc).isoformat(timespec='seconds'),
        'fqbn': FQBN, 'arduino_cli': receipt['cli_tag'], 'teensy_core': receipt['teensy_core_version'],
        'sketch': str(SKETCH.relative_to(ROOT)),
        'loader_notification_hook_disabled': True, 'upload_requested': False, 'board_flashed': False,
        'serial_port_opened': False, 'drivers_installed': False, 'physical_execution_tested': False,
        'own_files_warning_free': clean,
        'source_files': [{'path': str(p.relative_to(ROOT)), 'sha256': sha256(p)}
                         for p in sorted(SKETCH.iterdir()) if p.is_file()],
        'builds': results,
    }
    RECEIPT_OUT.write_text(json.dumps(receipt_out, indent=2), encoding='utf-8')
    print(f'receipt: {RECEIPT_OUT.relative_to(ROOT)} status={receipt_out["status"]} own_files_warning_free={clean}')
    if not ok:
        for r in results:
            if r['returncode']:
                print(r['variant'], 'wextra' if r['wextra'] else '', r.get('error_tail', ''))
        raise SystemExit(1)


if __name__ == '__main__':
    main()
