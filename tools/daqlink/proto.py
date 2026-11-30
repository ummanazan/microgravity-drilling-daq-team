"""orbital-cmd/2: the PC command channel of logger firmware 0.4.1, Python twin of cmd_proto.cpp.

Team rule, 2026-11-22: the PC may send commands from a short allowlist (list sessions,
download a session, upload DAQCONFIG.TXT); everything else is refused on the Teensy. This module holds
the same request rules, tables and order of checks as firmware/orbital_daq_logger/cmd_proto.cpp, so the
two can be compared line by line, plus the reply checks the host needs. Standard library only.

How the two stay the same (there is no PC C++ compiler here):
  1. tests/test_daqlink.py extracts the C tables (op names, error names, limits) and compares them.
  2. tools/daqlink/vectors.json holds request lines and the expected parse result. The tests run them
     through parse_request(); tools/daqlink/firmware_vectors.py writes the same vectors into
     firmware/orbital_daq_logger/cmd_vectors.h and the firmware runs them at every boot (cmdp::selfTest).
     If one fails there, the Teensy accepts no command that boot and its hello says so.

A request is one line: compact JSON, '*', 8 lowercase hex digits of CRC-32 (zlib) over the JSON, '\\n'.
Format reference: docs/USB_PROTOCOL.md, "PC commands".

Versions: orbital-cmd/1 (firmware 0.4.0) and orbital-cmd/2 (0.4.1). /2 adds two optional tuning arguments of
"read", "chunk" (bytes per data line) and "budget" (microseconds of job work per Teensy loop pass), reads of
up to 1 MB per request, and timing statistics in the "done" line. parse_request() is the /2 parser; the PC
learns which version the logger speaks from its hello (commands_from_hello) and never sends a /1 logger the
new arguments or a read longer than 256 kB.
"""
import base64
import binascii
import json
import re
import zlib

PROTOCOL = 'orbital-cmd/2'
PROTOCOL_V1 = 'orbital-cmd/1'
MAX_LINE = 3072
MAX_FIELDS = 10
MAX_KEY = 16
MAX_VALUE = 2800
MAX_READ = 1048576
MAX_READ_V1 = 262144             # orbital-cmd/1 (firmware 0.4.0)
CHUNK = 2048                     # default bytes per data line (the only size in orbital-cmd/1)
CHUNK_MIN = 512
CHUNK_MAX = 4096
CHUNK_STEP = 512
BUDGET_US = 3000                 # default slice budget on the Teensy
BUDGET_MIN_US = 500
BUDGET_MAX_US = 10000
MAX_START = 99999
MAX_CONFIG_BYTES = 2048          # = tools.daqconfig MAX_FILE_BYTES (checked by the tests)
CRC_SUFFIX_CHARS = 9

OPS = ('sessions', 'files', 'read', 'crc', 'put_config', 'cancel')
ERRORS = ('none', 'no_crc', 'bad_crc', 'too_long', 'malformed', 'unknown_op', 'bad_arg', 'bad_data', 'busy',
          'disabled', 'no_card', 'not_found', 'current_session', 'read_failed', 'write_failed', 'stalled')
ARGS = ('session', 'file', 'start', 'offset', 'length', 'size', 'crc', 'data', 'chunk', 'budget')
NUMBER_ARGS = {'start', 'offset', 'length', 'size', 'chunk', 'budget'}
OP_ARGS = {   # op: (allowed, required)
    'sessions': ({'start'}, set()),
    'files': ({'session', 'start'}, {'session'}),
    'read': ({'session', 'file', 'offset', 'length', 'chunk', 'budget'}, {'session', 'file', 'offset', 'length'}),
    'crc': ({'session', 'file'}, {'session', 'file'}),
    'put_config': ({'size', 'crc', 'data'}, {'size', 'crc', 'data'}),
    'cancel': (set(), set()),
}
SESSION = re.compile(r'S[0-9]{5}_[0-9a-f]{8}\Z')
SEGMENT = re.compile(r'SEG[0-9]{4}\.odl\Z')
_KEY = re.compile(rb'[a-z_]+')
_STR = re.compile(rb'[A-Za-z0-9_.+/=\-]*')
_NUM = re.compile(rb'[0-9]+')
_HEX8 = re.compile(rb'[0-9a-f]{8}\Z')


def crc32(data, value=0):
    return zlib.crc32(data, value) & 0xffffffff


def frame(body):
    """One request or reply line from its JSON bytes: body, '*', 8 lowercase hex digits, newline."""
    if isinstance(body, str):
        body = body.encode('ascii')
    return body + b'*' + format(crc32(body), '08x').encode('ascii') + b'\n'


def encode_request(rid, op, **args):
    """The request line (bytes, newline included). Keys in the order type, id, op, then as given."""
    parts = [('type', 'cmd'), ('id', rid), ('op', op)] + list(args.items())
    body = '{' + ','.join(f'"{k}":' + (str(v) if isinstance(v, int) else f'"{v}"') for k, v in parts) + '}'
    line = frame(body)
    result = parse_request(line[:-1])
    if result['error'] != 'none':
        raise ValueError(f"refusing to send an invalid {op} request: {result['error']} {result['arg']}".strip())
    return line


def config_request(rid, data):
    """A put_config request for the bytes of a DAQCONFIG.TXT file."""
    return encode_request(rid, 'put_config', size=len(data), crc=format(crc32(data), '08x'),
                          data=base64.b64encode(data).decode('ascii'))


def _result(error='none', rid=0, op=None, arg='', args=None, config=None):
    return {'error': error, 'id': rid, 'op': op, 'arg': arg, 'args': args or {}, 'config': config}


def _parse_object(b):
    """The strict JSON subset (cmd_proto.cpp parseObject). [(key, value)] or None."""
    n = len(b)
    if n < 2 or b[0:1] != b'{':
        return None
    p = 1
    fields = []
    while True:
        if len(fields) == MAX_FIELDS:
            return None
        if p >= n or b[p:p + 1] != b'"':
            return None
        p += 1
        m = _KEY.match(b, p)
        key = m.group(0) if m else b''
        p += len(key)
        if not key or len(key) > MAX_KEY or p >= n or b[p:p + 1] != b'"':
            return None
        p += 1
        if p >= n or b[p:p + 1] != b':':
            return None
        p += 1
        if p >= n:
            return None
        if b[p:p + 1] == b'"':
            p += 1
            m = _STR.match(b, p)
            text = m.group(0)
            p += len(text)
            if len(text) > MAX_VALUE or p >= n or b[p:p + 1] != b'"':
                return None
            p += 1
            value = text.decode('ascii')
        elif b[p:p + 1].isdigit():
            m = _NUM.match(b, p)
            digits = m.group(0)
            if len(digits) > 10 or (digits[:1] == b'0' and len(digits) > 1):
                return None
            value = int(digits)
            if value > 0xFFFFFFFF:
                return None
            p += len(digits)
        else:
            return None
        key = key.decode('ascii')
        if any(k == key for k, _ in fields):
            return None
        fields.append((key, value))
        if p >= n:
            return None
        if b[p:p + 1] == b',':
            p += 1
            continue
        if b[p:p + 1] == b'}' and p + 1 == n:
            return fields
        return None


_B64 = 'ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/'


def base64_decode(text):
    """cmd_proto.cpp base64Decode: bytes, or None for a length, alphabet or padding error."""
    if len(text) % 4:
        return None
    out = bytearray()
    for i in range(0, len(text), 4):
        last = i + 4 == len(text)
        values, pad = [], 0
        for k, c in enumerate(text[i:i + 4]):
            if c == '=' and last and k >= 2:
                values.append(0)
                pad += 1
                continue
            if pad or c not in _B64:
                return None
            values.append(_B64.index(c))
        bits = (values[0] << 18) | (values[1] << 12) | (values[2] << 6) | values[3]
        out += bytes([(bits >> 16) & 255, (bits >> 8) & 255, bits & 255][:3 - pad])
    return bytes(out)


def valid_chunk(value):
    """A "chunk" the Teensy accepts: whole microSD sectors, 512 to 4096 bytes."""
    return type(value) is int and CHUNK_MIN <= value <= CHUNK_MAX and value % CHUNK_STEP == 0


def valid_budget(value):
    """A "budget" the Teensy accepts: 500 to 10000 microseconds."""
    return type(value) is int and BUDGET_MIN_US <= value <= BUDGET_MAX_US


def parse_request(line):
    """cmd_proto.cpp parse(): the request line (bytes, no newline) -> dict(error, id, op, arg, args, config)."""
    if line.endswith(b'\r'):
        line = line[:-1]
    if len(line) > MAX_LINE:
        return _result('too_long')
    if len(line) < CRC_SUFFIX_CHARS + 2 or line[-CRC_SUFFIX_CHARS:-8] != b'*':
        return _result('no_crc')
    digits = line[-8:]
    body = line[:-CRC_SUFFIX_CHARS]
    if not _HEX8.match(digits) or crc32(body) != int(digits, 16):
        return _result('bad_crc')
    fields = _parse_object(body)
    if fields is None:
        return _result('malformed')
    found = dict(fields)
    rid = found['id'] if isinstance(found.get('id'), int) else 0
    if found.get('type') != 'cmd' or not isinstance(found.get('id'), int) or found['id'] == 0 \
            or not isinstance(found.get('op'), str):
        return _result('malformed', rid)
    op = found['op']
    if op not in OPS:
        return _result('unknown_op', rid)
    allowed, required = OP_ARGS[op]
    args = {}
    for key, value in fields:
        if key in ('type', 'id', 'op'):
            continue
        if key not in ARGS or key not in allowed:
            return _result('bad_arg', rid, op, key[:MAX_KEY])
        args[key] = value
    for key in ARGS:
        if key in required and key not in args:
            return _result('bad_arg', rid, op, key)
    for key in ARGS:
        if key not in args:
            continue
        value = args[key]
        ok = isinstance(value, int) == (key in NUMBER_ARGS)
        if ok:
            if key == 'session':
                ok = bool(SESSION.match(value))
            elif key == 'file':
                ok = bool(SEGMENT.match(value))
            elif key == 'start':
                ok = value <= MAX_START
            elif key == 'length':
                ok = 1 <= value <= MAX_READ
            elif key == 'size':
                ok = 1 <= value <= MAX_CONFIG_BYTES
            elif key == 'chunk':
                ok = valid_chunk(value)
            elif key == 'budget':
                ok = valid_budget(value)
            elif key == 'crc':
                ok = bool(_HEX8.match(value.encode('ascii')))
        if not ok:
            return _result('bad_arg', rid, op, key)
    config = None
    if op == 'put_config':
        data = args['data']
        config = base64_decode(data) if len(data) == 4 * ((args['size'] + 2) // 3) else None
        if config is None or len(config) != args['size']:
            return _result('bad_arg', rid, op, 'data')
        if crc32(config) != int(args['crc'], 16):
            return _result('bad_data', rid, op, args=args, config=config)
    return _result('none', rid, op, '', args, config)


# ---------------------------------------------------------------------------
# Replies (Teensy -> PC). Every reply is an orbital-daq/2 line {"type":"reply","id":...,"op":...,"status":...}.

STATUSES = {'ok', 'data', 'done', 'error', 'refused'}
# orbital-cmd/2 "done" line: where the burst's time went on the Teensy (cmd_link.cpp kDoneStats, same order).
DONE_STATS = ('us', 'lines', 'chunk', 'budget_us', 'sd_us', 'sd_max_us', 'enc_us', 'usb_wait_us', 'usb_waits',
              'pause_us', 'pauses', 'passes', 'budget_ends', 'ring_max')
_REPLY_PREFIX = b'{"type":"reply"'


def is_reply_line(payload):
    """True for the JSON bytes of a reply (the firmware always writes "type" first)."""
    return payload.startswith(_REPLY_PREFIX)


class ReplyError(ValueError):
    """A reply that does not have the documented shape."""


def check_reply(packet):
    """Shape check of one decoded reply. Returns the packet; raises ReplyError."""
    if not isinstance(packet, dict) or packet.get('type') != 'reply':
        raise ReplyError('not a reply')
    rid, op, status = packet.get('id'), packet.get('op'), packet.get('status')
    if type(rid) is not int or not 0 <= rid <= 0xFFFFFFFF:
        raise ReplyError('reply id must be an integer')
    if op not in OPS and op != '?':
        raise ReplyError(f'reply op {op!r} is not on the allowlist')
    if status not in STATUSES:
        raise ReplyError(f'reply status {status!r} is unknown')
    if status == 'error' and packet.get('error') not in ERRORS:
        raise ReplyError(f"reply error {packet.get('error')!r} is unknown")
    if status == 'data':
        for key in ('offset', 'len'):
            if type(packet.get(key)) is not int or packet[key] < 0:
                raise ReplyError(f'data reply needs a non-negative integer {key}')
        if not isinstance(packet.get('crc'), str) or not _HEX8.match(packet['crc'].encode('ascii')):
            raise ReplyError('data reply needs crc as 8 lowercase hex digits')
        if not isinstance(packet.get('data'), str):
            raise ReplyError('data reply needs data text')
    if status == 'done' and 'stats' in packet:
        stats = packet['stats']
        if not isinstance(stats, dict) or any(type(stats.get(k)) is not int or stats[k] < 0 for k in DONE_STATS):
            raise ReplyError('done reply stats need non-negative integers ' + ', '.join(DONE_STATS))
    return packet


def decode_data(packet):
    """The file bytes of a data reply, checked against its len and crc. Raises ReplyError."""
    try:
        data = base64.b64decode(packet['data'], validate=True)
    except (binascii.Error, ValueError) as error:
        raise ReplyError(f'data reply base64: {error}') from None
    if len(data) != packet['len']:
        raise ReplyError(f"data reply carries {len(data)} bytes, len says {packet['len']}")
    if format(crc32(data), '08x') != packet['crc']:
        raise ReplyError('data reply CRC-32 does not match its bytes')
    return data


def commands_from_hello(packet):
    """The 'commands' block of an orbital-daq/2 hello (firmware 0.4.0 or later), checked, or None if absent. The
    hello carries the protocol version, whether the channel is on, and the parser self-test; the allowlist and
    the limits follow from the version (this module): orbital-cmd/1 has no knobs and 256 kB reads, orbital-cmd/2
    the "chunk" and "budget" knobs and 1 MB reads."""
    block = packet.get('commands') if isinstance(packet, dict) else None
    if block is None:
        return None
    if not isinstance(block, dict) or block.get('protocol') not in (PROTOCOL, PROTOCOL_V1):
        raise ValueError(f'hello commands.protocol must be {PROTOCOL} or {PROTOCOL_V1}')
    enabled = block.get('enabled')
    if type(enabled) is not bool:
        raise ValueError('hello commands.enabled must be true or false')
    selftest = block.get('selftest')
    if not isinstance(selftest, dict) or type(selftest.get('checks')) is not int or type(selftest.get('failed')) is not int:
        raise ValueError('hello commands.selftest must hold checks and failed')
    knobs = block['protocol'] == PROTOCOL
    return {'protocol': block['protocol'], 'enabled': enabled, 'ops': list(OPS), 'max_request': MAX_LINE,
            'max_read': MAX_READ if knobs else MAX_READ_V1, 'chunk': CHUNK, 'knobs': knobs,
            'chunk_range': [CHUNK_MIN, CHUNK_MAX, CHUNK_STEP] if knobs else None,
            'budget_range_us': [BUDGET_MIN_US, BUDGET_MAX_US] if knobs else None,
            'selftest': {'checks': selftest['checks'], 'failed': selftest['failed']}}


def encode_reply(packet):
    """Frame a reply packet like the firmware (used by the fake device and the docs)."""
    return frame(json.dumps(packet, separators=(',', ':')).encode('ascii'))
