"""Motor package commands (logger firmware built with ORBITAL_MOTOR=1): Python twin of parseMotor() in
firmware/orbital_daq_logger/cmd_proto.cpp, the tables of motor_core_impl.h and motor_config.h, and the checks of
the motor replies and telemetry. Standard library only.

The motor build answers the card commands of proto.py exactly as before, plus the ops below. The firmware
tries its motor parser only for a line its card parser answered unknown_op, so a card request is never read
differently. The default logger build has no motor code and answers every motor op unknown_op.

How the C and Python sides stay the same (there is no PC C++ compiler here):
  1. tests/test_motor.py extracts the C tables (op names, argument names, states, reasons, parameters, results,
     ceilings) and compares them with the tables here.
  2. tools/daqlink/motor_vectors.json holds request lines and the expected parse result. The tests run them
     through parse_motor_request(); render_header() writes them into firmware/orbital_daq_logger/
     motor_cmd_vectors.h and the motor build runs them at every boot with the card vectors (cmdp::selfTest).

Requests (all with "type":"cmd" and an "id", same framing as proto.py):
  motor_status                      full status reply (parameters, ceilings, configuration)
  motor_hb                          heartbeat; the app sends one every 200 ms (every motor op also counts)
  motor_arm / motor_disarm          feed driver on (it then holds the carriage) / off
  motor_stop                        always accepted: latches STOPPED, drill off, no pulses, feed still enabled
  motor_reset                       leaves STOPPED or FAULT when the E-stop and driver alarm are healthy
  motor_jog  dir=up|down um ums     a capped move, only when ARMED and nothing runs
  motor_drill on=0|1 [dir=fwd|rev]  drill enable output on or off (speed from the driver's knob)
  motor_set  name value             one run parameter, checked against the hard ceilings
  motor_start                       the drilling sequence with the current parameters
Format reference: docs/USB_PROTOCOL.md, "Motor package".
"""
import json
import re
from pathlib import Path

from . import proto

OPS = ('motor_status', 'motor_hb', 'motor_arm', 'motor_disarm', 'motor_stop', 'motor_reset', 'motor_jog',
       'motor_drill', 'motor_set', 'motor_start')
ARGS = ('name', 'value', 'dir', 'um', 'ums', 'on')
NUMBER_ARGS = {'value', 'um', 'ums', 'on'}
OP_ARGS = {op: (set(), set()) for op in OPS}
OP_ARGS.update({
    'motor_jog': ({'dir', 'um', 'ums'}, {'dir', 'um', 'ums'}),
    'motor_drill': ({'on', 'dir'}, {'on'}),
    'motor_set': ({'name', 'value'}, {'name', 'value'}),
})
_NAME = re.compile(r'[a-z_]{1,16}\Z')

# motor_core.h / motor_core_impl.h tables (same order).
STATES = ('IDLE', 'ARMED', 'JOG', 'HOMING', 'APPROACH', 'DRILL', 'DWELL', 'RETRACT', 'DONE', 'STOPPED', 'FAULT')
REASONS = ('none', 'stop_cmd', 'pc_lost', 'limit_top', 'limit_bottom', 'driver_alarm', 'force', 'force_sensor',
           'soft_limit', 'estop', 'run_time', 'homing_failed', 'depth_reached', 'time_limit')
PARAMS = ('home', 'start_um', 'depth_um', 'approach_ums', 'feed_ums', 'retract_ums', 'dwell_ms', 'time_ms',
          'force_limit', 'drill', 'drill_dir', 'spinup_ms')
RESULTS = ('ok', 'not_allowed', 'over_ceiling', 'bad_value', 'inputs', 'no_heartbeat', 'not_ready')
FLAG_PARAMS = {'home', 'drill', 'drill_dir'}

# motor_config.h (PROVISIONAL values; tests/test_motor.py checks them against the header).
CONFIG = {
    'pulses_per_rev': 1600, 'lead_um': 5000, 'tick_us': 50, 'dir_setup_ticks': 2, 'enable_settle_us': 300000,
    'accel_ums2': 10000, 'min_start_ums': 50, 'heartbeat_timeout_ms': 1000, 'telemetry_us': 100000,
    'home_seek_ums': 2000, 'home_backoff_um': 1000, 'home_backoff_ums': 500, 'soft_min_homed_um': 2000,
    'force_stale_us': 250000,
}
CEILINGS = {
    'max_step_rate_hz': 2000, 'max_feed_ums': 1000, 'max_move_ums': 5000, 'max_jog_ums': 2000, 'max_jog_um': 10000,
    'max_travel_um': 150000, 'max_run_ms': 600000, 'max_dwell_ms': 60000, 'max_spinup_ms': 10000,
    'max_force_limit_counts': 4000000,
}
PARAM_MIN = dict(zip(PARAMS, (0, 0, 1, 1, 1, 1, 0, 1, 1, 0, 0, 0)))
PARAM_MAX = dict(zip(PARAMS, (1, CEILINGS['max_travel_um'], CEILINGS['max_travel_um'], CEILINGS['max_move_ums'],
                              CEILINGS['max_feed_ums'], CEILINGS['max_move_ums'], CEILINGS['max_dwell_ms'],
                              CEILINGS['max_run_ms'], CEILINGS['max_force_limit_counts'], 1, 1,
                              CEILINGS['max_spinup_ms'])))


def param_defaults(limits_present=True):
    """Parameter values at power-up (motor_core_impl.h kParamDefault; home follows the limit switches)."""
    return dict(zip(PARAMS, (1 if limits_present else 0, 0, 5000, 1000, 100, 2000, 1000, 120000, 500000, 1, 0,
                             1500)))


HEARTBEAT_INTERVAL_S = 0.2      # the app's heartbeat period (5 per timeout window)
STATUSES = {'ok', 'error', 'telemetry'}
ERRORS = proto.ERRORS + RESULTS[1:]
TELEMETRY_OP = 'motor'


def encode_request(rid, op, **args):
    """A motor request line (bytes, newline included), checked with parse_motor_request first."""
    parts = [('type', 'cmd'), ('id', rid), ('op', op)] + list(args.items())
    body = '{' + ','.join(f'"{k}":' + (str(v) if isinstance(v, int) else f'"{v}"') for k, v in parts) + '}'
    line = proto.frame(body)
    result = parse_motor_request(line[:-1])
    if result['error'] != 'none':
        raise ValueError(f"refusing to send an invalid {op} request: {result['error']} {result['arg']}".strip())
    return line


def _result(error='none', rid=0, op=None, arg='', args=None):
    return {'error': error, 'id': rid, 'op': op, 'arg': arg, 'args': args or {}}


def parse_motor_request(line):
    """cmd_proto.cpp parseMotor(): the request line (bytes, no newline) -> dict(error, id, op, arg, args)."""
    if line.endswith(b'\r'):
        line = line[:-1]
    if len(line) > proto.MAX_LINE:
        return _result('too_long')
    if len(line) < proto.CRC_SUFFIX_CHARS + 2 or line[-proto.CRC_SUFFIX_CHARS:-8] != b'*':
        return _result('no_crc')
    digits, body = line[-8:], line[:-proto.CRC_SUFFIX_CHARS]
    if not proto._HEX8.match(digits) or proto.crc32(body) != int(digits, 16):
        return _result('bad_crc')
    fields = proto._parse_object(body)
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
            return _result('bad_arg', rid, op, key[:proto.MAX_KEY])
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
            if key == 'name':
                ok = bool(_NAME.match(value))
            elif key == 'dir':
                ok = value in (('up', 'down') if op == 'motor_jog' else ('fwd', 'rev'))
            elif key == 'on':
                ok = value <= 1
        if not ok:
            return _result('bad_arg', rid, op, key)
    return _result('none', rid, op, '', args)


def is_motor_request(line):
    """True for a valid motor request line (bytes, newline optional)."""
    return parse_motor_request(line.rstrip(b'\n'))['error'] == 'none'


# ---------------------------------------------------------------------------------------------------------
# Replies and telemetry (Teensy -> PC). Both are "reply" lines, so a host older than the motor package sends
# them to its command sinks, whose clients ignore any op they do not know: nothing breaks.

class ReplyError(ValueError):
    """A motor reply or telemetry line that does not have the documented shape."""


TELEMETRY_KEYS = ('t', 'seq', 'state', 'reason', 'last_reason', 'end', 'homed', 'pos', 'pos_um', 'depth_um',
                  'target', 'rate', 'feed_en', 'drill', 'drill_rev', 'in', 'force', 'hb_ms', 'pc_loss', 'run_ms')
INPUT_KEYS = ('top', 'bottom', 'alarm', 'estop')
INPUT_STATES = {'ok', 'tripped', 'absent'}


def check_motor_reply(packet):
    """Shape check of a motor reply or telemetry packet. Returns the packet; raises ReplyError."""
    if not isinstance(packet, dict) or packet.get('type') != 'reply':
        raise ReplyError('not a reply')
    op, status = packet.get('op'), packet.get('status')
    if op != TELEMETRY_OP and op not in OPS and op != '?':
        raise ReplyError(f'not a motor reply: op {op!r}')
    if status not in STATUSES:
        raise ReplyError(f'motor reply status {status!r} is unknown')
    if type(packet.get('id')) is not int:
        raise ReplyError('reply id must be an integer')
    if status == 'error' and packet.get('error') not in ERRORS:
        raise ReplyError(f"motor reply error {packet.get('error')!r} is unknown")
    if status == 'telemetry':
        missing = [k for k in TELEMETRY_KEYS if k not in packet]
        if missing:
            raise ReplyError('motor telemetry is missing ' + ', '.join(missing))
        if packet['state'] not in STATES or packet['reason'] not in REASONS:
            raise ReplyError('motor telemetry state or reason is unknown')
        if not isinstance(packet['in'], dict) or any(packet['in'].get(k) not in INPUT_STATES for k in INPUT_KEYS):
            raise ReplyError('motor telemetry inputs must be ok, tripped or absent')
    return packet


def is_motor_line(packet):
    """True for a decoded reply packet that belongs to the motor package (a reply to a motor op, or telemetry)."""
    return isinstance(packet, dict) and (packet.get('op') == TELEMETRY_OP or packet.get('op') in OPS)


def um_to_steps(um):
    num = um * CONFIG['pulses_per_rev']
    half = CONFIG['lead_um'] // 2
    return (num + half) // CONFIG['lead_um'] if num >= 0 else -((-num + half) // CONFIG['lead_um'])


def steps_to_um(steps):
    num = steps * CONFIG['lead_um']
    half = CONFIG['pulses_per_rev'] // 2
    return (num + half) // CONFIG['pulses_per_rev'] if num >= 0 else -((-num + half) // CONFIG['pulses_per_rev'])


# ---------------------------------------------------------------------------------------------------------
# Shared vectors -> firmware header (the motor build runs them at boot).

ROOT = Path(__file__).resolve().parents[2]
VECTORS = Path(__file__).with_name('motor_vectors.json')
HEADER = ROOT / 'firmware' / 'orbital_daq_logger' / 'motor_cmd_vectors.h'


def load_vectors():
    return json.loads(VECTORS.read_text(encoding='utf-8'))['vectors']


def render_header(vectors=None):
    from tools.daqconfig.firmware_vectors import c_string
    vectors = vectors or load_vectors()
    lines = [
        '// motor_cmd_vectors.h: GENERATED by tools/daqlink/motor_proto.py from tools/daqlink/motor_vectors.json.',
        '// Do not edit by hand; edit motor_vectors.json and run: .venv\\Scripts\\python.exe -m tools.daqlink motor-vectors-header',
        '// cmdp::selfTest() (cmd_proto.cpp) runs every vector at boot in the ORBITAL_MOTOR=1 build only.',
        '#pragma once',
        '',
        '#include <Arduino.h>',
        '#include <stdint.h>',
        '',
        'namespace mcmdvec {',
        '',
        'struct Vector {',
        '  const char *name;',
        '  const char *line;      // the request without its newline',
        '  uint32_t len;',
        '  uint8_t error;         // cmdp::Error',
        '  uint32_t id;',
        '  uint8_t op;            // cmdp::MotorOp, 10 (kMOpCount) when not reached',
        '  const char *badArg;',
        '  const char *name_arg;  // the parsed values, compared only when error is 0',
        '  uint8_t dir;',
        '  uint32_t value;',
        '  uint32_t um;',
        '  uint32_t ums;',
        '  uint32_t on;',
        '};',
        '',
    ]
    strings, rows = [], []

    def s(name, data):
        strings.append(f'static const char {name}[] PROGMEM = {c_string(data)};')
        return name

    for i, v in enumerate(vectors):
        e = v['expect']
        line = v['line'].encode('ascii')
        op = OPS.index(e['op']) if e['op'] else len(OPS)
        a = e.get('args', {})
        direction = 1 if a.get('dir') in ('down', 'rev') else 0
        rows.append(f"    {{{s(f'kName{i}', v['name'])}, {s(f'kLine{i}', line)}, {len(line)}, "
                    f"{proto.ERRORS.index(e['error'])}, {e['id']}u, {op}, {s(f'kArg{i}', e['arg'])}, "
                    f"{s(f'kNameArg{i}', a.get('name', ''))}, {direction}, {a.get('value', 0)}u, "
                    f"{a.get('um', 0)}u, {a.get('ums', 0)}u, {a.get('on', 0)}u}},")
    lines += strings
    lines += ['', 'const Vector kVectors[] PROGMEM = {'] + rows + ['};',
              'constexpr uint32_t kCount = sizeof(kVectors) / sizeof(kVectors[0]);', '', '}  // namespace mcmdvec', '']
    return '\n'.join(lines)


def write_header(path=HEADER):
    path.write_text(render_header(), encoding='utf-8', newline='\n')
    return path
