"""Motor package (logger firmware built with ORBITAL_MOTOR=1): C sources against their Python twins, the state
machine and stop sources on the simulated rig, and the app path (fake motor logger -> SerialAcquisition ->
MotorService -> local server). Everything here is SYNTHETIC; nothing has run on hardware.

There is no PC C++ compiler here, so the C side is checked through its tables and literals (parsed from the
source text), the shared request vectors (also run by the firmware at boot) and the bit-identical default build
(STATUS: the default HEX is unchanged); the state machine itself is exercised through its Python twin.
"""
import json
import re
import tempfile
import threading
import time
import unittest
import urllib.request
from pathlib import Path

from tools.daqlink import motor_proto as mp
from tools.daqlink import proto
from tools.daqlink.motor_sim import MotorCore, MotorSim, SimRig, Inputs

ROOT = Path(__file__).resolve().parents[1]
FW = ROOT / 'firmware' / 'orbital_daq_logger'


def _text(name):
    return (FW / name).read_text(encoding='utf-8')


def _c_names(text, array):
    body = re.search(r'\b' + array + r'\[[^\]]*\]\s*=\s*\{(.*?)\};', text, re.S).group(1)
    return re.findall(r'"([^"]*)"', body)


def _constants(text):
    return {k: int(v) for k, v in re.findall(r'constexpr \w+ (k\w+) = (\d+);', text)}


def _literals(text):
    return {name: ''.join(re.findall(r'R"json\((.*?)\)json"', body, re.S))
            for name, body in re.findall(r'constexpr char (\w+)\[\] =\s*((?:R"json\(.*?\)json"\s*)+);', text, re.S)}


def _c_to_py(fmt):
    return re.sub(r'%(0?\d*)(?:ll|l)?([udxs])', lambda m: '%' + m.group(1) + ('d' if m.group(2) in 'ud' else m.group(2)), fmt)


class CSourceMatchesPythonTwin(unittest.TestCase):
    def test_op_arg_state_reason_param_and_result_tables(self):
        proto_c = _text('cmd_proto.cpp')
        core = _text('motor_core_impl.h')
        self.assertEqual(tuple(_c_names(proto_c, 'kMotorOpNames')), mp.OPS)
        self.assertEqual(tuple(_c_names(proto_c, 'kMotorArgNames')), mp.ARGS)
        self.assertEqual(tuple(_c_names(core, 'kStateNames')), mp.STATES)
        self.assertEqual(tuple(_c_names(core, 'kReasonNames')), mp.REASONS)
        self.assertEqual(tuple(_c_names(core, 'kParamNames')), mp.PARAMS)
        self.assertEqual(tuple(_c_names(core, 'kResultNames')), mp.RESULTS)
        # enum order in the header equals the table order
        header = _text('motor_core.h')
        states = re.search(r'enum State : uint8_t \{(.*?)\};', header, re.S).group(1)
        self.assertEqual(len([s for s in re.findall(r'k\w+', states) if s != 'kStateCount']), len(mp.STATES))
        ops = re.search(r'enum MotorOp : uint8_t \{(.*?)\};', _text('cmd_proto.h'), re.S).group(1)
        self.assertEqual(len([s for s in re.findall(r'kMOp\w+', ops) if s != 'kMOpCount']), len(mp.OPS))

    def test_config_ceilings_and_parameter_limits(self):
        c = _constants(_text('motor_config.h'))
        self.assertEqual(c['kPulsesPerRev'], mp.CONFIG['pulses_per_rev'])
        self.assertEqual(c['kLeadUm'], mp.CONFIG['lead_um'])
        self.assertEqual(c['kTickUs'], mp.CONFIG['tick_us'])
        self.assertEqual(c['kDirSetupTicks'], mp.CONFIG['dir_setup_ticks'])
        self.assertEqual(c['kEnableSettleUs'], mp.CONFIG['enable_settle_us'])
        self.assertEqual(c['kAccelUms2'], mp.CONFIG['accel_ums2'])
        self.assertEqual(c['kMinStartUms'], mp.CONFIG['min_start_ums'])
        self.assertEqual(c['kHeartbeatTimeoutMs'], mp.CONFIG['heartbeat_timeout_ms'])
        self.assertEqual(c['kTelemetryUs'], mp.CONFIG['telemetry_us'])
        self.assertEqual(c['kHomeSeekUms'], mp.CONFIG['home_seek_ums'])
        self.assertEqual(c['kHomeBackoffUm'], mp.CONFIG['home_backoff_um'])
        self.assertEqual(c['kHomeBackoffUms'], mp.CONFIG['home_backoff_ums'])
        self.assertEqual(c['kSoftMinHomedUm'], mp.CONFIG['soft_min_homed_um'])
        self.assertEqual(c['kForceStaleUs'], mp.CONFIG['force_stale_us'])
        for key, value in mp.CEILINGS.items():
            name = 'k' + ''.join(w.capitalize() for w in key.split('_'))
            name = name.replace('Ums', 'Ums').replace('Hz', 'Hz')
            self.assertEqual(c[name], value, key)
        core = _text('motor_core_impl.h')
        mins = [int(v) for v in re.search(r'kParamMin\[kParamCount\] = \{([^}]*)\}', core).group(1).split(',')]
        self.assertEqual(mins, [mp.PARAM_MIN[p] for p in mp.PARAMS])
        defaults = re.search(r'kParamDefault\[kParamCount\] = \{(.*?)\};', core, re.S).group(1)
        self.assertEqual([int(v) for v in re.findall(r'\b\d+\b', defaults.split(',', 1)[1])],
                         [mp.param_defaults()[p] for p in mp.PARAMS[1:]])
        # The run-time ceiling, travel and step-rate ceiling are consistent.
        self.assertLessEqual(mp.um_to_steps(mp.CEILINGS['max_move_ums']), mp.CEILINGS['max_step_rate_hz'])

    def test_pc_loss_default_is_stop_without_an_estop(self):
        cfg = _text('motor_config.h')
        self.assertIn('constexpr PcLossPolicy kPcLossPolicy = kPcLossStop;', cfg)
        self.assertIn('#define ORBITAL_MOTOR_ESTOP 0', cfg)
        self.assertIn('#define ORBITAL_MOTOR_ENA 0', cfg)          # ENA not wired (2026-12-01)
        self.assertIn('static_assert(kPcLossPolicy == kPcLossStop || kEstopPresent', cfg)
        with self.assertRaises(ValueError):
            MotorCore(0, estop=False, pc_loss='continue')

    def test_motor_pins_avoid_the_logger_pins(self):
        text = _text('motor_config.h')
        defines = {k: int(v) for k, v in re.findall(r'#define (MOTOR_PIN_\w+) (\d+)', text)}
        consts = dict(re.findall(r'constexpr uint8_t (kPin\w+) = (MOTOR_PIN_\w+);', text))
        used = {0, 1, 2, 3, 4, 5, 6, 10, 11, 12, 13, 16, 17, 18, 19, 22, 24, 25, 42, 43, 44, 45, 46, 47}
        pins = [defines[v] for v in consts.values()]
        self.assertEqual(len(pins), 10)
        self.assertEqual(len(set(pins)), 10)
        self.assertFalse(set(pins) & used)
        profile = json.loads((ROOT / 'hardware' / 'teensy41_bench_profile.json').read_text(encoding='utf-8'))
        self.assertEqual({p['function']: p['pin'] for p in profile['motor_build']['outputs'] + profile['motor_build']['inputs']},
                         {k: defines[v] for k, v in consts.items()})

    def test_event_codes_match_the_codec(self):
        from tools.daqlog import codec
        text = _text('log_format.h')
        codes = dict(re.findall(r'(kEventMotor\w+) = (\d+)', text))
        self.assertEqual({k: int(v) for k, v in codes.items()},
                         {'kEventMotorState': codec.EVENT_MOTOR_STATE, 'kEventMotorPos': codec.EVENT_MOTOR_POS,
                          'kEventMotorRate': codec.EVENT_MOTOR_RATE, 'kEventMotorCmd': codec.EVENT_MOTOR_CMD,
                          'kEventMotorParam': codec.EVENT_MOTOR_PARAM})

    def test_telemetry_and_status_literals_fill_into_valid_motor_lines(self):
        lit = _literals(_text('motor_impl.h'))
        fmt = _c_to_py(lit['kTelemetryFormat'])
        line = fmt % (123456789, 7, 'ARMED', 'none', 'stop_cmd', 'depth_reached', 'true', -320, -1000, 0, -320, 0,
                      'true', 'false', 'false', 'ok', 'tripped', 'absent', 'absent', 'true', 12000, -40, 500000, 120,
                      'stop', 0)
        packet = mp.check_motor_reply(json.loads(line))
        self.assertEqual(packet['op'], 'motor')
        self.assertTrue(line.startswith('{"type":"reply","id":0,"op":"motor","status":"telemetry"'))
        from serial_acquisition import MOTOR_TELEMETRY_PREFIX
        self.assertTrue(line.encode().startswith(MOTOR_TELEMETRY_PREFIX))
        self.assertLess(len(line) + 64, 1024)    # s_line in motor_impl.h, with room for longer numbers
        head = _c_to_py(lit['kReplyHead']) % (5, 'motor_status', 'ok')
        config = _c_to_py(lit['kStatusConfig'])
        n = config.count('%')
        values = ['ARMED', 'none', '0.5.0-motor', 1600, 5000, 'present', 'absent', 'absent', 'not wired', 'stop', 1000,
                  50, 10000]
        values += [7, 8, 9, 14, 15, 33, 20, 21, 26, 27] + [4000000] * 10
        self.assertEqual(n, len(values))
        params = ','.join(_c_to_py(lit['kParamEntry']) % (p, 4294967295) for p in mp.PARAMS)
        status = head + config % tuple(values) + params + '}}'
        packet = json.loads(status)
        self.assertEqual(set(packet['params']), set(mp.PARAMS))
        self.assertEqual(set(packet['ceilings']), set(mp.CEILINGS))
        self.assertLess(len(status) + 11, 1536)  # s_motorBuf in cmd_link.cpp
        error = head.replace('"ok"', '"error"') + _c_to_py(lit['kErrorTail']) % ('over_ceiling', 'x' * 80, 'um', 'ARMED')
        self.assertEqual(mp.check_motor_reply(json.loads(error))['error'], 'over_ceiling')

    def test_default_build_has_no_motor_code(self):
        """Every motor reference outside the motor files sits inside #if ORBITAL_MOTOR (the default HEX is
        bit-identical, STATUS); the motor implementation is never a .cpp file of its own."""
        self.assertFalse([p.name for p in FW.glob('motor*.cpp')])
        for name in ('cmd_link.cpp', 'cmd_proto.cpp', 'cmd_proto.h', 'orbital_daq_logger.ino', 'config.h'):
            text = _text(name)
            depth, motor_depth, stack = 0, 0, []
            for line in text.splitlines():
                s = line.strip()
                if s.startswith('#if'):
                    stack.append('ORBITAL_MOTOR' in s and 'ORBITAL_MOTOR_' not in s)
                elif s.startswith('#endif'):
                    stack.pop()
                elif s.startswith('#else'):
                    stack[-1] = False if stack[-1] else stack[-1]
                code = s.split('//')[0]
                if re.search(r'\bmotor::|\bparseMotor\b|motor_impl|s_motor\b|MotorRequest', code):
                    self.assertTrue(any(stack), f'{name}: motor code outside #if ORBITAL_MOTOR: {s}')

    def test_flash_tool_does_not_offer_the_motor_builds(self):
        from tools import compile_teensy_logger as ctl
        from tools import flash_teensy_logger as ftl
        self.assertEqual(ctl.VARIANTS['motor'], ['ORBITAL_MOTOR=1'])
        self.assertEqual(ctl.VARIANTS['motor_nolimits'], ['ORBITAL_MOTOR=1', 'ORBITAL_MOTOR_LIMITS=0'])
        self.assertEqual(ctl.VARIANTS['motor_estop'], ['ORBITAL_MOTOR=1', 'ORBITAL_MOTOR_ESTOP=1'])
        self.assertFalse({'motor', 'motor_nolimits', 'motor_estop'} & set(ftl.VARIANT_DEFINES))

    def test_estop_build_flag_is_recorded_and_defaults_off(self):
        """motor_estop turns on the pin 27 E-stop sense (NC to GND, HIGH = pressed or broken wire); the flag shows in
        the build flags the logger writes to the SD header, and every other build leaves the input absent."""
        config = _text('config.h')
        self.assertIn('#ifdef ORBITAL_MOTOR_ESTOP\n                                    " ORBITAL_MOTOR_ESTOP=" ORBITAL_STR(ORBITAL_MOTOR_ESTOP)', config)
        motor_cfg = _text('motor_config.h')
        self.assertIn('#define ORBITAL_MOTOR_ESTOP 0 ', motor_cfg)
        self.assertIn('constexpr bool kEstopPresent = ORBITAL_MOTOR_ESTOP != 0;', motor_cfg)
        self.assertIn('constexpr uint8_t kEstopActiveLevel = 1;', motor_cfg)
        self.assertIn('#define MOTOR_PIN_ESTOP 27', motor_cfg)


class SharedVectors(unittest.TestCase):
    def test_python_parser_gives_every_expected_answer(self):
        for v in mp.load_vectors():
            r = mp.parse_motor_request(v['line'].encode('ascii'))
            e = v['expect']
            self.assertEqual((r['error'], r['id'], r['op'], r['arg']), (e['error'], e['id'], e['op'], e['arg']), v['name'])
            if e['error'] == 'none':
                self.assertEqual(r['args'], e['args'], v['name'])

    def test_header_is_generated_from_the_vectors(self):
        self.assertEqual(mp.HEADER.read_text(encoding='utf-8'), mp.render_header())

    def test_card_parser_answers_unknown_op_to_every_motor_op(self):
        """What the default build (and every older logger) answers: unknown_op, nothing done."""
        for op in mp.OPS:
            line = proto.frame(json.dumps({'type': 'cmd', 'id': 9, 'op': op}, separators=(',', ':')))[:-1]
            self.assertEqual(proto.parse_request(line)['error'], 'unknown_op', op)
        for v in mp.load_vectors():
            if v['expect']['error'] == 'none':
                self.assertEqual(proto.parse_request(v['line'].encode())['error'], 'unknown_op', v['name'])


# ---------------------------------------------------------------------------------------------------------
# The state machine on the simulated rig, in simulated time (1 ms ticks).

class Rig:
    def __init__(self, limits=True, alarm=False, estop=False, **rig):
        self.sim = MotorSim(0, limits=limits, alarm=alarm, estop=estop, rig=SimRig(**rig))
        self.t = 0
        self.rid = 0

    def run(self, seconds, beat=True, until=None):
        end = self.t + int(seconds * 1e6)
        while self.t < end:
            self.t += 100_000
            if beat:
                self.cmd('motor_hb')
            self.sim.advance(self.t)
            if until and self.sim.core.state in until:
                return self.sim.core.state
        return self.sim.core.state

    def cmd(self, op, **args):
        self.rid += 1
        r = mp.parse_motor_request(mp.encode_request(self.rid, op, **args)[:-1])
        self.sim.advance(self.t)
        return self.sim.handle(r)

    def arm(self):
        self.cmd('motor_hb')
        reply = self.cmd('motor_arm')
        assert reply['status'] == 'ok', reply
        self.run(0.4)
        return reply


class StateMachine(unittest.TestCase):
    def test_arm_needs_a_heartbeat_and_idle_outputs_at_start(self):
        rig = Rig()
        c = rig.sim.core
        self.assertEqual((c.state, c.feed_enabled, c.drill_on, c.moving), ('IDLE', False, False, False))
        r = rig.sim.handle({'id': 1, 'op': 'motor_status', 'args': {}})   # status counts as a heartbeat
        self.assertEqual(r['status'], 'ok')
        rig.t += 2_000_000
        rig.sim.advance(rig.t)
        c.hb_seen = False
        self.assertEqual(c.arm(rig.t, Inputs())[0], 'no_heartbeat')
        rig.arm()
        self.assertTrue(c.feed_enabled)

    def test_jog_moves_the_commanded_distance_and_ceilings_refuse(self):
        rig = Rig()
        rig.arm()
        self.assertEqual(rig.cmd('motor_jog', dir='down', um=2000, ums=1000)['status'], 'ok')
        self.assertEqual(rig.run(5, until={'ARMED'}), 'ARMED')
        self.assertEqual(rig.sim.core.pos, mp.um_to_steps(2000))
        for args, error in (({'um': 10001, 'ums': 100}, 'over_ceiling'), ({'um': 100, 'ums': 2001}, 'over_ceiling'),
                            ({'um': 0, 'ums': 100}, 'bad_value')):
            reply = rig.cmd('motor_jog', dir='up', **args)
            self.assertEqual((reply['status'], reply['error']), ('error', error), args)
        self.assertEqual(rig.sim.core.pos, mp.um_to_steps(2000))   # refused, never clamped
        for name, value, error in (('feed_ums', 1001, 'over_ceiling'), ('depth_um', 150001, 'over_ceiling'),
                                   ('drill', 2, 'bad_value'), ('time_ms', 0, 'bad_value')):
            reply = rig.cmd('motor_set', name=name, value=value)
            self.assertEqual(reply['error'], error, name)
        self.assertEqual(rig.cmd('motor_set', name='nope', value=1)['error'], 'bad_arg')

    def test_stop_mid_feed_latches_with_drill_off_and_feed_holding(self):
        rig = Rig()
        rig.arm()
        for name, value in (('home', 0), ('start_um', 1000), ('depth_um', 6000), ('feed_ums', 200), ('spinup_ms', 200),
                            ('force_limit', 4000000)):
            self.assertEqual(rig.cmd('motor_set', name=name, value=value)['status'], 'ok')
        self.assertEqual(rig.cmd('motor_start')['status'], 'ok')
        self.assertEqual(rig.run(10, until={'DRILL'}), 'DRILL')
        rig.run(2)
        c = rig.sim.core
        self.assertTrue(c.drill_on and c.moving and c.feeding)
        pos = c.pos
        self.assertEqual(rig.cmd('motor_stop')['state'], 'STOPPED')
        self.assertEqual((c.reason, c.drill_on, c.moving, c.feed_enabled), ('stop_cmd', False, False, True))
        rig.run(2)
        self.assertEqual((c.state, c.pos), ('STOPPED', pos))           # latched, nothing moves
        self.assertEqual(rig.cmd('motor_jog', dir='up', um=100, ums=100)['error'], 'not_allowed')
        self.assertEqual(rig.cmd('motor_reset')['state'], 'ARMED')
        self.assertEqual(c.end_reason, 'stop_cmd')

    def test_limit_trip_latches_a_fault_and_jog_toward_it_is_refused(self):
        rig = Rig(bottom_um=3000, surface_um=50000)
        rig.arm()
        rig.cmd('motor_jog', dir='down', um=10000, ums=2000)
        self.assertEqual(rig.run(10, until={'FAULT'}), 'FAULT')
        c = rig.sim.core
        self.assertEqual((c.reason, c.drill_on, c.moving, c.feed_enabled), ('limit_bottom', False, False, True))
        self.assertLess(abs(rig.sim.rig.z_um() - 3000), 60)
        self.assertEqual(rig.cmd('motor_reset')['state'], 'ARMED')       # reset allowed with a limit open
        self.assertEqual(rig.cmd('motor_jog', dir='down', um=100, ums=100)['error'], 'inputs')
        self.assertEqual(rig.cmd('motor_jog', dir='up', um=1000, ums=500)['status'], 'ok')
        self.assertEqual(rig.run(5, until={'ARMED'}), 'ARMED')

    def test_force_limit_stops_a_run_and_only_jog_up_is_allowed(self):
        rig = Rig(surface_um=2000)
        rig.arm()
        for name, value in (('home', 0), ('start_um', 0), ('depth_um', 8000), ('feed_ums', 800), ('spinup_ms', 0),
                            ('drill', 0), ('force_limit', 300000)):
            rig.cmd('motor_set', name=name, value=value)
        self.assertEqual(rig.cmd('motor_start')['status'], 'ok')
        self.assertEqual(rig.run(20, until={'FAULT', 'DONE'}), 'FAULT')
        c = rig.sim.core
        self.assertEqual(c.reason, 'force')
        self.assertTrue(c.force_check)
        rig.cmd('motor_reset')
        self.assertEqual(rig.cmd('motor_jog', dir='down', um=100, ums=100)['error'], 'inputs')
        self.assertEqual(rig.cmd('motor_jog', dir='up', um=3000, ums=1000)['status'], 'ok')

    def test_force_sensor_lost_while_feeding(self):
        rig = Rig()
        rig.arm()
        rig.cmd('motor_jog', dir='down', um=5000, ums=500)
        rig.run(1)
        rig.sim.inject('axial_lost')
        self.assertEqual(rig.run(2, until={'FAULT'}), 'FAULT')
        self.assertEqual(rig.sim.core.reason, 'force_sensor')

    def test_pc_loss_stops_when_no_estop_is_configured(self):
        rig = Rig()
        rig.arm()
        rig.cmd('motor_jog', dir='down', um=8000, ums=500)
        rig.run(1)
        self.assertEqual(rig.run(3, beat=False, until={'STOPPED'}), 'STOPPED')
        c = rig.sim.core
        self.assertEqual((c.reason, c.moving, c.drill_on, c.feed_enabled), ('pc_lost', False, False, True))
        self.assertEqual(rig.cmd('motor_reset')['state'], 'ARMED')

    def test_pc_loss_continue_needs_and_follows_an_estop_input(self):
        sim = MotorSim(0, estop=True, pc_loss='continue')
        rid = [0]

        def send(op, **a):
            rid[0] += 1
            return sim.handle(mp.parse_motor_request(mp.encode_request(rid[0], op, **a)[:-1]))
        send('motor_arm')
        sim.advance(400_000)
        send('motor_jog', dir='down', um=3000, ums=1000)
        sim.advance(6_000_000)                                 # no heartbeat for 5.6 s: the jog still finishes
        self.assertEqual((sim.core.state, sim.core.pos), ('ARMED', mp.um_to_steps(3000)))
        sim.inject('estop')
        sim.advance(6_100_000)
        self.assertEqual((sim.core.state, sim.core.reason), ('FAULT', 'estop'))
        self.assertEqual(send('motor_reset')['error'], 'inputs')
        sim.inject('estop', False)
        self.assertEqual(send('motor_reset')['state'], 'ARMED')

    def test_driver_alarm_and_estop_inputs_when_configured(self):
        rig = Rig(alarm=True)
        rig.arm()
        rig.sim.inject('alarm')
        self.assertEqual(rig.run(0.5, until={'FAULT'}), 'FAULT')
        self.assertEqual(rig.sim.core.reason, 'driver_alarm')
        rig2 = Rig()                                          # not configured: the input is ignored
        rig2.arm()
        rig2.sim.inject('alarm')
        rig2.sim.inject('estop')
        self.assertEqual(rig2.run(0.5), 'ARMED')

    def test_full_sequence_with_homing_ends_done_at_the_origin(self):
        rig = Rig(top_um=-4000, surface_um=6000)
        rig.arm()
        for name, value in (('home', 1), ('start_um', 8000), ('depth_um', 12000), ('approach_ums', 4000),
                            ('feed_ums', 500), ('retract_ums', 4000), ('dwell_ms', 300), ('spinup_ms', 300),
                            ('force_limit', 4000000)):
            self.assertEqual(rig.cmd('motor_set', name=name, value=value)['status'], 'ok', name)
        self.assertEqual(rig.cmd('motor_start')['state'], 'HOMING')
        states = []
        for _ in range(600):
            rig.run(0.1)
            if not states or states[-1] != rig.sim.core.state:
                states.append(rig.sim.core.state)
            if rig.sim.core.state in ('DONE', 'FAULT', 'STOPPED'):
                break
        self.assertEqual(states, ['HOMING', 'APPROACH', 'DRILL', 'DWELL', 'RETRACT', 'DONE'])
        c = rig.sim.core
        self.assertEqual((c.end_reason, c.homed, c.pos, c.drill_on), ('depth_reached', True, 0, False))
        self.assertLess(abs(rig.sim.rig.z_um() - (-4000 + 1000)), 100)   # home = just below the top switch

    def test_drill_time_limit_retracts_without_a_fault(self):
        rig = Rig(surface_um=90000)
        rig.arm()
        for name, value in (('home', 0), ('depth_um', 20000), ('feed_ums', 1000), ('time_ms', 2000),
                            ('spinup_ms', 0)):
            rig.cmd('motor_set', name=name, value=value)
        rig.cmd('motor_start')
        self.assertEqual(rig.run(30, until={'DONE', 'FAULT', 'STOPPED'}), 'DONE')
        self.assertEqual(rig.sim.core.end_reason, 'time_limit')

    def test_start_refusals(self):
        rig = Rig(limits=False)
        rig.arm()
        rig.cmd('motor_set', name='home', value=1)
        self.assertEqual(rig.cmd('motor_start')['error'], 'bad_value')   # homing needs switches
        rig.cmd('motor_set', name='home', value=0)
        rig.cmd('motor_set', name='depth_um', value=1000)
        rig.cmd('motor_set', name='start_um', value=1000)
        self.assertEqual(rig.cmd('motor_start')['error'], 'bad_value')   # depth must be deeper
        rig.cmd('motor_set', name='depth_um', value=150000)
        rig.cmd('motor_set', name='feed_ums', value=10)
        self.assertEqual(rig.cmd('motor_start')['error'], 'over_ceiling')  # longer than 10 min
        rig.cmd('motor_drill', on=1, dir='fwd')
        self.assertEqual(rig.cmd('motor_start')['error'], 'not_allowed')   # manual drill on


# ---------------------------------------------------------------------------------------------------------
# The app path, in real time: fake motor logger -> SerialAcquisition -> MotorService -> local server.

class AppPath(unittest.TestCase):
    def setUp(self):
        from daq_settings import Settings
        from portable_server import build_server
        from tools.daqlink.fake_device import FakeLogger
        from serial_acquisition import SerialAcquisition
        self.tmp = tempfile.TemporaryDirectory()
        self.fakes = []

        def factory(store, settings):
            def transport(port, s):
                fake = FakeLogger(None, motor=MotorSim(rig=SimRig(surface_um=1500)))
                self.fakes.append(fake)
                return fake
            return SerialAcquisition(store, settings, transport_factory=transport,
                                     port_provider=lambda: [{'device': 'SIM-MOTOR', 'description': 'SYNTHETIC',
                                                             'vid': None, 'pid': None}])
        self.server = build_server(Path(self.tmp.name) / 'runs', port=0, seed=False, serial_factory=factory,
                                   settings=Settings(heartbeat_timeout=3.0), settings_file=Path(self.tmp.name) / 's.json')
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.base = f'http://127.0.0.1:{self.server.server_port}'

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        self.server.store.close()
        self.tmp.cleanup()

    def call(self, path, body=None):
        data = None if body is None else json.dumps(body).encode()
        req = urllib.request.Request(self.base + path, data=data, method='GET' if body is None else 'POST',
                                     headers={'Content-Type': 'application/json'})
        try:
            with urllib.request.urlopen(req, timeout=5) as response:
                return response.status, json.loads(response.read())
        except urllib.error.HTTPError as error:
            return error.code, json.loads(error.read())

    def wait_state(self, states, timeout):
        """The first telemetry in one of states that was sent at least 200 ms after this call (never a line that
        was already on its way when the last command was sent)."""
        first = (self.call('/api/motor/state')[1]['telemetry'] or {}).get('seq', -10)
        end = time.monotonic() + timeout
        while time.monotonic() < end:
            self.call('/api/motor/heartbeat', {})
            t = self.call('/api/motor/state')[1]['telemetry']
            if t and t['seq'] >= first + 2 and t['state'] in states:
                return t
            time.sleep(0.1)
        return self.call('/api/motor/state')[1]['telemetry']

    def test_sequence_stop_force_and_pc_loss_through_the_server(self):
        code, state = self.call('/api/motor/state')
        self.assertEqual((code, state['available']), (200, False))
        self.assertEqual(self.call('/api/motor/command', {'action': 'arm'})[0], 400)    # nothing connected
        self.call('/api/connections', {'action': 'connect', 'port': 'SIM-MOTOR', 'confirm_safe_open': True})
        self.assertEqual(self.wait_state({'IDLE'}, 5)['state'], 'IDLE')
        status = self.call('/api/motor/state')[1]
        self.assertTrue(status['available'] and status['synthetic'])
        self.assertEqual(status['status']['config']['pc_loss'], 'stop')
        self.assertEqual(self.call('/api/motor/command', {'action': 'fly'})[0], 400)
        self.assertEqual(self.call('/api/motor/command', {'action': 'arm'})[1]['state'], 'ARMED')
        time.sleep(0.4)
        # 1. a short run to DONE
        values = {'home': 0, 'start_um': 0, 'depth_um': 1000, 'feed_ums': 1000, 'spinup_ms': 200, 'dwell_ms': 200,
                  'retract_ums': 2000, 'force_limit': 4000000}
        replies = self.call('/api/motor/params', {'values': values})[1]['replies']
        self.assertTrue(all(r['status'] == 'ok' for r in replies))
        self.assertEqual(self.call('/api/motor/command', {'action': 'start'})[1]['state'], 'APPROACH')
        done = self.wait_state({'DONE', 'FAULT', 'STOPPED'}, 15)
        self.assertEqual((done['state'], done['end'], done['pos']), ('DONE', 'depth_reached', 0))
        # 2. STOP mid-feed
        self.call('/api/motor/params', {'values': {'depth_um': 5000, 'feed_ums': 500}})
        self.call('/api/motor/command', {'action': 'start'})
        self.wait_state({'DRILL'}, 5)
        time.sleep(0.8)
        stop = self.call('/api/motor/stop', {})[1]
        self.assertEqual((stop['state'], stop['reason']), ('STOPPED', 'stop_cmd'))
        t = self.wait_state({'STOPPED'}, 2)
        self.assertEqual((t['drill'], t['rate'], t['feed_en']), (False, 0, True))
        self.assertEqual(self.call('/api/motor/command', {'action': 'reset'})[1]['state'], 'ARMED')
        # 3. force limit: drill off, pressing into the sample at 1.5 mm
        self.call('/api/motor/command', {'action': 'jog', 'params': {'dir': 'up', 'um': 3000, 'ums': 2000}})
        self.wait_state({'ARMED'}, 5)
        self.call('/api/motor/params', {'values': {'drill': 0, 'depth_um': 6000, 'feed_ums': 1000,
                                                   'force_limit': 200000}})
        self.assertEqual(self.call('/api/motor/command', {'action': 'start'})[1]['status'], 'ok')
        t = self.wait_state({'FAULT', 'DONE'}, 15)
        self.assertEqual((t['state'], t['reason']), ('FAULT', 'force'))
        self.call('/api/motor/command', {'action': 'reset'})
        # 4. limit trip
        self.fakes[-1].motor.inject('limit_bottom')
        reply = self.call('/api/motor/command', {'action': 'jog', 'params': {'dir': 'down', 'um': 100, 'ums': 100}})[1]
        self.assertEqual(reply['error'], 'inputs')
        self.fakes[-1].motor.inject('limit_bottom', False)
        self.call('/api/motor/command', {'action': 'jog', 'params': {'dir': 'up', 'um': 9000, 'ums': 1000}})
        time.sleep(0.5)
        self.fakes[-1].motor.inject('limit_top')
        t = self.wait_state({'FAULT'}, 3)
        self.assertEqual((t['state'], t['reason']), ('FAULT', 'limit_top'))
        self.fakes[-1].motor.inject('limit_top', False)
        self.call('/api/motor/command', {'action': 'reset'})
        # 5. PC loss: the page stops beating, the server stops forwarding, the Teensy latches STOPPED
        self.call('/api/motor/command', {'action': 'jog', 'params': {'dir': 'up', 'um': 4000, 'ums': 500}})
        end = time.monotonic() + 8
        while time.monotonic() < end:
            t = self.call('/api/motor/state')[1]['telemetry']
            if t['state'] == 'STOPPED':
                break
            time.sleep(0.2)
        self.assertEqual((t['state'], t['reason']), ('STOPPED', 'pc_lost'))
        snap = self.server.controllers.get('serial').snapshot()
        self.assertEqual(snap['counters']['invalid_frames'], 0)
        self.assertEqual(snap['counters']['crc_rejects'], 0)

    def test_drill_page_stop_bar_and_keys_are_served(self):
        for path in ('/drill', '/drill.js', '/drill.css', '/motor-heartbeat-worker.js', '/shell.js', '/embed.js'):
            with urllib.request.urlopen(self.base + path, timeout=5) as response:
                self.assertEqual(response.status, 200, path)
        shell = (ROOT / 'web' / 'shell.html').read_text(encoding='utf-8')
        self.assertIn('id="motorStop"', shell)
        self.assertIn('id="tab-drill"', shell)
        js = (ROOT / 'web' / 'shell.js').read_text(encoding='utf-8')
        self.assertIn("event.key === 'Escape' || (key === ' ' && !typing)".replace('event.key', 'key'), js)
        self.assertIn("fetch('/api/motor/stop'", js)
        self.assertNotIn('confirm(', js + (ROOT / 'web' / 'drill.js').read_text(encoding='utf-8'))   # STOP never asks
        embed = (ROOT / 'web' / 'embed.js').read_text(encoding='utf-8')
        self.assertIn("send('motor-key', {key: event.key, typing})", embed)
        worker = (ROOT / 'web' / 'motor-heartbeat-worker.js').read_text(encoding='utf-8')
        self.assertIn("fetch('/api/motor/heartbeat'", worker)
        self.assertIn('setInterval(beat, 500)', worker)

    def test_sim_motor_server_lists_the_synthetic_port_beside_the_real_ones(self):
        from daq_settings import Settings
        from portable_server import SIM_MOTOR_PORT, build_server
        server = build_server(Path(self.tmp.name) / 'sim', port=0, seed=False, settings=Settings(),
                              settings_file=Path(self.tmp.name) / 's2.json', sim_motor=True)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            with urllib.request.urlopen(f'http://127.0.0.1:{server.server_port}/api/connections', timeout=5) as r:
                ports = json.loads(r.read())['discovery']['ports']
            self.assertEqual(ports[-1]['device'], SIM_MOTOR_PORT)
            self.assertIn('SYNTHETIC', ports[-1]['description'])
        finally:
            server.shutdown()
            server.server_close()
            server.store.close()

    def test_motor_ops_refused_for_a_logger_without_the_motor_build(self):
        from serial_acquisition import SerialAcquisition
        from tools.daqlink.fake_device import FakeLogger
        from portable_daq import RunStore
        from daq_settings import Settings
        store = RunStore(Path(self.tmp.name) / 'plain')
        fake = FakeLogger(None)
        acq = SerialAcquisition(store, Settings(), transport_factory=fake.factory,
                                port_provider=lambda: [{'device': 'F', 'description': '', 'vid': None, 'pid': None}])
        try:
            acq.command('connect', {'port': 'F', 'confirm_safe_open': True})
            end = time.monotonic() + 5
            while acq.commands() is None and time.monotonic() < end:
                time.sleep(0.02)
            with self.assertRaises(ValueError):
                acq.send_command_line(mp.encode_request(3, 'motor_stop'))
            self.assertFalse(acq.motor_build())
        finally:
            acq.close()
            store.close()


if __name__ == '__main__':
    unittest.main()
