"""The app's side of the motor package: the Drill tab and the STOP button talk to this through the local server
(portable_server.py, 127.0.0.1 only). Everything goes through the Connect tab's open USB connection
(serial_acquisition.SerialAcquisition), so the port is never opened twice, and only the motor ops of
tools/daqlink/motor_proto.py can be sent (the acquisition refuses them unless the logger reports a motor build).

Heartbeat chain (PC loss, docs/USB_PROTOCOL.md "Motor package"):
  page  -> server   the Drill tab or the STOP bar posts /api/motor/heartbeat every 500 ms while it is open;
  server -> Teensy  this service sends motor_hb every 200 ms, but only while a page heartbeat is younger than
                    PAGE_TIMEOUT_S. So the Teensy sees the PC as lost when the USB cable, the server or every app
                    page with the STOP button is gone; with no hardware E-stop it then latches STOPPED (pc_lost).
The Teensy is the authority for every check (states, ceilings, inputs); this module only checks the shape of the
request so the page gets a plain message, and passes the Teensy's answer through.
"""
import json
import threading
import time

from . import motor_proto as mp
from .client import CommandTimeout

PAGE_TIMEOUT_S = 3.0          # browsers slow hidden pages' timers to about 1 per second; 3 s tolerates that
REPLY_TIMEOUT_S = 1.5
ACTIONS = ('status', 'arm', 'disarm', 'stop', 'reset', 'jog', 'drill', 'set', 'start')


class MotorError(ValueError):
    """A plain message for the page (HTTP 400)."""


class MotorService:
    def __init__(self, acquisition, clock=time.monotonic, heartbeat_interval=mp.HEARTBEAT_INTERVAL_S,
                 page_timeout=PAGE_TIMEOUT_S, background=True):
        """acquisition() -> the current SerialAcquisition (it changes when the data folder changes)."""
        self.acquisition = acquisition
        self.clock = clock
        self.heartbeat_interval = heartbeat_interval
        self.page_timeout = page_timeout
        self.lock = threading.Lock()
        self.cond = threading.Condition(self.lock)
        self.next_id = int(time.time() * 1000) % 1_000_000_000 + 1
        self.replies = {}             # id -> reply packet, for the request waiting on it
        self.telemetry = None
        self.telemetry_at = None
        self.status = None            # the latest motor_status reply (config, ceilings, params)
        self.page_at = None
        self.hb_sent = 0
        self.hb_sent_at = None
        self.hb_error = None
        self.log = []                 # recent commands and replies, for the page
        self.attached_to = None
        self.stop_event = threading.Event()
        self.thread = None
        if background:
            self.thread = threading.Thread(target=self._heartbeat_loop, daemon=True)
            self.thread.start()

    # -- reply sink --------------------------------------------------------------------------------------
    def _attach(self):
        acq = self.acquisition()
        if acq is not self.attached_to:
            if self.attached_to is not None:
                self.attached_to.remove_reply_sink(self._sink)
            acq.add_reply_sink(self._sink)
            self.attached_to = acq
        return acq

    def _sink(self, payload):
        try:
            packet = json.loads(payload)
        except ValueError:
            return
        if not mp.is_motor_line(packet):
            return                          # a card reply: not ours
        try:
            mp.check_motor_reply(packet)
        except mp.ReplyError:
            return
        with self.cond:
            if packet['status'] == 'telemetry':
                self.telemetry = packet
                self.telemetry_at = self.clock()
            elif packet['id'] in self.replies:
                self.replies[packet['id']] = packet
                self.cond.notify_all()

    # -- availability ------------------------------------------------------------------------------------
    def available(self):
        acq = self._attach()
        if acq.state in {'DISCONNECTED', 'ERROR'} or not acq.definition:
            return False, 'Connect the Teensy first (Connect tab).'
        if not acq.motor_build():
            return False, (f"{acq.definition.get('firmware')} is not a motor build (no motor telemetry). The default "
                           'logger build drives no motor pin.')
        commands = acq.commands()
        if not commands or not commands.get('enabled'):
            return False, 'The logger switched its command channel off this boot (parser self-test failed).'
        return True, ''

    def page_beat(self):
        with self.lock:
            self.page_at = self.clock()
        return {'ok': True}

    def page_fresh(self):
        return self.page_at is not None and self.clock() - self.page_at <= self.page_timeout

    # -- requests ----------------------------------------------------------------------------------------
    def _send(self, op, wait=True, **args):
        acq = self._attach()
        with self.lock:
            rid = self.next_id
            self.next_id = self.next_id % 0xFFFFFFFF + 1
            if wait:
                self.replies[rid] = None
        line = mp.encode_request(rid, op, **args)
        try:
            acq.send_command_line(line)
        except ValueError:
            with self.lock:
                self.replies.pop(rid, None)
            raise
        if not wait:
            return None
        deadline = self.clock() + REPLY_TIMEOUT_S
        with self.cond:
            while self.replies.get(rid) is None:
                left = deadline - self.clock()
                if left <= 0:
                    self.replies.pop(rid, None)
                    raise CommandTimeout(f'no reply to {op} within {REPLY_TIMEOUT_S:g} s')
                self.cond.wait(min(left, 0.05))
            return self.replies.pop(rid)

    def _heartbeat_loop(self):
        while not self.stop_event.wait(self.heartbeat_interval):
            self.heartbeat_once()

    def heartbeat_once(self):
        """Send one motor_hb if a motor build is connected and an app page is alive. Returns True if sent."""
        try:
            ok, _ = self.available()
        except Exception as error:   # the acquisition is being replaced (data folder change)
            self.hb_error = str(error)
            return False
        if not ok:
            return False
        if not self.page_fresh():
            self.hb_error = 'no app page with the STOP button is open: heartbeats paused (the Teensy will stop)'
            return False
        try:
            self._send('motor_hb', wait=False)
        except (ValueError, OSError) as error:
            self.hb_error = str(error)
            return False
        with self.lock:
            self.hb_sent += 1
            self.hb_sent_at = self.clock()
            self.hb_error = None
        return True

    def command(self, action, params=None):
        """One action from the page. Returns the Teensy's reply (ok or error) as a dict."""
        params = params or {}
        if action not in ACTIONS:
            raise MotorError(f'Unknown motor action {action!r}; allowed: ' + ', '.join(ACTIONS))
        ok, reason = self.available()
        if not ok:
            raise MotorError(reason)
        args = {}
        if action == 'jog':
            if params.get('dir') not in ('up', 'down'):
                raise MotorError('jog dir must be up or down')
            args = {'dir': params['dir'], 'um': _uint(params.get('um'), 'um'), 'ums': _uint(params.get('ums'), 'ums')}
        elif action == 'drill':
            on = _uint(params.get('on'), 'on')
            if on > 1:
                raise MotorError('drill on must be 0 or 1')
            args = {'on': on}
            if params.get('dir') is not None:
                if params['dir'] not in ('fwd', 'rev'):
                    raise MotorError('drill dir must be fwd or rev')
                args['dir'] = params['dir']
        elif action == 'set':
            if params.get('name') not in mp.PARAMS:
                raise MotorError('set name must be one of ' + ', '.join(mp.PARAMS))
            args = {'name': params['name'], 'value': _uint(params.get('value'), 'value')}
        reply = self._send('motor_' + action, **args)
        if action == 'status' and reply.get('status') == 'ok':
            self.status = reply
        with self.lock:
            self.log.append({'t': self.clock(), 'action': action, 'args': args, 'status': reply.get('status'),
                             'error': reply.get('error'), 'detail': reply.get('detail'), 'state': reply.get('state')})
            self.log = self.log[-30:]
        return reply

    def stop(self):
        """STOP from the page: sent at once, no confirmation. Raises only when nothing can be sent at all."""
        return self.command('stop')

    def set_params(self, values):
        """Several motor_set requests in a row; stops at the first refusal and returns every reply."""
        replies = []
        for name, value in values.items():
            reply = self.command('set', {'name': name, 'value': value})
            replies.append({'name': name, **reply})
            if reply.get('status') != 'ok':
                break
        return replies

    def state(self):
        try:
            ok, reason = self.available()
        except Exception as error:
            ok, reason = False, str(error)
        now = self.clock()
        if not ok:
            self.status = None        # a reconnect may bring another board: ask again next time
        elif self.status is None:
            try:
                self.command('status')
            except (MotorError, CommandTimeout, ValueError):
                pass
        with self.lock:
            return {'available': ok, 'reason': reason,
                    'telemetry': self.telemetry if ok else None,
                    'telemetry_age_s': None if self.telemetry_at is None else now - self.telemetry_at,
                    'status': self.status if ok else None,
                    'heartbeat': {'page_fresh': self.page_fresh(), 'sent': self.hb_sent,
                                  'last_sent_age_s': None if self.hb_sent_at is None else now - self.hb_sent_at,
                                  'error': self.hb_error, 'interval_s': self.heartbeat_interval,
                                  'teensy_timeout_ms': mp.CONFIG['heartbeat_timeout_ms']},
                    'log': list(self.log[-12:]), 'synthetic': bool(self.telemetry and self.telemetry.get('synthetic'))}

    def close(self):
        self.stop_event.set()
        if self.thread:
            self.thread.join(timeout=2)
        if self.attached_to is not None:
            self.attached_to.remove_reply_sink(self._sink)
            self.attached_to = None


def _uint(value, name):
    if type(value) is not int or not 0 <= value <= 0xFFFFFFFF:
        raise MotorError(f'{name} must be a whole number from 0 to 4294967295')
    return value
