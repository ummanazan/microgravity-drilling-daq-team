"""SYNTHETIC motor package: a Python twin of firmware/orbital_daq_logger/motor_core_impl.h plus a rig model, for the
simulator and the tests. No hardware. Everything it produces is SYNTHETIC.

MotorCore mirrors mcore::Core line by line (same states, reasons, parameters, rules and step planner); keep the
two in step. tests/test_motor.py checks the tables against the C source and runs the state machine through the
stop cases. The one deliberate difference: the firmware ticks every 50 us and emits at most one pulse per tick;
the twin may run with a longer tick (default 1 ms) and then emits several steps in one tick. Positions, rates and
state changes are the same to within a tick.

Rig (SimRig): a vertical carriage (position in micrometres, down positive, 0 = where it powered up) between a top
switch and a bottom switch (normally closed: tripped when the carriage is past them), a sample surface the bit
touches, an axial load cell whose raw count rises with penetration (much faster with the drill off), and the
drill speed. Faults can be injected: limit switch open (as a broken wire), driver alarm, E-stop, axial sensor
lost. MotorSim joins the two and answers motor requests and telemetry exactly in the firmware's reply shapes.
"""
import random

from . import motor_proto as mp

STATE = {name: i for i, name in enumerate(mp.STATES)}
REASON = {name: i for i, name in enumerate(mp.REASONS)}
RESULT = {name: i for i, name in enumerate(mp.RESULTS)}


class Inputs:
    __slots__ = ('top', 'bottom', 'alarm', 'estop', 'force_valid', 'force', 'force_t')

    def __init__(self, top=False, bottom=False, alarm=False, estop=False, force_valid=False, force=0, force_t=0):
        self.top, self.bottom, self.alarm, self.estop = top, bottom, alarm, estop
        self.force_valid, self.force, self.force_t = force_valid, force, force_t


class MotorCore:
    """mcore::Core in Python (times in microseconds, positions in steps, down positive)."""

    def __init__(self, now, limits=True, alarm=False, estop=False, pc_loss='stop', tick_us=1000, on_event=None):
        if pc_loss == 'continue' and not estop:
            raise ValueError("PC loss 'continue' needs a configured E-stop input (motor_config.h static_assert)")
        self.limits_present, self.alarm_present, self.estop_present = limits, alarm, estop
        self.pc_loss = pc_loss
        self.tick_us = tick_us
        self.on_event = on_event
        self.params = mp.param_defaults(limits)
        self.state, self.reason, self.last_reason, self.end_reason = 'IDLE', 'none', 'none', 'none'
        self.home_phase = 0
        self.feed_enabled = self.drill_on = self.drill_rev = self.homed = False
        self.moving = self.dir_down = self.force_check = self.hb_seen = self.feeding = False
        self.pos = self.target = self.origin = self.tare = self.last_force_delta = 0
        self.settle_ticks = 0
        self.v = self.vmax = self.acc = 0.0
        self.last_hb = 0
        self.enable_at = now
        self.run_start = 0
        self.phase_at = 0
        self.events = []
        self._emit(now, 'state', self.state)

    # -- helpers ----------------------------------------------------------------------------------------
    @staticmethod
    def ums_to_steps(ums):
        return ums * mp.CONFIG['pulses_per_rev'] / mp.CONFIG['lead_um']

    def _emit(self, now, kind, value):
        event = {'t': now, 'kind': kind, 'value': value}
        if kind == 'state':
            event.update(reason=self.reason, end=self.end_reason, homed=self.homed)
        self.events.append(event)
        self.events = self.events[-500:]
        if self.on_event:
            self.on_event(event)

    def _set_state(self, now, state, reason='none'):
        self.state, self.reason = state, reason
        self._emit(now, 'state', state)

    def running(self):
        return self.state in ('HOMING', 'APPROACH', 'DRILL', 'DWELL', 'RETRACT')

    def hb_fresh(self, now):
        return self.hb_seen and now - self.last_hb <= mp.CONFIG['heartbeat_timeout_ms'] * 1000

    def soft_min(self):
        return -mp.um_to_steps(mp.CONFIG['soft_min_homed_um'] if self.homed else mp.CEILINGS['max_travel_um'])

    def soft_max(self):
        return mp.um_to_steps(mp.CEILINGS['max_travel_um'])

    def soft_ok(self, p):
        return self.soft_min() <= p <= self.soft_max()

    def rate_milli(self):
        if not self.moving:
            return 0
        r = int(self.v * 1000)
        return r if self.dir_down else -r

    def _latch(self, now, fault, reason):
        was_running = self.running()
        self.moving = False
        self.v = self.acc = 0.0
        self.target = self.pos
        self.drill_on = self.feeding = False
        self.home_phase = 0
        self.last_reason = reason
        if was_running:
            self.end_reason = reason
        if reason == 'driver_alarm':
            self.homed = False
        self._set_state(now, 'FAULT' if fault else 'STOPPED', reason)

    def _start_move(self, target, vmax):
        self.target = target
        self.dir_down = target > self.pos
        self.settle_ticks = mp.CONFIG['dir_setup_ticks']
        self.v = self.acc = 0.0
        self.vmax = vmax
        self.moving = True

    def _move_done(self, now, inp):
        p = self.params
        if self.state == 'JOG':
            self._set_state(now, 'ARMED')
        elif self.state == 'HOMING':
            if self.home_phase == 1 or inp.top:
                self._latch(now, True, 'homing_failed')
                return
            self.pos = self.target = self.origin = 0
            self.homed = True
            self.home_phase = 0
            self._start_move(self.origin + mp.um_to_steps(p['start_um']), self.ums_to_steps(p['approach_ums']))
            self._set_state(now, 'APPROACH')
        elif self.state == 'APPROACH':
            self.drill_on = p['drill'] != 0
            self.drill_rev = p['drill_dir'] != 0
            self.feeding = False
            self.phase_at = now
            self._set_state(now, 'DRILL')
        elif self.state == 'DRILL':
            self.end_reason = 'depth_reached'
            self.phase_at = now
            self._set_state(now, 'DWELL')
        elif self.state == 'RETRACT':
            self.drill_on = False
            self._set_state(now, 'DONE')

    # -- the tick ---------------------------------------------------------------------------------------
    def tick(self, now, inp):
        """One tick. Returns the number of steps emitted (signed, down positive)."""
        p = self.params
        if self.state not in ('STOPPED', 'FAULT'):
            homing_seek = self.state == 'HOMING' and self.home_phase == 1
            downward = (self.moving and self.dir_down) or self.state in ('DRILL', 'DWELL')
            if self.estop_present and inp.estop:
                self._latch(now, True, 'estop')
            elif self.alarm_present and inp.alarm and self.feed_enabled:
                self._latch(now, True, 'driver_alarm')
            elif self.pc_loss == 'stop' and self.state != 'IDLE' and not self.hb_fresh(now):
                self._latch(now, False, 'pc_lost')
            elif homing_seek and inp.top:
                self.home_phase = 2
                self._start_move(self.pos + mp.um_to_steps(mp.CONFIG['home_backoff_um']),
                                 self.ums_to_steps(mp.CONFIG['home_backoff_ums']))
            elif self.moving and not self.dir_down and inp.top and self.state != 'HOMING':
                self._latch(now, True, 'limit_top')
            elif self.moving and self.dir_down and inp.bottom:
                self._latch(now, True, 'limit_bottom')
            elif self.running() and self.state != 'HOMING' and (inp.top or inp.bottom):
                self._latch(now, True, 'limit_bottom' if inp.bottom else 'limit_top')
            elif self.moving and self.state != 'HOMING' and not self.soft_ok(self.pos):
                self._latch(now, True, 'soft_limit')
            elif self.force_check and downward and (not inp.force_valid
                                                    or max(0, now - inp.force_t) > mp.CONFIG['force_stale_us']):
                self._latch(now, True, 'force_sensor')
            elif self.force_check and downward and abs(inp.force - self.tare) > p['force_limit']:
                self._latch(now, True, 'force')
            elif self.running() and now - self.run_start > mp.CEILINGS['max_run_ms'] * 1000:
                self._latch(now, True, 'run_time')
            elif self.state == 'DRILL' and not self.feeding and \
                    now - self.phase_at >= (p['spinup_ms'] if p['drill'] else 0) * 1000:
                self.feeding = True
                self.phase_at = now
                self._start_move(self.origin + mp.um_to_steps(p['depth_um']), self.ums_to_steps(p['feed_ums']))
            elif self.state == 'DRILL' and self.feeding and now - self.phase_at > p['time_ms'] * 1000:
                self.moving = False
                self.v = 0.0
                self.end_reason = 'time_limit'
                self._start_move(self.origin, self.ums_to_steps(p['retract_ums']))
                self._set_state(now, 'RETRACT')
            elif self.state == 'DWELL' and now - self.phase_at >= p['dwell_ms'] * 1000:
                self._start_move(self.origin, self.ums_to_steps(p['retract_ums']))
                self._set_state(now, 'RETRACT')
        if self.force_check and inp.force_valid:
            self.last_force_delta = inp.force - self.tare

        if not self.moving:
            return 0
        if self.settle_ticks:
            self.settle_ticks -= 1
            return 0
        if now - self.enable_at < mp.CONFIG['enable_settle_us']:
            return 0
        remaining = self.target - self.pos if self.dir_down else self.pos - self.target
        if remaining <= 0:
            self.moving = False
            self.v = self.acc = 0.0
            self._move_done(now, inp)
            return 0
        dt = self.tick_us * 1e-6
        a = self.ums_to_steps(mp.CONFIG['accel_ums2'])
        if self.v * self.v / (2 * a) >= remaining:
            self.v -= a * dt
        elif self.v < self.vmax:
            self.v += a * dt
        self.v = min(self.v, self.vmax)
        self.v = max(self.v, min(self.ums_to_steps(mp.CONFIG['min_start_ums']), self.vmax))
        self.acc += self.v * dt
        steps = min(int(self.acc), remaining)
        self.acc -= steps
        self.pos += steps if self.dir_down else -steps
        return steps if self.dir_down else -steps

    # -- commands ---------------------------------------------------------------------------------------
    def heartbeat(self, now):
        self.hb_seen = True
        self.last_hb = now

    def arm(self, now, inp):
        if self.state != 'IDLE':
            return 'not_allowed', ''
        if (self.estop_present and inp.estop) or (self.alarm_present and inp.alarm):
            return 'inputs', ''
        if not self.hb_fresh(now):
            return 'no_heartbeat', ''
        self.feed_enabled = True
        self.enable_at = now
        self.force_check = inp.force_valid and max(0, now - inp.force_t) <= mp.CONFIG['force_stale_us']
        self.tare = inp.force if self.force_check else 0
        self.last_force_delta = 0
        self._set_state(now, 'ARMED')
        return 'ok', ''

    def disarm(self, now):
        if self.moving or self.running():
            return 'not_allowed', ''
        self.drill_on = self.feed_enabled = self.homed = self.force_check = False
        if self.state not in ('STOPPED', 'FAULT'):
            self._set_state(now, 'IDLE')
        else:
            self._set_state(now, self.state, self.reason)
        return 'ok', ''

    def stop(self, now):
        if self.state in ('STOPPED', 'FAULT'):
            self.moving = False
            self.v = 0.0
            self.drill_on = False
            return 'ok', ''
        self._latch(now, False, 'stop_cmd')
        return 'ok', ''

    def reset(self, now, inp):
        if self.state not in ('STOPPED', 'FAULT'):
            return 'not_allowed', ''
        if (self.estop_present and inp.estop) or (self.alarm_present and inp.alarm):
            return 'inputs', ''
        if not self.hb_fresh(now):
            return 'no_heartbeat', ''
        self._set_state(now, 'ARMED' if self.feed_enabled else 'IDLE')
        return 'ok', ''

    def jog(self, now, inp, down, um, ums):
        if self.state not in ('ARMED', 'DONE') or self.moving:
            return 'not_allowed', 'jog needs the ARMED (or DONE) state with nothing moving'
        if um == 0:
            return 'bad_value', 'um must be at least 1'
        if um > mp.CEILINGS['max_jog_um']:
            return 'over_ceiling', 'um is above the jog ceiling'
        if ums == 0:
            return 'bad_value', 'ums must be at least 1'
        if ums > mp.CEILINGS['max_jog_ums']:
            return 'over_ceiling', 'ums is above the jog speed ceiling'
        if not self.hb_fresh(now):
            return 'no_heartbeat', ''
        if now - self.enable_at < mp.CONFIG['enable_settle_us']:
            return 'not_ready', 'the feed driver was enabled less than 300 ms ago'
        if down and inp.bottom:
            return 'inputs', 'the bottom limit switch is open (tripped or not wired)'
        if not down and inp.top:
            return 'inputs', 'the top limit switch is open (tripped or not wired)'
        if down and self.force_check and abs(self.last_force_delta) > self.params['force_limit']:
            return 'inputs', 'the axial force is over force_limit: only jog up'
        steps = mp.um_to_steps(um)
        target = self.pos + (steps if down else -steps)
        if not self.soft_ok(target):
            return 'over_ceiling', 'the move would leave the soft travel range'
        self._start_move(target, self.ums_to_steps(ums))
        self._set_state(now, 'JOG')
        return 'ok', ''

    def drill(self, now, on, rev):
        if self.running():
            return 'not_allowed', 'the sequence controls the drill; use STOP'
        if not on:
            self.drill_on = False
            return 'ok', ''
        if self.state not in ('ARMED', 'DONE'):
            return 'not_allowed', 'drill on needs the ARMED (or DONE) state'
        if self.drill_on and rev != self.drill_rev:
            return 'not_allowed', 'turn the drill off before changing direction'
        self.drill_rev = rev
        self.drill_on = True
        return 'ok', ''

    def set(self, now, name, value):
        if self.running():
            return 'not_allowed', 'parameters cannot change during a run'
        if value < mp.PARAM_MIN[name]:
            return 'bad_value', 'below the smallest allowed value'
        if value > mp.PARAM_MAX[name]:
            if name in mp.FLAG_PARAMS:
                return 'bad_value', 'must be 0 or 1'
            return 'over_ceiling', 'above the hard ceiling compiled into the firmware'
        self.params[name] = value
        self._emit(now, 'param', (name, value))
        return 'ok', ''

    def start(self, now, inp):
        p = self.params
        if self.state not in ('ARMED', 'DONE') or self.moving:
            return 'not_allowed', 'start needs the ARMED (or DONE) state'
        if self.drill_on:
            return 'not_allowed', 'turn the drill off first; the sequence switches it on'
        if not self.hb_fresh(now):
            return 'no_heartbeat', ''
        if now - self.enable_at < mp.CONFIG['enable_settle_us']:
            return 'not_ready', 'the feed driver was enabled less than 300 ms ago'
        if p['depth_um'] <= p['start_um']:
            return 'bad_value', 'depth_um must be deeper than start_um'
        if p['home'] and not self.limits_present:
            return 'bad_value', 'homing needs the limit switches (this build has none)'
        ms = (p['start_um'] * 1000 // p['approach_ums'] + (p['spinup_ms'] if p['drill'] else 0)
              + (p['depth_um'] - p['start_um']) * 1000 // p['feed_ums'] + p['dwell_ms']
              + p['depth_um'] * 1000 // p['retract_ums'])
        if ms > mp.CEILINGS['max_run_ms']:
            return 'over_ceiling', 'the planned run is longer than the run-time ceiling'
        if inp.bottom:
            return 'inputs', 'the bottom limit switch is open (tripped or not wired)'
        if inp.top and not p['home']:
            return 'inputs', 'the top limit switch is open (tripped or not wired)'
        if self.force_check and abs(self.last_force_delta) > p['force_limit']:
            return 'inputs', 'the axial force is already over force_limit'
        if not p['home'] and not self.soft_ok(self.pos + mp.um_to_steps(p['depth_um'])):
            return 'over_ceiling', 'depth_um from here would leave the soft travel range'
        self.run_start = now
        self.end_reason = 'none'
        if p['home']:
            self.home_phase = 1
            self._start_move(self.pos - mp.um_to_steps(mp.CEILINGS['max_travel_um'] + 10000),
                             self.ums_to_steps(mp.CONFIG['home_seek_ums']))
            self._set_state(now, 'HOMING')
        else:
            self.origin = self.pos
            self._start_move(self.origin + mp.um_to_steps(p['start_um']), self.ums_to_steps(p['approach_ums']))
            self._set_state(now, 'APPROACH')
        return 'ok', ''


class SimRig:
    """The SYNTHETIC rig around the core: carriage, switches, sample, load cell, drill speed."""

    def __init__(self, top_um=-17000, bottom_um=120000, surface_um=3000, seed=7):
        self.top_um, self.bottom_um, self.surface_um = top_um, bottom_um, surface_um
        self.z_steps = 0                  # the carriage, in steps from power-up (follows the pulses exactly)
        self.rpm = 0.0
        self.tare_counts = 12000
        self.static_counts_per_um = 400.0      # bit pressed into the sample without cutting
        self.cut_counts_per_ums = 2000.0       # cutting: force grows with the feed rate
        self.faults = set()                    # limit_top, limit_bottom, alarm, estop, axial_lost
        self.random = random.Random(seed)
        self.force = self.tare_counts

    def z_um(self):
        return mp.steps_to_um(self.z_steps)

    def update(self, dt_s, core):
        target_rpm = 200.0 if core.drill_on else 0.0
        self.rpm += (target_rpm - self.rpm) * min(1.0, dt_s / 0.3)
        penetration = self.z_um() - self.surface_um
        if penetration <= 0:
            load = 0.0
        elif self.rpm > 150:
            feed_ums = max(0.0, core.rate_milli() / 1000 * mp.CONFIG['lead_um'] / mp.CONFIG['pulses_per_rev'])
            load = self.cut_counts_per_ums * feed_ums + 20 * penetration
        else:
            load = self.static_counts_per_um * penetration
        self.force = int(self.tare_counts + load + self.random.gauss(0, 150))
        if self.rpm > 1 and penetration > 0:
            self.rpm = max(0.0, self.rpm - load / 20000)

    def inputs(self, now):
        z = self.z_um()
        return Inputs(top=z <= self.top_um or 'limit_top' in self.faults,
                      bottom=z >= self.bottom_um or 'limit_bottom' in self.faults,
                      alarm='alarm' in self.faults, estop='estop' in self.faults,
                      force_valid='axial_lost' not in self.faults, force=self.force,
                      force_t=now if 'axial_lost' not in self.faults else 0)


class MotorSim:
    """A SYNTHETIC motor build: the core twin, the rig, and the firmware's request and telemetry formats.
    Time is in microseconds on the caller's clock (the fake logger maps its wall clock onto the stream time)."""

    FAULTS = ('limit_top', 'limit_bottom', 'alarm', 'estop', 'axial_lost')

    def __init__(self, now_us=0, limits=True, alarm=False, estop=False, pc_loss='stop', tick_us=1000, rig=None):
        self.core = MotorCore(now_us, limits=limits, alarm=alarm, estop=estop, pc_loss=pc_loss, tick_us=tick_us)
        self.rig = rig or SimRig()
        self.now = now_us
        self.seq = 0
        self.tick_us = tick_us

    def advance(self, now_us):
        """Run ticks up to now_us."""
        while self.now + self.tick_us <= now_us:
            self.now += self.tick_us
            self.rig.update(self.tick_us * 1e-6, self.core)
            steps = self.core.tick(self.now, self._inputs())
            self.rig.z_steps += steps

    def _inputs(self):
        inp = self.rig.inputs(self.now)
        if not self.core.limits_present:
            inp.top = inp.bottom = False
        if not self.core.alarm_present:
            inp.alarm = False
        if not self.core.estop_present:
            inp.estop = False
        return inp

    def inject(self, fault, on=True):
        if fault not in self.FAULTS:
            raise ValueError(f'unknown fault {fault!r}; use one of ' + ', '.join(self.FAULTS))
        (self.rig.faults.add if on else self.rig.faults.discard)(fault)

    def axial_counts(self):
        return None if 'axial_lost' in self.rig.faults else self.rig.force

    def rpm_period_ticks(self):
        return int(150_000_000 * 60 / self.rig.rpm) if self.rig.rpm > 1 else None

    # -- the firmware's reply shapes ------------------------------------------------------------------------
    def _input_word(self, present, tripped):
        return 'absent' if not present else 'tripped' if tripped else 'ok'

    def telemetry(self):
        c, inp = self.core, self._inputs()
        rate_ums = int(c.rate_milli() * mp.CONFIG['lead_um'] / (mp.CONFIG['pulses_per_rev'] * 1000))
        packet = {'type': 'reply', 'id': 0, 'op': 'motor', 'status': 'telemetry', 't': self.now, 'seq': self.seq,
                  'state': c.state, 'reason': c.reason, 'last_reason': c.last_reason, 'end': c.end_reason,
                  'homed': c.homed, 'pos': c.pos, 'pos_um': mp.steps_to_um(c.pos),
                  'depth_um': mp.steps_to_um(c.pos - c.origin), 'target': c.target if c.moving else c.pos,
                  'rate': rate_ums, 'feed_en': c.feed_enabled, 'drill': c.drill_on, 'drill_rev': c.drill_rev,
                  'in': {'top': self._input_word(c.limits_present, inp.top),
                         'bottom': self._input_word(c.limits_present, inp.bottom),
                         'alarm': self._input_word(c.alarm_present, inp.alarm),
                         'estop': self._input_word(c.estop_present, inp.estop)},
                  'force': {'check': c.force_check, 'tare': c.tare, 'delta': c.last_force_delta if c.force_check else 0,
                            'limit': c.params['force_limit']},
                  'hb_ms': -1 if not c.hb_seen else min(999999, (self.now - c.last_hb) // 1000),
                  'pc_loss': c.pc_loss, 'run_ms': (self.now - c.run_start) // 1000 if c.running() else 0,
                  'synthetic': True}
        self.seq += 1
        return packet

    def status_reply(self, rid):
        c = self.core
        return {'type': 'reply', 'id': rid, 'op': 'motor_status', 'status': 'ok', 'state': c.state, 'reason': c.reason,
                'config': {'build': 'motor', 'firmware': '0.5.0-motor-SYNTHETIC',
                           'pulses_per_rev': mp.CONFIG['pulses_per_rev'], 'lead_um': mp.CONFIG['lead_um'],
                           'limits': 'present' if c.limits_present else 'absent',
                           'alarm': 'present' if c.alarm_present else 'absent',
                           'estop': 'present' if c.estop_present else 'absent', 'ena': 'not wired',
                           'pc_loss': c.pc_loss,
                           'hb_timeout_ms': mp.CONFIG['heartbeat_timeout_ms'], 'tick_us': c.tick_us,
                           'accel_ums2': mp.CONFIG['accel_ums2'],
                           'pins': {'step': 7, 'dir': 8, 'ena': 9, 'drill_en': 14, 'drill_dir': 15, 'drill_pwm': 33,
                                    'limit_top': 20, 'limit_bottom': 21, 'alarm': 26, 'estop': 27}},
                'ceilings': dict(mp.CEILINGS), 'params': dict(c.params)}

    def handle(self, request):
        """request: a parse_motor_request() result with error 'none'. Returns the reply packet."""
        c, now, op, a = self.core, self.now, request['op'], request['args']
        inp = self._inputs()
        c.heartbeat(now)
        arg = ''
        if op == 'motor_stop':
            result = c.stop(now)
        elif op == 'motor_arm':
            result = c.arm(now, inp)
        elif op == 'motor_disarm':
            result = c.disarm(now)
        elif op == 'motor_reset':
            result = c.reset(now, inp)
        elif op == 'motor_jog':
            result = c.jog(now, inp, a['dir'] == 'down', a['um'], a['ums'])
        elif op == 'motor_drill':
            result = c.drill(now, bool(a['on']), a.get('dir') == 'rev')
        elif op == 'motor_start':
            result = c.start(now, inp)
        elif op == 'motor_set':
            arg = a['name']
            if a['name'] not in mp.PARAMS:
                return self.error(request['id'], op, 'bad_arg', 'no such run parameter', 'name')
            result = c.set(now, a['name'], a['value'])
        else:
            result = ('ok', '')
        code, detail = result
        if code != 'ok':
            detail = detail or {'no_heartbeat': 'no heartbeat from the PC in the last second',
                                'inputs': 'the E-stop or the driver alarm is active',
                                'not_allowed': 'not allowed in this state'}.get(code, 'refused')
            return self.error(request['id'], op, code, detail, arg)
        if op == 'motor_status':
            return self.status_reply(request['id'])
        return {'type': 'reply', 'id': request['id'], 'op': op, 'status': 'ok', 'state': c.state, 'reason': c.reason}

    def error(self, rid, op, code, detail, arg=''):
        return {'type': 'reply', 'id': rid, 'op': op or '?', 'status': 'error', 'error': code, 'detail': detail,
                'arg': arg, 'state': self.core.state}

