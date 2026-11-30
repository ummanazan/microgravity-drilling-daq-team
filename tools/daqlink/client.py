"""CardClient: the PC side of orbital-cmd/1 and /2 (one request at a time, like the Teensy).

Each request gets a fresh id; replies with another id (left over from an earlier, abandoned request) are
ignored, and an error reply with id 0 answers a request the Teensy could not read at all (bad CRC, too long).
A read request returns a burst of data lines and one "done" line; every data line is checked here (offset,
length, CRC-32 of its bytes). When a line is lost on the way, the rest of that burst is useless (the file is
written in order), so the client cancels the burst at once and the caller asks again from the last good offset.
Retries and resuming live in download.py.
"""
import json
import queue
import random
import time

from . import proto


class CommandError(RuntimeError):
    """The Teensy answered with an error reply (or refused a put_config)."""

    def __init__(self, code, detail, reply=None):
        super().__init__(f'{code}: {detail}')
        self.code = code
        self.detail = detail
        self.reply = reply or {}


class CommandTimeout(RuntimeError):
    """No reply in time (the Teensy is unplugged, busy with an SD stall, or the link dropped lines)."""


class _BurstBroken(Exception):
    """A data line of the running read was lost or damaged; the rest of the burst is not needed."""


class CardClient:
    def __init__(self, link, timeout=5.0, clock=time.monotonic):
        self.link = link
        self.timeout = timeout
        self.clock = clock
        self.replies = queue.Queue()
        self.next_id = random.randint(1, 1 << 30)
        self.sent = 0
        link.add_sink(self._sink)

    def _sink(self, payload):
        self.replies.put(payload)

    def close(self):
        self.link.remove_sink(self._sink)

    def capabilities(self):
        """The logger's commands block as proto.commands_from_hello returns it (protocol, max_read, knobs, ...),
        or None when no hello with commands has been seen."""
        try:
            return self.link.commands()
        except Exception:          # a link without a hello yet
            return None

    def _drain(self):
        while True:
            try:
                self.replies.get_nowait()
            except queue.Empty:
                return

    def exchange(self, op, on_data=None, timeout=None, **args):
        """Send one request and wait for its final reply (ok, done or refused). Data replies go to on_data.
        Raises CommandError for an error reply, CommandTimeout when nothing arrives for `timeout` seconds."""
        rid = self.next_id
        self.next_id = self.next_id % 0xFFFFFFFF + 1
        line = proto.encode_request(rid, op, **args)
        self._drain()
        self.link.send(line)
        self.sent += 1
        wait = self.timeout if timeout is None else timeout
        deadline = self.clock() + wait
        while True:
            left = deadline - self.clock()
            if left <= 0:
                raise CommandTimeout(f'no reply to {op} within {wait:g} s')
            try:
                payload = self.replies.get(timeout=min(left, 0.25))
            except queue.Empty:
                continue
            try:
                packet = proto.check_reply(json.loads(payload))
            except (ValueError, proto.ReplyError):
                continue
            if packet['id'] != rid:
                if packet['id'] == 0 and packet['status'] == 'error':
                    raise CommandError(packet['error'], packet.get('detail', ''), packet)
                continue                      # a late reply to an earlier request
            status = packet['status']
            if status == 'data':
                deadline = self.clock() + wait  # data keeps the request alive
                if on_data:
                    on_data(packet)
                continue
            if status == 'error':
                raise CommandError(packet['error'], packet.get('detail', ''), packet)
            return packet

    # -- the allowlist ------------------------------------------------------------------------------

    def sessions(self):
        """Every session folder on the card: {'current': name or None, 'sessions': [{name, files, bytes, current}]}."""
        found, start, current = [], 0, None
        while True:
            reply = self.exchange('sessions', start=start, timeout=max(self.timeout, 15.0))
            current = reply.get('current')
            found += reply['sessions']
            if not reply.get('more') or not reply['sessions']:
                return {'current': current, 'sessions': found}
            start += len(reply['sessions'])

    def files(self, session):
        """The SEG####.odl files of one session: {'current': bool, 'files': [{name, bytes}]}."""
        found, start, current = [], 0, False
        while True:
            reply = self.exchange('files', session=session, start=start, timeout=max(self.timeout, 15.0))
            current = reply.get('current', False)
            found += reply['files']
            if not reply.get('more') or not reply['files']:
                return {'current': current, 'files': found}
            start += len(reply['files'])

    def read(self, session, file, offset, length, on_chunk, chunk=None, budget=None):
        """One read burst. on_chunk(offset, data) gets each checked chunk in order. A chunk the link lost (bad
        line CRC on the way) leaves a gap: the burst is cancelled at once and the caller re-requests from the
        last good offset. chunk and budget are the orbital-cmd/2 knobs (None: the Teensy's defaults; never sent
        to an orbital-cmd/1 logger, see download.plan). Returns (done_reply or None if cancelled, contiguous_end)."""
        state = {'next': offset}

        def data(packet):
            if packet['offset'] != state['next']:
                raise _BurstBroken()
            try:
                piece = proto.decode_data(packet)
            except proto.ReplyError:
                raise _BurstBroken() from None
            on_chunk(packet['offset'], piece)
            state['next'] += len(piece)

        knobs = {k: v for k, v in (('chunk', chunk), ('budget', budget)) if v is not None}
        try:
            done = self.exchange('read', on_data=data, session=session, file=file, offset=offset, length=length,
                                 **knobs)
        except _BurstBroken:
            self.cancel()              # the late lines of this burst carry the old id and are ignored
            return None, state['next']
        return done, state['next']

    def crc(self, session, file, size=0):
        """The Teensy's own CRC-32 of a whole file (it reads the file again in small slices)."""
        reply = self.exchange('crc', session=session, file=file, timeout=max(30.0, size / 2e6))
        return reply['crc']

    def put_config(self, data):
        """Upload DAQCONFIG.TXT. Returns the Teensy's verdict reply (status ok or refused)."""
        rid = self.next_id
        self.next_id = self.next_id % 0xFFFFFFFF + 1
        line = proto.config_request(rid, data)
        self._drain()
        self.link.send(line)
        deadline = self.clock() + max(self.timeout, 10.0)
        while self.clock() < deadline:
            try:
                payload = self.replies.get(timeout=0.25)
            except queue.Empty:
                continue
            try:
                packet = proto.check_reply(json.loads(payload))
            except (ValueError, proto.ReplyError):
                continue
            if packet['id'] == rid or (packet['id'] == 0 and packet['status'] == 'error'):
                if packet['status'] == 'error':
                    raise CommandError(packet['error'], packet.get('detail', ''), packet)
                return packet
        raise CommandTimeout('no reply to put_config')

    def cancel(self):
        try:
            return self.exchange('cancel', timeout=3.0)
        except (CommandError, CommandTimeout):
            return None
