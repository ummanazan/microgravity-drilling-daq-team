"""W1 tests: ODL1 log format codec, firmware header contract, logcheck and virtual logger."""
import contextlib
import csv
import io
import json
import re
import shutil
import struct
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from tools.daqlog import codec, logcheck, reader, virtual_logger  # noqa: E402

HEADER = ROOT / 'firmware' / 'orbital_daq_logger' / 'log_format.h'
SPEC = ROOT / 'docs' / 'LOG_FORMAT.md'
C_TYPES = {'uint8_t': 'B', 'int8_t': 'b', 'uint16_t': 'H', 'int16_t': 'h', 'uint32_t': 'I', 'int32_t': 'i',
           'uint64_t': 'Q', 'int64_t': 'q', 'char': 'c'}
EXPECTED_FINDING = {'drop': 'COUNTER_GAP', 'drop_notice': 'DROP_NOTICE', 'crc': 'CRC_FAIL',
                    'truncate': 'TRUNCATED_FILE', 'stale': 'STUCK_VALUES', 'clip': 'CLIPPING',
                    'stale_tail': 'STALE_TRAILING_BLOCKS', 'no_close': 'NO_CLEAN_CLOSE'}


def codes(report):
    return {f['code'] for f in report['findings']}


def parse_header(text):
    text = re.sub(r'//[^\n]*', '', text)
    consts = {}
    for name, value in re.findall(r'constexpr\s+(?:u?int\d+_t)\s+(k\w+)\s*=\s*([^;{]+);', text):
        consts[name] = int(value.strip().rstrip('uUlL'), 0)
    enums = {}
    for body in re.findall(r'enum\s+\w+\s*:\s*uint8_t\s*\{([^}]*)\}', text):
        for name, value in re.findall(r'(k\w+)\s*=\s*(0x[0-9A-Fa-f]+|\d+)', body):
            enums[name] = int(value, 0)
    structs = {}
    for name, body in re.findall(r'struct\s+__attribute__\(\(packed\)\)\s+(\w+)\s*\{([^}]*)\};', text):
        fields = []
        for ctype, fname, count in re.findall(r'(\w+)\s+(\w+)(?:\[(\d+)\])?\s*;', body):
            fields.append((ctype, fname, int(count) if count else None))
        structs[name] = fields
    asserts = {n: int(v) for n, v in re.findall(r'static_assert\(sizeof\((\w+)\)\s*==\s*(\d+)', text)}
    arrays = {}
    for name, body in re.findall(r'constexpr\s+uint8_t\s+(k\w+)\[\d+\]\s*=\s*\{([^}]*)\}', text):
        arrays[name] = bytes(int(v, 0) for v in re.findall(r'0x[0-9A-Fa-f]+|\d+', body))
    magic = re.search(r"kMagic\[4\]\s*=\s*\{([^}]*)\}", text).group(1)
    consts['kMagic'] = ''.join(re.findall(r"'(.)'", magic)).encode()
    return consts, enums, structs, asserts, arrays


def expand(fmt):
    """Normalise a struct format: '<6h' -> '<hhhhhh' (byte strings like '16s' stay)."""
    out = ''
    for count, code in re.findall(r'(\d*)([<a-zA-Z?])', fmt):
        out += code * int(count) if count and code != 's' else count + code
    return out


def struct_format(structs, name):
    fmt = ''
    for ctype, _fname, count in structs[name]:
        if ctype in structs:
            fmt += struct_format(structs, ctype)
        elif count:
            fmt += f'{count}s' if ctype in ('char', 'uint8_t') else C_TYPES[ctype] * count
        else:
            fmt += C_TYPES[ctype]
    return fmt


class CodecTests(unittest.TestCase):
    def test_crc_is_zlib_ieee(self):
        self.assertEqual(codec.crc32(b'123456789'), codec.CRC32_CHECK)

    def test_every_record_type_round_trips_with_extremes(self):
        samples = {
            codec.TYPE_FRAME_IMU: (32767, -32768, 0, 1, -1, 8197),
            codec.TYPE_DRILL_IMU: (-32768, 32767, -2049, 2049, 0, 7),
            codec.TYPE_AXIAL_ADC: (-8388608, 0xFF),
            codec.TYPE_TORQUE_ADC: (8388607, 0),
            codec.TYPE_POWER: (0xFFFFFFFF, 0),
            codec.TYPE_RPM: (0xFFFFFFFF,),
            codec.TYPE_EVENT: (codec.EVENT_SD_ERROR, 0xFFFFFFFF),
            codec.TYPE_HEALTH: (0xFFFFFFFF, 1, 65535, 0, 7, 123456, -27315, 99),
            codec.TYPE_DROP: (codec.TYPE_DRILL_IMU, 0xFFFFFFFF),
        }
        self.assertEqual(set(samples), set(codec.RECORD_DEFS))
        payload = b''
        for rtype, fields in samples.items():
            for counter, dt in ((0, 0), (65535, codec.INT32_MIN), (12345, codec.INT32_MAX)):
                data = codec.encode_record(rtype, counter, dt, *fields)
                self.assertEqual(len(data), codec.RECORD_SIZE[rtype])
                self.assertEqual(codec.decode_record(data), (rtype, counter, dt, fields, len(data)))
            payload += codec.encode_record(rtype, 1, -5, *fields)
        block = codec.encode_block(b'\x11' * 16, 42, 10 ** 12, codec.FLAG_SYNTHETIC, payload, len(samples))
        self.assertEqual(len(block), codec.BLOCK_SIZE)
        head, records = codec.decode_block(block)
        self.assertEqual(head['block_seq'], 42)
        self.assertEqual(head['bytes_used'], len(payload))
        self.assertEqual([(r[0], r[3]) for r in records], list(samples.items()))
        with self.assertRaises(codec.FormatError):
            codec.decode_block(block[:100] + bytes([block[100] ^ 1]) + block[101:])
        with self.assertRaises(codec.FormatError):
            codec.encode_record(codec.TYPE_RPM, 0, codec.INT32_MAX + 1, 5)
        self.assertEqual(codec.RECORD_SIZE_TABLE[0], 0)

    def test_block_packer_never_spans_and_respects_capacity(self):
        packer = codec.BlockPacker(b'\x22' * 16, 5)
        blocks = []
        t = 1_000_000
        for i in range(500):
            rtype = (codec.TYPE_DRILL_IMU, codec.TYPE_HEALTH, codec.TYPE_AXIAL_ADC)[i % 3]
            fields = {codec.TYPE_DRILL_IMU: (i, -i, 1, 2, 3, 4), codec.TYPE_HEALTH: (i, 0, 0, 0, 0, 1, 2, 3),
                      codec.TYPE_AXIAL_ADC: (-i, 1)}[rtype]
            out = packer.add(rtype, i, t + i * 37, fields)
            if out:
                blocks.append(out)
        blocks.append(packer.flush(codec.FLAG_SEGMENT_END))
        seen = 0
        for n, block in enumerate(blocks):
            head, records = codec.decode_block(block)
            self.assertEqual(head['block_seq'], 5 + n)
            self.assertLessEqual(head['bytes_used'], codec.PAYLOAD_CAPACITY)
            self.assertEqual(head['base_time_us'], t + seen * 37)
            seen += len(records)
        self.assertEqual(seen, 500)
        self.assertTrue(codec.decode_block_header(blocks[-1])['flags'] & codec.FLAG_SEGMENT_END)

    def test_header_json_spans_continuation_blocks(self):
        header = {'note': 'x' * 2000, 'sources': virtual_logger.source_header()}
        blocks = codec.header_blocks(b'\x33' * 16, 0, 99, header, codec.FLAG_SYNTHETIC)
        self.assertGreater(len(blocks), 1)
        text = b''
        for i, block in enumerate(blocks):
            head, payload = codec.decode_block(block)
            want = codec.FLAG_HEADER | codec.FLAG_SYNTHETIC | (codec.FLAG_CONTINUATION if i else 0)
            self.assertEqual(head['flags'], want)
            self.assertEqual(head['record_count'], 0)
            text += payload
        self.assertEqual(json.loads(text), header)

    def test_golden_vector_matches_spec_hex_and_decoded_table(self):
        spec = SPEC.read_text(encoding='utf-8')
        section = spec.split('<!-- golden-hex-begin -->')[1].split('<!-- golden-hex-end -->')[0]
        spec_bytes = bytes.fromhex(''.join(re.findall(r'^[0-9a-f]{64}$', section, re.M)))
        golden = codec.golden_block()
        self.assertEqual(len(spec_bytes), codec.BLOCK_SIZE)
        self.assertEqual(spec_bytes, golden)
        crc = codec.CRC_STRUCT.unpack_from(golden, codec.CRC_OFFSET)[0]
        self.assertIn(f'0x{crc:08X}', spec)
        head, records = codec.decode_block(golden)
        self.assertEqual(head['session_id'], codec.GOLDEN_SESSION_ID)
        self.assertEqual([(r[0], r[1], r[2], r[3]) for r in records], list(codec.GOLDEN_RECORDS))
        table = spec.split('<!-- golden-table-begin -->')[1].split('<!-- golden-table-end -->')[0]
        rows = [line for line in table.splitlines() if line.startswith('| ') and line[2].isdigit()]
        self.assertEqual(len(rows), len(codec.GOLDEN_RECORDS))
        offset = codec.PAYLOAD_OFFSET
        for row, (rtype, counter, dt, fields) in zip(rows, codec.GOLDEN_RECORDS):
            cells = [c.strip() for c in row.strip('|').split('|')]
            self.assertEqual(int(cells[1]), offset)
            self.assertEqual(int(cells[2], 0), rtype)
            self.assertEqual(int(cells[4]), counter)
            self.assertEqual(int(cells[5]), dt)
            self.assertEqual([int(v, 0) for v in re.findall(r'-?(?:0x[0-9A-Fa-f]+|\d+)', cells[6])], list(fields))
            offset += codec.RECORD_SIZE[rtype]


class FirmwareHeaderContractTests(unittest.TestCase):
    def test_log_format_h_matches_python_codec(self):
        consts, enums, structs, asserts, arrays = parse_header(HEADER.read_text(encoding='utf-8'))
        expected = {
            'kMagic': codec.MAGIC, 'kFormatVersion': codec.FORMAT_VERSION, 'kBlockSize': codec.BLOCK_SIZE,
            'kBlockHeaderSize': codec.BLOCK_HEADER_SIZE, 'kPayloadOffset': codec.PAYLOAD_OFFSET,
            'kCrcOffset': codec.CRC_OFFSET, 'kPayloadCapacity': codec.PAYLOAD_CAPACITY,
            'kSessionIdSize': codec.SESSION_ID_SIZE, 'kRecordHeaderSize': codec.RECORD_HEADER_SIZE,
            'kClockHz': codec.CLOCK_HZ, 'kCounterModulus': codec.COUNTER_MODULUS, 'kCrc32Check': codec.CRC32_CHECK,
            'kAdcClip': codec.ADC_CLIP, 'kStuckRun': codec.STUCK_RUN, 'kSegmentSeconds': codec.SEGMENT_SECONDS,
            'kFlagHeader': codec.FLAG_HEADER, 'kFlagContinuation': codec.FLAG_CONTINUATION,
            'kFlagSegmentEnd': codec.FLAG_SEGMENT_END, 'kFlagFinal': codec.FLAG_FINAL,
            'kFlagSynthetic': codec.FLAG_SYNTHETIC, 'kFlagsKnown': codec.FLAGS_KNOWN,
            'kAdcStatusCr': codec.ADC_STATUS_CR, 'kAdcStatusI2cRetry': codec.ADC_STATUS_I2C_RETRY,
            'kAdcStatusLate': codec.ADC_STATUS_LATE, 'kAdcStatusFirst': codec.ADC_STATUS_FIRST,
            'kGoldenBlockSeq': codec.GOLDEN_BLOCK_SEQ, 'kGoldenBaseTimeUs': codec.GOLDEN_BASE_TIME_US,
            'kGoldenFlags': codec.GOLDEN_FLAGS, 'kGoldenRecordCount': len(codec.GOLDEN_RECORDS),
            'kGoldenBytesUsed': codec.decode_block_header(codec.golden_block())['bytes_used'],
            'kGoldenCrc': codec.CRC_STRUCT.unpack_from(codec.golden_block(), codec.CRC_OFFSET)[0],
        }
        for name, value in expected.items():
            with self.subTest(constant=name):
                self.assertEqual(consts[name], value)
        type_names = {'kTypeFrameImu': codec.TYPE_FRAME_IMU, 'kTypeDrillImu': codec.TYPE_DRILL_IMU,
                      'kTypeAxialAdc': codec.TYPE_AXIAL_ADC, 'kTypeTorqueAdc': codec.TYPE_TORQUE_ADC,
                      'kTypePower': codec.TYPE_POWER, 'kTypeRpm': codec.TYPE_RPM, 'kTypeEvent': codec.TYPE_EVENT,
                      'kTypeHealth': codec.TYPE_HEALTH, 'kTypeDrop': codec.TYPE_DROP}
        event_names = {'kEventBoot': codec.EVENT_BOOT, 'kEventMark': codec.EVENT_MARK, 'kEventStop': codec.EVENT_STOP,
                       'kEventHallEdge': codec.EVENT_HALL_EDGE, 'kEventSyncLed': codec.EVENT_SYNC_LED,
                       'kEventSdError': codec.EVENT_SD_ERROR, 'kEventClose': codec.EVENT_CLOSE,
                       'kEventMotorState': codec.EVENT_MOTOR_STATE, 'kEventMotorPos': codec.EVENT_MOTOR_POS,
                       'kEventMotorRate': codec.EVENT_MOTOR_RATE, 'kEventMotorCmd': codec.EVENT_MOTOR_CMD,
                       'kEventMotorParam': codec.EVENT_MOTOR_PARAM}
        self.assertEqual({k: v for k, v in enums.items() if k.startswith('kType')}, type_names)
        self.assertEqual({k: v for k, v in enums.items() if k.startswith('kEvent')}, event_names)
        self.assertEqual(set(event_names.values()), set(codec.EVENT_NAMES))
        self.assertEqual(expand('<' + struct_format(structs, 'BlockHeader')), expand(codec.BLOCK_HEADER.format))
        self.assertEqual(expand('<' + struct_format(structs, 'RecordHeader')), expand(codec.RECORD_HEADER.format))
        payload_struct = {codec.TYPE_FRAME_IMU: 'ImuPayload', codec.TYPE_DRILL_IMU: 'ImuPayload',
                          codec.TYPE_AXIAL_ADC: 'AdcPayload', codec.TYPE_TORQUE_ADC: 'AdcPayload',
                          codec.TYPE_POWER: 'PowerPayload', codec.TYPE_RPM: 'RpmPayload',
                          codec.TYPE_EVENT: 'EventPayload', codec.TYPE_HEALTH: 'HealthPayload',
                          codec.TYPE_DROP: 'DropPayload'}
        for rtype, sname in payload_struct.items():
            with self.subTest(payload=sname):
                self.assertEqual(expand('<' + struct_format(structs, sname)), expand(codec.PAYLOAD_STRUCTS[rtype].format))
                self.assertEqual(tuple(f[1] for f in structs[sname]), codec.FIELDS_BY_TYPE[rtype])
                self.assertEqual(asserts[sname], codec.PAYLOAD_STRUCTS[rtype].size)
                self.assertEqual(arrays['kRecordSize'][rtype], codec.RECORD_SIZE[rtype])
        self.assertEqual(asserts['BlockHeader'], codec.BLOCK_HEADER.size)
        self.assertEqual(asserts['RecordHeader'], codec.RECORD_HEADER.size)
        self.assertEqual(list(arrays['kRecordSize']), codec.RECORD_SIZE_TABLE[:10])
        self.assertEqual(arrays['kGoldenBlock'], codec.golden_block())


class SessionTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.base = Path(cls.tmp.name)
        cls.clean = virtual_logger.write_session(cls.base / 'clean', 12, seed=3, segment_seconds=5)

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def copy_clean(self, name):
        dest = self.base / name / self.clean.name
        shutil.copytree(self.clean, dest)
        return dest

    def test_clean_multi_segment_session_passes_with_zero_findings(self):
        report = logcheck.check(self.clean)
        self.assertEqual(report['findings'], [])
        self.assertTrue(report['pass'])
        self.assertTrue(report['clean_close'])
        self.assertTrue(report['synthetic'])
        self.assertEqual(report['provenance'], 'SYNTHETIC')
        segs = report['segments']
        self.assertGreaterEqual(len(segs), 3)
        for a, b in zip(segs, segs[1:]):
            self.assertEqual(b['first_seq'], a['last_seq'] + 1)
            self.assertTrue(a['segment_end'])
        self.assertTrue(segs[-1]['final'])
        for name in ('frame_imu', 'drill_imu', 'axial_adc', 'torque_adc', 'power', 'health'):
            src = report['sources'][name]
            self.assertLess(abs(src['rate_error']), 0.005, name)
            self.assertEqual(src['counter_gaps'], 0)
        self.assertAlmostEqual(report['sources']['drill_imu']['records'] / 12, 1666, delta=20)

    def test_virtual_logger_is_byte_exact_and_labels_synthetic(self):
        again = virtual_logger.write_session(self.base / 'again', 12, seed=3, segment_seconds=5)
        a = sorted(p.name for p in self.clean.iterdir())
        self.assertEqual(a, sorted(p.name for p in again.iterdir()))
        for name in a:
            self.assertEqual((self.clean / name).read_bytes(), (again / name).read_bytes(), name)
        info = reader.scan_segment(self.clean / 'SEG0000.odl', 0)
        self.assertEqual(info['header']['provenance'], 'SYNTHETIC')
        self.assertTrue(all(s['provenance'] == 'SYNTHETIC' for s in info['header']['sources'].values()))
        self.assertIn('SYNTHETIC', info['header']['generator']['label'])
        data = (self.clean / 'SEG0001.odl').read_bytes()
        for off in range(0, len(data), codec.BLOCK_SIZE):
            self.assertTrue(codec.decode_block_header(data, off)['flags'] & codec.FLAG_SYNTHETIC)

    def test_every_fault_flag_is_detected_by_name_with_nonzero_exit(self):
        for n, fault in enumerate(virtual_logger.FAULTS):
            with self.subTest(fault=fault):
                folder = virtual_logger.write_session(self.base / f'fault_{fault}', 12, seed=3, segment_seconds=5,
                                                      faults=[fault], session_number=n + 2)
                report = logcheck.check(folder)
                self.assertIn(EXPECTED_FINDING[fault], codes(report))
                out = io.StringIO()
                with contextlib.redirect_stdout(out):
                    status = logcheck.main([str(folder), '--json'])
                self.assertIn(EXPECTED_FINDING[fault], {f['code'] for f in json.loads(out.getvalue())['findings']})
                if fault == 'no_close':
                    # power loss is the normal flight ending: WARN and exit 0 unless --strict
                    self.assertTrue(report['pass'])
                    self.assertEqual(status, 0)
                    continue
                self.assertFalse(report['pass'])
                self.assertEqual(status, 1)

    def test_no_clean_close_is_warn_by_default_and_fail_with_strict(self):
        folder = virtual_logger.write_session(self.base / 'power_cut', 12, seed=3, segment_seconds=5,
                                              faults=['no_close'], session_number=40)
        report = logcheck.check(folder)
        finding = next(f for f in report['findings'] if f['code'] == 'NO_CLEAN_CLOSE')
        self.assertEqual(finding['severity'], 'WARN')
        self.assertEqual(codes(report), {'NO_CLEAN_CLOSE'})     # the unwritten preallocated tail is not stale
        self.assertTrue(report['pass'])
        self.assertIsNotNone(finding['truncation_point'])
        strict = logcheck.check(folder, strict=True)
        self.assertEqual(next(f for f in strict['findings'] if f['code'] == 'NO_CLEAN_CLOSE')['severity'], 'FAIL')
        self.assertFalse(strict['pass'])
        for argv, want in (([str(folder)], 0), ([str(folder), '--strict'], 1)):
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                self.assertEqual(logcheck.main(argv), want)
            self.assertIn('NO_CLEAN_CLOSE', out.getvalue())
        # a power cut with stale blocks after the data end keeps the existing rule: WARN in the last segment
        stale = virtual_logger.write_session(self.base / 'power_cut_stale', 12, seed=3, segment_seconds=5,
                                             faults=['no_close', 'stale_tail'], session_number=41)
        report = logcheck.check(stale)
        sev = {f['code']: f['severity'] for f in report['findings']}
        self.assertEqual(sev, {'NO_CLEAN_CLOSE': 'WARN', 'STALE_TRAILING_BLOCKS': 'WARN'})

    def test_rpm_records_only_while_drilling_and_derived_rpm_reported(self):
        folder = virtual_logger.write_session(self.base / 'rpm', 36, seed=3, segment_seconds=20, session_number=42)

        class Rpm(reader.NullSink):
            def __init__(self):
                self.zero = None
                self.rows = []

            def begin_segment(self, info):
                if self.zero is None:
                    self.zero = info['segment_open_us']

            def consume(self, recs, times):
                self.rows += [(t, r[3]) for r, t in zip(recs[codec.TYPE_RPM], times[codec.TYPE_RPM])]

        sink = Rpm()
        reader.scan_session(folder, sink)
        decl = virtual_logger.source_header()['rpm']
        self.assertIsNone(decl['rate_hz'])
        # drilling (spindle on) runs from session time 29 s; 36 s session -> about 7 s at 20 pulses/s
        self.assertGreater(len(sink.rows), 120)
        for t, period in sink.rows:
            self.assertGreaterEqual((t - sink.zero) / 1e6, 29.0)
            rpm = 60 * decl['tick_hz'] / (decl['pulses_per_rev'] * period)
            self.assertTrue(195 < rpm < 215, rpm)
        report = logcheck.check(folder)
        self.assertEqual(report['findings'], [])
        src = report['sources']['rpm']
        self.assertTrue(src['event_driven'])
        self.assertIsNone(src['configured_rate_hz'])
        self.assertIsNone(src['rate_error'])
        d = src['derived_rpm']
        self.assertTrue(d['available'])
        self.assertEqual(d['periods_used'], len(sink.rows))
        self.assertAlmostEqual(d['mean_rpm'], 200.0, delta=3.0)
        self.assertGreater(d['max_rpm'], 205.0)       # spin-up at 210 RPM before the force ramp
        self.assertGreater(d['min_rpm'], 195.0)
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            logcheck.main([str(folder)])
        self.assertIn('Spindle (rpm records, event-driven, no rate check)', out.getvalue())
        # spindle stopped: no RPM records at all in the short clean session
        self.assertEqual(logcheck.check(self.clean)['sources']['rpm']['records'], 0)
        # a period spanning a stop is excluded from the speed statistics, not reported as 1 RPM
        sc = logcheck.SourceCheck(codec.TYPE_RPM, decl)
        sc.update([(6, 0, 0, 7_500_000), (6, 1, 0, 150_000_000 * 3), (6, 2, 0, 7_500_000)], [1, 2, 3])
        self.assertEqual(sc.derived_rpm()['periods_excluded'], 1)
        self.assertAlmostEqual(sc.derived_rpm()['min_rpm'], 200.0)

    def test_fault_details_name_the_right_place(self):
        folder = virtual_logger.write_session(self.base / 'detail', 12, seed=3, segment_seconds=5,
                                              faults=['drop', 'clip', 'crc'], session_number=20)
        report = logcheck.check(folder)
        gap = next(f for f in report['findings'] if f['code'] == 'COUNTER_GAP' and f['source'] == 'drill_imu')
        self.assertTrue(any(g['missing'] == 25 for g in gap['gaps']))
        clip = next(f for f in report['findings'] if f['code'] == 'CLIPPING')
        self.assertEqual(clip['source'], 'drill_imu')
        self.assertIn('az', clip['clipped'])
        seq_gap = next(f for f in report['findings'] if f['code'] == 'BLOCK_SEQ_GAP')
        self.assertEqual(seq_gap['blocks'], 1)
        self.assertEqual(seq_gap['reasons'], ['crc'])

    def test_stale_blocks_are_rejected_and_not_decoded(self):
        clean_report = logcheck.check(self.clean)
        folder = self.copy_clean('stale')
        last = sorted(folder.glob('SEG*.odl'))[-1]
        old = codec.BlockPacker(b'\xee' * 16, 3)
        stale = []
        for k in range(2000):
            b = old.add(codec.TYPE_DRILL_IMU, k, 5_000_000 + k * 600, (1, 2, 3, 4, 5, 6))
            if b:
                stale.append(b)
        # same session id but a sequence that does not continue, as left by an earlier write
        sid = bytes.fromhex(clean_report['session_id'])
        stale.append(codec.encode_block(sid, 9_999, 1, codec.FLAG_SYNTHETIC, b'', 0))
        with open(last, 'ab') as f:
            f.write(b''.join(stale) + codec.ZERO_BLOCK * 3)
        report = logcheck.check(folder)
        self.assertEqual(codes(report), {'STALE_TRAILING_BLOCKS'})
        self.assertEqual(report['records'], clean_report['records'])
        self.assertEqual(report['sources']['drill_imu']['records'], clean_report['sources']['drill_imu']['records'])
        seg = report['segments'][-1]
        self.assertEqual(seg['trailing']['foreign_session'], len(stale) - 1)
        self.assertEqual(seg['trailing']['sequence'], 1)
        self.assertEqual(seg['trailing']['unwritten'], 3)

    def test_session_mismatch_and_missing_segment(self):
        folder = self.copy_clean('mismatch')
        other = virtual_logger.write_session(self.base / 'other', 3, seed=8, segment_seconds=5, session_number=9)
        shutil.copy(other / 'SEG0000.odl', folder / 'SEG0007.odl')
        report = logcheck.check(folder)
        self.assertIn('SESSION_MISMATCH', codes(report))
        self.assertIn('SEGMENT_MISSING', codes(report))
        clean_records = logcheck.check(self.clean)['records']
        self.assertEqual(report['records'], clean_records)   # foreign segment excluded

        folder = self.copy_clean('gap')
        (folder / 'SEG0001.odl').unlink()
        report = logcheck.check(folder)
        self.assertIn('SEGMENT_MISSING', codes(report))
        self.assertIn('SEGMENT_GAP', codes(report))
        self.assertIn('COUNTER_GAP', codes(report))

    def test_foreign_block_mid_file_is_skipped_and_reading_resumes(self):
        folder = self.copy_clean('midfile')
        seg = folder / 'SEG0000.odl'
        data = bytearray(seg.read_bytes())
        idx = 20
        data[idx * 512:(idx + 1) * 512] = codec.encode_block(b'\xaa' * 16, 77, 1, 0, b'', 0)
        seg.write_bytes(bytes(data))
        report = logcheck.check(folder)
        self.assertIn('SESSION_MISMATCH', codes(report))
        self.assertIn('BLOCK_SEQ_GAP', codes(report))
        self.assertTrue(report['segments'][0]['segment_end'])
        self.assertEqual(report['segments'][0]['mid_file_losses'], 1)

    def test_single_segment_file_input_and_script_mode(self):
        seg = self.clean / 'SEG0000.odl'
        report = logcheck.check(seg)
        self.assertEqual(report['segments'][0]['name'], 'SEG0000.odl')
        self.assertIn('NO_CLEAN_CLOSE', codes(report))   # a lone first segment is not the clean end
        run = subprocess.run([sys.executable, str(ROOT / 'tools' / 'daqlog' / 'logcheck.py'), str(self.clean)],
                             capture_output=True, text=True, timeout=60)
        self.assertEqual(run.returncode, 0, run.stdout + run.stderr)
        self.assertIn('RESULT: PASS', run.stdout)
        self.assertIn('SYNTHETIC', run.stdout)

    def test_csv_export_is_raw_and_labelled(self):
        out = self.base / 'csv'
        report = logcheck.check(self.clean, csv_dir=out)
        info = json.loads((out / 'export_info.json').read_text(encoding='utf-8'))
        self.assertEqual(info['provenance'], 'SYNTHETIC')
        with open(out / 'axial_adc.csv', newline='', encoding='utf-8') as f:
            rows = list(csv.DictReader(f))
        self.assertEqual(len(rows), report['sources']['axial_adc']['records'])
        self.assertEqual({r['provenance'] for r in rows}, {'SYNTHETIC'})
        self.assertEqual(list(rows[0]), ['provenance', 't_s', 'session_t_s', 'counter', 'count', 'status'])
        times = [float(r['t_s']) for r in rows]
        self.assertEqual(times, sorted(times))

    def test_run_export_loads_through_portable_daq_runstore(self):
        import portable_daq
        out = self.base / 'runs'
        report = logcheck.check(self.clean, run_export=(out, 2.0, 8.0, 'microgravity'))
        export = report['run_export']
        store = portable_daq.RunStore(out)
        self.assertEqual(store.recovery_errors, [])
        run = store.get(export['run_id'])
        self.assertEqual(run['provenance'], 'SYNTHETIC')
        self.assertEqual(run['status'], 'complete')
        self.assertEqual(run['duration'], 8.0)
        self.assertEqual(len(run['frames']), 8 * 20 + 1)
        ids = {c['id'] for c in run['config']['channels']}
        self.assertTrue({'apparent_g', 'vibration', 'power', 'voltage', 'current', 'rpm',
                         'axial_counts', 'torque_counts'} <= ids)
        self.assertNotIn('axial_force', ids)       # needs W4 calibration
        self.assertTrue(all('SYNTHETIC' in c['kind'] for c in run['config']['channels']))
        g = [f['values']['apparent_g'] for f in run['frames']]
        self.assertTrue(all(0.9 < v < 1.1 for v in g[:20]))   # 1 g at rest before the first pull-up
        health = portable_daq.health(run, run['duration'])
        self.assertEqual({c['state'] for c in health['channels']}, {'valid'})
        rows = list(csv.DictReader(io.StringIO(store.export_csv(run['id']))))
        self.assertEqual({r['provenance'] for r in rows}, {'SYNTHETIC'})
        with self.assertRaises(ValueError):
            logcheck.check(self.clean, run_export=(out, 0.0, 121.0, 'microgravity'))


class SourceCheckTests(unittest.TestCase):
    def feed(self, sc, values, chunk, start_ctr=0):
        rows, ts = [], []
        for i, v in enumerate(values):
            rows.append((sc.type, (start_ctr + i) & 0xFFFF, 0) + tuple(v))
            ts.append(1000 + i * 600)
        for a in range(0, len(rows), chunk):
            sc.update(rows[a:a + chunk], ts[a:a + chunk])
        sc.finish()
        return sc

    def test_counter_wrap_is_not_a_gap(self):
        sc = self.feed(logcheck.SourceCheck(codec.TYPE_RPM, {'rate_hz': None}), [(i,) for i in range(1, 200)], 7,
                       start_ctr=65500)
        self.assertEqual(sc.gap_events, 0)
        self.assertEqual(sc.ctr_span, 198)

    def test_stuck_runs_across_chunk_boundaries(self):
        noisy = [(i * 7 % 101, -i, i % 13, i, 3 * i, -2 * i) for i in range(300)]
        imu = noisy[:100] + [(5, 5, 5, 5, 5, 5)] * 60 + noisy[100:]
        for chunk in (1, 7, 50, 1000):
            with self.subTest(chunk=chunk):
                sc = self.feed(logcheck.SourceCheck(codec.TYPE_DRILL_IMU, {'rate_hz': 1666.0}), imu, chunk)
                self.assertEqual([s['samples'] for s in sc.stuck], [60])
        adc49 = [(i * 31,) for i in range(100)] + [(42,)] * 49 + [(i * 17,) for i in range(100)]
        adc50 = [(i * 31,) for i in range(100)] + [(42,)] * 50
        clipped = [(i * 31,) for i in range(100)] + [(codec.ADC_CLIP,)] * 80
        for chunk in (3, 64, 1000):
            with self.subTest(chunk=chunk):
                rows = [(v[0], 1) for v in adc49]
                self.assertEqual(self.feed(logcheck.SourceCheck(codec.TYPE_AXIAL_ADC, {}), rows, chunk).stuck, [])
                rows = [(v[0], 1) for v in adc50]
                sc = self.feed(logcheck.SourceCheck(codec.TYPE_AXIAL_ADC, {}), rows, chunk)
                self.assertEqual([s['samples'] for s in sc.stuck], [50])
                rows = [(v[0], 1) for v in clipped]
                sc = self.feed(logcheck.SourceCheck(codec.TYPE_AXIAL_ADC, {}), rows, chunk)
                self.assertEqual(sc.stuck, [])
                self.assertEqual(sc.clipped['count'], 80)

    def test_nonmonotonic_time_detected_for_single_producer_sources(self):
        sc = logcheck.SourceCheck(codec.TYPE_POWER, {'rate_hz': 50.0})
        sc.update([(5, 0, 0, 1, 2), (5, 1, 0, 1, 2), (5, 2, 0, 1, 2)], [100, 200, 150])
        self.assertEqual(sc.nonmono_count, 1)
        ev = logcheck.SourceCheck(codec.TYPE_EVENT, {})
        ev.update([(7, 0, 0, 2, 1), (7, 1, 0, 4, 1)], [200, 150])
        self.assertEqual(ev.nonmono_count, 0)


if __name__ == '__main__':
    unittest.main()
