"""Bring-up page service for the local dashboard (/bringup): the same checks as python -m tools.bringup,
run in-process from buttons instead of typed commands.

What it does:
- lists session folders (S#####_xxxxxxxx, copied off the microSD card) under a sessions root the user
  chose, reading only the first header of each; every path is validated to stay inside that root;
- runs one check at a time in a worker thread: the session stages through the CLI's own dispatch
  (tools/bringup/__main__.run with the CLI parser), Step 0 through live.ports (lists ports, never
  opens one), and the listen check and Stage C push test on the dashboard's existing data link
  (SerialAcquisition taps through live.StreamSession), so a port is never opened a second time;
- saves every result where the CLI saves it (beside the session in a bringup folder; live checks in
  the home folder's OrbitalDAQ-bringup) and reads those files back as progress memory.

What it never does: flash, upload, reboot or program the board, start another process, open a serial
port, or send anything to a device. The flash command is only shown as text for the user to copy into
a terminal, where the flash script asks its two safety questions.
"""
import json
import re
import sys
import threading
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path

from tools.app.paths import resource_root
from tools.daqlink.download import sessions_dir
from tools.daqlog import codec, reader

from . import __main__ as cli
from . import decode, live, report

# The repo folder, or the unpacked bundle inside OrbitalDAQ.exe. Read-only: the wiring document is
# read from here, and sessions folders inside it are refused.
ROOT = resource_root()
WIRING_DOC = ROOT / 'docs' / 'WIRING_BENCH.md'
# The default sessions folder is the one session downloads go to (tools/daqlink/download.sessions_dir:
# C:\Users\<name>\OrbitalDAQ\sessions beside the runs folder), so a download lands where the checks look.
# DEFAULT_ROOT_TEXT is the fallback when the service has no data folder (default data folder assumed).
DEFAULT_ROOT_TEXT = '~/OrbitalDAQ/sessions'
# Until 2026-11-27 the page defaulted to this folder and stored it in the browser even when the user never
# chose it. web/bringup.js treats exactly this stored text as "not chosen" and shows the new default;
# any other stored folder is the user's choice and is kept. No folder is moved or deleted.
OLD_DEFAULT_ROOT_TEXT = '~/OrbitalDAQ-sessions'
SESSION_TIMEOUT_S = 600.0
MAX_LISTED = 400
MAX_RESULT_FILES = 1500
HEADER_READ_BLOCKS = 64

# Shown as text only (copied by the user into a terminal). Nothing in the server runs it.
FLASH_DISPLAY = '.venv\\Scripts\\python.exe tools\\flash_teensy_logger.py'
FLASH_NOTE = ('Run it in PowerShell from the repo folder. The flash script asks two safety questions in the '
              'terminal: answer yes (the Teensy is on USB power only) and no (no motor driver is connected). '
              'Without --i-have-the-board it only prints the plan. This page never flashes the board.')
if sys.platform == 'darwin':     # same script on a Mac: Terminal, the .venv/bin/python spelling of the path
    FLASH_DISPLAY = FLASH_DISPLAY.replace('\\', '/').replace('Scripts/python.exe', 'bin/python')
    FLASH_NOTE = FLASH_NOTE.replace('in PowerShell', 'in Terminal')
elif sys.platform != 'win32':   # tools/setup_firmware_tools.py pins the toolchain for Windows and macOS only
    FLASH_NOTE += (' Compiling and flashing are set up on Windows and macOS only: flash there, then come back to '
                   'this computer for the checks.')

VARIANTS = {
    'synth': 'SYNTH build: generated data, no sensors needed (Stage A)',
    'stall_synth': 'stall-test build: SYNTH plus a 250 ms SD stall every 10 s (Stage A stall check only)',
    'default': 'real-sensor build, status polling, no solder (Stages B to E; drill IMU on Wire1 at 833 Hz)',
    'drill_spi': 'drill IMU on SPI at 1666 Hz (Stage D, only after the board is soldered at the Makerspace)',
}

STAGES = [
    {'id': 'step0', 'title': 'Step 0: find the board', 'short': 'Find the board',
     'wiring': ['Nothing to wire.', 'Plug the Teensy 4.1 into the laptop with a micro-USB cable that carries data '
                '(charge-only cables are common).',
                'A brand new Teensy runs a blink program and may show no port at all. That is fine: go to Stage A '
                'and flash.'],
     'wiring_section': None, 'variants': [], 'checks': ['ports'], 'expect': [],
     'steps': ['Click List ports. It only lists ports; it never opens one.',
               'PASS looks like "Teensy found COM5 (USB 16C0:0483)" on Windows, or "Teensy found '
               '/dev/cu.usbmodem... (USB 16C0:0483)" on a Mac. Note the port name.']},
    {'id': 'stage-a', 'title': 'Stage A: bare Teensy plus SD card', 'short': 'Bare Teensy + SD',
     'wiring': ['Nothing is wired. Only the microSD card goes into the Teensy slot (contacts facing the board, '
                'pushed in until flush).'],
     'wiring_section': 'Stage A', 'variants': ['synth', 'stall_synth'], 'checks': ['listen', 'session'],
     'expect': [],
     'steps': ['Flash the SYNTH build (command below, in a terminal).',
               'Wait 5 s, open Connect data link on the mission or Connections page, then run the Listen check '
               'here. Expect provenance SYNTHETIC (by design), golden_ok, sd_ok, about 50 lines/s.',
               'Leave it logging at least 30 minutes, unplug USB, copy the session folder off the card into the '
               'sessions folder, pick it below and run the 30-minute log check.',
               'Power cuts: 10 unplug/replug cycles, copy the whole ODL folder into a new folder holding only '
               'those 11 sessions, pick that folder with the power-cut check.',
               'Stall test: flash the stall-test build, log at least 2 minutes, copy, run the stall check.']},
    {'id': 'stage-b', 'title': 'Stage B: frame IMU on Wire', 'short': 'Frame IMU',
     'wiring': ['Unplug USB first. Frame IMU (Adafruit ISM330DHCX) on Wire with its STEMMA QT cable: blue SDA to '
                'pin 18, yellow SCL to pin 19, red to 3.3 V, black to GND (colours UNVERIFIED until checked). '
                '3.3 V only.'],
     'wiring_section': 'Stage B', 'variants': ['default'], 'checks': ['listen', 'session'],
     'expect': ['frame_imu'],
     'steps': ['Flash the real-sensor build (default).',
               'Connect the data link and run the Listen check: frame IMU should be live; other devices ABSENT.',
               'Record: bench completely still, plug in, hands off at least 10 s, leave it 60 s, unplug. Copy the '
               'session and run the session check.']},
    {'id': 'stage-c', 'title': 'Stage C: both load cells (NAU7802 on Wire1 and Wire2)', 'short': 'Load cells',
     'wiring': ['Unplug USB first. Axial ADC on Wire1, torque ADC on Wire2, each with its load cell on the screw '
                'terminal. Check the bridge colours against the Phidgets FRC4163 datasheet first. 3.3 V only.'],
     'wiring_section': 'Stage C', 'variants': ['default'], 'checks': ['listen', 'push', 'session'],
     'expect': ['axial_adc', 'torque_adc'],
     'steps': ['Connect the data link and run the Listen check.',
               'Run the guided push test: hands off during the countdown, then push the named cell firmly when '
               'the page says PUSH. PASS needs a change of at least 20 times the resting noise (and 1000 counts).',
               'Record: hands off 10 s; push the axial cell 3 s, release; wait 3 s; push the torque cell 3 s, '
               'release; wait 10 s; unplug. Copy and run the session check.']},
    {'id': 'stage-d', 'title': 'Stage D: drill IMU on Wire1 (SPI after soldering)', 'short': 'Drill IMU',
     'wiring': ['Unplug USB first. Drill IMU (second Adafruit ISM330DHCX) on Wire1 with its STEMMA QT cable, '
                'daisy-chained from the axial NAU7802 board or wired to pins 17 (SDA) and 16 (SCL). No solder. '
                'After soldering at the Makerspace it moves to SPI with the drill_spi build.'],
     'wiring_section': 'Stage D', 'variants': ['default', 'drill_spi'], 'checks': ['listen', 'session'],
     'expect': ['drill_imu'],
     'steps': ['Connect the data link and run the Listen check.',
               'Record: still bench, 60 s, unplug, copy, run the session check. The check reads the bus (Wire1 or '
               'SPI) from the session header, so the same check covers both builds.']},
    {'id': 'stage-e', 'title': 'Stage E: power sensor and RPM/Hall input (motor OFF)', 'short': 'Power + RPM input',
     'wiring': ['Unplug USB first. ACS37800 Qwiic board on the Wire chain, nothing on its high-current terminals. '
                'Optional Hall sensor output to pin 2 (open-collector or 3.3 V output only). The motor driver stays '
                'disconnected.'],
     'wiring_section': 'Stage E', 'variants': ['default'], 'checks': ['listen', 'session'],
     'expect': ['power', 'rpm'],
     'steps': ['Record: plug in, wave the magnet past the Hall sensor 5 times, wait 20 s, unplug, copy, run the '
               'session check with "magnet waved" ticked.',
               'Stop after this stage: running the motor needs a separate team approval.']},
]
STAGE_IDS = {s['id'] for s in STAGES}
SESSION_STAGES = ('stage-a', 'stage-b', 'stage-c', 'stage-d', 'stage-e')
KNOWN_DEVICES = ('frame_imu', 'drill_imu', 'axial_adc', 'torque_adc', 'power', 'rpm')


class BringupError(ValueError):
    """Bad request (400)."""


class NotFound(LookupError):
    """Missing file or folder (404)."""


class Busy(RuntimeError):
    """Another check is running (409)."""


# ---------------------------------------------------------------------------
# Plan (stage cards)

def flash_command(variant):
    if variant not in VARIANTS:
        raise BringupError(f'unknown firmware variant {variant!r}')
    return f'{FLASH_DISPLAY} --variant {variant} --i-have-the-board'


def _clean(text):
    return text.replace('**', '').replace('`', '').strip()


def wiring_sections(path=WIRING_DOC):
    """Parse docs/WIRING_BENCH.md into {'Stage B': {'text': [...], 'tables': [...]}}. Read-only."""
    try:
        lines = Path(path).read_text(encoding='utf-8').splitlines()
    except OSError:
        return {}
    sections, current, name = {}, None, None
    table = None
    caption = None
    for raw in lines + ['']:
        line = raw.rstrip()
        if line.startswith('## '):
            heading = line[3:].strip()
            m = re.match(r'(Stage [A-E])\b', heading)
            name = m.group(1) if m else None
            current = sections.setdefault(name, {'heading': heading, 'text': [], 'tables': []}) if name else None
            table, caption = None, None
            continue
        if current is None:
            continue
        if line.startswith('|'):
            cells = [_clean(c) for c in line.strip().strip('|').split('|')]
            if all(re.fullmatch(r':?-{3,}:?', c) for c in cells):
                continue
            if table is None:
                table = {'caption': caption, 'header': cells, 'rows': []}
                current['tables'].append(table)
            else:
                table['rows'].append(cells)
            continue
        table = None
        if line.strip():
            text = _clean(line)
            caption = text if text.endswith(':') else None
            if not text.endswith(':'):
                current['text'].append(text)
    return sections


def default_root(data_dir=None):
    """The default sessions folder: where session downloads go for this data folder, else the default."""
    return str(sessions_dir(data_dir)) if data_dir is not None else DEFAULT_ROOT_TEXT


def plan(data_dir=None):
    wiring = wiring_sections()
    out = []
    for s in STAGES:
        card = {k: v for k, v in s.items() if k != 'wiring_section'}
        sec = wiring.get(s['wiring_section']) if s['wiring_section'] else None
        card['wiring_doc'] = {'heading': sec['heading'], 'tables': sec['tables'], 'text': sec['text'][:6]} \
            if sec else None
        card['firmware'] = [{'variant': v, 'label': VARIANTS[v], 'command': flash_command(v)} for v in s['variants']]
        out.append(card)
    return {'stages': out, 'flash_note': FLASH_NOTE, 'default_root': default_root(data_dir),
            'old_default_root': OLD_DEFAULT_ROOT_TEXT,
            'wiring_doc_url': '/bringup/wiring', 'variants': VARIANTS,
            'devices': {d: decode.FRIENDLY.get(d, d) for d in KNOWN_DEVICES}}


# ---------------------------------------------------------------------------
# Paths

def _inside(child, parent):
    try:
        child.relative_to(parent)
        return True
    except ValueError:
        return False


def resolve_root(raw, create=False):
    """Validate the sessions root the browser sends with each request. It must be an absolute folder (after
    ~ expansion) outside the repository. create=True makes it (one level) if it does not exist."""
    if not isinstance(raw, str) or not raw.strip():
        raise BringupError('choose a sessions folder first')
    if len(raw) > 1024 or '\x00' in raw:
        raise BringupError('sessions folder path is not valid')
    path = Path(raw.strip()).expanduser()
    if not path.is_absolute():
        raise BringupError('the sessions folder must be a full path, for example C:\\Users\\you\\OrbitalDAQ\\sessions')
    path = path.resolve()
    if _inside(path, ROOT.resolve()):
        raise BringupError('the sessions folder must be outside the repository folder')
    if not path.exists():
        if not create:
            raise NotFound(f'folder does not exist yet: {path}')
        if not path.parent.is_dir():
            raise BringupError(f'the parent folder does not exist: {path.parent}')
        path.mkdir(exist_ok=True)
    if not path.is_dir():
        raise BringupError(f'not a folder: {path}')
    return path


def resolve_session(root, rel):
    """A folder strictly inside root, given as a path relative to root. Rejects absolute paths, drive
    letters, '..' and anything that resolves outside (symlinks included)."""
    if not isinstance(rel, str) or not rel.strip():
        raise BringupError('pick a session folder first')
    rel = rel.strip().replace('\\', '/')
    parts = [p for p in rel.split('/') if p not in ('', '.')]
    if (rel.startswith('/') or re.match(r'^[A-Za-z]:', rel) or not parts or any(p == '..' for p in parts)
            or any(':' in p for p in parts)):
        raise BringupError('session path must be a folder inside the sessions folder')
    target = root.joinpath(*parts).resolve()
    if target == root or not _inside(target, root):
        raise BringupError('session path must be a folder inside the sessions folder')
    if not target.exists():
        raise NotFound(f'session folder not found: {rel}')
    if not target.is_dir():
        raise BringupError(f'not a folder: {rel}')
    return target


def _rel(root, path):
    return Path(path).relative_to(root).as_posix()


# ---------------------------------------------------------------------------
# Session listing (reads only the first header of the first segment)

def read_first_header(folder):
    segs = sorted(p for p in folder.iterdir() if p.is_file() and reader.SEGMENT_RE.match(p.name))
    if not segs:
        return None, 'no SEG####.odl files'
    try:
        with open(segs[0], 'rb') as f:
            data = f.read(codec.BLOCK_SIZE * HEADER_READ_BLOCKS)
    except OSError as error:
        return None, f'unreadable: {error}'
    n = len(data) // codec.BLOCK_SIZE
    if n == 0 or not codec.block_crc_ok(data, 0):
        return None, 'first block is not a valid ODL1 block'
    h0 = codec.decode_block_header(data, 0)
    if h0['magic'] != codec.MAGIC or not h0['flags'] & codec.FLAG_HEADER:
        return None, 'first block is not an ODL1 header'
    text = [data[codec.PAYLOAD_OFFSET:codec.PAYLOAD_OFFSET + h0['bytes_used']]]
    for i in range(1, n):
        off = i * codec.BLOCK_SIZE
        if not codec.block_crc_ok(data, off):
            break
        h = codec.decode_block_header(data, off)
        if (h['session_id'] != h0['session_id'] or h['block_seq'] != h0['block_seq'] + i
                or (h['flags'] & (codec.FLAG_HEADER | codec.FLAG_CONTINUATION))
                != (codec.FLAG_HEADER | codec.FLAG_CONTINUATION)):
            break
        text.append(data[off + codec.PAYLOAD_OFFSET:off + codec.PAYLOAD_OFFSET + h['bytes_used']])
    try:
        header = json.loads(b''.join(text).decode('utf-8'))
    except ValueError:
        return None, 'header longer than the listing reads, or not valid JSON'
    return (header if isinstance(header, dict) else None), None


def build_variant(build):
    flags = dict(re.findall(r'ORBITAL_([A-Z0-9_]+)=(\d)', build or ''))
    if not flags:
        return 'unknown'
    if flags.get('SYNTH') == '1':
        return 'stall_synth' if flags.get('STALL_TEST') == '1' else 'synth'
    if flags.get('DRILL_IMU_SPI') == '1':
        return 'drill_spi'
    if flags.get('DRILL_IMU_I2C') == '1':
        return 'drill_i2c (old firmware, data-ready interrupts)'
    return 'default'


def describe_session(root, folder):
    files = [p for p in folder.iterdir() if p.is_file()]
    segs = [p for p in files if reader.SEGMENT_RE.match(p.name)]
    mtimes = [p.stat().st_mtime for p in segs] or [folder.stat().st_mtime]
    header, problem = read_first_header(folder)
    fw = (header or {}).get('firmware') or {}
    m = reader.SESSION_DIR_RE.match(folder.name)
    return {'kind': 'session', 'path': _rel(root, folder), 'name': folder.name,
            'session_number': int(m.group(1)) if m else None, 'segments': len(segs),
            'bytes': sum(p.stat().st_size for p in files), 'modified': max(mtimes),
            'modified_utc': datetime.fromtimestamp(max(mtimes), timezone.utc).isoformat(timespec='seconds'),
            'firmware_name': fw.get('name'), 'firmware_version': fw.get('version'),
            'variant': build_variant(fw.get('build')) if header else None,
            'provenance': (header or {}).get('provenance'), 'header_problem': problem,
            'from_teensy': fw.get('name') == 'orbital-daq-logger'}


def list_sessions(root):
    sessions, groups = [], []
    try:
        children = sorted((p for p in root.iterdir() if p.is_dir()), key=lambda p: p.name)
    except OSError as error:
        raise BringupError(f'cannot read {root}: {error}')
    for child in children:
        if len(sessions) >= MAX_LISTED:
            break
        if reader.SESSION_DIR_RE.match(child.name):
            sessions.append(describe_session(root, child))
            continue
        if child.name == 'bringup':
            continue
        try:
            inner = sorted(p for p in child.iterdir() if p.is_dir() and reader.SESSION_DIR_RE.match(p.name))
        except OSError:
            continue
        if not inner:
            continue
        described = [describe_session(root, p) for p in inner[:MAX_LISTED]]
        sessions.extend(described)
        groups.append({'kind': 'group', 'path': _rel(root, child), 'name': child.name,
                       'session_count': len(inner), 'modified': max(d['modified'] for d in described),
                       'modified_utc': max(d['modified_utc'] for d in described)})
    sessions.sort(key=lambda s: (s['modified'], s['path']), reverse=True)
    groups.sort(key=lambda g: (g['modified'], g['path']), reverse=True)
    return {'root': str(root), 'exists': True, 'sessions': sessions, 'groups': groups,
            'truncated': len(sessions) >= MAX_LISTED}


# ---------------------------------------------------------------------------
# Progress memory (saved JSON results)

def _card_and_check(data):
    dash = (data.get('facts') or {}).get('dashboard') or {}
    if dash.get('card') in STAGE_IDS and dash.get('check'):
        return dash['card'], dash['check']
    stage = data.get('stage')
    if stage == 'ports':
        return 'step0', 'ports'
    if stage == 'listen':
        return 'stage-a', 'listen'      # a CLI listen result does not say which stage it was for
    if stage in SESSION_STAGES:
        return stage, 'session'
    return None, None


def _summary(path, data, root):
    dash = (data.get('facts') or {}).get('dashboard') or {}
    out = {'path': str(path), 'created_utc': data.get('created_utc'), 'result': data.get('result'),
           'title': data.get('title'), 'target': data.get('target'), 'failed': data.get('failed'),
           'warnings': data.get('warnings'), 'synthetic': bool(data.get('synthetic') or data.get('rehearsal')),
           'label': data.get('label'), 'options': dash.get('options')}
    folder = Path(path).parent.parent
    if root is not None and Path(path).parent.name == 'bringup' and folder != root and _inside(folder, root):
        out['session'] = _rel(root, folder)
    return out


def result_files(root, live_dir):
    files = []
    if root is not None:
        files += list(root.glob('*/bringup/*.json')) + list(root.glob('*/*/bringup/*.json'))
    if live_dir is not None and Path(live_dir).is_dir():
        files += list(Path(live_dir).glob('*.json'))
    files = [f for f in files if f.is_file()]
    files.sort(key=lambda f: f.stat().st_mtime, reverse=True)
    return files[:MAX_RESULT_FILES]


def load_result_file(path):
    try:
        data = json.loads(Path(path).read_text(encoding='utf-8'))
    except (OSError, ValueError):
        return None
    if not isinstance(data, dict) or data.get('tool') != 'tools/bringup':
        return None
    return data


def progress(root, live_dir):
    latest = {}
    for path in result_files(root, live_dir):
        data = load_result_file(path)
        if data is None:
            continue
        card, check = _card_and_check(data)
        if card is None:
            continue
        key = f'{card}/{check}'
        summary = _summary(path, data, root)
        if key not in latest or (summary['created_utc'] or '') > (latest[key]['created_utc'] or ''):
            latest[key] = summary
    return {'root': str(root) if root else None, 'live_dir': str(live_dir) if live_dir else None, 'latest': latest}


# ---------------------------------------------------------------------------
# Option validation (mirrors the CLI options)

def _bool(options, key):
    value = options.get(key, False)
    if not isinstance(value, bool):
        raise BringupError(f'{key} must be true or false')
    return value


def _number(options, key, default, low, high, integer=False):
    value = options.get(key, default)
    if value is None or value == '':
        return default
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise BringupError(f'{key} must be a number')
    if integer and int(value) != value:
        raise BringupError(f'{key} must be a whole number')
    if not low <= value <= high:
        raise BringupError(f'{key} must be between {low:g} and {high:g}')
    return int(value) if integer else float(value)


def _choice(options, key, default, choices):
    value = options.get(key, default)
    if value not in choices:
        raise BringupError(f'{key} must be one of {", ".join(choices)}')
    return value


def session_argv(card, folder, options):
    """CLI arguments for a session stage, built from validated options only."""
    argv = [card, '--session', str(folder)]
    if _bool(options, 'rehearsal'):
        argv.append('--rehearsal')
    if card == 'stage-a':
        mode = _choice(options, 'mode', 'log', ('log', 'stall', 'power_cuts'))
        if mode == 'power_cuts':
            argv += ['--power-cuts', str(_number(options, 'power_cuts', 10, 1, 100, integer=True))]
        else:
            if mode == 'stall':
                argv.append('--stall')
            default = 2.0 if mode == 'stall' else 30.0
            argv += ['--min-minutes', repr(_number(options, 'min_minutes', default, 0.01, 1440))]
    else:
        argv += ['--rate-tolerance', repr(_number(options, 'rate_tolerance', 0.02, 0.001, 0.2))]
    if card == 'stage-c':
        argv += ['--cell', _choice(options, 'cell', 'both', ('both', 'axial', 'torque'))]
        if _bool(options, 'no_push'):
            argv.append('--no-push')
        cap = _number(options, 'capacity_n', None, 0.001, 1e6)
        if cap is not None:
            argv += ['--capacity-n', repr(cap)]
        argv += ['--mv-per-v', repr(_number(options, 'mv_per_v', 2.0, 0.1, 20.0))]
    if card == 'stage-e' and _bool(options, 'expect_hall'):
        argv.append('--expect-hall')
    return argv


def clean_options(options):
    return {k: v for k, v in options.items() if isinstance(v, (bool, int, float, str)) and len(str(v)) < 64}


# ---------------------------------------------------------------------------
# Jobs (one check at a time)

class Job:
    def __init__(self, card, check, clock):
        self.id = uuid.uuid4().hex
        self.card = card
        self.check = check
        self.clock = clock
        self.started = clock()
        self.started_utc = datetime.now(timezone.utc).isoformat(timespec='seconds')
        self.ended = None
        self.status = 'running'
        self.cancel = threading.Event()
        self.phase_info = None
        self.messages = []
        self.result = None
        self.saved = None
        self.error = None
        self.thread = None
        self.timeout_s = None

    def say(self, message):
        self.messages = (self.messages + [str(message)])[-12:]

    def phase(self, name, seconds, message):
        self.phase_info = {'name': name, 'seconds': float(seconds), 'message': message, 'started': self.clock()}
        self.say(message)

    def finish(self, status):
        if self.status == 'running':
            self.status = status
        self.ended = self.clock()

    def snapshot(self):
        now = self.clock()
        out = {'id': self.id, 'card': self.card, 'check': self.check, 'status': self.status,
               'started_utc': self.started_utc, 'elapsed_s': round((self.ended or now) - self.started, 2),
               'messages': list(self.messages), 'result': self.result, 'saved': self.saved, 'error': self.error,
               'stopping': self.thread is not None and self.thread.is_alive() and self.status != 'running'}
        if self.phase_info and self.status == 'running':
            p = self.phase_info
            out['phase'] = {'name': p['name'], 'message': p['message'], 'seconds': p['seconds'],
                            'remaining_s': round(max(0.0, p['seconds'] - (now - p['started'])), 2)}
        return out


class BringupService:
    """Owned by the HTTP server. acquisition() returns the dashboard's SerialAcquisition (or None)."""

    def __init__(self, acquisition=None, live_dir=None, lister=None, session_timeout_s=SESSION_TIMEOUT_S,
                 clock=time.monotonic, data_dir=None):
        self.acquisition = acquisition or (lambda: None)
        self.data_dir = data_dir or (lambda: None)   # () -> the app's current data folder, for default_root
        self.live_dir = Path(live_dir) if live_dir else report.default_result_dir(None)
        self.lister = lister
        self.session_timeout_s = session_timeout_s
        self.clock = clock
        self.lock = threading.Lock()
        self.job = None

    # --- read-only views
    def plan(self):
        return plan(self.data_dir())

    def sessions(self, root_raw, create=False):
        try:
            root = resolve_root(root_raw, create)
        except NotFound:
            return {'root': str(Path(root_raw.strip()).expanduser()), 'exists': False, 'sessions': [], 'groups': []}
        return list_sessions(root)

    def progress(self, root_raw):
        root = None
        if root_raw:
            try:
                root = resolve_root(root_raw)
            except NotFound:
                root = None
        return progress(root, self.live_dir)

    def load_result(self, root_raw, path_raw):
        if not isinstance(path_raw, str) or not path_raw:
            raise BringupError('result path missing')
        path = Path(path_raw).resolve()
        allowed = False
        if root_raw:
            try:
                root = resolve_root(root_raw)
                allowed = _inside(path, root) and path.parent.name == 'bringup'
            except NotFound:
                pass
        allowed = allowed or path.parent == self.live_dir.resolve()
        if not allowed or path.suffix.lower() != '.json':
            raise BringupError('only saved bring-up results in the sessions folder or OrbitalDAQ-bringup can be read')
        if not path.is_file():
            raise NotFound('result file not found')
        data = load_result_file(path)
        if data is None:
            raise BringupError('not a bring-up result file')
        return {'path': str(path), 'result': data}

    def data_link(self):
        acq = self.acquisition()
        if acq is None or not hasattr(acq, 'add_tap'):
            return {'connected': False, 'state': 'UNAVAILABLE', 'port': None, 'provenance': None, 'protocol': None}
        with acq.lock:
            definition = getattr(acq, 'definition', None) or {}
            state = getattr(acq, 'state', 'UNKNOWN')
            thread = getattr(acq, 'thread', None)
            alive = thread is not None and thread.is_alive()
            return {'connected': alive and state not in ('DISCONNECTED', 'ERROR'), 'state': state,
                    'port': getattr(acq, 'port', None), 'provenance': definition.get('provenance'),
                    'protocol': definition.get('protocol')}

    def status(self):
        with self.lock:
            job = self._check_timeout()
            return {'job': job.snapshot() if job else None, 'data_link': self.data_link()}

    def _check_timeout(self):
        job = self.job
        if job and job.status == 'running' and job.timeout_s and self.clock() - job.started > job.timeout_s:
            job.cancel.set()
            job.error = f'the check took longer than {job.timeout_s:g} s and was stopped; its result is discarded'
            job.finish('timeout')
        return job

    def cancel(self):
        with self.lock:
            job = self._check_timeout()
            if job and job.status == 'running':
                job.cancel.set()
                job.error = 'cancelled by the user; nothing was saved'
                job.finish('cancelled')
            return {'job': job.snapshot() if job else None, 'data_link': self.data_link()}

    # --- running
    def start(self, payload):
        card = payload.get('card')
        check = payload.get('check')
        options = payload.get('options') or {}
        if card not in STAGE_IDS:
            raise BringupError('unknown stage card')
        if not isinstance(options, dict):
            raise BringupError('options must be an object')
        stage = next(s for s in STAGES if s['id'] == card)
        if check not in stage['checks']:
            raise BringupError(f'{card} has no {check!r} check (available: {", ".join(stage["checks"])})')
        prepared = self._prepare(card, check, payload, options, stage)
        with self.lock:
            job = self._check_timeout()
            if job and job.thread is not None and job.thread.is_alive():
                if job.status == 'running':
                    raise Busy('another check is running; wait for it or cancel it first')
                raise Busy('the previous check is still stopping; try again in a moment')
            job = Job(card, check, self.clock)
            job.timeout_s = prepared['timeout']
            job.thread = threading.Thread(target=self._worker, args=(job, prepared), daemon=True,
                                          name='bringup-check')
            self.job = job
            job.thread.start()
            return {'job': job.snapshot(), 'data_link': self.data_link()}

    def _prepare(self, card, check, payload, options, stage):
        rehearsal = _bool(options, 'rehearsal')
        prepared = {'card': card, 'check': check, 'rehearsal': rehearsal, 'options': clean_options(options)}
        if check == 'ports':
            prepared['timeout'] = 30.0
            return prepared
        if check in ('listen', 'push'):
            acq = self.acquisition()
            if acq is None or not self.data_link()['connected']:
                raise BringupError('No data link is connected. Use Connect data link on the mission page or the '
                                   'Connections page first; this page never opens the port itself.')
            prepared['acq'] = acq
            if check == 'listen':
                prepared['seconds'] = _number(options, 'seconds', 20.0, 2.0, 120.0)
                expect = options.get('expect', stage['expect'])
                if not isinstance(expect, list) or any(d not in KNOWN_DEVICES for d in expect):
                    raise BringupError('expect must list known devices only')
                prepared['expect'] = expect
                prepared['timeout'] = prepared['seconds'] + 30.0
            else:
                cell = _choice(options, 'cell', 'both', ('both', 'axial', 'torque'))
                prepared['channels'] = cli.PUSH_CHANNELS[cell]
                prepared['expect'] = list(cli.CELL_DEVICES[cell])
                prepared['seconds'] = _number(options, 'settle_s', 5.0, 2.0, 30.0)
                prepared['rest_s'] = _number(options, 'rest_s', 5.0, 1.0, 10.0)
                prepared['push_s'] = _number(options, 'push_s', 5.0, 1.0, 10.0)
                prepared['timeout'] = (prepared['seconds'] + len(prepared['channels'])
                                       * (prepared['rest_s'] + prepared['push_s']) + 30.0)
            return prepared
        # session check
        root = resolve_root(payload.get('root'))
        folder = resolve_session(root, payload.get('session'))
        argv = session_argv(card, folder, options)
        parser = cli.build_parser()
        try:
            args = parser.parse_args(argv)
        except SystemExit:
            raise BringupError('options rejected by the bring-up command line parser')
        prepared.update(args=args, root=root, folder=folder, session_rel=_rel(root, folder),
                        timeout=self.session_timeout_s)
        return prepared

    def _worker(self, job, p):
        try:
            res, save_kw = self._execute(job, p)
            res.facts['dashboard'] = {'card': p['card'], 'check': p['check'], 'session': p.get('session_rel'),
                                      'options': p['options'], 'source': 'dashboard /bringup'}
            with self.lock:
                if self.job is job:
                    self._check_timeout()
                if job.status != 'running' or job.cancel.is_set():
                    return                   # cancelled or timed out: discard, never save
            path = report.save(res, **save_kw)
            with self.lock:
                if job.status != 'running':
                    try:
                        path.unlink()        # cancelled while saving
                    except OSError:
                        pass
                    return
                job.result = res.to_dict()
                job.saved = str(path)
                job.finish('done')
        except live.Cancelled:
            with self.lock:
                job.finish('cancelled')
        except Exception as error:           # report every failure to the page instead of hanging
            with self.lock:
                job.error = f'{type(error).__name__}: {error}'
                job.finish('error')
        finally:
            with self.lock:
                if job.ended is None:
                    job.ended = self.clock()

    def _execute(self, job, p):
        check = p['check']
        if check == 'ports':
            job.say('Listing serial ports (none is opened)')
            res = live.ports(self.lister)
            return res, {'out': self.live_dir}
        if check in ('listen', 'push'):
            acq = p['acq']
            target = f'dashboard data link {acq.port}'
            session = live.StreamSession(acq, cancel=job.cancel)
            try:
                if check == 'listen':
                    res = live.listen_result(target, 'live USB check (read-only, dashboard data link)')
                    job.phase('listen', p['seconds'], f"Listening to the data link for {p['seconds']:g} s")
                    live.listen_session(res, session, p['seconds'], p['expect'], p['rehearsal'])
                else:
                    res = report.StageResult('stage-c', 'load-cell push test (live, dashboard data link)', target)
                    res.next_on_pass = ('Push test passed. Now record the Stage C session (hands off 10 s, push each '
                                        'cell 3 s) and run the session check.')
                    live.run_live(res, session, 'stage-c', p['seconds'], p['expect'], p['rehearsal'],
                                  p['channels'], job.say, job.phase, p['rest_s'], p['push_s'])
            finally:
                session.close()
            res.facts['card'] = p['card']
            return res, {'out': self.live_dir}
        job.say(f"Checking {p['session_rel']}")
        res, session_dir = cli.run(p['args'], say=job.say)
        return res, {'session_dir': session_dir}
