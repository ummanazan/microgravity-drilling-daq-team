"""Live USB checks: list serial ports (never opened) and listen read-only to orbital-daq/2.

The port is opened exactly as the host viewer opens it (serial_acquisition.open_read_only_port:
DTR and RTS deasserted, nothing ever written). The Teensy core sends USB serial data whether or
not DTR is set (cores/teensy4/usb_serial.c only checks usb_configuration), so nothing is lost.

The same checks also run on the dashboard's existing data link (StreamSession): it reads the
lines that serial_acquisition.SerialAcquisition already receives through a read-only tap, so the
port is never opened a second time.
"""
import json
import math
import threading
import time
from collections import deque

from tools.serial_ports import drop_tty_twins, venv_python

from . import decode
from .report import StageResult

# Teensyduino USB IDs (cores/teensy4/usb_desc.h in the installed core 1.62.0). The logger is built
# with usb=serial (tools/compile_teensy_logger.py FQBN), which enumerates as 16C0:0483.
TEENSY_VID = 0x16C0
TEENSY_LOGGER_PID = 0x0483
TEENSY_OTHER_SERIAL_PIDS = {0x048B: 'Dual Serial', 0x048C: 'Triple Serial', 0x0487: 'Serial + Keyboard + Mouse',
                            0x0489: 'Serial + MIDI', 0x04D0: 'Serial (other USB type)'}
USB_RATE_HZ = 50.0
MAX_LINE = 16384


def _default_lister():
    from serial.tools import list_ports
    return list_ports.comports()


def classify_port(p):
    vid, pid = getattr(p, 'vid', None), getattr(p, 'pid', None)
    if vid == TEENSY_VID and pid == TEENSY_LOGGER_PID:
        return 'teensy-serial'
    if vid == TEENSY_VID:
        return 'teensy-other'
    return 'other'


def ports(lister=None):
    """List serial ports and flag the Teensy. Never opens a port. On a Mac only the /dev/cu. device of each
    port counts (tools/serial_ports.py), so one Teensy never shows as two."""
    res = StageResult('ports', 'serial ports (listed only, never opened)')
    try:
        found = drop_tty_twins((lister or _default_lister)())
    except ImportError:
        res.fail('pyserial', 'pyserial is not importable', 'the command was not run with the project Python',
                 f'Run it as {venv_python()} -m tools.bringup ports from the repo folder.')
        return res
    rows = []
    for p in found:
        kind = classify_port(p)
        vid, pid = getattr(p, 'vid', None), getattr(p, 'pid', None)
        ids = f'{vid:04X}:{pid:04X}' if vid is not None and pid is not None else 'no USB id'
        rows.append({'device': p.device, 'description': getattr(p, 'description', ''), 'usb_id': ids, 'kind': kind,
                     'serial_number': getattr(p, 'serial_number', None)})
        label = {'teensy-serial': 'TEENSY (logger USB type)', 'teensy-other': 'Teensy, other USB type',
                 'other': 'not a Teensy'}[kind]
        res.info(p.device, f'{ids} {label}: {getattr(p, "description", "")}')
    res.facts['ports'] = rows
    teensies = [r for r in rows if r['kind'] == 'teensy-serial']
    others = [r for r in rows if r['kind'] == 'teensy-other']
    if len(teensies) == 1:
        res.ok('Teensy found', f"{teensies[0]['device']} (USB {teensies[0]['usb_id']})")
        res.next_on_pass = (f"Run: {venv_python()} -m tools.bringup listen --port {teensies[0]['device']} "
                            '--seconds 20')
    elif len(teensies) > 1:
        res.fail('Teensy found', f"{len(teensies)} Teensy serial ports: {', '.join(r['device'] for r in teensies)}",
                 'more than one Teensy is plugged in', 'Unplug every Teensy except the logger and run ports again.')
    elif others:
        res.fail('Teensy found', f"a Teensy is present but with another USB type ({others[0]['usb_id']})",
                 'it runs other firmware (not the logger), so it does not show as 16C0:0483',
                 'Flash the logger: tools\\flash_teensy_logger.py (see docs/HARDWARE_BRINGUP.md).')
    else:
        res.fail('Teensy found', 'no serial port with USB id 16C0:0483',
                 'the USB cable is charge-only, the board is not powered, it has no firmware with USB serial yet '
                 '(a new Teensy runs a blink program that does not show a port), or it sits in the bootloader',
                 'Try a different USB cable that you know carries data, watch for the Teensy LED, then run ports again. '
                 'A brand new Teensy may show no port until the logger is flashed: that is fine, go to the flash step.')
    return res


class ListenStats:
    """Parses orbital-daq/2 lines with daq_protocol and keeps the counters the checks need."""

    def __init__(self, project='microgravity'):
        self.project = project
        self.definition = None
        self.hello = None
        self.boot_ids = []
        self.lines = 0
        self.crc_rejects = 0
        self.undecodable = 0
        self.invalid = 0
        self.oversize = 0
        self.resets = 0
        self.replies = 0
        self.samples = []            # (sequence, timestamp_us, values)
        self.gaps = 0
        self.health = []
        self.events = []
        self.errors = []
        self.buffer = b''
        self.discard = False

    def feed(self, chunk):
        if self.discard:
            _, nl, chunk = chunk.partition(b'\n')
            if not nl:
                return
            self.discard = False
        self.buffer += chunk
        while b'\n' in self.buffer:
            line, self.buffer = self.buffer.split(b'\n', 1)
            if len(line) > MAX_LINE:
                self.oversize += 1
                continue
            self.line(line.rstrip(b'\r'))
        if len(self.buffer) > MAX_LINE:
            self.buffer = b''
            self.discard = True
            self.oversize += 1

    def line(self, raw):
        import daq_protocol as dp
        self.lines += 1
        try:
            payload, has_crc = dp.split_crc(raw)
        except dp.CrcError as error:
            self.crc_rejects += 1
            self._err(str(error))
            return
        if not has_crc:
            self.crc_rejects += 1
            self._err('line without a CRC suffix')
            return
        try:
            packet = json.loads(payload.decode('utf-8'))
        except UnicodeDecodeError:
            self.undecodable += 1
            return
        except ValueError as error:
            self.invalid += 1
            self._err(f'JSON: {error}')
            return
        try:
            kind = packet.get('type')
            if kind == 'reply':
                self.replies += 1    # answers to PC commands (firmware 0.4.0): not part of the stream checks
                return
            if kind == 'hello':
                definition = dp.manifest_v2(packet, self.project)
                if self.definition and definition['boot_id'] != self.definition['boot_id']:
                    self.resets += 1
                if definition['boot_id'] not in self.boot_ids:
                    self.boot_ids.append(definition['boot_id'])
                self.definition, self.hello = definition, packet
                return
            if self.definition is None:
                return               # lines before the first hello cannot be validated yet
            if packet.get('boot_id') != self.definition['boot_id']:
                self.resets += 1
                self.definition = None
                return
            if kind == 'sample':
                seq, ts, values = dp.sample(packet, self.definition)
                if self.samples and seq > self.samples[-1][0] + 1:
                    self.gaps += seq - self.samples[-1][0] - 1
                self.samples.append((seq, ts, values))
            elif kind == 'health':
                self.health.append(dp.health_v2(packet, self.definition))
            elif kind == 'event':
                self.events.append(dp.event_v2(packet, self.definition))
            else:
                raise ValueError(f'unknown line type {kind!r}')
        except (ValueError, TypeError, KeyError) as error:
            self.invalid += 1
            self._err(str(error))

    def _err(self, message):
        if len(self.errors) < 20:
            self.errors.append(message)

    def device_provenance(self):
        out = {}
        if not self.definition:
            return out
        chans = {c['id']: c['provenance'] for c in self.definition['config']['channels']}
        for device, ids in decode.DEVICE_CHANNELS.items():
            provs = {chans.get(i) for i in ids if i in chans}
            out[device] = provs.pop() if len(provs) == 1 else ('MIXED' if provs else 'NOT DECLARED')
        return out

    def channel_values(self, channel, start=0):
        return [v[channel] for _, _, v in self.samples[start:] if channel in v]


class LiveSession:
    """A read-only connection plus a ListenStats. collect(seconds) reads for that long."""

    def __init__(self, port, transport_factory=None, clock=None, project='microgravity'):
        self.port = port
        self.clock = clock or (lambda: time.monotonic())
        self.stats = ListenStats(project)
        if transport_factory is None:
            from daq_settings import Settings
            from serial_acquisition import open_read_only_port
            transport_factory = open_read_only_port
            settings = Settings()
        else:
            settings = None
        self.connection = transport_factory(port, settings)
        self.elapsed = 0.0

    def collect(self, seconds):
        start = self.clock()
        deadline = start + seconds
        while self.clock() < deadline:
            chunk = self.connection.read(4096)
            if chunk:
                self.stats.feed(chunk)
        self.elapsed += self.clock() - start

    def close(self):
        try:
            self.connection.close()
        except OSError:
            pass


class Cancelled(Exception):
    """A live check was cancelled (or timed out) while it was listening."""


class StreamSession:
    """Same interface as LiveSession (stats, elapsed, collect, close), fed by a source that already holds
    the port: anything with add_tap(fn), remove_tap(fn) and optionally last_hello_line (the dashboard's
    SerialAcquisition). Each tap call delivers one complete line. Nothing is opened and nothing is written.

    The most recent hello already received on that connection seeds the statistics, so the checks do not
    have to wait up to 5 s for the next periodic hello. wait(seconds) is injectable for tests; by default
    it waits on the cancel event."""

    def __init__(self, source, clock=None, cancel=None, wait=None, project='microgravity'):
        self.source = source
        self.clock = clock or (lambda: time.monotonic())
        self.cancel = cancel or threading.Event()
        self.wait = wait or self.cancel.wait
        self.stats = ListenStats(project)
        self.elapsed = 0.0
        self._lines = deque()
        seed = getattr(source, 'last_hello_line', None)
        if seed:
            self.stats.feed(bytes(seed).rstrip(b'\n') + b'\n')
        source.add_tap(self._tap)
        self._closed = False

    def _tap(self, line):
        self._lines.append(line)      # deque.append is thread-safe; the reader thread calls this

    def _drain(self):
        while self._lines:
            self.stats.feed(self._lines.popleft())

    def collect(self, seconds):
        start = self.clock()
        deadline = start + seconds
        try:
            while True:
                if self.cancel.is_set():
                    raise Cancelled('cancelled while listening')
                self._drain()
                left = deadline - self.clock()
                if left <= 0:
                    break
                self.wait(min(0.05, left))
            self._drain()
        finally:
            self.elapsed += self.clock() - start

    def close(self):
        if not self._closed:
            self._closed = True
            self.source.remove_tap(self._tap)


def polling_checks(res, health, provenance):
    """Status-polling counters from the health line (firmware 0.2.0 and later; older firmware has none).

    polls_empty: status reads that found no new data (normal, about 1 to 2 per sample).
    samples_missed: gaps longer than 1.5 sample periods, so a sample was probably overwritten before a
    poll read it. Any value above zero for a present sensor is a WARN here; the session check turns the
    same loss into a COUNTER_GAP failure.
    """
    rows = [line for line in health if isinstance(line.get('samples_missed'), list)]
    if not rows:
        return
    first, last = rows[0], rows[-1]
    present = [d for d in decode.POLLED_DEVICES if provenance.get(d) == 'REAL']
    facts = {}
    for i, device in enumerate(decode.POLLED_DEVICES):
        facts[device] = {'polls_empty': last['polls_empty'][i], 'samples_missed': last['samples_missed'][i],
                         'samples_missed_while_listening': last['samples_missed'][i] - first['samples_missed'][i]}
    res.facts['polling'] = facts
    if not present:
        return
    res.info('Status polling', '; '.join(f"{decode.FRIENDLY[d]}: {facts[d]['polls_empty']} empty polls, "
                                         f"{facts[d]['samples_missed']} suspected missed" for d in present))
    missed = {d: facts[d]['samples_missed'] for d in present if facts[d]['samples_missed']}
    if missed:
        res.warn('Missed samples', ', '.join(f'{decode.FRIENDLY[d]} {n}' for d, n in missed.items()),
                 'a status poll came too late and the sensor overwrote a sample (bus busy, bus errors or a loose '
                 'cable)', 'Reseat the cables on that bus and check the I2C error counters; the session check '
                 'reports the same loss as a counter gap.')
    else:
        res.ok('Missed samples', 'no suspected missed samples on the polled sensors')


def device_word(stats, device, provenance):
    """How a device is described in the Devices line. The RPM input is a capture pin, not a sensor that can
    be found: REAL only means the capture is armed, so say whether any pulse arrived."""
    if device == 'rpm' and provenance == 'REAL':
        pulses = len(stats.channel_values('rpm_period_ticks'))
        if not pulses:
            return 'RPM input enabled, no pulses seen'
        return f'RPM input enabled, pulses seen ({pulses} sample lines with a period)'
    return f'{decode.FRIENDLY[device]} {provenance}'


SENSOR_OK = ('FOUND', 'SYNTHETIC', 'DISABLED')


def sensor_config_checks(res, sensors):
    """Report how the logger was configured (firmware 0.3.0 hello: config, bus_map, detected;
    docs/SENSOR_CONFIG.md): the source of the layout and why, every problem in DAQCONFIG.TXT, the parser
    self-test, and each role that is not FOUND with the logger's own explanation."""
    if sensors is None:
        res.info('Sensor config', 'this firmware does not report its sensor configuration (before 0.3.0)')
        return
    res.facts['sensor_config'] = sensors
    load = ', '.join(f'wire{i} {v:g}%' for i, v in enumerate(sensors['bus_load_pct']))
    if sensors['source'] == 'file':
        res.ok('Sensor config', f'DAQCONFIG.TXT from the microSD card is in use (estimated bus load {load})')
    elif sensors['problem_count']:
        shown = sensors['problems']
        more = sensors['problem_count'] - len(shown)
        res.warn('Sensor config', f"{sensors['reason']}: " + '; '.join(shown) + (f'; and {more} more' if more else ''),
                 'DAQCONFIG.TXT on the card has a mistake, so the logger ignored it and kept its built-in layout',
                 'Fix the lines listed (docs/SENSOR_CONFIG.md lists every message), or save a new file from the app '
                 '(Connect tab, Save SD config file), copy it to the card root and power-cycle the Teensy.')
    else:
        res.info('Sensor config', f"{sensors['reason']} (estimated bus load {load})")
    card = sensors.get('card')   # firmware 0.3.1: how the microSD card started at boot
    if card:
        error = (f", last SdFat error {card['sd_error']} (data {card['sd_error_data']})"
                 if card['sd_error'] != '0x00' else '')
        res.info('microSD start', f"{card['attempts']} SdFat start attempt{'s' if card['attempts'] != 1 else ''} "
                 f"at boot{error}")
    selftest = sensors['selftest']
    if selftest['failed']:
        res.fail('Config self-test', f"{selftest['failed']} of {selftest['checks']} parser checks failed at boot",
                 'the firmware\'s DAQCONFIG.TXT parser does not match the shared test vectors, so it uses its built-in '
                 'layout', 'Reflash the verified build; if it repeats, stop and report it.')
    for role, entry in sensors['bus_map'].items():
        address = f" {entry['address']}" if entry['address'] else ''
        where = f"{entry['bus']}{address}, {entry['rate_hz']} Hz" if entry['bus'] != 'none' else 'switched off'
        if entry['status'] in SENSOR_OK:
            res.info(f'Sensor map {role}', f"{entry['status']} ({where}): {entry['note']}")
        else:
            res.info(f'Sensor map {role}', f"{entry['status']}: {entry['note']}")
    if sensors['detected']:
        res.info('I2C scan', ', '.join(f"{d['bus']} {d['address'] or ''} {d['part']}".replace('  ', ' ')
                                         for d in sensors['detected'])
                 + (f" (and {sensors['detected_total'] - len(sensors['detected'])} more)"
                    if sensors['detected_total'] > len(sensors['detected']) else ''))


def command_checks(res, definition, health):
    """Firmware 0.4.0 hello fields: the PC command channel (orbital-cmd/1, /2 since 0.4.1) and each IMU's clock trim
    INTERNAL_FREQ_FINE, both INFO. A failed command parser self-test is a FAIL (the Teensy then refuses every
    command this boot). Older firmware has neither field and gets one INFO line each."""
    definition = definition or {}
    commands = definition.get('commands')
    if commands is None:
        res.info('Commands', 'this firmware accepts no PC commands (before 0.4.0): copy sessions off the card by hand')
    else:
        res.facts['commands'] = commands
        self_test = commands['selftest']
        if commands['enabled']:
            res.info('Commands', f"{commands['protocol']} supported: {', '.join(commands['ops'])} "
                     f"(request parser self-test {self_test['checks'] - self_test['failed']} of {self_test['checks']})"
                     + ('; download tuning knobs chunk and budget' if commands.get('knobs') else ''))
        else:
            res.fail('Commands', f"{commands['protocol']} switched off: {self_test['failed']} of {self_test['checks']} "
                     'request parser self-test checks failed at boot',
                     'the firmware\'s command parser does not match the shared test vectors, so it refuses every command',
                     'Reflash the verified build; if it repeats, stop and report it. Logging is not affected.')
        rows = [h for h in health if 'cmd_ok' in h]
        if rows:
            h = rows[-1]
            res.info('Command counters', f"ok {h['cmd_ok']}, rejected {h['cmd_rejected']}, file bytes sent "
                     f"{h['cmd_bytes']}, pauses for the ring buffer {h['cmd_pauses']}, dropped {h['cmd_aborted']}")
    trims = definition.get('imu_freq_fine')
    if trims is None:
        if commands is None:
            res.info('IMU clock trim', 'not in this firmware\'s hello (before 0.4.0); the SD header has it')
        return
    res.facts['imu_freq_fine'] = trims
    words = []
    for role in ('frame_imu', 'drill_imu'):
        value = trims.get(role)
        if value is None:
            words.append(f'{decode.FRIENDLY[role]} unknown')
        else:
            words.append(f'{decode.FRIENDLY[role]} INTERNAL_FREQ_FINE {value:+d} (0x{value & 0xFF:02X}, clock '
                         f'{value * decode.ISM330DHCX_FREQ_FINE_STEP * 100:+.2f}%)')
    res.info('IMU clock trim', '; '.join(words) + ' (unknown: not found, trim not readable, or the SYNTH build)')


def listen_checks(res, live, expect=(), rehearsal=False):
    s = live.stats
    res.facts.update(lines=s.lines, samples=len(s.samples), seconds=round(live.elapsed, 2))
    if s.hello is None:
        res.fail('Hello', f'no orbital-daq/2 hello in {live.elapsed:.0f} s ({s.lines} lines, {s.crc_rejects} CRC rejects)',
                 'wrong port, the logger firmware is not flashed, or the board is still rebooting',
                 'Run ports to confirm the COM port, wait 5 s after plugging in, and listen again. If it stays silent, '
                 'flash the logger (docs/HARDWARE_BRINGUP.md, Flash step).')
        return
    hello = s.hello
    synthetic = hello.get('provenance') == 'SYNTHETIC'
    res.ok('Hello', f"{hello['device_id']} {hello['firmware']}, boot {hello['boot_id'][:8]}, session {hello['session']}, "
           f"provenance {hello['provenance']}" + (' (SYNTHETIC build: generated data, labelled)' if synthetic else ''))
    if synthetic or hello['firmware'].endswith('FIXTURE') or 'SYNTHETIC' in hello['firmware']:
        res.synthetic = True
    res.facts.update(hello={k: hello[k] for k in ('device_id', 'firmware', 'boot_id', 'session', 'provenance')})
    if hello.get('golden_ok') is True:
        res.ok('Golden self-test', 'golden_ok true: the log encoder matches the format')
    else:
        res.fail('Golden self-test', 'golden_ok false', 'the firmware\'s log encoder failed its boot self-test, so it '
                 'does not write the SD card', 'Reflash the verified build; if it repeats, stop and report it.')
    sd_now = s.health[-1]['sd_ok'] if s.health else hello.get('sd_ok')
    if sd_now is True:
        res.ok('SD card', f"sd_ok true, logging to session {hello['session']}")
    else:
        res.fail('SD card', 'sd_ok false: the microSD primary record is NOT being written',
                 'no card in the Teensy slot, the card is not FAT32 or exFAT, or it is not pushed in until it clicks',
                 'Unplug USB, push the microSD card fully into the Teensy 4.1 slot (contacts facing the board), '
                 'replug and listen again. If it repeats, format the card FAT32 or exFAT on the laptop.')
    if s.crc_rejects == 0:
        res.ok('Line CRC', f'{s.lines} lines, 0 CRC rejects')
    elif s.crc_rejects <= max(1, s.lines // 100):
        res.warn('Line CRC', f'{s.crc_rejects} of {s.lines} lines rejected', 'a noisy USB connection or hub',
                 'Plug straight into the laptop, not through a hub; the SD log is unaffected.')
    else:
        res.fail('Line CRC', f'{s.crc_rejects} of {s.lines} lines rejected', 'a damaged cable or a different firmware',
                 'Try another data USB cable straight into the laptop; reflash if it continues.')
    if s.invalid or s.undecodable or s.oversize:
        res.warn('Line format', f'{s.invalid} invalid, {s.undecodable} undecodable, {s.oversize} oversize lines; '
                 f"first error: {(s.errors or ['none'])[0]}", 'firmware and host disagree on a field',
                 'Report this with the JSON result (it is a software mismatch, not wiring).')
    n = len(s.samples)
    # Lines before the first hello cannot be validated and are not counted, so dividing by the whole listen time
    # under-reports the rate by up to 5 s worth. Measure over the device-time span of the samples actually counted.
    span_s = (s.samples[-1][1] - s.samples[0][1]) / 1e6 if n >= 2 else 0.0
    if span_s > 0:
        rate = (n - 1) / span_s
    else:
        rate = n / live.elapsed if live.elapsed > 0 else 0.0
    res.facts['usb_rate_hz'] = rate
    present = [d for d, p in s.device_provenance().items() if p in ('REAL', 'SYNTHETIC')]
    if n == 0 and not present:
        res.info('USB samples', 'no samples: every channel is ABSENT (bare Teensy with the default build is silent '
                 'on samples; health and hello still arrive)')
    elif abs(rate / USB_RATE_HZ - 1) <= 0.10:
        res.ok('USB rate', f'{rate:.1f} lines/s received (50 expected), {s.gaps} sequence gaps')
    else:
        res.fail('USB rate', f'{rate:.1f} sample lines/s received, 50 expected',
                 'the laptop is not keeping up, or samples stop (a sensor stopped answering)',
                 'Close other programs using the port (the browser connection page), plug straight into the laptop, '
                 'and listen again.')
    if s.health:
        hl = s.health[-1]
        hm = {k: max(x[k] for x in s.health) for k in ('ring_high_water', 'drops', 'sd_max_write_us',
                                                       'usb_dropped_lines')}
        i2c = [max(x['i2c_errors'][i] for x in s.health) for i in range(3)]
        sd_errors = max(x.get('sd_errors', 0) for x in s.health)
        res.facts['health_max'] = dict(hm, i2c_errors=i2c, sd_errors=sd_errors, segment=hl['segment'],
                                       block_seq=hl['block_seq'])
        res.info('Health maxima', f"ring {hm['ring_high_water']} B, SD max write {hm['sd_max_write_us'] / 1000:.1f} ms, "
                 f"I2C errors {i2c}, segment {hl['segment']}, block {hl['block_seq']}")
        if hm['drops'] or sd_errors:
            res.fail('Logger loss', f"drops {hm['drops']}, sd_errors {sd_errors}",
                     'the SD card could not keep up or failed', 'Try another card (name brand, A1/A2), reformat, retry.')
        else:
            res.ok('Logger loss', 'drops 0, sd_errors 0')
        # The device counters are totals since boot. Only growth DURING this listen points at a live problem;
        # a constant non-zero total happened earlier (for example while no program had the port open).
        h0 = s.health[0]
        i2c_new = [hl['i2c_errors'][i] - h0['i2c_errors'][i] for i in range(3)]
        if any(i2c_new):
            res.warn('I2C errors', f'Wire/Wire1/Wire2 errors during this listen {i2c_new} (totals {i2c})',
                     'a loose Qwiic cable or a marginal bus', 'Reseat the cables of the sensors on the bus that counts errors.')
        elif any(i2c):
            res.info('I2C errors', f'totals {i2c} since boot, none during this listen (often the start-up probe of a '
                     'sensor that is not connected)')
        usb_new = hl['usb_dropped_lines'] - h0['usb_dropped_lines']
        if usb_new:
            res.warn('USB drops', f'{usb_new} lines dropped by the Teensy during this listen (USB view only; SD unaffected)',
                     'the laptop read too slowly', 'Close other serial programs.')
        elif hm['usb_dropped_lines']:
            res.info('USB drops', f"{hm['usb_dropped_lines']} lines dropped since boot, none during this listen (the Teensy "
                     'counts lines it could not send while no program had the port open; SD unaffected)')
        polling_checks(res, s.health, s.device_provenance())
    else:
        res.warn('Health', 'no health line received', 'listened for less than 2 s', 'Listen for at least 10 s.')
    names = [e['name'] for e in s.events]
    res.info('Events', ', '.join(f'{n} x{names.count(n)}' for n in sorted(set(names))) or 'none')
    if 'SD_ERROR' in names:
        res.fail('SD events', 'SD_ERROR event received', 'the card failed a write',
                 'Try another card; reformat; retry.')
    if s.resets:
        res.warn('Resets', f'{s.resets} board reset(s) while listening', 'the board lost power or crashed',
                 'Use a shorter USB cable straight into the laptop; check nothing shorts the 3.3 V pin.')
    prov = s.device_provenance()
    res.facts['device_provenance'] = prov
    res.info('Devices', ', '.join(device_word(s, d, p) for d, p in prov.items()))
    sensor_config_checks(res, (s.definition or {}).get('sensor_config'))
    command_checks(res, s.definition, s.health)
    roles =((s.definition or {}).get('sensor_config') or {}).get('bus_map') or {}
    for device in expect:
        p = prov.get(device)
        if p == 'REAL' or (p == 'SYNTHETIC' and rehearsal):
            got = [c for c in decode.DEVICE_CHANNELS[device] if s.channel_values(c)]
            if device == 'rpm':
                res.ok(f'{decode.FRIENDLY[device]} live', device_word(s, device, p) + ' (event driven: no pulses '
                       'while nothing drives pin 22)')
            elif got:
                res.ok(f'{decode.FRIENDLY[device]} live', f'{p}, values arriving on {", ".join(got)}')
            else:
                res.fail(f'{decode.FRIENDLY[device]} live', f'{p} in the hello but no values arrived',
                         'found at boot but its status polls never report new data (or every read fails)',
                         'Reseat its STEMMA QT cable, check the I2C error counters, power-cycle and rerun.')
        elif p == 'SYNTHETIC':
            res.fail(f'{decode.FRIENDLY[device]} live', 'SYNTHETIC: the SYNTH build is flashed',
                     'sensor stages need the default build', 'Flash --variant default.')
        else:
            why, nxt = decode.absent_hint(device)
            note = (roles.get(device) or {}).get('note')
            res.fail(f'{decode.FRIENDLY[device]} live', f'{p}' + (f': {note}' if note else ''), why, nxt)


LISTEN_NEXT = ('Listen passed. For Stage A, leave it logging for 30 minutes, then follow the Stage A steps '
               'in docs/HARDWARE_BRINGUP.md.')


def listen_result(target, title='live USB check (read-only)'):
    res = StageResult('listen', title, target)
    res.next_on_pass = LISTEN_NEXT
    return res


def listen_session(res, live, seconds, expect=(), rehearsal=False):
    """Collect for `seconds` on an open session (port or data-link stream), close it, run the listen checks."""
    try:
        live.collect(seconds)
    finally:
        live.close()
    listen_checks(res, live, expect, rehearsal)
    return res


def listen(port, seconds=20.0, expect=(), rehearsal=False, transport_factory=None, clock=None):
    res = listen_result(f'port {port}')
    try:
        live = LiveSession(port, transport_factory, clock)
    except Exception as error:      # pyserial raises SerialException (an OSError subclass on most versions)
        res.fail('Open port', f'could not open {port}: {error}',
                 'the port name is wrong, or another program (the browser connection page, Arduino serial monitor) '
                 'has it open', 'Close other serial programs, run ports to get the right COM name, and retry.')
        return res
    return listen_session(res, live, seconds, expect, rehearsal)


def run_live(res, live, stage, seconds, expect=(), rehearsal=False, push_channels=(), say=print, phase=None,
             rest_s=5.0, push_s=5.0):
    """The stage-level live check (CLI --port, or the dashboard push test): listen, then the guided push for
    each channel in push_channels. Appends the checks to res prefixed 'Live: '. The caller closes `live`."""
    if phase:
        phase('listen', seconds, f'Checking the live stream for {seconds:g} s')
    live.collect(seconds)
    live_res = StageResult(stage, 'live')
    listen_checks(live_res, live, expect, rehearsal)
    for channel in push_channels:
        guided_push(live_res, live, channel, say, rest_s, push_s, phase=phase)
    for c in live_res.checks:
        c.name = 'Live: ' + c.name
        res.checks.append(c)
    res.synthetic |= live_res.synthetic
    res.facts.update({'live_' + k: v for k, v in live_res.facts.items()})
    return res


def guided_push(res, live, channel, say=print, rest_s=5.0, push_s=5.0, phase=None):
    """Stage C live: hands-off window, then a push window; confirm the counts respond.

    phase(name, seconds, message), if given, is told when each window starts (the dashboard shows a
    countdown from it)."""
    label = 'axial' if channel == 'axial_counts' else 'torque'
    say(f'[{label}] Hands OFF the load cell for {rest_s:g} s...')
    if phase:
        phase('rest', rest_s, f'Hands OFF the {label} load cell')
    start = len(live.stats.samples)
    live.collect(rest_s)
    rest = live.stats.channel_values(channel, start)
    say(f'[{label}] PUSH NOW on the {label} load cell and hold for {push_s:g} s...')
    if phase:
        phase('push', push_s, f'PUSH the {label} load cell now and hold')
    mid = len(live.stats.samples)
    live.collect(push_s)
    pushed = live.stats.channel_values(channel, mid)
    say(f'[{label}] Release.')
    if len(rest) < 10 or len(pushed) < 10:
        res.fail(f'{label} live push', f'only {len(rest)} rest and {len(pushed)} push samples arrived',
                 'the ADC is ABSENT or samples stopped', 'Check the ADC wiring and rerun.')
        return
    mean = sum(rest) / len(rest)
    noise = math.sqrt(sum((v - mean) ** 2 for v in rest) / len(rest))
    best = max(pushed, key=lambda v: abs(v - mean)) - mean
    need = max(20 * noise, 1000)
    detail = f'rest {mean:.0f} counts (noise {noise:.0f} RMS at 50 Hz), largest change while pushing {best:+.0f}'
    if abs(best) >= need:
        res.ok(f'{label} live push', detail + f' (needed {need:.0f})')
    else:
        res.fail(f'{label} live push', detail + f' (needed {need:.0f})',
                 'no response: the pushed cell is not wired to this ADC, or a bridge wire is loose',
                 'Check the four load-cell wires and which ADC board the pushed cell goes to; rerun.')
