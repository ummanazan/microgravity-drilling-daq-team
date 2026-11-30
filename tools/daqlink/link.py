"""The two ways the card commands reach the Teensy. Both hand reply payloads to sinks and send request lines.

SerialLink        the command line tool (python -m tools.daqlink): opens the port itself, exactly as the app
                  does (DTR and RTS deasserted), and reads the stream on a thread. Only one program can hold a
                  COM port, so close the app's USB connection first (or use the app's Connect tab instead).
AcquisitionLink   the app: rides on the Connect tab's open connection (serial_acquisition.SerialAcquisition),
                  so the port is never opened a second time.

Both also keep what the PC command checks need from the ordinary stream: the latest hello's commands block,
firmware and IMU clock trims, the latest health line (logger drops, command counters) and the count of
sample lines with their sequence gaps (the 50 Hz lines must keep flowing during a download).
"""
import json
import threading
import time

from . import proto


def open_port(port, settings=None):
    """Open the COM port like the app's Connect tab (serial_acquisition.open_read_only_port): DTR and RTS
    deasserted before opening, so the Teensy is not reset and nothing else changes on the board. The PC driver's
    receive queue is enlarged to 1 MB (serial_acquisition.enlarge_receive_queue)."""
    import serial
    from daq_settings import Settings
    settings = settings or Settings()
    connection = serial.Serial(port=None, baudrate=settings.baud, timeout=0.05, write_timeout=2.0)
    connection.dtr = settings.dtr
    connection.rts = settings.rts
    connection.port = port
    connection.open()
    from serial_acquisition import enlarge_receive_queue
    enlarge_receive_queue(connection)      # host-side driver queue only (see there)
    return connection


class StreamWatch:
    """Counters over the ordinary orbital-daq/2 lines, fed one CRC-checked payload at a time."""

    def __init__(self):
        self.hello = None
        self.commands = None
        self.health = None
        self.first_health = None
        self.samples = 0
        self.gaps = 0
        self.last_sequence = None
        self.sample_times = []

    def feed(self, packet, now):
        kind = packet.get('type')
        if kind == 'hello':
            if self.hello and packet.get('boot_id') != self.hello.get('boot_id'):
                self.last_sequence = None
            self.hello = packet
            try:
                self.commands = proto.commands_from_hello(packet)
            except ValueError:
                self.commands = None
        elif kind == 'health':
            if self.first_health is None:
                self.first_health = packet
            self.health = packet
        elif kind == 'sample':
            seq = packet.get('sequence')
            if isinstance(seq, int):
                if self.last_sequence is not None and seq > self.last_sequence + 1:
                    self.gaps += seq - self.last_sequence - 1
                self.last_sequence = seq
            self.samples += 1
            self.sample_times.append(now)
            if len(self.sample_times) > 4096:
                del self.sample_times[:2048]

    def snapshot(self):
        return {'samples': self.samples, 'gaps': self.gaps, 'health': self.health, 'hello': self.hello}


class SerialLink:
    def __init__(self, port, transport_factory=None, clock=time.monotonic):
        self.port = port
        self.clock = clock
        self.connection = (transport_factory or open_port)(port, None)
        self.sinks = []
        self.watch = StreamWatch()
        self.lock = threading.Lock()
        self.stop = threading.Event()
        self.crc_rejects = 0
        self.thread = threading.Thread(target=self._loop, name='daqlink-reader', daemon=True)
        self.thread.start()

    def _loop(self):
        buffer = b''
        while not self.stop.is_set():
            try:
                waiting = int(getattr(self.connection, 'in_waiting', 0) or 0)
            except (OSError, TypeError, ValueError):
                waiting = 0
            try:
                # Take what has arrived, or block for the first byte (up to the 50 ms port timeout). Asking for
                # a fixed 4 kB made every short final reply wait out the whole timeout (about 50 ms per request).
                chunk = self.connection.read(min(waiting, 1 << 20) if waiting > 0 else 1)
            except Exception:       # the port went away (unplugged); the client times out with a clear message
                if self.stop.is_set():
                    return
                time.sleep(0.05)
                continue
            if not chunk:
                continue
            data = buffer + chunk
            start = 0
            while True:
                end = data.find(b'\n', start)
                if end < 0:
                    break
                self._line(data[start:end].rstrip(b'\r'))
                start = end + 1
            buffer = data[start:]
            if len(buffer) > 65536:
                buffer = b''

    def _line(self, raw):
        import daq_protocol
        try:
            payload, has_crc = daq_protocol.split_crc(raw)
        except daq_protocol.CrcError:
            with self.lock:
                self.crc_rejects += 1
            return
        if not has_crc:
            return
        if proto.is_reply_line(payload):
            for sink in list(self.sinks):
                sink(payload)
            return
        try:
            packet = json.loads(payload)
        except ValueError:
            return
        if isinstance(packet, dict):
            with self.lock:
                self.watch.feed(packet, self.clock())

    def add_sink(self, sink):
        self.sinks.append(sink)

    def remove_sink(self, sink):
        if sink in self.sinks:
            self.sinks.remove(sink)

    def send(self, line):
        if proto.parse_request(line[:-1])['error'] != 'none':
            raise ValueError('refusing to send an invalid request line')
        self.connection.write(line)

    def commands(self):
        with self.lock:
            return self.watch.commands

    def stream(self):
        with self.lock:
            return dict(self.watch.snapshot(), crc_rejects=self.crc_rejects)

    def wait_for_hello(self, seconds=7.0):
        """The logger sends a hello every 5 s; returns it, or None."""
        deadline = self.clock() + seconds
        while self.clock() < deadline:
            with self.lock:
                if self.watch.hello:
                    return self.watch.hello
            time.sleep(0.05)
        return None

    def close(self):
        self.stop.set()
        try:
            self.connection.close()
        except OSError:
            pass
        self.thread.join(timeout=2)


class AcquisitionLink:
    """The Connect tab's open connection (SerialAcquisition): requests go through send_command_line, replies
    come back through a reply sink. The acquisition keeps the stream counters itself."""

    def __init__(self, acquisition):
        self.acq = acquisition
        self.sinks = []

    def add_sink(self, sink):
        self.sinks.append(sink)
        self.acq.add_reply_sink(sink)

    def remove_sink(self, sink):
        if sink in self.sinks:
            self.sinks.remove(sink)
        self.acq.remove_reply_sink(sink)

    def send(self, line):
        self.acq.send_command_line(line)

    def commands(self):
        return self.acq.commands()

    def stream(self):
        snap = self.acq.snapshot()
        counters = snap.get('counters') or {}
        health = (snap.get('device') or {}).get('health')
        return {'samples': counters.get('samples_received', 0), 'gaps': counters.get('packet_gaps', 0),
                'health': health, 'hello': None, 'crc_rejects': counters.get('crc_rejects', 0)}
