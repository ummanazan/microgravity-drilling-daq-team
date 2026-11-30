"""The DAQCONFIG.TXT rules, written to match firmware/orbital_daq_logger/daqconfig.cpp step by step.

Read this file top to bottom: constants, then parse() (one line at a time), then evaluate() (file or
built-in defaults), then the bus-load estimate, then the sensor matching used after the boot-time
I2C scan, then generate() for the app. Every function says which C function it mirrors.

Numbers are kept as integers on purpose: the firmware has no floating point in this code, and the
same integer arithmetic here gives exactly the same answers (for example the bus load in tenths of a
percent).
"""

__all__ = [
    'FILE_NAME', 'VERSION', 'MAX_FILE_BYTES', 'MAX_LINE_CHARS', 'MAX_PROBLEMS', 'MAX_TOKEN_CHARS',
    'LOAD_LIMIT_NS', 'POLL_TICK_US', 'BUSES', 'HEADER_BUS_NAMES', 'ROLES', 'ROLE_PART', 'ROLE_LABEL',
    'PART_RATES', 'SPI_ONLY_RATES', 'PART_ADDRESSES', 'AUTO_ADDRESSES', 'PART_ADDRESS_TEXT',
    'PART_RATE_TEXT', 'ROLE_DEFAULT_RATE', 'SPI_DEFAULT_RATE', 'ISM_ODR_DIVIDER', 'ISM_ODR_CODE',
    'NAU_CRS_CODE', 'BUILDS', 'DEFAULTS', 'PROBLEM_CODES', 'PROBLEM_TEMPLATES', 'REASONS', 'REASON_TEXT',
    'FILE_STATES', 'KINDS', 'KIND_NAMES', 'MATCH_STATUSES', 'MATCH_TEMPLATES', 'NOTE_MAX', 'SETUP_FAILURES',
    'SETUP_STATUSES', 'SETUP_TEMPLATES', 'setup_note', 'VECTOR_SECTIONS',
    'WIRE0', 'WIRE1', 'WIRE2', 'SPI', 'NONE', 'FRAME', 'DRILL', 'AXIAL', 'TORQUE', 'POWER',
    'MAX_ELSEWHERE', 'HELLO_MAX_PROBLEMS', 'HELLO_MAX_DETECTED', 'selftest_check_count', 'synthetic_roles', 'hello_fields',
    'period_ns', 'poll_ticks', 'transaction_ns', 'bus_load_ns', 'load_tenths', 'parse', 'evaluate',
    'classify', 'match_role', 'problem_lines', 'role_dict', 'from_project', 'generate', 'build_for_roles',
]

# ---------------------------------------------------------------------------------------------------
# Constants (daqconfig.h)

FILE_NAME = 'DAQCONFIG.TXT'      # at the root of the microSD card
VERSION = 1
MAX_FILE_BYTES = 2048            # a bigger file is refused (the generated file is about 1.6 kB)
MAX_LINE_CHARS = 120             # longer lines are refused
MAX_PROBLEMS = 8                 # problems kept with their text; the total is always counted
MAX_TOKEN_CHARS = 16             # a wrong word is quoted back in a message, cut to this length
LOAD_LIMIT_NS = 700_000_000      # 70 % of one second: the estimated busy time allowed per bus
POLL_TICK_US = 100               # firmware poll timer tick (config.h kPollTickUs)

# Bus codes are the index in this tuple (daqconfig.h enum Bus).
BUSES = ('wire0', 'wire1', 'wire2', 'spi', 'none')
WIRE0, WIRE1, WIRE2, SPI, NONE = range(5)
HEADER_BUS_NAMES = ('Wire', 'Wire1', 'Wire2', 'SPI', 'none')   # names used in the SD header sources

# Roles (daqconfig.h enum Role); the order equals the firmware's device index (drivers.h DevIndex).
ROLES = ('frame_imu', 'drill_imu', 'axial_adc', 'torque_adc', 'power')
FRAME, DRILL, AXIAL, TORQUE, POWER = range(5)
ROLE_PART = ('ISM330DHCX', 'ISM330DHCX', 'NAU7802', 'NAU7802', 'ACS37800')
ROLE_LABEL = ('frame IMU', 'drill IMU', 'axial ADC', 'torque ADC', 'power sensor')

# Allowed output rates per part. ISM330DHCX: DS13012 Tables 43 and 46 ODR codes 0100 to 1000; 1666 Hz only on
# SPI (on I2C the drill IMU alone would keep the bus about 100 % busy). NAU7802: CTRL2 CRS codes
# (Nuvoton datasheet section 11.3). ACS37800: the firmware reads it on a fixed 50 Hz timer.
PART_RATES = {'ISM330DHCX': (104, 208, 416, 833, 1666), 'NAU7802': (10, 20, 40, 80, 320), 'ACS37800': (50,)}
SPI_ONLY_RATES = (1666,)
# Addresses a part can have (7-bit). ISM330DHCX: DS13012 5.1.1.1 (0x6A, or 0x6B with SDO/SA0 high);
# NAU7802: fixed 0x2A (datasheet 8.3.2); ACS37800: 0x60 to 0x6F (SparkFun board default 0x60).
PART_ADDRESSES = {'ISM330DHCX': (0x6A, 0x6B), 'NAU7802': (0x2A,), 'ACS37800': tuple(range(0x60, 0x70))}
# Addresses tried, in order, when the file gives none. The ACS37800 search skips 0x6A and 0x6B because
# those belong to the IMUs, which can share its bus (exactly what firmware 0.2.0 did).
AUTO_ADDRESSES = {'ISM330DHCX': (0x6A, 0x6B), 'NAU7802': (0x2A,),
                  'ACS37800': tuple(a for a in range(0x60, 0x70) if a not in (0x6A, 0x6B))}
PART_ADDRESS_TEXT = {'ISM330DHCX': '0x6A or 0x6B', 'NAU7802': '0x2A', 'ACS37800': '0x60 to 0x6F'}
PART_RATE_TEXT = {'ISM330DHCX': '104, 208, 416, 833, or 1666 on spi', 'NAU7802': '10, 20, 40, 80, 320',
                  'ACS37800': '50'}
# Rate used when a line gives none: the role's usual I2C rate, or 1666 Hz for the drill IMU on spi.
ROLE_DEFAULT_RATE = (416, 833, 320, 320, 50)
SPI_DEFAULT_RATE = 1666
# ISM330DHCX: the chip's real output rate is 6667 Hz divided by this (DS13012 Table 139: 416 Hz is
# really 416.7 Hz), used by the bus-load estimate; and the ODR code written to CTRL1_XL / CTRL2_G.
ISM_ODR_DIVIDER = {104: 64, 208: 32, 416: 16, 833: 8, 1666: 4}
ISM_ODR_CODE = {104: 0x4, 208: 0x5, 416: 0x6, 833: 0x7, 1666: 0x8}
NAU_CRS_CODE = {10: 0, 20: 1, 40: 2, 80: 3, 320: 7}

# Builds (config.h variants): default (I2C only), drill_spi (after soldering), synth (generated data).
BUILDS = ('default', 'drill_spi', 'synth')
# Built-in layout per build, role by role: (bus, address, rate_hz). Address 0 means "the usual
# addresses" (AUTO_ADDRESSES). This is firmware 0.2.0's fixed mapping (team rules of 2026-11-22: status polling, IMU bus layout).
DEFAULTS = {
    'default': ((WIRE0, 0, 416), (WIRE1, 0, 833), (WIRE1, 0, 320), (WIRE2, 0, 320), (WIRE0, 0, 50)),
    'drill_spi': ((WIRE0, 0, 416), (SPI, 0, 1666), (WIRE1, 0, 320), (WIRE2, 0, 320), (WIRE0, 0, 50)),
    # The SYNTH build describes the same layout as drill_spi (it passed Stage A that way).
    'synth': ((WIRE0, 0, 416), (SPI, 0, 1666), (WIRE1, 0, 320), (WIRE2, 0, 320), (WIRE0, 0, 50)),
}

# Problems: code names and message templates, in the order of daqconfig.h enum ProblemCode and
# daqconfig.cpp kProblemTemplates. Templates use printf conversions (%s, %u, %02X) that Python's %
# operator understands the same way.
PROBLEM_CODES = (
    'FILE_TOO_BIG', 'LINE_TOO_LONG', 'BAD_CHAR', 'NO_EQUALS', 'NO_KEY', 'NO_VALUE', 'UNKNOWN_KEY',
    'BAD_VERSION', 'DUPLICATE', 'TOO_MANY_ITEMS', 'EMPTY_ITEM', 'BAD_BUS', 'NONE_EXTRA', 'SPI_ROLE',
    'SPI_BUILD', 'BAD_ITEM', 'SPI_ADDRESS', 'TWO_ADDRESSES', 'ADDRESS_AFTER_RATE', 'BAD_ADDRESS',
    'TWO_RATES', 'BAD_RATE', 'RATE_NEEDS_SPI', 'MISSING_VERSION', 'MISSING_ROLE', 'CLASH', 'BUS_LOAD',
)
PROBLEM_TEMPLATES = (
    'file is larger than %u bytes',
    'line is longer than %u characters',
    'unexpected character (use plain ASCII text)',
    'expected key = value',
    'missing key before =',
    'missing value after =',
    "unknown key '%s'",
    'version must be 1',
    '%s given twice (first on line %u)',
    'too many items (use bus, address, rate)',
    'empty item in the value',
    "unknown bus '%s' (use wire0, wire1, wire2 or none)",
    'none takes no address or rate',
    'only drill_imu can use spi',
    'spi needs the drill_spi build',
    "cannot read '%s' (an address is hex like 0x6A, a rate is a number)",
    'spi takes no address',
    'two addresses given',
    'the address must come before the rate',
    '%s address must be %s',
    'two rates given',
    '%u Hz is not allowed for %s (allowed: %s)',
    '1666 Hz needs spi (I2C is too slow for it)',
    'version = 1 is missing',
    '%s is missing (write %s = none to switch it off)',
    '%s clashes with %s on %s at 0x%02X',
    '%s would be %u.%u%% busy (limit 70%%)',
)
P = {name: i for i, name in enumerate(PROBLEM_CODES)}

# Why the built-in defaults were used (daqconfig.h enum Reason, daqconfig.cpp kReasonText).
REASONS = ('NONE', 'NO_CARD', 'NO_FILE', 'READ_ERROR', 'INVALID', 'OVERLOAD', 'SELFTEST_FAILED',
           'SYNTH_NO_FILE', 'SYNTH_CHECKED')
REASON_TEXT = (
    '',
    'no readable microSD card, built-in defaults used',
    'no DAQCONFIG.TXT on the card, built-in defaults used',
    'DAQCONFIG.TXT could not be read, built-in defaults used',
    'DAQCONFIG.TXT has problems (listed), built-in defaults used',
    'DAQCONFIG.TXT refused: a bus would be over 70% busy, built-in defaults used',
    'the config parser failed its boot self-test, built-in defaults used',
    'SYNTH build: data is generated with the built-in layout',
    'SYNTH build: DAQCONFIG.TXT was checked but not applied; data is generated with the built-in layout',
)
# What the firmware knows about the file before parsing (daqconfig.h enum FileState).
FILE_STATES = ('NO_CARD', 'NO_FILE', 'READ_ERROR', 'PRESENT')

# What the boot-time I2C scan says answered at an address (daqconfig.h enum Kind, kKindNames).
KINDS = ('ISM330DHCX', 'LSM6DSO', 'NAU7802', 'ACS37800', 'UNKNOWN')
KIND_NAMES = ('ISM330DHCX', 'LSM6DSO-family IMU, unsupported', 'NAU7802', 'assumed ACS37800 (no ID register)',
              'unknown device')
K = {name: i for i, name in enumerate(KINDS)}

# Sensor matching results (daqconfig.h enum MatchStatus) and their note templates.
MATCH_STATUSES = ('FOUND', 'ABSENT', 'WRONG_ID', 'DISABLED', 'SPI')
MATCH_TEMPLATES = (
    '%s found on %s at 0x%02X',                     # FOUND
    '%s expected on %s at %s; %s found on %s',     # ABSENT, the part answered elsewhere
    '%s expected on %s at %s; no %s found on any bus',   # ABSENT, nowhere
    '%s expected on %s at %s; found %s at 0x%02X instead',   # WRONG_ID
    '%s switched off (none)',                       # DISABLED
    '%s on spi (CS pin 10)',                         # SPI: no scan, the SPI probe decides
)
MAX_ELSEWHERE = 4      # at most this many "found on" places are listed in one note
NOTE_MAX = 128         # daqconfig.h kNoteMax: a note is cut to NOTE_MAX - 1 characters (snprintf)

# A part the scan FOUND whose setup then failed (firmware 0.3.1, daqconfig.h enum SetupFailure,
# daqconfig.cpp kSetupStatusNames / kSetupTemplates): the status the firmware reports, and the reason
# appended to the FOUND note with the register, so a "found" note never comes with ABSENT.
SETUP_FAILURES = ('NO_ANSWER', 'WRONG_ID', 'NOT_KEPT')
SETUP_STATUSES = ('SETUP_FAILED', 'WRONG_ID', 'CONFIG_MISMATCH')
SETUP_TEMPLATES = (
    '%s; setup failed: no answer reading %s (0x%02X)',                   # NO_ANSWER
    '%s; setup failed: %s (0x%02X) read 0x%02X, expected 0x%02X',         # WRONG_ID
    '%s; setup failed: %s (0x%02X) read back 0x%02X, expected 0x%02X',    # NOT_KEPT
)


# ---------------------------------------------------------------------------------------------------
# Poll periods and bus load (daqconfig.h pollTicks, transactionNs, busLoadNs)

def period_ns(hz):
    """Sample period in nanoseconds, rounded (config.h cfg::periodNs)."""
    return (1_000_000_000 + hz // 2) // hz


def poll_ticks(hz):
    """Status-poll period in 100 us timer ticks for an output rate (team rule, 2026-11-22): the largest
    whole number of ticks that still polls at least 2.2 times per sample period. 416 Hz -> 10 ticks
    (1000 us, 2.4x); 833 Hz -> 5 (2.4x); 320 SPS -> 14 (2.23x); 1666 Hz -> 2 (3.0x)."""
    return period_ns(hz) // (2200 * POLL_TICK_US)


def transaction_ns(data_bytes, bit_ns=2600, overhead_ns=5000):
    """One register read on I2C (docs/WIRING_BENCH.md, "Bus-load budget"): START, address+W, register,
    repeated START, address+R, n data bytes, STOP = 30 + 9n bit-times, plus a fixed overhead for bus
    free time and the interrupt hand-off. Defaults are the conservative figures (2.6 us per bit at
    400 kHz, 5 us per transaction); bit_ns=2500, overhead_ns=0 gives the nominal estimate."""
    return (30 + 9 * data_bytes) * bit_ns + overhead_ns


def bus_load_ns(roles, bus, bit_ns=2600, overhead_ns=5000):
    """Estimated bus time per second, in nanoseconds (1e9 = 100 % busy), of every role on `bus`.
    roles: five (bus, address, rate[, line]) tuples. Each polled sensor costs its status polls
    (1 byte, every poll period) plus its data reads (12 bytes per IMU sample, 3 per ADC sample); the
    ACS37800 costs two 4-byte reads per sample. Each term is rounded down separately, as in C."""
    polls_per_s_numerator = 1_000_000 // POLL_TICK_US          # polls per second = this / ticks
    t_poll = transaction_ns(1, bit_ns, overhead_ns)
    total = 0
    for r, role in enumerate(roles):
        b, rate = role[0], role[2]
        if b != bus:
            continue
        part = ROLE_PART[r]
        if part == 'ISM330DHCX':
            total += polls_per_s_numerator * t_poll // poll_ticks(rate)
            total += 6667 * transaction_ns(12, bit_ns, overhead_ns) // ISM_ODR_DIVIDER[rate]
        elif part == 'NAU7802':
            total += polls_per_s_numerator * t_poll // poll_ticks(rate)
            total += rate * transaction_ns(3, bit_ns, overhead_ns)
        else:
            total += rate * 2 * transaction_ns(4, bit_ns, overhead_ns)
    return total


def load_tenths(ns):
    """Bus time per second in tenths of a percent, rounded: 641_005_825 ns -> 641 (64.1 %)."""
    return (ns + 500_000) // 1_000_000


# ---------------------------------------------------------------------------------------------------
# Parsing (daqconfig.cpp parse, parseLine, parseRole)

class _Problems:
    """Collects problems: the first MAX_PROBLEMS keep their text, all are counted (Result.add)."""

    def __init__(self):
        self.items = []      # (line, code name, text)
        self.total = 0

    def add(self, line, code, *args):
        self.total += 1
        if len(self.items) < MAX_PROBLEMS:
            self.items.append((line, PROBLEM_CODES[code], PROBLEM_TEMPLATES[code] % args))


def _token(word):
    """A word quoted back in a message: cut to MAX_TOKEN_CHARS (it is printable ASCII already)."""
    return word[:MAX_TOKEN_CHARS].decode('ascii')


def _is_hex(text):
    return all(c in b'0123456789abcdef' for c in text)


def _parse_role(role, value, spi_ok):
    """One sensor line's value, for example b'wire1, 0x6a, 833' (already lower case).
    Returns ('ok', (bus, address, rate)) or ('problem', code, args)."""
    part = ROLE_PART[role]
    items = [item.strip(b' \t') for item in value.split(b',')]
    if len(items) > 3:
        return ('problem', P['TOO_MANY_ITEMS'], ())
    if any(not item for item in items):
        return ('problem', P['EMPTY_ITEM'], ())
    if items[0] not in [b.encode() for b in BUSES]:
        return ('problem', P['BAD_BUS'], (_token(items[0]),))
    bus = BUSES.index(items[0].decode())
    if bus == NONE:
        if len(items) > 1:
            return ('problem', P['NONE_EXTRA'], ())
        return ('ok', (NONE, 0, 0))
    if bus == SPI:
        if role != DRILL:
            return ('problem', P['SPI_ROLE'], ())
        if not spi_ok:
            return ('problem', P['SPI_BUILD'], ())
    address = 0
    rate = 0
    for item in items[1:]:
        if item.startswith(b'0x'):
            digits = item[2:]
            if not (1 <= len(digits) <= 2 and _is_hex(digits)):
                return ('problem', P['BAD_ITEM'], (_token(item),))
            if bus == SPI:
                return ('problem', P['SPI_ADDRESS'], ())
            if address:
                return ('problem', P['TWO_ADDRESSES'], ())
            if rate:
                return ('problem', P['ADDRESS_AFTER_RATE'], ())
            value_ = int(digits, 16)
            if value_ not in PART_ADDRESSES[part]:
                return ('problem', P['BAD_ADDRESS'], (part, PART_ADDRESS_TEXT[part]))
            address = value_
        elif item.isdigit() and len(item) <= 5:
            if rate:
                return ('problem', P['TWO_RATES'], ())
            value_ = int(item)
            if value_ not in PART_RATES[part]:
                return ('problem', P['BAD_RATE'], (value_, part, PART_RATE_TEXT[part]))
            if value_ in SPI_ONLY_RATES and bus != SPI:
                return ('problem', P['RATE_NEEDS_SPI'], ())
            rate = value_
        else:
            return ('problem', P['BAD_ITEM'], (_token(item),))
    if rate == 0:
        rate = SPI_DEFAULT_RATE if bus == SPI else ROLE_DEFAULT_RATE[role]
    return ('ok', (bus, address, rate))


def _candidates(role, address):
    """Addresses a role may answer at: the one given, or the part's usual ones."""
    return (address,) if address else AUTO_ADDRESSES[ROLE_PART[role]]


def parse(data, build='default'):
    """Read DAQCONFIG.TXT text (bytes, or str which is encoded as UTF-8) and check it.

    Returns a dict: roles (five (bus, address, rate, line) tuples when every role was read, else None),
    problems (up to MAX_PROBLEMS (line, code, text) tuples; line 0 means the whole file),
    problem_count (all problems found) and overload (True when the only problems are bus load).
    Mirrors daqconfig.cpp parse()."""
    if isinstance(data, str):
        data = data.encode('utf-8')
    if build not in BUILDS:
        raise ValueError(f'unknown build {build!r}')
    spi_ok = build != 'default'
    problems = _Problems()
    if len(data) > MAX_FILE_BYTES:
        problems.add(0, P['FILE_TOO_BIG'], MAX_FILE_BYTES)
        return {'roles': None, 'problems': problems.items, 'problem_count': problems.total, 'overload': False}
    version_line = 0
    role_line = [0] * len(ROLES)
    parsed = [None] * len(ROLES)
    for number, raw in enumerate(data.split(b'\n'), 1):
        if raw.endswith(b'\r'):
            raw = raw[:-1]
        if len(raw) > MAX_LINE_CHARS:
            problems.add(number, P['LINE_TOO_LONG'], MAX_LINE_CHARS)
            continue
        hash_at = raw.find(b'#')
        body = raw if hash_at < 0 else raw[:hash_at]           # '#' starts a comment
        if any(not (0x20 <= c <= 0x7E or c == 0x09) for c in body):
            problems.add(number, P['BAD_CHAR'])
            continue
        body = body.strip(b' \t').lower()
        if not body:
            continue                                            # blank or comment-only line
        eq = body.find(b'=')
        if eq < 0:
            problems.add(number, P['NO_EQUALS'])
            continue
        key, value = body[:eq].strip(b' \t'), body[eq + 1:].strip(b' \t')
        if not key:
            problems.add(number, P['NO_KEY'])
            continue
        if not value:
            problems.add(number, P['NO_VALUE'])
            continue
        if key == b'version':
            if version_line:
                problems.add(number, P['DUPLICATE'], 'version', version_line)
                continue
            version_line = number
            if value != b'1':
                problems.add(number, P['BAD_VERSION'])
            continue
        if key not in [r.encode() for r in ROLES]:
            problems.add(number, P['UNKNOWN_KEY'], _token(key))
            continue
        role = ROLES.index(key.decode())
        if role_line[role]:
            problems.add(number, P['DUPLICATE'], ROLES[role], role_line[role])
            continue
        role_line[role] = number
        answer = _parse_role(role, value, spi_ok)
        if answer[0] == 'ok':
            parsed[role] = answer[1] + (number,)
        else:
            problems.add(number, answer[1], *answer[2])
    if not version_line:
        problems.add(0, P['MISSING_VERSION'])
    for role, name in enumerate(ROLES):
        if not role_line[role]:
            problems.add(0, P['MISSING_ROLE'], name, name)
    # Two roles on the same I2C bus must not be able to answer at the same address.
    for j in range(len(ROLES)):
        for i in range(j):
            a, b = parsed[i], parsed[j]
            if a is None or b is None or a[0] != b[0] or a[0] > WIRE2:
                continue
            common = sorted(set(_candidates(i, a[1])) & set(_candidates(j, b[1])))
            if common:
                problems.add(role_line[j], P['CLASH'], ROLES[j], ROLES[i], BUSES[a[0]], common[0])
    # The bus-load check runs only on a file that is otherwise correct.
    overload = False
    if problems.total == 0:
        for bus in (WIRE0, WIRE1, WIRE2):
            ns = bus_load_ns(parsed, bus)
            if ns > LOAD_LIMIT_NS:
                tenths = load_tenths(ns)
                problems.add(0, P['BUS_LOAD'], BUSES[bus], tenths // 10, tenths % 10)
                overload = True
    roles = parsed if problems.total == 0 else None
    return {'roles': roles, 'problems': problems.items, 'problem_count': problems.total, 'overload': overload}


def evaluate(file_state, data=b'', build='default', selftest_ok=True):
    """Decide the layout the logger uses (daqconfig.cpp evaluate()). file_state is one of FILE_STATES.
    Returns a dict: from_file, reason (REASONS name), reason_text, problems, problem_count, roles (the
    effective five (bus, address, rate, line) tuples; line 0 for built-in defaults) and load_tenths
    (bus-load estimate of the effective layout for wire0, wire1, wire2)."""
    if file_state not in FILE_STATES:
        raise ValueError(f'unknown file state {file_state!r}')
    defaults = tuple(d + (0,) for d in DEFAULTS[build])
    result = {'from_file': False, 'reason': 'NONE', 'problems': [], 'problem_count': 0, 'roles': defaults}
    parsed = None
    if file_state == 'PRESENT':
        parsed = parse(data, build)
        result['problems'] = parsed['problems']
        result['problem_count'] = parsed['problem_count']
    if build == 'synth':
        result['reason'] = 'SYNTH_CHECKED' if parsed else 'SYNTH_NO_FILE'
    elif not selftest_ok:
        result['reason'] = 'SELFTEST_FAILED'
    elif parsed is None:
        result['reason'] = file_state            # NO_CARD, NO_FILE or READ_ERROR
    elif parsed['problem_count'] == 0:
        result['from_file'] = True
        result['roles'] = tuple(parsed['roles'])
    else:
        result['reason'] = 'OVERLOAD' if parsed['overload'] else 'INVALID'
    result['reason_text'] = REASON_TEXT[REASONS.index(result['reason'])]
    result['load_tenths'] = [load_tenths(bus_load_ns(result['roles'], bus)) for bus in (WIRE0, WIRE1, WIRE2)]
    return result


def problem_lines(problems):
    """Problems as the firmware prints them in the hello and the SD header: 'line 7: ...' (no prefix
    for line 0, which means the whole file)."""
    return [f'line {line}: {text}' if line else text for line, _, text in problems]


# ---------------------------------------------------------------------------------------------------
# Boot-time scan and matching (daqconfig.cpp classify, matchRole)

def classify(address, id_ok=False, id_byte=0):
    """What answered at `address` (it acknowledged). The scan reads one identity byte where a part has
    one: WHO_AM_I (register 0x0F) at 0x6A and 0x6B, REVISION_ID (register 0x1F) at 0x2A.
      0x6A/0x6B: WHO_AM_I 0x6B = ISM330DHCX (DS13012 Table 40); 0x6C = an LSM6DSO-family IMU
                 (supported parts only: ISM330DHCX); anything else, or no answer to the read, unknown.
      0x2A:      REVISION_ID low four bits 0xF = NAU7802 (Nuvoton datasheet section 11.15.3, "Chip
                 Revision ID" 1111). This is a silicon revision code, not a unique part ID, so it is a
                 weak check: a different chip at 0x2A passes it 1 time in 16.
      0x60..0x6F (other than 0x6A/0x6B): the ACS37800 has no identity register, so anything that
                 answers there is assumed to be one.
      any other address: unknown device."""
    if address in (0x6A, 0x6B):
        if id_ok and id_byte == 0x6B:
            return 'ISM330DHCX'
        if id_ok and id_byte == 0x6C:
            return 'LSM6DSO'
        return 'UNKNOWN'
    if address == 0x2A:
        return 'NAU7802' if id_ok and (id_byte & 0x0F) == 0x0F else 'UNKNOWN'
    if 0x60 <= address <= 0x6F:
        return 'ACS37800'
    return 'UNKNOWN'


def _wanted_kinds(role, address):
    part = ROLE_PART[role]
    if part == 'ISM330DHCX':
        return ('ISM330DHCX',)
    if part == 'NAU7802':
        return ('NAU7802',)
    # Power sensor given an explicit address: anything that answers there that is not identified as
    # another known part (an ACS37800 at 0x6A or 0x6B reads as "unknown device").
    return ('ACS37800', 'UNKNOWN') if address else ('ACS37800',)


def match_role(role, config, detected):
    """Check one role of the effective layout against the scan (daqconfig.cpp matchRole()).
    config: (bus, address, rate[, line]); detected: list of (bus, address, kind) in scan order.
    Returns (status, address, note): FOUND with the address that answered (the firmware then sets the
    part up and may still report SETUP_FAILED, WRONG_ID or CONFIG_MISMATCH, see setup_note()), ABSENT,
    WRONG_ID, DISABLED, or SPI (no scan: the
    firmware's SPI probe decides). No guessing: an identical part on another bus is never taken over."""
    bus, address = config[0], config[1]
    label, part = ROLE_LABEL[role], ROLE_PART[role]
    if bus == NONE:
        return ('DISABLED', 0, MATCH_TEMPLATES[4] % (label,))
    if bus == SPI:
        return ('SPI', 0, MATCH_TEMPLATES[5] % (label,))
    candidates = _candidates(role, address)
    wanted = _wanted_kinds(role, address)
    at = {(b, a): kind for b, a, kind in detected}
    for c in candidates:
        if at.get((bus, c)) in wanted:
            return ('FOUND', c, MATCH_TEMPLATES[0] % (label, BUSES[bus], c))
    expect = '0x%02X' % address if address else PART_ADDRESS_TEXT[part]
    for c in candidates:
        kind = at.get((bus, c))
        if kind is not None:
            return ('WRONG_ID', c, MATCH_TEMPLATES[3] % (label, BUSES[bus], expect, KIND_NAMES[K[kind]], c))
    # Where this part type was found instead (the scan kind names equal the part names).
    places = ['%s 0x%02X' % (BUSES[b], a) for b, a, kind in detected if kind == part][:MAX_ELSEWHERE]
    if places:
        return ('ABSENT', 0, MATCH_TEMPLATES[1] % (label, BUSES[bus], expect, part, ', '.join(places)))
    return ('ABSENT', 0, MATCH_TEMPLATES[2] % (label, BUSES[bus], expect, part))


def setup_note(note, failure, register, reg_address, got=0, expected=0):
    """daqconfig.cpp setupNote(): the FOUND note of a part whose setup failed, with the reason and the
    register appended. failure is one of SETUP_FAILURES; returns (status, note). got and expected are
    used for WRONG_ID and NOT_KEPT only. The note is cut like the firmware's snprintf (NOTE_MAX - 1)."""
    k = SETUP_FAILURES.index(failure)
    found = note[:NOTE_MAX - 1]
    args = (found, register, reg_address) if failure == 'NO_ANSWER' else (found, register, reg_address, got, expected)
    return SETUP_STATUSES[k], (SETUP_TEMPLATES[k] % args)[:NOTE_MAX - 1]


# ---------------------------------------------------------------------------------------------------
# What the firmware reports (usb_link.cpp appendSensorConfig, sd_writer.cpp writeConfig)

HELLO_MAX_PROBLEMS = 3       # usb_protocol.h kHelloMaxProblems
HELLO_MAX_DETECTED = 6       # usb_protocol.h kHelloMaxDetected
SYNTH_ADDRESSES = (0x6A, None, 0x2A, 0x2A, 0x60)   # drivers.cpp beginSynthetic (the drill IMU is on SPI)
# The vectors.json sections dcfg::selfTest() runs, one check per vector (setup: firmware 0.3.1).
VECTOR_SECTIONS = ('evaluate', 'match', 'classify', 'load', 'poll_ticks', 'setup')


def selftest_check_count():
    """How many checks dcfg::selfTest() runs: one per vector in vectors.json."""
    import json
    from pathlib import Path
    v = json.loads(Path(__file__).with_name('vectors.json').read_text(encoding='utf-8'))
    return sum(len(v[k]) for k in VECTOR_SECTIONS)


def synthetic_roles(result):
    """Per-role report of the SYNTH build (drivers.cpp beginSynthetic): status SYNTHETIC, no scan."""
    out = []
    for r, role in enumerate(result['roles']):
        address = None if role[0] in (SPI, NONE) else SYNTH_ADDRESSES[r]
        out.append({'status': 'SYNTHETIC', 'address': address,
                    'note': f'{ROLE_LABEL[r]}: SYNTHETIC, no bus scan in the SYNTH build'})
    return out


def hello_fields(result, roles, detected=(), selftest=None, detected_total=None, card=(1, 0, 0)):
    """The hello's config, bus_map and detected fields (docs/USB_PROTOCOL.md "Sensor configuration").
    result: evaluate(); roles: five {'status', 'address' (int or None), 'note'}; detected: (bus, address,
    kind) tuples in scan order; selftest: (checks, failed), default all vectors passing; card: (SdFat
    start attempts, SdFat error code, error data), default a card that started at the first attempt."""
    checks, failed = selftest if selftest is not None else (selftest_check_count(), 0)
    config = {'source': 'file' if result['from_file'] else 'default'}
    if not result['from_file']:
        config['reason'] = result['reason_text']
    config['problems'] = problem_lines(result['problems'][:HELLO_MAX_PROBLEMS])
    config['problem_count'] = result['problem_count']
    config['bus_load_pct'] = [t / 10 for t in result['load_tenths']]
    config['selftest'] = {'checks': checks, 'failed': failed}
    config['detected_total'] = len(detected) if detected_total is None else detected_total
    config['card'] = {'attempts': card[0], 'sd_error': '0x%02X' % card[1], 'sd_error_data': '0x%08X' % card[2]}
    bus_map = {}
    for r, name in enumerate(ROLES):
        bus, _address, rate = result['roles'][r][:3]
        info = roles[r]
        bus_map[name] = {'bus': BUSES[bus], 'address': None if info['address'] is None else '0x%02X' % info['address'],
                         'rate_hz': rate, 'status': info['status'], 'note': info['note']}
    found = [{'bus': BUSES[b], 'address': '0x%02X' % a, 'part': KIND_NAMES[K[k]]}
             for b, a, k in list(detected)[:HELLO_MAX_DETECTED]]
    return {'config': config, 'bus_map': bus_map, 'detected': found}


# ---------------------------------------------------------------------------------------------------
# Project files and generate() (host only)

def role_dict(config):
    """(bus, address, rate[, line]) -> the project-file form {"bus", "address", "rate_hz"}."""
    bus, address, rate = config[0], config[1], config[2]
    return {'bus': BUSES[bus], 'address': ('0x%02X' % address) if address else None,
            'rate_hz': rate if bus != NONE else None}


def from_project(project):
    """The five (bus, address, rate) tuples of a project's device_config block, checked.
    Raises ValueError with a plain message when the block is missing or wrong."""
    block = project.get('device_config') if isinstance(project, dict) else None
    if not isinstance(block, dict):
        raise ValueError(f"project {project.get('id', '?') if isinstance(project, dict) else '?'} has no "
                         'device_config block, so it has no sensor layout to write')
    if block.get('version') != VERSION:
        raise ValueError('device_config version must be 1')
    roles = block.get('roles')
    if not isinstance(roles, dict) or set(roles) != set(ROLES):
        raise ValueError('device_config roles must list exactly: ' + ', '.join(ROLES))
    out = []
    for r, name in enumerate(ROLES):
        entry = roles[name]
        if not isinstance(entry, dict) or entry.get('bus') not in BUSES:
            raise ValueError(f'device_config {name}: bus must be one of ' + ', '.join(BUSES))
        bus = BUSES.index(entry['bus'])
        address = entry.get('address')
        if address is None:
            address = 0
        elif isinstance(address, str) and address.lower().startswith('0x') and _is_hex(address[2:].lower().encode()) \
                and 1 <= len(address) - 2 <= 2:
            address = int(address, 16)
        else:
            raise ValueError(f'device_config {name}: address must be null or hex text like "0x6A"')
        rate = entry.get('rate_hz')
        if bus == NONE:
            out.append((NONE, 0, 0))
            continue
        if rate is None:
            rate = SPI_DEFAULT_RATE if bus == SPI else ROLE_DEFAULT_RATE[r]
        if type(rate) is not int:
            raise ValueError(f'device_config {name}: rate_hz must be a whole number or null')
        out.append((bus, address, rate))
    return tuple(out)


def build_for_roles(roles):
    """The build a layout needs: drill_spi when the drill IMU is on spi, else default."""
    return 'drill_spi' if any(r[0] == SPI for r in roles) else 'default'


_HEADER = """\
# DAQCONFIG.TXT for {name} (project file projects/{pid}.json)
# Made by Orbital DAQ ("Save SD config file"). Hand edits are fine.
# Copy this file to the ROOT of the Teensy's microSD card. The logger reads it once at power-up.
#
# Format: key = value. '#' starts a comment. Blank lines are ignored. Upper or lower case is fine.
# Each sensor line is:  role = bus[, address][, rate_hz]
#   bus      wire0 (Teensy pins 18 SDA, 19 SCL), wire1 (17, 16), wire2 (25, 24),
#            spi (drill IMU only, drill_spi build), or none to switch the sensor off
#   address  optional, hex like 0x6A; leave it out to use the usual address
#   rate_hz  optional; the allowed rates are listed above each line
# Two sensors on one bus need different addresses. A layout that would keep a bus more than
# 70% busy is refused. If anything is wrong, the logger ignores this file, keeps logging with
# its built-in layout, and says why in the USB hello (Connect tab) and in the SD log header.
"""

_ROLE_COMMENT = (
    '# Frame IMU, ISM330DHCX: address 0x6A or 0x6B; rate 104, 208, 416 or 833 Hz',
    '# Drill IMU, ISM330DHCX: address 0x6A or 0x6B; rate 104 to 833 Hz on I2C, 1666 Hz on spi',
    '# Axial load cell ADC, NAU7802: address always 0x2A; rate 10, 20, 40, 80 or 320 SPS',
    '# Torque load cell ADC, NAU7802: address always 0x2A; rate 10, 20, 40, 80 or 320 SPS',
    '# Power sensor, ACS37800: address 0x60 to 0x6F (board default 0x60); rate 50 Hz',
)


def generate(project):
    """A commented DAQCONFIG.TXT for a project (dict from projects/<id>.json). The text is parsed back
    before it is returned; a layout the firmware would refuse raises ValueError with the problems."""
    roles = from_project(project)
    lines = [_HEADER.format(name=project.get('name', project.get('id', 'project')), pid=project.get('id', 'project')),
             'version = 1', '']
    for r, name in enumerate(ROLES):
        bus, address, rate = roles[r]
        lines.append(_ROLE_COMMENT[r])
        items = [BUSES[bus]]
        if bus != NONE:
            if address:
                items.append('0x%02X' % address)
            items.append(str(rate))
        lines.append(f'{name} = ' + ', '.join(items))
        lines.append('')
    text = '\n'.join(lines)
    check = parse(text, build_for_roles(roles))
    if check['problem_count']:
        raise ValueError('the project layout would be refused by the logger: '
                         + '; '.join(problem_lines(check['problems'])))
    return text
