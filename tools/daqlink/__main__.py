"""Card commands by hand: talk to the Teensy logger (firmware 0.4.0 or later) over USB.

Run from the repo folder with the project Python. Close the app's USB connection first: one program at a
time can hold the COM port (the app's Connect tab has the same commands under "Card on the Teensy").
On a Mac: .venv/bin/python instead of .venv\\Scripts\\python.exe, and the port is /dev/cu.usbmodem...
(`python -m tools.bringup ports` prints it) instead of COM4.

  .venv\\Scripts\\python.exe -m tools.daqlink info --port COM4
      Wait for the logger's hello and show what it supports (commands, parser self-test, IMU clock trims).
  .venv\\Scripts\\python.exe -m tools.daqlink sessions --port COM4
      List the session folders on the card, their files and sizes, and which one is being written now.
  .venv\\Scripts\\python.exe -m tools.daqlink files S00008_56a45d72 --port COM4
      List one session's SEG####.odl files.
  .venv\\Scripts\\python.exe -m tools.daqlink download S00008_56a45d72 --port COM4 [--out DIR]
                [--burst BYTES] [--chunk BYTES] [--budget US]
      Copy a session to <sessions folder>\\S00008_56a45d72 (default C:\\Users\\<name>\\OrbitalDAQ\\sessions),
      checking every chunk and every file CRC-32; reports throughput, the logger's drops during the copy and
      (firmware 0.4.1) where the Teensy spent its time. Run it again to continue an interrupted copy.
      --chunk (512 to 4096, whole 512-byte sectors) and --budget (500 to 10000 us) are firmware 0.4.1 tuning
      knobs; leave them out for the Teensy's defaults (2048 B, 3000 us). --burst is bytes per read request
      (default 1 MB for 0.4.1, 128 kB for 0.4.0).
  .venv\\Scripts\\python.exe -m tools.daqlink put-config --port COM4 (--project microgravity | --file F)
      Send a DAQCONFIG.TXT. The Teensy checks it with its own parser and writes it only if it would use it;
      it applies at the next power-up.
  .venv\\Scripts\\python.exe -m tools.daqlink compare DOWNLOADED_FOLDER OTHER_FOLDER
      Byte-compare two copies of a session (read only, no port).
  .venv\\Scripts\\python.exe -m tools.daqlink vectors-header
      Regenerate firmware/orbital_daq_logger/cmd_vectors.h from tools/daqlink/vectors.json.
"""
import argparse
import sys
import time
from pathlib import Path

if __package__ in (None, ''):
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
    __package__ = 'tools.daqlink'

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from . import download as dl  # noqa: E402
from . import firmware_vectors, proto  # noqa: E402
from .client import CardClient, CommandError, CommandTimeout  # noqa: E402


def _mb(n):
    return f'{n / 1e6:.1f} MB'


def compare_sessions(a, b, say=print):
    """Byte-compare the SEG####.odl files of two session folders. Returns 0 when every file of `a` is equal to
    the same file in `b`. A file that is shorter in `a` but whose extra bytes in `b` are all zero is reported
    separately (an exFAT card can report a shorter size for an unclosed segment than Windows copies)."""
    a, b = Path(a), Path(b)
    files = sorted(p.name for p in a.glob('SEG*.odl'))
    if not files:
        say(f'no SEG*.odl files in {a}')
        return 2
    bad = 0
    for name in files:
        pa, pb = a / name, b / name
        if not pb.exists():
            say(f'{name}: missing in {b}')
            bad += 1
            continue
        sa, sb = pa.stat().st_size, pb.stat().st_size
        first, pos = None, 0
        with open(pa, 'rb') as fa, open(pb, 'rb') as fb:
            while pos < min(sa, sb) and first is None:
                n = min(1 << 20, min(sa, sb) - pos)
                x, y = fa.read(n), fb.read(n)
                if x != y:
                    first = pos + next(i for i in range(min(len(x), len(y))) if x[i] != y[i])
                pos += n
            zero_tail = first is None and sa < sb and not fb.read().strip(b'\0')
        if first is None and sa == sb:
            say(f'{name}: IDENTICAL ({sa} bytes)')
        elif zero_tail:
            say(f'{name}: SAME DATA; this copy is {sa} bytes, the other {sb} with only zero bytes after that')
        elif first is None:
            say(f'{name}: DIFFERENT size ({sa} vs {sb} bytes), equal for the first {min(sa, sb)} bytes')
            bad += 1
        else:
            say(f'{name}: DIFFERENT at byte {first} ({sa} vs {sb} bytes)')
            bad += 1
    extra = sorted(set(p.name for p in b.glob('SEG*.odl')) - set(files))
    for name in extra:
        say(f'{name}: only in {b}')
        bad += 1
    say(f"RESULT: {'PASS' if not bad else 'FAIL'} ({len(files)} files compared, {bad} different or missing)")
    return 0 if not bad else 1


def _client(args, transport_factory=None):
    from .link import SerialLink
    link = SerialLink(args.port, transport_factory)
    hello = link.wait_for_hello()
    if hello is None:
        link.close()
        raise CommandTimeout(f'no orbital-daq/2 hello on {args.port} in 7 s (wrong port, or not the logger)')
    commands = link.commands()
    if not commands:
        link.close()
        raise CommandError('unsupported', f"{hello.get('firmware')} accepts no PC commands (logger 0.4.0 or later "
                                          'is needed); copy sessions off the card by hand')
    if not commands['enabled']:
        link.close()
        raise CommandError('disabled', 'the logger switched its command channel off: its request parser failed '
                                       'the boot self-test; reflash the verified build')
    return link, CardClient(link), hello


def _us(n):
    return f'{n / 1e6:.2f} s'


def _pct(part, whole):
    return f'{100 * part / whole:.0f}%' if whole else 'n/a'


def teensy_lines(report):
    """Plain-text lines for the Teensy's timing of a download (report['teensy'], orbital-cmd/2), or a note."""
    t = report.get('teensy')
    tuning = report.get('tuning') or {}
    head = (f"tuning: {tuning.get('protocol', '?')}, burst {tuning.get('burst')} B, chunk "
            f"{tuning.get('chunk') or 'default'}, budget {tuning.get('budget') or 'default'}")
    if not t:
        return [head, 'Teensy timing: not reported (orbital-cmd/1 firmware, or every file was skipped)']
    us = t['us']
    rest = max(0, us - t['sd_us'] - t['enc_us'] - t['usb_wait_us'] - t['pause_us'])
    lines = [head + f" (Teensy used chunk {t['chunk']} B, budget {t['budget_us']} us)",
             f"Teensy timing over {t['bursts']} read requests: busy {_us(us)}, "
             f"{t['bytes'] / us if us else 0:.2f} MB/s while busy",
             f"  SD reads {_us(t['sd_us'])} ({_pct(t['sd_us'], us)}, longest {t['sd_max_us'] / 1000:.2f} ms); "
             f"encode and copy {_us(t['enc_us'])} ({_pct(t['enc_us'], us)}); waiting for USB room "
             f"{_us(t['usb_wait_us'])} ({_pct(t['usb_wait_us'], us)}, {t['usb_waits']} of {t['lines']} lines waited)",
             f"  ring pauses {_us(t['pause_us'])} ({t['pauses']}); rest of the loop {_us(rest)} ({_pct(rest, us)}); "
             f"{t['lines'] / t['passes'] if t['passes'] else 0:.1f} lines per loop pass ({t['passes']} passes, "
             f"{t['budget_ends']} ended by the budget); ring max {t['ring_max']} B of 262144"]
    seconds = report.get('seconds') or 0
    if seconds:
        gap = max(0.0, seconds - us / 1e6)
        lines.append(f"  PC side: {seconds:.1f} s in all, {gap:.2f} s ({_pct(gap, seconds)}) outside Teensy read "
                     'requests (request round trips, file checks, CRC requests)')
    return lines


def _default_out():
    from daq_settings import load_settings
    return dl.sessions_dir(load_settings().data_dir)


def run(args, say=print, transport_factory=None):
    if args.command == 'vectors-header':
        say(f'wrote {firmware_vectors.write_header()}')
        return 0
    if args.command == 'motor-vectors-header':
        from . import motor_proto
        say(f'wrote {motor_proto.write_header()}')
        return 0
    if args.command == 'compare':
        return compare_sessions(args.a, args.b, say)
    link, client, hello = _client(args, transport_factory)
    try:
        if args.command == 'info':
            c = link.commands()
            say(f"{hello.get('device_id')} {hello.get('firmware')}, session {hello.get('session')}")
            say(f"commands: {c['protocol']} {'enabled' if c['enabled'] else 'DISABLED'}: {', '.join(c['ops'])}")
            say(f"request parser self-test: {c['selftest']['checks'] - c['selftest']['failed']} of "
                f"{c['selftest']['checks']} passed; read bursts up to {c['max_read']} bytes, {c['chunk']} per line")
            if c.get('knobs'):
                low, high, step = c['chunk_range']
                say(f"download tuning knobs: --chunk {low} to {high} in steps of {step} (default {proto.CHUNK}), "
                    f"--budget {c['budget_range_us'][0]} to {c['budget_range_us'][1]} us (default {proto.BUDGET_US})")
            else:
                say('download tuning knobs: none (firmware 0.4.0)')
            trims = hello.get('imu_freq_fine') or {}
            for role in ('frame_imu', 'drill_imu'):
                value = trims.get(role)
                say(f'{role} INTERNAL_FREQ_FINE: ' + ('unknown' if value is None else
                                                     f'{value:+d} (0x{value & 0xFF:02X}, clock {value * 0.15:+.2f}%)'))
            return 0
        if args.command == 'sessions':
            listing = client.sessions()
            for s in listing['sessions']:
                mark = '  <- being written now (cannot be downloaded)' if s['current'] else ''
                say(f"{s['name']}  {s['files']:>3} files  {_mb(s['bytes']):>10}{mark}")
            say(f"{len(listing['sessions'])} sessions; current: {listing['current'] or 'none'}")
            return 0
        if args.command == 'files':
            listing = client.files(args.session)
            for f in listing['files']:
                say(f"{f['name']}  {f['bytes']} bytes")
            say(f"{len(listing['files'])} files" + ('; this session is being written now' if listing['current'] else ''))
            return 0
        if args.command == 'download':
            out = Path(args.out) if args.out else _default_out()
            before = link.stream()
            last = {'t': 0.0}

            def progress(p):
                now = time.monotonic()
                if now - last['t'] >= 1.0 or p['done'] >= p['total']:
                    last['t'] = now
                    say(f"  {p['file']}: {_mb(p['done'])} of {_mb(p['total'])}, {p['rate'] / 1e6:.2f} MB/s")

            report = dl.download_session(client, args.session, out, progress, burst=args.burst, chunk=args.chunk,
                                         budget=args.budget)
            after = link.stream()
            say(f"saved {report['folder']} ({len(report['files'])} files, {_mb(report['bytes'])}); "
                f"{report['verified']}")
            if report['rate_bytes_per_s']:
                say(f"throughput: {report['rate_bytes_per_s'] / 1e6:.2f} MB/s of file data "
                    f"({_mb(report['bytes_transferred'])} in {report['seconds']:.1f} s)")
            for line in teensy_lines(report):
                say(line)
            hb, ha = before.get('health') or {}, after.get('health') or {}
            if 'drops' in ha:
                drops = ha['drops'] - hb.get('drops', ha['drops'])
                say(f"logger during the download: ring drops +{drops} (total {ha['drops']}), ring high water "
                    f"{ha.get('ring_high_water')} B, command pauses {ha.get('cmd_pauses', 'n/a')}")
            say(f"50 Hz lines received during the download: {after['samples'] - before['samples']}, "
                f"sequence gaps +{after['gaps'] - before['gaps']}")
            from tools.serial_ports import venv_python
            say(f"stage tools take it as is: {venv_python()} -m tools.bringup stage-b --session "
                f"\"{report['folder']}\" --out <a folder outside the session>")
            return 0
        if args.command == 'put-config':
            from tools import daqconfig
            if args.file:
                data = Path(args.file).read_bytes()
                label = args.file
            else:
                import json
                project = json.loads((ROOT / 'projects' / f'{args.project}.json').read_text(encoding='utf-8'))
                data = daqconfig.generate(project).encode('ascii')
                label = f'generated from projects/{args.project}.json'
            check = daqconfig.evaluate('PRESENT', data[:daqconfig.MAX_FILE_BYTES + 1], 'default')
            say(f"DAQCONFIG.TXT ({len(data)} bytes, {label}): PC check says "
                f"{'used' if check['from_file'] else 'NOT used: ' + check['reason_text']}")
            for line in daqconfig.problem_lines(check['problems']):
                say('  problem: ' + line)
            if len(data) > proto.MAX_CONFIG_BYTES:
                say(f'refused on the PC: the logger accepts at most {proto.MAX_CONFIG_BYTES} bytes')
                return 1
            reply = client.put_config(data)
            say(f"Teensy: {reply['status'].upper()}, written {reply['written']}, used at the next power-up "
                f"{reply['used_at_next_boot']}" + (f", reason: {reply['reason']}" if reply.get('reason') else ''))
            for line in reply.get('problems', []):
                say('  problem: ' + line)
            if reply.get('old_file'):
                say(f"the previous file was kept on the card as {reply['old_file']}")
            say('it applies ' + reply.get('applies', 'at the next power-up') + '; after a replug, listen shows '
                '"DAQCONFIG.TXT from the microSD card is in use"')
            return 0 if reply['status'] == 'ok' else 1
    finally:
        client.close()
        link.close()
    return 2


def build_parser():
    ap = argparse.ArgumentParser(prog='python -m tools.daqlink', description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest='command', required=True)
    for name in ('info', 'sessions'):
        p = sub.add_parser(name)
        p.add_argument('--port', required=True)
    p = sub.add_parser('files')
    p.add_argument('session')
    p.add_argument('--port', required=True)
    p = sub.add_parser('download')
    p.add_argument('session')
    p.add_argument('--port', required=True)
    p.add_argument('--out', help='sessions folder to save into (default: next to the app data folder)')
    p.add_argument('--burst', type=int, default=None,
                   help=f'bytes per read request (default and max {proto.MAX_READ} for firmware 0.4.1, '
                        f'{dl.BURST_V1} and max {proto.MAX_READ_V1} for 0.4.0)')
    p.add_argument('--chunk', type=int, default=None,
                   help=f'firmware 0.4.1: file bytes per data line, {proto.CHUNK_MIN} to {proto.CHUNK_MAX} in steps of '
                        f'{proto.CHUNK_STEP} (default {proto.CHUNK})')
    p.add_argument('--budget', type=int, default=None,
                   help=f'firmware 0.4.1: Teensy microseconds of download work per loop pass while its ring buffer is '
                        f'nearly empty, {proto.BUDGET_MIN_US} to {proto.BUDGET_MAX_US} (default {proto.BUDGET_US})')
    p = sub.add_parser('put-config')
    p.add_argument('--port', required=True)
    g = p.add_mutually_exclusive_group(required=True)
    g.add_argument('--project', help='generate the file from projects/<id>.json (device_config block)')
    g.add_argument('--file', help='send this DAQCONFIG.TXT')
    p = sub.add_parser('compare')
    p.add_argument('a')
    p.add_argument('b')
    sub.add_parser('vectors-header')
    sub.add_parser('motor-vectors-header')
    return ap


def main(argv=None, transport_factory=None, say=print):
    args = build_parser().parse_args(argv)
    try:
        return run(args, say, transport_factory)
    except (CommandError, CommandTimeout, OSError, ValueError) as error:
        print(f'daqlink: {error}', file=sys.stderr)
        return 2


if __name__ == '__main__':
    raise SystemExit(main())
