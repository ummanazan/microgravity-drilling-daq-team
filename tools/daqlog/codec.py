"""ODL1 block and record codec. Standard library only.

Every constant here is mirrored in firmware/orbital_daq_logger/log_format.h and
specified in docs/LOG_FORMAT.md; tests/test_daqlog.py checks all three agree.
All multi-byte fields are little-endian and packed (no padding).
"""
import json
import struct
import zlib

MAGIC = b'ODL1'
FORMAT_VERSION = 1
BLOCK_SIZE = 512
BLOCK_HEADER_SIZE = 40
CRC_OFFSET = 508            # CRC-32 over bytes 0..507, stored little-endian at 508..511
PAYLOAD_OFFSET = BLOCK_HEADER_SIZE
PAYLOAD_CAPACITY = CRC_OFFSET - BLOCK_HEADER_SIZE   # 468
SESSION_ID_SIZE = 16
CLOCK_HZ = 1_000_000        # block base time and record offsets are microseconds
COUNTER_MODULUS = 1 << 16
SEGMENT_SECONDS = 600       # one segment file per 10 minutes
CRC32_CHECK = 0xCBF43926    # crc32(b'123456789'), zlib / IEEE / FastCRC crc32

# Block flags (u16)
FLAG_HEADER = 0x0001        # payload is UTF-8 JSON segment header text, record_count == 0
FLAG_CONTINUATION = 0x0002  # header JSON continues from the previous block (only with FLAG_HEADER)
FLAG_SEGMENT_END = 0x0004   # last block of a segment that was closed normally
FLAG_FINAL = 0x0008         # last block of the session, clean close (always with FLAG_SEGMENT_END)
FLAG_SYNTHETIC = 0x0010     # at least one source in this session is SYNTHETIC
FLAGS_KNOWN = 0x001F

# Block header: magic, version, flags, session_id, block_seq, bytes_used, record_count, base_time_us
BLOCK_HEADER = struct.Struct('<4sHH16sIHHQ')
assert BLOCK_HEADER.size == BLOCK_HEADER_SIZE
CRC_STRUCT = struct.Struct('<I')

# Record header: type, counter, dt_us (signed offset from block base time)
RECORD_HEADER = struct.Struct('<BHi')
RECORD_HEADER_SIZE = RECORD_HEADER.size  # 7
INT32_MIN, INT32_MAX = -(1 << 31), (1 << 31) - 1

# Record types (u8). 0x00 is never a valid type, so zero padding cannot parse as a record.
TYPE_FRAME_IMU = 0x01
TYPE_DRILL_IMU = 0x02
TYPE_AXIAL_ADC = 0x03
TYPE_TORQUE_ADC = 0x04
TYPE_POWER = 0x05
TYPE_RPM = 0x06
TYPE_EVENT = 0x07
TYPE_HEALTH = 0x08
TYPE_DROP = 0x09

# name, payload struct format (after the record header), payload field names
RECORD_DEFS = {
    TYPE_FRAME_IMU: ('frame_imu', '6h', ('ax', 'ay', 'az', 'gx', 'gy', 'gz')),
    TYPE_DRILL_IMU: ('drill_imu', '6h', ('ax', 'ay', 'az', 'gx', 'gy', 'gz')),
    TYPE_AXIAL_ADC: ('axial_adc', 'iB', ('count', 'status')),
    TYPE_TORQUE_ADC: ('torque_adc', 'iB', ('count', 'status')),
    TYPE_POWER: ('power', 'II', ('reg20', 'reg21')),
    TYPE_RPM: ('rpm', 'I', ('period_ticks',)),
    TYPE_EVENT: ('event', 'BI', ('code', 'arg')),
    TYPE_HEALTH: ('health', 'IIHHHIhI', ('ring_high_water', 'total_drops', 'i2c_err_wire',
                                        'i2c_err_wire1', 'i2c_err_wire2', 'sd_max_write_us',
                                        'mcu_temp_cdeg', 'sd_sync_count')),
    TYPE_DROP: ('drop', 'BI', ('source_type', 'lost')),
}
TYPE_BY_NAME = {d[0]: t for t, d in RECORD_DEFS.items()}
NAME_BY_TYPE = {t: d[0] for t, d in RECORD_DEFS.items()}
FIELDS_BY_TYPE = {t: d[2] for t, d in RECORD_DEFS.items()}
RECORD_STRUCTS = {t: struct.Struct('<BHi' + d[1]) for t, d in RECORD_DEFS.items()}
PAYLOAD_STRUCTS = {t: struct.Struct('<' + d[1]) for t, d in RECORD_DEFS.items()}
RECORD_SIZE = {t: s.size for t, s in RECORD_STRUCTS.items()}
# 256-entry lookup used by the decoder: 0 means "not a valid type"
RECORD_SIZE_TABLE = [0] * 256
for _t, _s in RECORD_SIZE.items():
    RECORD_SIZE_TABLE[_t] = _s

# Event codes (EVENT record, u8) and the meaning of the u32 argument
EVENT_BOOT = 1        # arg: reset cause register (SRC_SRSR on Teensy 4.1)
EVENT_MARK = 2        # arg: cumulative MARK press count
EVENT_STOP = 3        # arg: cumulative STOP press count
EVENT_HALL_EDGE = 4   # arg: cumulative Hall edge count (one spindle revolution each)
EVENT_SYNC_LED = 5    # arg: sync code word index (LED edge timestamped at the pin write)
EVENT_SD_ERROR = 6    # arg: SdFat error code (low 8 bits) | (SdFat error data << 8)
EVENT_CLOSE = 7       # arg: close reason (1 = STOP long press, 2 = low voltage, 3 = host-less timeout)
# Motor package, ORBITAL_MOTOR=1 builds only (docs/LOG_FORMAT.md "Motor events"); tools/daqlink/motor_proto.py
# has the state, reason, op and parameter tables the arguments index into.
EVENT_MOTOR_STATE = 8    # arg: state | reason << 8 | end reason << 16 | homed << 24
EVENT_MOTOR_POS = 9      # arg: position in steps, int32 two's complement (down positive)
EVENT_MOTOR_RATE = 10    # arg: commanded rate, int32 milli-steps per second (down positive)
EVENT_MOTOR_CMD = 11     # arg: motor op | result << 8 | accepted << 16 (result 255: unknown parameter name)
EVENT_MOTOR_PARAM = 12   # arg: parameter index << 24 | value (low 24 bits)
EVENT_NAMES = {EVENT_BOOT: 'BOOT', EVENT_MARK: 'MARK', EVENT_STOP: 'STOP', EVENT_HALL_EDGE: 'HALL_EDGE',
               EVENT_SYNC_LED: 'SYNC_LED', EVENT_SD_ERROR: 'SD_ERROR', EVENT_CLOSE: 'CLOSE',
               EVENT_MOTOR_STATE: 'MOTOR_STATE', EVENT_MOTOR_POS: 'MOTOR_POS', EVENT_MOTOR_RATE: 'MOTOR_RATE',
               EVENT_MOTOR_CMD: 'MOTOR_CMD', EVENT_MOTOR_PARAM: 'MOTOR_PARAM'}

# ADC status bits (u8 in AXIAL_ADC and TORQUE_ADC records)
ADC_STATUS_CR = 0x01            # NAU7802 PU_CTRL.CR was set when the conversion was read
ADC_STATUS_I2C_RETRY = 0x02     # the read needed at least one I2C retry or bus recovery
ADC_STATUS_LATE = 0x04          # read started more than half a conversion period after DRDY
ADC_STATUS_FIRST = 0x08         # first conversion after power-up or reconfiguration

# Limits used by checks
IMU_MIN, IMU_MAX = -32768, 32767
ADC_CLIP = (1 << 23) - 1        # |count| >= 8388607 is treated as clipped (NAU7802 saturates at 0x7FFFFF / 0x800000)
STUCK_RUN = 50                  # identical consecutive samples that make a source "stuck"

PROVENANCES = ('REAL', 'SYNTHETIC', 'ABSENT')
ZERO_BLOCK = bytes(BLOCK_SIZE)
FF_BLOCK = b'\xff' * BLOCK_SIZE


class FormatError(ValueError):
    pass


def crc32(data):
    return zlib.crc32(data) & 0xFFFFFFFF


def encode_record(rtype, counter, dt_us, *fields):
    if rtype not in RECORD_STRUCTS:
        raise FormatError(f'unknown record type {rtype}')
    if not INT32_MIN <= dt_us <= INT32_MAX:
        raise FormatError('record time offset does not fit int32')
    return RECORD_STRUCTS[rtype].pack(rtype, counter & 0xFFFF, dt_us, *fields)


def decode_record(data, offset=0):
    """Return (type, counter, dt_us, fields_tuple, size)."""
    rtype = data[offset]
    size = RECORD_SIZE_TABLE[rtype]
    if not size or offset + size > len(data):
        raise FormatError(f'bad record type 0x{rtype:02x} at offset {offset}')
    values = RECORD_STRUCTS[rtype].unpack_from(data, offset)
    return rtype, values[1], values[2], values[3:], size


def encode_block(session_id, block_seq, base_time_us, flags, payload, record_count):
    if len(session_id) != SESSION_ID_SIZE:
        raise FormatError('session id must be 16 bytes')
    if len(payload) > PAYLOAD_CAPACITY:
        raise FormatError('payload exceeds block capacity')
    head = BLOCK_HEADER.pack(MAGIC, FORMAT_VERSION, flags, session_id, block_seq & 0xFFFFFFFF,
                             len(payload), record_count, base_time_us)
    body = head + payload + bytes(PAYLOAD_CAPACITY - len(payload))
    return body + CRC_STRUCT.pack(crc32(body))


def decode_block_header(block, offset=0):
    """Return dict of header fields (no CRC check)."""
    magic, version, flags, sid, seq, used, count, base = BLOCK_HEADER.unpack_from(block, offset)
    return {'magic': magic, 'version': version, 'flags': flags, 'session_id': sid, 'block_seq': seq,
            'bytes_used': used, 'record_count': count, 'base_time_us': base}


def block_crc_ok(block, offset=0):
    return crc32(block[offset:offset + CRC_OFFSET]) == CRC_STRUCT.unpack_from(block, offset + CRC_OFFSET)[0]


def decode_block(block, offset=0):
    """Fully decode and validate one block. Raises FormatError.

    Returns (header_dict, payload) where payload is the JSON bytes for header
    blocks, or a list of (type, counter, dt_us, fields) for data blocks.
    """
    if len(block) - offset < BLOCK_SIZE:
        raise FormatError('short block')
    if not block_crc_ok(block, offset):
        raise FormatError('CRC mismatch')
    head = decode_block_header(block, offset)
    if head['magic'] != MAGIC or head['version'] != FORMAT_VERSION:
        raise FormatError('bad magic or version')
    used = head['bytes_used']
    if used > PAYLOAD_CAPACITY:
        raise FormatError('bytes_used exceeds capacity')
    start = offset + PAYLOAD_OFFSET
    if head['flags'] & FLAG_HEADER:
        return head, bytes(block[start:start + used])
    records = []
    pos, end = start, start + used
    while pos < end:
        rtype, counter, dt, fields, size = decode_record(block, pos)
        if pos + size > end:
            raise FormatError('record crosses bytes_used')
        records.append((rtype, counter, dt, fields))
        pos += size
    if len(records) != head['record_count']:
        raise FormatError('record_count mismatch')
    return head, records


class BlockPacker:
    """Packs time-stamped records into data blocks exactly as the firmware writer does.

    Rules (docs/LOG_FORMAT.md, "Writer rules"): a block's base time is the absolute
    time of its first record; a record that does not fit in the remaining payload, or
    whose offset would overflow int32, closes the block; records never span blocks.
    """

    def __init__(self, session_id, next_seq, extra_flags=0):
        self.session_id = session_id
        self.seq = next_seq
        self.extra_flags = extra_flags
        self._parts = []
        self._used = 0
        self._count = 0
        self._base = None

    def add(self, rtype, counter, t_us, fields):
        """Add one record; returns a completed block (bytes) or None."""
        size = RECORD_SIZE[rtype]
        out = None
        if self._base is not None:
            dt = t_us - self._base
            if self._used + size > PAYLOAD_CAPACITY or not INT32_MIN <= dt <= INT32_MAX:
                out = self.flush()
        if self._base is None:
            self._base = t_us
        self._parts.append(RECORD_STRUCTS[rtype].pack(rtype, counter & 0xFFFF, t_us - self._base, *fields))
        self._used += size
        self._count += 1
        return out

    @property
    def pending(self):
        return self._count

    def flush(self, flags=0, base_time_us=None):
        """Emit the current block (possibly empty, e.g. a bare FINAL block)."""
        base = self._base if self._base is not None else (base_time_us or 0)
        block = encode_block(self.session_id, self.seq, base, self.extra_flags | flags,
                             b''.join(self._parts), self._count)
        self.seq += 1
        self._parts, self._used, self._count, self._base = [], 0, 0, None
        return block


def header_blocks(session_id, first_seq, base_time_us, header, extra_flags=0):
    """Encode a segment header dict as one or more HEADER blocks."""
    text = json.dumps(header, sort_keys=True, separators=(',', ':'), allow_nan=False).encode('utf-8')
    chunks = [text[i:i + PAYLOAD_CAPACITY] for i in range(0, len(text), PAYLOAD_CAPACITY)] or [b'']
    blocks = []
    for i, chunk in enumerate(chunks):
        flags = FLAG_HEADER | (FLAG_CONTINUATION if i else 0) | extra_flags
        blocks.append(encode_block(session_id, first_seq + i, base_time_us, flags, chunk, 0))
    return blocks


# ---------------------------------------------------------------------------
# Golden vector: one fixed data block used by the firmware boot self-test.
GOLDEN_SESSION_ID = bytes(range(16))
GOLDEN_BLOCK_SEQ = 7
GOLDEN_BASE_TIME_US = 1_234_567_890
GOLDEN_FLAGS = FLAG_SYNTHETIC
GOLDEN_RECORDS = (
    # (type, counter, dt_us, fields)
    (TYPE_FRAME_IMU, 100, 0, (120, -340, 8197, -5, 12, 3)),
    (TYPE_DRILL_IMU, 65535, 150, (-2049, 1024, 32767, -32768, 0, 7)),
    (TYPE_AXIAL_ADC, 4000, -42, (123456, ADC_STATUS_CR)),
    (TYPE_TORQUE_ADC, 4001, 600, (-654321, ADC_STATUS_CR | ADC_STATUS_I2C_RETRY)),
    (TYPE_POWER, 9, 1000, (0x0FA05DC0, 0x00C812C0)),
    (TYPE_RPM, 77, 1234, (8571428,)),
    (TYPE_EVENT, 3, 2000, (EVENT_MARK, 1)),
    (TYPE_HEALTH, 60, 2500, (16384, 0, 0, 1, 2, 12345, 4321, 60)),
    (TYPE_DROP, 0, 3000, (TYPE_DRILL_IMU, 5)),
)


def golden_block():
    payload = b''.join(encode_record(t, c, dt, *f) for t, c, dt, f in GOLDEN_RECORDS)
    return encode_block(GOLDEN_SESSION_ID, GOLDEN_BLOCK_SEQ, GOLDEN_BASE_TIME_US, GOLDEN_FLAGS,
                        payload, len(GOLDEN_RECORDS))


def hexdump(data, width=32):
    return '\n'.join(data[i:i + width].hex() for i in range(0, len(data), width))
