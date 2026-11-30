"""SYNTHETIC orbital-daq/2 transports for rehearsal and tests. No physical port is opened.

SteppedFixture: each read() returns the next 20 ms of the stream and advances its own fake clock,
so a "20 s listen" takes milliseconds. PacedFixture: real-time pacing for SerialAcquisition, which
reads on its own thread with the wall clock. Both stream tools/orbital_v2_stream.V2Stream, which
labels everything SYNTHETIC.
"""
import time

from orbital_v2_stream import V2Stream, corrupt_crc


class PushStream(V2Stream):
    """V2Stream plus an optional step on one channel between two sequence numbers (a 'push')."""

    def __init__(self, pushes=(), frozen=(), **kw):
        super().__init__(**kw)
        self.pushes = list(pushes)  # [(channel, first_sequence, last_sequence, delta), ...]
        self.frozen = set(frozen)

    def values(self, sequence):
        out = super().values(sequence)
        for c in self.frozen:
            if c in out:
                out[c] = 1234
        for channel, first, last, delta in self.pushes:
            if channel in out and first <= sequence <= last:
                out[channel] += delta
        return out


class SteppedFixture:
    def __init__(self, stream=None, corrupt_every=0, sd_ok=True, golden_ok=True):
        self.stream = stream or PushStream()
        self.stream.sd_ok = sd_ok
        self.stream.golden_ok = golden_ok
        self.corrupt_every = corrupt_every
        self.now = 0.0
        self.reads = 0
        self.closed = False

    def clock(self):
        return self.now

    def factory(self, port, settings):
        return self

    def read(self, n=4096):
        lines = []
        if self.reads % 250 == 0:
            lines.append(self.stream.hello())
        line = self.stream.sample()
        if self.corrupt_every and self.reads % self.corrupt_every == self.corrupt_every - 1:
            line = corrupt_crc(line)
        lines.append(line)
        if self.reads % 50 == 49:
            lines.append(self.stream.health())
        self.reads += 1
        self.now += 0.02
        return b''.join(lines)

    def close(self):
        self.closed = True


class PacedFixture:
    """Real-time 50 Hz stream with one corrupt-CRC line at sample corrupt_at (None for none)."""

    def __init__(self, total_samples, corrupt_at=None, stream=None):
        self.stream = stream or V2Stream()
        self.total = total_samples
        self.corrupt_at = corrupt_at
        self.t0 = None
        self.emitted = 0
        self.closed = False
        self.sent_ok = 0

    def factory(self, port, settings):
        return self

    def read(self, n=4096):
        now = time.monotonic()
        lines = []
        if self.t0 is None:
            self.t0 = now
            lines.append(self.stream.hello())
        due = min(self.total, int((now - self.t0) * self.stream.rate_hz))
        while self.emitted < due:
            line = self.stream.sample()
            if self.emitted == self.corrupt_at:
                line = corrupt_crc(line)
            else:
                self.sent_ok += 1
            lines.append(line)
            self.emitted += 1
            if self.emitted % 50 == 0:
                lines.append(self.stream.health())
            if self.emitted % 250 == 0:
                lines.append(self.stream.hello())
        if not lines:
            time.sleep(0.005)
        return b''.join(lines)

    @property
    def done(self):
        return self.emitted >= self.total

    def close(self):
        self.closed = True
