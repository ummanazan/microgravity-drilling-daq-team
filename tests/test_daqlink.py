"""PC command channel (orbital-cmd/1, logger firmware 0.4.0; team rule 2026-11-22: allowlisted commands only).

1. The Python twin (tools/daqlink/proto.py) and the firmware parser (cmd_proto.cpp) share tables, limits and
   the request vectors; the vectors header in the firmware folder is up to date.
2. Firmware contract: reply literals parse and fit their buffers; the channel can only do the allowlist
   (no delete, no stop, no pins); logging keeps priority; host bytes are read in one bounded place.
3. Host client, download, CLI and the app's card service against tools/daqlink/fake_device.FakeLogger,
   which answers like the firmware (SYNTHETIC; no physical port).
"""
import base64
import io
import json
import random
import re
import sys
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request
from contextlib import redirect_stderr
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
FW = ROOT / 'firmware' / 'orbital_daq_logger'
for p in (str(ROOT), str(ROOT / 'tests')):
    if p not in sys.path:
        sys.path.insert(0, p)
TMP = ROOT / '.test-tmp'
TMP.mkdir(exist_ok=True)

from test_firmware_contract import body_of, c_to_py, code_only, raw_literals  # noqa: E402
from tools import daqconfig  # noqa: E402
from tools.daqlink import download as dl  # noqa: E402
from tools.daqlink import firmware_vectors, proto  # noqa: E402
from tools.daqlink.client import CardClient, CommandError, CommandTimeout  # noqa: E402
from tools.daqlink.fake_device import FakeLogger  # noqa: E402
from tools.daqlink.link import SerialLink  # noqa: E402

VECTORS = json.loads((ROOT / 'tools' / 'daqlink' / 'vectors.json').read_text(encoding='utf-8'))['vectors']
SESSION = 'S00008_56a45d72'
CURRENT = 'S00011_0badc0de'


def c_names(text, array):
    body = re.search(r'const char \*const ' + array + r'\[[^\]]*\] = \{(.*?)\};', text, re.S).group(1)
    return re.findall(r'"([^"]*)"', body)


def make_card(root, sizes=(300_000, 70_001), seed=3):
    rng = random.Random(seed)
    folder = Path(root) / 'ODL' / SESSION
    folder.mkdir(parents=True)
    for i, n in enumerate(sizes):
        (folder / f'SEG{i:04d}.odl').write_bytes(rng.randbytes(n))
    cur = Path(root) / 'ODL' / CURRENT
    cur.mkdir()
    (cur / 'SEG0000.odl').write_bytes(b'\x01' * 4096)
    (Path(root) / 'ODL' / 'notes').mkdir()          # not a session folder: never listed
    return folder


class ProtocolTwinTests(unittest.TestCase):
    def setUp(self):
        self.cpp = (FW / 'cmd_proto.cpp').read_text(encoding='utf-8')
        self.h = (FW / 'cmd_proto.h').read_text(encoding='utf-8')

    def test_tables_and_limits_match_the_firmware(self):
        self.assertEqual(tuple(c_names(self.cpp, 'kOpNames')), proto.OPS)
        self.assertEqual(tuple(c_names(self.cpp, 'kErrorNames')), proto.ERRORS)
        self.assertEqual(tuple(c_names(self.cpp, 'kArgNames')), proto.ARGS)
        self.assertEqual(len(c_names(self.cpp, 'kErrorText')), len(proto.ERRORS))
        consts = dict((k, int(v)) for k, v in re.findall(r'constexpr uint32_t (k\w+) = (\d+);', self.h))
        self.assertEqual((consts['kMaxLine'], consts['kMaxFields'], consts['kMaxKey'], consts['kMaxValue'],
                          consts['kMaxRead'], consts['kChunk'], consts['kMaxStart'], consts['kMaxConfigBytes']),
                         (proto.MAX_LINE, proto.MAX_FIELDS, proto.MAX_KEY, proto.MAX_VALUE, proto.MAX_READ, proto.CHUNK,
                          proto.MAX_START, proto.MAX_CONFIG_BYTES))
        # firmware 0.4.1 (orbital-cmd/2): the read knobs and their hard limits
        self.assertEqual((consts['kChunkMin'], consts['kChunkMax'], consts['kChunkStep'], consts['kBudgetUs'],
                          consts['kBudgetMinUs'], consts['kBudgetMaxUs']),
                         (proto.CHUNK_MIN, proto.CHUNK_MAX, proto.CHUNK_STEP, proto.BUDGET_US, proto.BUDGET_MIN_US,
                          proto.BUDGET_MAX_US))
        self.assertTrue(proto.valid_chunk(proto.CHUNK) and proto.valid_budget(proto.BUDGET_US))
        self.assertLessEqual(proto.BUDGET_MAX_US, 20000 // 2)   # every pass inside half a 20 ms slot of the 50 Hz lines
        # the upload limit is the DAQCONFIG.TXT parser's own limit, on both sides
        self.assertEqual(proto.MAX_CONFIG_BYTES, daqconfig.MAX_FILE_BYTES)
        self.assertIn('constexpr uint32_t kMaxFileBytes = 2048;', (FW / 'daqconfig.h').read_text(encoding='utf-8'))
        self.assertIn('constexpr char kProtocol[] = "orbital-cmd/2";', self.h)
        self.assertEqual((proto.PROTOCOL, proto.PROTOCOL_V1, proto.MAX_READ_V1), ('orbital-cmd/2', 'orbital-cmd/1', 262144))
        # a read with both knobs, the largest values and the longest names fits the field and line limits
        line = proto.encode_request(4294967295, 'read', session=SESSION, file='SEG9999.odl', offset=4294967295,
                                    length=proto.MAX_READ, chunk=proto.CHUNK_MAX, budget=proto.BUDGET_MAX_US)
        self.assertEqual(proto.parse_request(line[:-1])['error'], 'none')
        # base64 of the largest file fits one string value, and the largest request fits one line
        self.assertGreaterEqual(proto.MAX_VALUE, 4 * ((proto.MAX_CONFIG_BYTES + 2) // 3))
        biggest = proto.config_request(4294967295, bytes(range(256)) * 8)
        self.assertLessEqual(len(biggest) - 1, proto.MAX_LINE)

    def test_allowlist_is_the_approved_one(self):
        # Team rule 2026-11-22, first allowlist: list sessions, download a session, upload DAQCONFIG.TXT.
        self.assertEqual(set(proto.OPS), {'sessions', 'files', 'read', 'crc', 'put_config', 'cancel'})
        for op in proto.OPS:
            self.assertNotRegex(op, r'del|remove|erase|format|stop|pause|flash|boot|motor|step|enable|dir|write')

    def test_every_shared_vector_through_the_python_parser(self):
        self.assertGreaterEqual(len(VECTORS), 60)
        for v in VECTORS:
            with self.subTest(v['name']):
                r = proto.parse_request(v['line'].encode('ascii'))
                e = v['expect']
                op = r['op'] if r['error'] not in ('no_crc', 'bad_crc', 'too_long', 'malformed', 'unknown_op') else None
                self.assertEqual((r['error'], r['id'], op, r['arg']), (e['error'], e['id'], e['op'], e['arg']))
                if e['error'] == 'none':
                    a = r['args']
                    self.assertEqual((a.get('session', ''), a.get('file', ''), a.get('start', 0), a.get('offset', 0),
                                      a.get('length', 0), a.get('size', 0), a.get('chunk', 0), a.get('budget', 0)),
                                     (e['session'], e['file'], e['start'], e['offset'], e['length'], e['size'],
                                      e['chunk'], e['budget']))
        names = {v['name'] for v in VECTORS}
        for name in ('read_knobs_max', 'read_knobs_min', 'read_chunk_not_sectors', 'read_chunk_too_big',
                     'read_budget_low', 'read_budget_high', 'files_with_chunk', 'crc_with_budget', 'eleven_fields'):
            self.assertIn(name, names)
        errors = {v['expect']['error'] for v in VECTORS}
        self.assertEqual(errors, {'none', 'no_crc', 'bad_crc', 'too_long', 'malformed', 'unknown_op', 'bad_arg', 'bad_data'})
        refused = [v for v in VECTORS if v['name'].startswith('refused_')]
        self.assertTrue(all(v['expect']['error'] == 'unknown_op' for v in refused) and len(refused) >= 10)

    def test_firmware_vectors_header_is_current(self):
        self.assertEqual((FW / 'cmd_vectors.h').read_text(encoding='utf-8'), firmware_vectors.render(),
                         'run: .venv\\Scripts\\python.exe -m tools.daqlink vectors-header')
        self.assertIn('check(ok, e.name);', body_of(self.cpp, 'SelfTestResult selfTest()'))

    def test_requests_round_trip_and_invalid_ones_are_never_built(self):
        cases = [('sessions', {}), ('sessions', {'start': 16}), ('files', {'session': SESSION}),
                 ('read', {'session': SESSION, 'file': 'SEG0003.odl', 'offset': 4096, 'length': 131072}),
                 ('read', {'session': SESSION, 'file': 'SEG0003.odl', 'offset': 0, 'length': 1048576, 'chunk': 2560,
                           'budget': 4000}),
                 ('crc', {'session': SESSION, 'file': 'SEG0000.odl'}), ('cancel', {})]
        for op, args in cases:
            line = proto.encode_request(7, op, **args)
            self.assertTrue(line.endswith(b'\n'))
            r = proto.parse_request(line[:-1])
            self.assertEqual((r['error'], r['id'], r['op'], r['args']), ('none', 7, op, args))
        for op, args in [('delete', {}), ('read', {'session': '../x', 'file': 'SEG0000.odl', 'offset': 0, 'length': 1}),
                         ('read', {'session': SESSION, 'file': 'SEG0000.odl', 'offset': 0, 'length': 0}),
                         ('read', {'session': SESSION, 'file': 'SEG0000.odl', 'offset': 0, 'length': 1, 'chunk': 1024 + 1}),
                         ('read', {'session': SESSION, 'file': 'SEG0000.odl', 'offset': 0, 'length': 1, 'budget': 20000}),
                         ('sessions', {'start': -1})]:
            with self.assertRaises(ValueError):
                proto.encode_request(1, op, **args)
        data = daqconfig.generate(json.loads((ROOT / 'projects' / 'microgravity.json').read_text(encoding='utf-8'))).encode()
        r = proto.parse_request(proto.config_request(9, data)[:-1])
        self.assertEqual((r['error'], r['config']), ('none', data))

    def test_base64_twin_matches_the_standard_library(self):
        rng = random.Random(5)
        for n in list(range(0, 9)) + [2047, 2048]:
            raw = rng.randbytes(n)
            text = base64.b64encode(raw).decode()
            self.assertEqual(proto.base64_decode(text), raw)
        for bad in ('A', 'AB=C', 'A===', '****', 'QQ==QQ==', 'Q-=='):
            self.assertIsNone(proto.base64_decode(bad), bad)


def fill_reply(lit, *parts):
    out = ''
    for name, args in parts:
        out += (c_to_py(lit[name]) % args) if args is not None else lit[name]
    return out


class FirmwareCommandContractTests(unittest.TestCase):
    def setUp(self):
        self.link = (FW / 'cmd_link.cpp').read_text(encoding='utf-8')
        self.code = code_only(self.link)
        self.lit = raw_literals(self.link)

    def check(self, text, cap):
        packet = proto.check_reply(json.loads(text))
        self.assertLessEqual(len(text) + 11, cap, f'{packet["op"]} {packet["status"]} reply is {len(text)} bytes')
        return packet

    def test_reply_literals_parse_and_fit_their_buffers(self):
        lit = self.lit
        self.assertIn('DMAMEM char s_mainBuf[6144];', self.link)
        self.assertIn('DMAMEM char s_quickBuf[640];', self.link)
        big = 4294967295

        def data_line(n):
            data = base64.b64encode(bytes(n)).decode()
            return fill_reply(lit, ('kReplyHead', (big, 'read', 'data')),
                              ('kDataHead', (2**64 - 1, n, 0xFFFFFFFF))) + data + lit['kDataTail']

        # one data line: the default 2048 bytes of file as base64, and the largest chunk the knob allows
        packet = self.check(data_line(proto.CHUNK), 6144)
        self.assertEqual(len(proto.decode_data(dict(packet, crc=format(proto.crc32(bytes(2048)), '08x')))), 2048)
        self.check(data_line(proto.CHUNK_MAX), 6144)
        self.assertIn('constexpr uint32_t kDataBytes = kCrcStep > cmdp::kChunkMax ? kCrcStep : cmdp::kChunkMax;', self.link)
        # Pipelining (firmware 0.4.1): availableForWrite() counts whole free 2048-byte buffers other than the one
        # being filled, so a line of at most 4096 bytes framed can be written while one buffer is still on its
        # way to the PC. The default chunk (and 2560) stays under that; 3072 and up need every buffer empty.
        self.assertLessEqual(len(data_line(proto.CHUNK)) + 10, 4096)
        self.assertLessEqual(len(data_line(2560)) + 10, 4096)
        self.assertGreater(len(data_line(3072)) + 10, 4096)
        stats = c_to_py(lit['kDoneStats']) % tuple([big] * len(proto.DONE_STATS))
        done = fill_reply(lit, ('kReplyHead', (big, 'read', 'done')), ('kDoneTail', (2**64 - 1, 2**64 - 1, 2**64 - 1, 'true',
                                                                                     '"0123abcd"'))) + stats
        packet = self.check(done, 640)
        self.assertEqual(list(packet['stats']), list(proto.DONE_STATS))   # same names, same order as the host
        # the longest immediate error reply (quick buffer)
        longest = max(c_names((FW / 'cmd_proto.cpp').read_text(encoding='utf-8'), 'kErrorText'), key=len)
        err = fill_reply(lit, ('kReplyHead', (big, 'put_config', 'error')), ('kErrorTail', ('current_session', longest)),
                         ('kArgTail', ('x' * 16,)), ('kEnd', None))
        self.check(err, 640)
        # write_failed goes in the main buffer with a detail of up to 199 characters
        err = fill_reply(lit, ('kReplyHead', (big, 'put_config', 'error')), ('kErrorTail', ('write_failed', 'd' * 199)),
                         ('kEnd', None))
        self.check(err, 4096)
        # a full sessions page (16) and a full files page (48)
        entries = ','.join(c_to_py(lit['kSessionEntry']) % (SESSION, big, 2**64 - 1, 'false') for _ in range(16))
        page = fill_reply(lit, ('kReplyHead', (big, 'sessions', 'ok')), ('kSessionsHead', (f'"{CURRENT}"', 99999))) + entries \
            + c_to_py(lit['kSessionsTail']) % (big, 'true')
        self.assertEqual(len(self.check(page, 4096)['sessions']), 16)
        self.assertIn('constexpr uint32_t kSessionsPerPage = 16;', self.link)
        entries = ','.join(c_to_py(lit['kFileEntry']) % ('SEG0000.odl', 2**64 - 1) for _ in range(48))
        page = fill_reply(lit, ('kReplyHead', (big, 'files', 'ok')), ('kFilesHead', (SESSION, 'false', 9999))) + entries \
            + c_to_py(lit['kFilesTail']) % (big, 'true')
        self.assertEqual(len(self.check(page, 4096)['files']), 48)
        self.assertIn('constexpr uint32_t kFilesPerPage = 48;', self.link)
        self.check(fill_reply(lit, ('kReplyHead', (big, 'crc', 'ok')), ('kCrcTail', (SESSION, 'SEG0000.odl', 2**64 - 1, 0))), 640)
        self.check(fill_reply(lit, ('kReplyHead', (big, 'cancel', 'ok')), ('kCancelTail', (big,))), 640)
        # put_config with the longest reason and eight of the longest problems (JSON escaping doubles quotes)
        word = '"' * daqconfig.MAX_TOKEN_CHARS
        problem = json.dumps('line 2049: ' + max([t % (word,) for t in daqconfig.PROBLEM_TEMPLATES
                                                  if t.count('%s') == 1 and '%u' not in t], key=len))
        reason = json.dumps(max(daqconfig.REASON_TEXT, key=len))
        reply = (fill_reply(lit, ('kReplyHead', (big, 'put_config', 'refused')),
                            ('kConfigHead', ('false', 2048, 'false', 'default'))) + reason
                 + c_to_py(lit['kConfigProblems']) % (255,) + ','.join([problem] * daqconfig.MAX_PROBLEMS)
                 + c_to_py(lit['kConfigTail']) % (999, 9, 999, 9, 999, 9, '"/CFGHIST/DAQCONFIG_9999.TXT"'))
        packet = self.check(reply, 4096)
        self.assertEqual(packet['applies'], 'at the next power-up')

    def test_the_channel_can_only_do_the_allowlist(self):
        both = self.code + code_only((FW / 'cmd_proto.cpp').read_text(encoding='utf-8'))
        for banned in (r'\.remove\s*\(', r'\brmdir\s*\(', r'\.truncate\s*\(', r'\.format\s*\(', r'Formatter', r'sdw::close\s*\(',
                       r'ring::setAccepting', r'\bpinMode\s*\(', r'digitalWrite', r'analogWrite', r'_reboot',
                       r'SCB_AIRCR', r'\bwipe\b', r'\berase\b'):
            self.assertNotRegex(both, banned)
        # the only file opened for writing is the firmware's own temporary file
        self.assertEqual(self.code.count('O_RDWR'), 1)
        self.assertIn('f.open(&v, kTempPath, O_RDWR | O_CREAT | O_TRUNC)', self.code)
        self.assertIn('constexpr const char *kTempPath = "/DAQCONFIG.TMP";', self.code)
        for opened in re.findall(r'\.open\(&sdw::volume\(\), [^,]+, (\w+)\)', self.code):
            self.assertEqual(opened, 'O_RDONLY')
        # renames: old file into /CFGHIST, then the checked temporary file into place
        writer = body_of(self.code, 'const char *writeConfig(uint32_t size, char *oldName, size_t oldCap)')
        self.assertLess(writer.index('memcmp(s_data, s_cfg, size)'), writer.index('v.rename(kConfigPath, oldName)'))
        self.assertLess(writer.index('v.rename(kConfigPath, oldName)'), writer.index('v.rename(kTempPath, kConfigPath)'))
        # a file the logger's own parser would not use is never written
        put = body_of(self.code, 'void putConfig(const cmdp::Request &r)')
        self.assertIn('dcfg::evaluate(dcfg::kPresent, reinterpret_cast<const char *>(s_cfg), r.size, dcfg::thisBuild(), '
                      'selftestOk, s_verdict);', put)
        self.assertIn('const bool accept = s_verdict.problemCount == 0 && selftestOk;', put)
        self.assertLess(put.index('if (accept) {'), put.index('writeConfig('))
        # the session being written is refused before any file is opened
        opener = body_of(self.code, 'bool openSessionFile(uint32_t id, uint8_t op, const char *session, const char *file)')
        self.assertLess(opener.index('sdw::currentSessionName()'), opener.index('s_file.open('))
        # every request goes through the parser; errors are answered and counted, never acted on
        handle = body_of(self.code, 'void handleLine(const char *line, uint32_t len)')
        self.assertLess(handle.index('cmdp::parse(line, len, s_req, s_cfg)'), handle.index('switch (r.op)'))
        self.assertIn('s_rejected++;', body_of(self.code, 'void replyError(Out &o, uint32_t id, uint8_t op, uint8_t err, '
                                                         'const char *badArg, const char *detail)'))
        self.assertIn('if (!s_enabled) {', handle)

    def test_logging_keeps_priority(self):
        ino = code_only((FW / 'orbital_daq_logger.ino').read_text(encoding='utf-8'))
        loop = body_of(ino, 'void loop()')
        self.assertLess(loop.index('sdw::service();'), loop.index('usb::service();'))
        self.assertLess(loop.index('usb::service();'), loop.index('cmd::service();'))
        for const in ('constexpr uint32_t kPauseHighBytes = cfg::kRingBytes / 4;',
                      'constexpr uint32_t kPauseLowBytes = cfg::kRingBytes / 8;', 'constexpr uint64_t kSliceUs = 1500;',
                      'constexpr uint32_t kRingCalmBytes = cfg::kRingBytes / 16;',
                      'constexpr uint64_t kStallUs = 5000000;'):
            self.assertIn(const, self.code)
        service = body_of(self.code, 'void service()')
        # the ring guard comes first, then the time limit, before every step
        self.assertLess(service.index('if (ringPaused(used)) break;'), service.index('sliceLimitUs(used)'))
        self.assertLess(service.index('sliceLimitUs(used)'), service.index('stepRead();'))
        self.assertIn('const uint32_t used = ring::used();', service)
        # adaptive slice (0.4.1): the read's budget only while the ring is nearly empty, else the 0.4.0 slice
        limit = body_of(self.code, 'uint64_t sliceLimitUs(uint32_t used)')
        self.assertIn('if (used <= kRingCalmBytes) return budget;', limit)
        self.assertIn('return budget < kSliceUs ? budget : kSliceUs;', limit)
        self.assertIn('const uint64_t budget = s_job == Job::kRead ? s_budgetUs : kSliceUs;', limit)
        # the knobs reach the job only through the parser's checked values, with defaults otherwise
        start = body_of(self.code, 'void startRead(const cmdp::Request &r)')
        self.assertIn('s_chunk = r.chunk ? r.chunk : cmdp::kChunk;', start)
        self.assertIn('s_budgetUs = r.budget ? r.budget : cmdp::kBudgetUs;', start)
        self.assertIn('usb::sendReply(o.buf, o.len, o.cap)', self.code)
        self.assertNotIn('kUsbReserve', self.code)
        # replies hold back while a telemetry line waits for room (usb_link.cpp)
        usb = code_only((FW / 'usb_link.cpp').read_text(encoding='utf-8'))
        self.assertIn('if (!s_started || s_waitLen) return false;', body_of(usb, 'bool sendReply(char *buf, int len, size_t cap)'))
        # the largest data line fits what USB can ever accept at once (3 x 2048 bytes)
        longest = 59 + 67 + 4 * ((proto.CHUNK_MAX + 2) // 3) + 2 + 10
        self.assertLessEqual(longest, 6144)

    def test_imu_trim_read_failure_no_longer_fails_setup(self):
        drivers = code_only((FW / 'drivers.cpp').read_text(encoding='utf-8'))
        imu = body_of(drivers, 'Status initImu(')
        self.assertIn('if (fineOk) addReadback(d, "INTERNAL_FREQ_FINE", fine, 1);', imu)
        self.assertNotIn('"INTERNAL_FREQ_FINE", kImuFreqFine', imu)      # no failWith on the trim read any more
        self.assertIn('d.freqFineKnown = fineOk;', imu)
        link = code_only((FW / 'usb_link.cpp').read_text(encoding='utf-8'))
        trim = body_of(link, 'int appendImuTrim(int len)')
        self.assertIn('d.freqFineKnown && d.status == drv::Status::kFound', trim)
        self.assertIn('d.freqFineKnown = false;', body_of(drivers, 'void resetInfo('))
        self.assertIn('constexpr const char *kFirmwareVersion = "0.4.1";', (FW / 'config.h').read_text(encoding='utf-8'))


class HostProtocolTests(unittest.TestCase):
    def test_hello_and_health_fields_reach_the_host(self):
        import daq_protocol as dp
        fake = FakeLogger(None, telemetry=False)
        hello = json.loads(fake._hello().split(b'*')[0])
        definition = dp.manifest_v2(hello, 'microgravity')
        self.assertEqual(definition['commands']['ops'], list(proto.OPS))
        self.assertEqual(definition['imu_freq_fine'], {'frame_imu': 45, 'drill_imu': None})
        for bad in ({'frame_imu': 200, 'drill_imu': None}, {'frame_imu': 1}, {'frame_imu': '1', 'drill_imu': None}):
            with self.assertRaises(ValueError):
                dp.manifest_v2(dict(hello, imu_freq_fine=bad), 'microgravity')
        with self.assertRaises(ValueError):
            dp.manifest_v2(dict(hello, commands={'protocol': 'orbital-cmd/9', 'enabled': True}), 'microgravity')
        older = {k: v for k, v in hello.items() if k not in ('commands', 'imu_freq_fine')}
        definition = dp.manifest_v2(older, 'microgravity')
        self.assertIsNone(definition['commands'])
        self.assertIsNone(definition['imu_freq_fine'])
        health = json.loads(fake._health().split(b'*')[0])
        self.assertEqual(dp.health_v2(health, {'boot_id': health['boot_id']})['cmd_bytes'], 0)

    def test_sessions_folder_sits_next_to_the_runs_folder(self):
        self.assertEqual(dl.sessions_dir(Path('C:/Users/x/OrbitalDAQ/runs')), Path('C:/Users/x/OrbitalDAQ/sessions'))
        self.assertEqual(dl.sessions_dir(Path('E:/data')), Path('E:/data/sessions'))


class ClientAgainstFakeDeviceTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(dir=TMP))
        self.card = self.tmp / 'card'
        self.segs = make_card(self.card)
        self.out = self.tmp / 'sessions'

    def tearDown(self):
        import shutil
        shutil.rmtree(self.tmp, ignore_errors=True)

    def cli(self, *argv, fake=None):
        from tools.daqlink import __main__ as cli
        fake = fake or FakeLogger(self.card, current_session=CURRENT)
        lines, err = [], io.StringIO()
        with redirect_stderr(err):
            rc = cli.main(list(argv), transport_factory=fake.factory, say=lines.append)
        return rc, '\n'.join(lines), err.getvalue(), fake

    def test_sessions_and_files(self):
        rc, text, _, _ = self.cli('sessions', '--port', 'FAKE')
        self.assertEqual(rc, 0)
        self.assertIn(SESSION, text)
        self.assertIn(f'{CURRENT}', text)
        self.assertIn('being written now', text)
        self.assertNotIn('notes', text)
        rc, text, _, _ = self.cli('files', SESSION, '--port', 'FAKE')
        self.assertIn('SEG0000.odl  300000 bytes', text)
        rc, _, err, _ = self.cli('files', 'S00099_00000000', '--port', 'FAKE')
        self.assertEqual(rc, 2)
        self.assertIn('not_found', err)

    def test_download_with_damaged_lines_is_byte_identical_and_verified(self):
        fake = FakeLogger(self.card, current_session=CURRENT, corrupt_every=11)
        rc, text, err, fake = self.cli('download', SESSION, '--port', 'FAKE', '--out', str(self.out), '--burst', '65536',
                                       fake=fake)
        self.assertEqual(rc, 0, err)
        for seg in self.segs.iterdir():
            self.assertEqual((self.out / SESSION / seg.name).read_bytes(), seg.read_bytes(), seg.name)
        self.assertFalse(list((self.out / SESSION).glob('*.part')))
        receipt = json.loads((self.out / SESSION / 'download.json').read_text(encoding='utf-8'))
        self.assertTrue(receipt['complete'])
        self.assertEqual({f['crc'] for f in receipt['files']},
                         {format(proto.crc32(s.read_bytes()), '08x') for s in self.segs.iterdir()})
        self.assertIn('throughput:', text)
        self.assertIn('ring drops +0', text)
        self.assertGreater(fake.data_lines, (300_000 + 70_001) // proto.CHUNK)   # damaged lines were sent again
        # a second run skips the verified files
        rc, text, _, _ = self.cli('download', SESSION, '--port', 'FAKE', '--out', str(self.out))
        receipt = json.loads((self.out / SESSION / 'download.json').read_text(encoding='utf-8'))
        self.assertTrue(all(f.get('skipped') for f in receipt['files']))
        rc, text, _, _ = self.cli('compare', str(self.out / SESSION), str(self.segs))
        self.assertEqual(rc, 0)
        self.assertIn('RESULT: PASS', text)

    def test_download_resumes_from_a_partial_file(self):
        folder = self.out / SESSION
        folder.mkdir(parents=True)
        first = (self.segs / 'SEG0000.odl').read_bytes()
        (folder / 'SEG0000.odl.part').write_bytes(first[:100_000] + b'garbage-tail')
        rc, _, err, fake = self.cli('download', SESSION, '--port', 'FAKE', '--out', str(self.out))
        self.assertEqual(rc, 0, err)
        self.assertEqual((folder / 'SEG0000.odl').read_bytes(), first)
        receipt = json.loads((folder / 'download.json').read_text(encoding='utf-8'))
        seg0 = [f for f in receipt['files'] if f['name'] == 'SEG0000.odl'][0]
        self.assertEqual(seg0['resumed_from'], 100_000 // proto.CHUNK * proto.CHUNK)
        self.assertEqual(seg0['crc_source'], 'crc request')     # not read from 0 in one go: the Teensy's crc op
        self.assertIn(('crc',), [(op,) for _, op, _ in fake.requests if op == 'crc'])

    def test_current_session_is_refused(self):
        rc, _, err, _ = self.cli('download', CURRENT, '--port', 'FAKE', '--out', str(self.out))
        self.assertEqual(rc, 2)
        self.assertIn('current_session', err)
        self.assertFalse((self.out / CURRENT / 'SEG0000.odl').exists())

    def test_put_config_good_file_keeps_the_old_one_and_bad_file_is_refused(self):
        (self.card / 'DAQCONFIG.TXT').write_bytes(b'version = 1\nfram_imu = wire0\n')     # the bad test-3 style file
        rc, text, _, _ = self.cli('put-config', '--port', 'FAKE', '--project', 'microgravity')
        self.assertEqual(rc, 0)
        self.assertIn('Teensy: OK, written True, used at the next power-up True', text)
        self.assertIn('/CFGHIST/DAQCONFIG_0001.TXT', text)
        project = json.loads((ROOT / 'projects' / 'microgravity.json').read_text(encoding='utf-8'))
        self.assertEqual((self.card / 'DAQCONFIG.TXT').read_text(), daqconfig.generate(project))
        self.assertEqual((self.card / 'CFGHIST' / 'DAQCONFIG_0001.TXT').read_bytes(), b'version = 1\nfram_imu = wire0\n')
        bad = self.tmp / 'bad.txt'
        bad.write_bytes(b'version = 1\ntorque_adc = wire2, 640\n')
        before = (self.card / 'DAQCONFIG.TXT').read_bytes()
        rc, text, _, _ = self.cli('put-config', '--port', 'FAKE', '--file', str(bad))
        self.assertEqual(rc, 1)
        self.assertIn('Teensy: REFUSED, written False', text)
        self.assertIn('640 Hz is not allowed for NAU7802', text)
        self.assertEqual((self.card / 'DAQCONFIG.TXT').read_bytes(), before)
        big = self.tmp / 'big.txt'
        big.write_bytes(b'#' * 2049)
        rc, text, _, _ = self.cli('put-config', '--port', 'FAKE', '--file', str(big))
        self.assertEqual(rc, 1)
        self.assertIn('at most 2048 bytes', text)

    def test_unreadable_request_errors_and_silence_time_out(self):
        fake = FakeLogger(self.card, current_session=CURRENT, telemetry=False)
        link = SerialLink('FAKE', fake.factory)
        client = CardClient(link, timeout=0.5)
        try:
            self.assertIsNotNone(link.wait_for_hello(2))
            link.connection.write(b'{"type":"cmd","id":1,"op":"sessions"}*00000000\n')    # bad CRC: answered with id 0
            with self.assertRaises(CommandError) as caught:
                client.exchange('cancel', timeout=1.0)   # the id-0 error arrives first and is reported
            self.assertEqual(caught.exception.code, 'bad_crc')
            fake.silent_ids.add(client.next_id)
            with self.assertRaises(CommandTimeout):
                client.exchange('sessions', timeout=0.5)
            self.assertEqual(client.sessions()['current'], CURRENT)
        finally:
            client.close()
            link.close()

    def test_knobs_reach_the_teensy_and_its_timing_is_printed(self):
        fake = FakeLogger(self.card, current_session=CURRENT)
        rc, text, err, fake = self.cli('download', SESSION, '--port', 'FAKE', '--out', str(self.out), '--chunk', '4096',
                                       '--budget', '5000', fake=fake)
        self.assertEqual(rc, 0, err)
        for seg in self.segs.iterdir():
            self.assertEqual((self.out / SESSION / seg.name).read_bytes(), seg.read_bytes(), seg.name)
        # one 1 MB request per file (both files are smaller), each with both knobs
        self.assertEqual(fake.reads, [(0, 300_000, 4096, 5000), (0, 70_001, 4096, 5000)])
        self.assertEqual(fake.data_lines, -(-300_000 // 4096) + -(-70_001 // 4096))
        self.assertIn('tuning: orbital-cmd/2, burst 1048576 B, chunk 4096, budget 5000 (Teensy used chunk 4096 B, '
                      'budget 5000 us)', text)
        self.assertIn('Teensy timing over 2 read requests: busy', text)
        self.assertIn('lines per loop pass', text)
        receipt = json.loads((self.out / SESSION / 'download.json').read_text(encoding='utf-8'))
        self.assertEqual((receipt['teensy']['bursts'], receipt['teensy']['bytes'], receipt['teensy']['lines']),
                         (2, 370_001, fake.data_lines))
        self.assertEqual(receipt['tuning']['protocol'], 'orbital-cmd/2')
        # defaults: no knobs sent, the Teensy reports its own defaults
        shutil_out = self.tmp / 'again'
        rc, text, err, fake = self.cli('download', SESSION, '--port', 'FAKE', '--out', str(shutil_out))
        self.assertEqual(rc, 0, err)
        self.assertEqual({(c, b) for _, _, c, b in fake.reads}, {(None, None)})
        self.assertIn(f'(Teensy used chunk {proto.CHUNK} B, budget {proto.BUDGET_US} us)', text)
        # a knob outside the firmware's limits is refused on the PC before anything is sent
        for bad in (['--chunk', '1000'], ['--chunk', '8192'], ['--budget', '20000'], ['--burst', str(proto.MAX_READ + 1)]):
            rc, _, err, fake = self.cli('download', SESSION, '--port', 'FAKE', '--out', str(self.tmp / 'x'), *bad)
            self.assertEqual(rc, 2, bad)
            self.assertFalse([r for r in fake.requests if r[1] == 'read'], bad)

    def test_firmware_040_gets_exactly_the_040_requests(self):
        old = dict(protocol=proto.PROTOCOL_V1, current_session=CURRENT)
        rc, text, err, fake = self.cli('info', '--port', 'FAKE', fake=FakeLogger(self.card, **old))
        self.assertIn('commands: orbital-cmd/1 enabled', text)
        self.assertIn('read bursts up to 262144 bytes', text)
        self.assertIn('download tuning knobs: none (firmware 0.4.0)', text)
        rc, text, err, fake = self.cli('download', SESSION, '--port', 'FAKE', '--out', str(self.out),
                                       fake=FakeLogger(self.card, **old))
        self.assertEqual(rc, 0, err)
        self.assertTrue(fake.reads and all(length <= dl.BURST_V1 and c is None and b is None
                                           for _, length, c, b in fake.reads))
        self.assertIn('Teensy timing: not reported', text)
        for seg in self.segs.iterdir():
            self.assertEqual((self.out / SESSION / seg.name).read_bytes(), seg.read_bytes(), seg.name)
        for bad in (['--chunk', '4096'], ['--budget', '5000'], ['--burst', '524288']):
            rc, _, err, fake = self.cli('download', SESSION, '--port', 'FAKE', '--out', str(self.tmp / 'x'), *bad,
                                        fake=FakeLogger(self.card, **old))
            self.assertEqual(rc, 2, bad)
            self.assertFalse([r for r in fake.requests if r[1] == 'read'], bad)
            if bad[0] != '--burst':
                self.assertIn('has no tuning knobs', err)
        # what a 0.4.0 Teensy answers to the new arguments (the fake copies firmware 0.4.0's parser limits)
        fake = FakeLogger(self.card, telemetry=False, **old)
        fake.write(proto.encode_request(5, 'read', session=SESSION, file='SEG0000.odl', offset=0, length=4096, chunk=4096))
        fake.write(proto.encode_request(6, 'read', session=SESSION, file='SEG0000.odl', offset=0, length=4096, chunk=4096,
                                        budget=3000))
        replies = [json.loads(line.split(b'*')[0]) for line in fake.read(1 << 20).splitlines()
                   if line.startswith(b'{"type":"reply"')]
        self.assertEqual([(r['id'], r['error'], r.get('arg')) for r in replies], [(5, 'bad_arg', 'chunk'), (0, 'malformed', None)])

    def test_a_lost_line_cancels_the_rest_of_the_burst(self):
        fake = FakeLogger(self.card, current_session=CURRENT, corrupt_every=40)
        rc, _, err, fake = self.cli('download', SESSION, '--port', 'FAKE', '--out', str(self.out), fake=fake)
        self.assertEqual(rc, 0, err)
        for seg in self.segs.iterdir():
            self.assertEqual((self.out / SESSION / seg.name).read_bytes(), seg.read_bytes(), seg.name)
        ops = [op for _, op, _ in fake.requests]
        self.assertGreaterEqual(ops.count('cancel'), 3)        # one per damaged line, then the read goes on from there
        self.assertGreater(ops.count('read'), ops.count('cancel'))

    def test_plan_holds_every_choice_inside_the_firmware_limits(self):
        v2 = proto.commands_from_hello({'commands': {'protocol': proto.PROTOCOL, 'enabled': True,
                                                     'selftest': {'checks': 1, 'failed': 0}}})
        v1 = dict(v2, protocol=proto.PROTOCOL_V1, knobs=False, max_read=proto.MAX_READ_V1)
        self.assertEqual(dl.plan(v2), {'protocol': 'orbital-cmd/2', 'knobs': True, 'burst': 1048576, 'chunk': None,
                                       'budget': None})
        self.assertEqual(dl.plan(v1)['burst'], 131072)
        self.assertEqual(dl.plan(None)['burst'], 131072)       # unknown logger: the 0.4.0 requests
        self.assertEqual(dl.plan(v2, 262144, 512, 500)['chunk'], 512)
        for args in ((v2, None, 0), (v2, None, 4608), (v2, None, 1536 + 1), (v2, None, None, 499), (v2, None, None, 10001),
                     (v2, 1048577), (v2, 1024), (v1, None, 2048), (v1, None, None, 3000), (v1, 262145), (None, None, 2048)):
            with self.assertRaises(ValueError, msg=args):
                dl.plan(*args)

    def test_host_throughput_against_the_fake_logger(self):
        """The PC side (reader thread, line CRC, JSON, base64, chunk CRC, file write, whole-file CRC) must not be
        what limits a download. Against the fake logger (which also has to make every line in Python) the whole
        chain has to manage well above the 1.7 MB/s that firmware 0.4.0 reached on the board."""
        import shutil
        from tools.daqlink.link import SerialLink
        folder = self.card / 'ODL' / 'S00042_0f0f0f0f'
        folder.mkdir()
        size = 24 * 1024 * 1024
        (folder / 'SEG0000.odl').write_bytes(random.Random(9).randbytes(size))
        fake = FakeLogger(self.card, current_session=CURRENT)
        link = SerialLink('FAKE', fake.factory)
        client = CardClient(link)
        try:
            self.assertIsNotNone(link.wait_for_hello(2))
            started = time.perf_counter()
            report = dl.download_session(client, folder.name, self.out)
            seconds = time.perf_counter() - started
            stream = link.stream()
        finally:
            client.close()
            link.close()
        rate = size / seconds / 1e6
        print(f'\n  host throughput against the fake logger: {rate:.1f} MB/s ({size / 1e6:.1f} MB in {seconds:.2f} s, '
              f'1 MB requests, 2048-byte lines)', file=sys.stderr)
        self.assertEqual((self.out / folder.name / 'SEG0000.odl').read_bytes(), (folder / 'SEG0000.odl').read_bytes())
        self.assertEqual(report['teensy']['bursts'], size // dl.BURST)
        self.assertGreater(stream['samples'], 0)              # the 50 Hz lines kept arriving meanwhile
        self.assertGreater(rate, 6.0)
        shutil.rmtree(folder, ignore_errors=True)

    def test_firmware_without_commands_is_not_sent_anything(self):
        fake = FakeLogger(self.card, commands_enabled=False)
        rc, _, err, fake = self.cli('sessions', '--port', 'FAKE', fake=fake)
        self.assertEqual(rc, 2)
        self.assertIn('switched its command channel off', err)
        self.assertEqual(fake.requests, [])


class AppCardServiceTests(unittest.TestCase):
    """The Connect tab's card section on the dashboard's own connection (no second port open)."""

    def setUp(self):
        import portable_server
        from daq_settings import Settings
        from serial_acquisition import SerialAcquisition
        self.tmp = Path(tempfile.mkdtemp(dir=TMP))
        self.segs = make_card(self.tmp / 'card')
        self.fake = FakeLogger(self.tmp / 'card', current_session=CURRENT)
        opened = self.opened = []

        def transport(port, settings):
            opened.append(port)
            return self.fake

        factory = lambda store, settings: SerialAcquisition(
            store, Settings(heartbeat_timeout=3), port_provider=lambda: [{'device': 'FAKE', 'description': 'SYNTHETIC',
                                                                          'vid': None, 'pid': None}],
            transport_factory=transport)
        self.server = portable_server.build_server(self.tmp / 'runs', port=0, seed=False, serial_factory=factory)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.base = f'http://127.0.0.1:{self.server.server_port}'

    def tearDown(self):
        import shutil
        self.server.shutdown()
        self.server.server_close()
        self.server.store.close()
        shutil.rmtree(self.tmp, ignore_errors=True)

    def call(self, path, payload=None):
        req = urllib.request.Request(self.base + path, data=None if payload is None else json.dumps(payload).encode(),
                                     headers={'Content-Type': 'application/json'})
        try:
            with urllib.request.urlopen(req, timeout=20) as r:
                return r.status, json.loads(r.read())
        except urllib.error.HTTPError as error:
            return error.code, json.loads(error.read())

    def wait(self, cond, seconds=10):
        deadline = time.monotonic() + seconds
        while not cond():
            if time.monotonic() > deadline:
                self.fail('timed out')
            time.sleep(0.05)

    def test_list_download_and_send_config_through_the_open_connection(self):
        code, state = self.call('/api/card/state')
        self.assertFalse(state['available'])
        self.assertIn('Connect the Teensy', state['reason'])
        self.assertEqual(self.call('/api/card/sessions', {})[0], 400)
        self.call('/api/connections', {'action': 'connect', 'port': 'FAKE', 'confirm_safe_open': True})
        self.wait(lambda: self.call('/api/card/state')[1]['available'])
        code, state = self.call('/api/card/sessions', {})
        self.assertEqual(code, 200)
        names = {s['name']: s for s in state['sessions']['sessions']}
        self.assertTrue(names[CURRENT]['current'])
        self.assertFalse(names[SESSION]['downloaded'])
        before = self.call('/api/connections/state')[1]['counters']['samples_received']
        code, state = self.call('/api/card/download', {'session': SESSION})
        self.assertEqual(code, 202)
        self.wait(lambda: self.call('/api/card/state')[1]['job']['status'] != 'running', 30)
        state = self.call('/api/card/state')[1]
        self.assertEqual(state['job']['status'], 'done', state['job']['error'])
        folder = Path(state['job']['result']['folder'])
        self.assertEqual(folder, dl.sessions_dir(self.tmp / 'runs') / SESSION)
        for seg in self.segs.iterdir():
            self.assertEqual((folder / seg.name).read_bytes(), seg.read_bytes())
        snap = self.call('/api/connections/state')[1]
        self.assertGreater(snap['counters']['command_replies'], 100)
        self.assertEqual(snap['counters']['invalid_frames'], 0)            # replies are not stream errors
        self.assertFalse(any('"type":"reply"' in line for line in snap['raw_preview']))
        self.assertGreaterEqual(snap['counters']['samples_received'], before)
        code, state = self.call('/api/card/send-config', {'project': 'microgravity'})
        self.assertEqual(code, 200)
        self.assertEqual(state['config']['teensy']['status'], 'ok')
        self.assertTrue(state['config']['pc_check']['used'])
        self.assertEqual(self.call('/api/card/download', {'session': '../etc'})[0], 400)
        self.assertEqual(self.opened, ['FAKE'])                            # the port was opened once, by Connect

    def test_acquisition_refuses_anything_but_a_valid_request_line(self):
        acq = self.server.controllers.get('serial')
        with self.assertRaises(ValueError):
            acq.send_command_line(proto.encode_request(1, 'sessions'))     # not connected yet
        self.call('/api/connections', {'action': 'connect', 'port': 'FAKE', 'confirm_safe_open': True})
        self.wait(lambda: acq.commands() is not None)
        for line in (b'{"type":"cmd","id":1,"op":"delete"}*00000000\n', b'hello\n',
                     proto.encode_request(1, 'sessions')[:-1]):
            with self.assertRaises(ValueError):
                acq.send_command_line(line)


class ListenTests(unittest.TestCase):
    def test_listen_ignores_replies_and_reports_commands_and_trims(self):
        from tools.bringup import live
        from tools.bringup.report import StageResult
        fake = FakeLogger(None, telemetry=False)
        stats = live.ListenStats()
        stats.feed(fake._hello())
        stats.feed(proto.encode_reply({'type': 'reply', 'id': 3, 'op': 'read', 'status': 'done'}))
        self.assertEqual((stats.replies, stats.invalid), (1, 0))
        res = StageResult('listen', 'x')
        live.command_checks(res, stats.definition, [])
        text = res.render()
        self.assertIn('orbital-cmd/2 supported: sessions, files, read, crc, put_config, cancel', text)
        self.assertIn('frame IMU INTERNAL_FREQ_FINE +45 (0x2D, clock +6.75%); drill IMU unknown', text)
        res = StageResult('listen', 'x')
        live.command_checks(res, {'commands': None, 'imu_freq_fine': None}, [])
        self.assertIn('accepts no PC commands (before 0.4.0)', res.render())


if __name__ == '__main__':
    unittest.main()
