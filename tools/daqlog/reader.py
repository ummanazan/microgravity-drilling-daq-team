"""Segment and session scanning for ODL1 logs (docs/LOG_FORMAT.md, "Decoder rules").

A segment block at file index i is accepted only when its CRC is valid, magic and
version match, its session id equals the segment header's, and its block_seq equals
first_block_seq + i (positional continuity). Everything after the last accepted block
is the trailing region (unwritten preallocation, stale blocks, torn writes). Invalid
blocks between accepted blocks are mid-file losses and are reported individually.

Records of accepted data blocks are streamed to a sink in chunks:
    sink.begin_segment(info)          info: dict with 'index', 'header', 'session_id', ...
    sink.consume(recs, times)         recs[type] = list of record tuples
                                      (type, counter, dt_us, *fields); times[type] = absolute us
    sink.end_segment(info)
"""
import json
import re
from pathlib import Path

from . import codec

SEGMENT_RE = re.compile(r'^SEG(\d{4})\.odl$')
SESSION_DIR_RE = re.compile(r'^S(\d{5})_([0-9a-f]{8})$')
CHUNK_BLOCKS = 4096
N_TYPES = 10


def session_dir_name(session_number, session_id):
    return f'S{session_number:05d}_{session_id.hex()[:8]}'


def segment_file_name(index):
    return f'SEG{index:04d}.odl'


def find_segments(path):
    """Return (session_dir_or_None, [(index, Path)]) for a session folder or one segment file."""
    path = Path(path)
    if path.is_file():
        m = SEGMENT_RE.match(path.name)
        return None, [(int(m.group(1)) if m else 0, path)]
    if not path.is_dir():
        raise FileNotFoundError(str(path))
    segs = []
    for p in sorted(path.iterdir()):
        m = SEGMENT_RE.match(p.name)
        if m and p.is_file():
            segs.append((int(m.group(1)), p))
    return path, segs


class NullSink:
    def begin_segment(self, info):
        pass

    def consume(self, recs, times):
        pass

    def end_segment(self, info):
        pass


def _reject_reason(data, mv, off, sid, expected_seq):
    """Return None for an accepted block, or the reason string (slow path helper)."""
    if codec.crc32(mv[off:off + codec.CRC_OFFSET]) != codec.CRC_STRUCT.unpack_from(data, off + codec.CRC_OFFSET)[0]:
        blk = data[off:off + codec.BLOCK_SIZE]
        if blk == codec.ZERO_BLOCK or blk == codec.FF_BLOCK:
            return 'unwritten'
        return 'crc'
    magic, version, _flags, bsid, seq = codec.BLOCK_HEADER.unpack_from(data, off)[:5]
    if magic != codec.MAGIC or version != codec.FORMAT_VERSION:
        return 'garbage'
    if bsid != sid:
        return 'foreign_session'
    if seq != expected_seq:
        return 'sequence'
    return None


def scan_segment(path, index, sink=None, expected_session=None):
    """Scan one segment file. Returns an info dict (see LOG_FORMAT.md, logcheck JSON).

    expected_session: None, the exact 16-byte session id, or a lowercase hex prefix
    (taken from the session folder name). A segment whose header session id does not
    match is excluded without streaming its records.
    """
    sink = sink or NullSink()
    path = Path(path)
    data = path.read_bytes()
    size = len(data)
    n_blocks, partial = divmod(size, codec.BLOCK_SIZE)
    info = {'path': str(path), 'name': path.name, 'index': index, 'size': size, 'n_blocks': n_blocks,
            'partial_bytes': partial, 'header': None, 'header_blocks': 0, 'session_id': None,
            'first_seq': None, 'last_seq': None, 'last_valid_index': None, 'data_blocks': 0, 'records': 0,
            'segment_end': False, 'final': False, 'synthetic_flag': False, 'mid_file_losses': [],
            'trailing': {}, 'structure_errors': [], 'unknown_flags': 0, 'nonzero_padding': 0,
            'first_base_us': None, 'last_base_us': None, 'error': None, 'excluded': False}
    if n_blocks == 0:
        info['error'] = 'file holds no complete block'
        return info
    try:
        head0 = codec.decode_block_header(data, 0)
    except Exception as error:  # pragma: no cover - struct errors on short data
        info['error'] = f'unreadable first block: {error}'
        return info
    if not codec.block_crc_ok(data, 0) or head0['magic'] != codec.MAGIC:
        info['error'] = 'first block is not a valid ODL1 block'
        return info
    if head0['version'] != codec.FORMAT_VERSION:
        info['error'] = f"unsupported format version {head0['version']}"
        return info
    if not head0['flags'] & codec.FLAG_HEADER:
        info['error'] = 'first block is not a HEADER block'
        return info
    sid = head0['session_id']
    first_seq = head0['block_seq']
    info.update(session_id=sid.hex(), first_seq=first_seq, segment_open_us=head0['base_time_us'],
                synthetic_flag=bool(head0['flags'] & codec.FLAG_SYNTHETIC))
    if expected_session is not None and (not sid.hex().startswith(expected_session) if isinstance(expected_session, str)
                                         else sid != expected_session):
        info['excluded'] = True
        info['error'] = 'session id differs from the session'
        return info

    # Header blocks: block 0 plus HEADER|CONTINUATION blocks that continue positionally.
    text = [data[codec.PAYLOAD_OFFSET:codec.PAYLOAD_OFFSET + head0['bytes_used']]]
    i = 1
    while i < n_blocks:
        off = i * codec.BLOCK_SIZE
        if not codec.block_crc_ok(data, off):
            break
        h = codec.decode_block_header(data, off)
        if (h['magic'] != codec.MAGIC or h['session_id'] != sid or h['block_seq'] != first_seq + i
                or (h['flags'] & (codec.FLAG_HEADER | codec.FLAG_CONTINUATION))
                != (codec.FLAG_HEADER | codec.FLAG_CONTINUATION)):
            break
        text.append(data[off + codec.PAYLOAD_OFFSET:off + codec.PAYLOAD_OFFSET + h['bytes_used']])
        i += 1
    info['header_blocks'] = i
    try:
        header = json.loads(b''.join(text).decode('utf-8'))
        if not isinstance(header, dict):
            raise ValueError('header JSON is not an object')
    except ValueError as error:
        info['error'] = f'segment header JSON invalid: {error}'
        return info
    info['header'] = header
    info['last_seq'] = first_seq + i - 1
    info['last_valid_index'] = i - 1
    sink.begin_segment(info)

    # Data blocks
    mv = memoryview(data)
    crc32 = codec.crc32
    unpack_crc = codec.CRC_STRUCT.unpack_from
    unpack_head_from = codec.BLOCK_HEADER.unpack_from
    magic_ok = codec.MAGIC
    version_ok = codec.FORMAT_VERSION
    crc_off = codec.CRC_OFFSET
    size_table = codec.RECORD_SIZE_TABLE
    unpackers = [None] * 256
    for t, s in codec.RECORD_STRUCTS.items():
        unpackers[t] = s.unpack_from
    zeros = codec.ZERO_BLOCK
    window = getattr(sink, 'time_window', None)
    lo, hi = (window if window else (None, None))
    flag_header = codec.FLAG_HEADER
    known = codec.FLAGS_KNOWN
    payload_cap = codec.PAYLOAD_CAPACITY
    pad_end = codec.CRC_OFFSET

    invalid = []          # (index, reason) since the last accepted block
    losses = []           # mid-file invalid blocks (index, reason)
    recs = [[] for _ in range(N_TYPES)]
    times = [[] for _ in range(N_TYPES)]
    pending = 0
    last_flags = head0['flags']
    for i in range(i, n_blocks):
        off = i * codec.BLOCK_SIZE
        magic, version, flags, bsid, seq, used, count, base = unpack_head_from(data, off)
        if (crc32(mv[off:off + crc_off]) != unpack_crc(data, off + crc_off)[0] or magic != magic_ok
                or version != version_ok or bsid != sid or seq != first_seq + i):
            invalid.append((i, _reject_reason(data, mv, off, sid, first_seq + i)))
            continue
        if invalid:
            losses.extend(invalid)
            invalid = []
        info['last_seq'] = seq
        info['last_valid_index'] = i
        last_flags = flags
        if flags & ~known:
            info['unknown_flags'] += 1
        if flags & flag_header:
            info['structure_errors'].append({'index': i, 'seq': seq, 'error': 'HEADER block after data blocks'})
            continue
        info['data_blocks'] += 1
        if info['first_base_us'] is None:
            info['first_base_us'] = base
        info['last_base_us'] = base
        if used > payload_cap:
            info['structure_errors'].append({'index': i, 'seq': seq, 'error': 'bytes_used exceeds capacity'})
            continue
        p = off + codec.PAYLOAD_OFFSET
        end = p + used
        if data[end:off + pad_end] != zeros[:off + pad_end - end]:
            info['nonzero_padding'] += 1
        if lo is not None and (base > hi or base < lo):
            info['records'] += count
            continue
        n = 0
        bad = None
        while p < end:
            t = data[p]
            sz = size_table[t]
            if not sz or p + sz > end:
                bad = f'invalid record type 0x{t:02x} or record crosses bytes_used at payload offset {p - off - codec.PAYLOAD_OFFSET}'
                break
            r = unpackers[t](data, p)
            recs[t].append(r)
            times[t].append(base + r[2])
            p += sz
            n += 1
        if bad is None and n != count:
            bad = f'record_count {count} but {n} records parsed'
        if bad is not None:
            info['structure_errors'].append({'index': i, 'seq': seq, 'error': bad})
        info['records'] += n
        pending += 1
        if pending >= CHUNK_BLOCKS:
            sink.consume(recs, times)
            recs = [[] for _ in range(N_TYPES)]
            times = [[] for _ in range(N_TYPES)]
            pending = 0
    if pending:
        sink.consume(recs, times)

    info['mid_file_losses'] = [{'index': j, 'seq': first_seq + j, 'reason': r} for j, r in losses]
    trailing = {'blocks': len(invalid)}
    for _j, r in invalid:
        trailing[r] = trailing.get(r, 0) + 1
    if invalid:
        trailing['first_index'] = invalid[0][0]
    info['trailing'] = trailing
    info['segment_end'] = bool(last_flags & codec.FLAG_SEGMENT_END)
    info['final'] = bool(last_flags & codec.FLAG_FINAL)
    info['data_end_offset'] = (info['last_valid_index'] + 1) * codec.BLOCK_SIZE
    sink.end_segment(info)
    return info


def scan_session(path, sink=None):
    """Scan a session folder (or a single segment). Returns a dict with segments and folder facts."""
    sink = sink or NullSink()
    session_dir, segs = find_segments(path)
    result = {'path': str(path), 'session_dir': str(session_dir) if session_dir else None,
              'folder_session_prefix': None, 'session_number': None, 'segments': []}
    if session_dir is not None:
        m = SESSION_DIR_RE.match(session_dir.name)
        if m:
            result['session_number'] = int(m.group(1))
            result['folder_session_prefix'] = m.group(2)
    expected = result['folder_session_prefix']
    for index, seg_path in segs:
        info = scan_segment(seg_path, index, sink, expected)
        if not isinstance(expected, bytes) and info['session_id'] and not info['excluded'] and info['error'] is None:
            expected = bytes.fromhex(info['session_id'])
        result['segments'].append(info)
    expected = expected if isinstance(expected, bytes) else None
    result['session_id'] = expected.hex() if expected else None
    return result
