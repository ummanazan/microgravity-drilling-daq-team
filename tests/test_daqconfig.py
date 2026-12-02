"""DAQCONFIG.TXT: the Python twin (tools/daqconfig), its parity with the firmware (daqconfig.cpp / .h and
the generated daqconfig_vectors.h), the hello fields on the host, the listen check, and the app's
Save SD config file route. Team rule 2026-11-22 (B+C); docs/SENSOR_CONFIG.md.

How firmware/Python parity is checked (there is no PC C++ compiler here):
  * TableParityTests extracts every table, message template, limit and default layout from the C
    sources and compares it with tools/daqconfig/model.py, so both sides format the same messages from
    the same data;
  * VectorTests runs tools/daqconfig/vectors.json through the Python twin, and
    test_firmware_vectors_header_is_current checks that firmware/orbital_daq_logger/daqconfig_vectors.h
    holds exactly the same vectors, which the firmware runs through its own C code at every boot
    (dcfg::selfTest, reported as config.selftest in the hello and the SD header).
"""
import importlib
import json
import math
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / 'tools'))

import daq_protocol as dp  # noqa: E402
from tools import daqconfig as dc  # noqa: E402
from tools.daqconfig import firmware_vectors  # noqa: E402

FW = ROOT / 'firmware' / 'orbital_daq_logger'
VECTORS = json.loads((ROOT / 'tools' / 'daqconfig' / 'vectors.json').read_text(encoding='utf-8'))


def fw(name):
    return (FW / name).read_text(encoding='utf-8')


def c_strings(text, name):
    """The string literals of a C array `name[...] = {...};`."""
    body = re.search(r'\b' + name + r'\[[^\]]*\]\s*=\s*\{(.*?)\};', text, re.S).group(1)
    return [bytes(s, 'utf-8').decode('unicode_escape') for s in re.findall(r'"((?:[^"\\]|\\.)*)"', body)]


def c_numbers(text, name):
    body = re.search(r'\b' + name + r'\[[^\]]*\]\s*=\s*\{(.*?)\};', text, re.S).group(1)
    return [int(v, 0) for v in re.findall(r'\b(0x[0-9A-Fa-f]+|\d+)\b', body)]


def enum_names(text, name):
    body = re.search(r'enum ' + name + r' : uint8_t \{(.*?)\};', text, re.S).group(1)
    names = [n.strip().split('=')[0].strip() for n in body.split(',') if n.strip()]
    return [n for n in names if not n.endswith('Count')]


def upper_snake(name, prefix):
    """kLineTooLong -> LINE_TOO_LONG; kReasonNoFile -> NO_FILE (prefix 'kReason')."""
    return re.sub(r'(?<!^)(?=[A-Z])', '_', name[len(prefix):]).upper()


def config_numbers():
    """config.h uint32_t constants that are plain numbers (default build)."""
    return {n: int(v) for n, v in re.findall(r'constexpr uint32_t (k\w+) = (\d+);', fw('config.h'))}


class TableParityTests(unittest.TestCase):
    """Every table and message template is the same text in daqconfig.cpp/.h and model.py."""

    @classmethod
    def setUpClass(cls):
        cls.cpp, cls.h = fw('daqconfig.cpp'), fw('daqconfig.h')

    def test_names_templates_and_reasons(self):
        cpp = self.cpp
        self.assertEqual(c_strings(cpp, 'kBusNames'), list(dc.BUSES))
        self.assertEqual(c_strings(cpp, 'kHeaderBusNames'), list(dc.HEADER_BUS_NAMES))
        self.assertEqual(c_strings(cpp, 'kRoleNames'), list(dc.ROLES))
        self.assertEqual(c_strings(cpp, 'kRoleLabels'), list(dc.ROLE_LABEL))
        self.assertEqual(c_strings(cpp, 'kPartNames'), ['ISM330DHCX', 'NAU7802', 'ACS37800'])
        parts = c_strings(cpp, 'kPartNames')
        self.assertEqual(c_strings(cpp, 'kPartAddressText'), [dc.PART_ADDRESS_TEXT[p] for p in parts])
        self.assertEqual(c_strings(cpp, 'kPartRateText'), [dc.PART_RATE_TEXT[p] for p in parts])
        self.assertEqual(c_strings(cpp, 'kProblemTemplates'), list(dc.PROBLEM_TEMPLATES))
        self.assertEqual([upper_snake(n, 'k') for n in enum_names(self.h, 'ProblemCode')], list(dc.PROBLEM_CODES))
        self.assertEqual(c_strings(cpp, 'kReasonNames'), list(dc.REASONS))
        self.assertEqual([upper_snake(n, 'kReason') for n in enum_names(self.h, 'Reason')], list(dc.REASONS))
        self.assertEqual(c_strings(cpp, 'kReasonText'), list(dc.REASON_TEXT))
        self.assertEqual(c_strings(cpp, 'kKindNames'), list(dc.KIND_NAMES))
        self.assertEqual(c_strings(cpp, 'kMatchStatusNames'), list(dc.MATCH_STATUSES))
        self.assertEqual(c_strings(cpp, 'kMatchTemplates'), list(dc.MATCH_TEMPLATES))
        self.assertIn('constexpr uint8_t kMaxElsewhere = %d;' % dc.MAX_ELSEWHERE, cpp)
        # Setup failures after a FOUND match (firmware 0.3.1): same statuses, templates and enum order.
        self.assertEqual(c_strings(cpp, 'kSetupStatusNames'), list(dc.SETUP_STATUSES))
        self.assertEqual(c_strings(cpp, 'kSetupTemplates'), list(dc.SETUP_TEMPLATES))
        self.assertEqual([upper_snake(n, 'kSetup') for n in enum_names(self.h, 'SetupFailure')], list(dc.SETUP_FAILURES))
        self.assertIn('constexpr uint32_t kNoteMax = %d;' % dc.NOTE_MAX, self.h)
        drivers = fw('drivers.cpp')
        self.assertIn('case Status::kSetupFailed: return "SETUP_FAILED";', drivers)
        failwith = drivers[drivers.index('Status failWith('):drivers.index('// One register expected')]
        self.assertIn('failure == dcfg::kSetupNoAnswer ? Status::kSetupFailed', failwith)
        self.assertIn('failure == dcfg::kSetupWrongId ? Status::kWrongId : Status::kConfigMismatch', failwith)
        self.assertEqual(set(dc.SETUP_STATUSES) - dp.SENSOR_STATUSES, set())
        self.assertEqual([upper_snake(n, 'k') for n in enum_names(self.h, 'FileState')], list(dc.FILE_STATES))
        self.assertEqual(len(enum_names(self.h, 'Kind')), len(dc.KINDS))
        self.assertEqual([n for n in enum_names(self.h, 'Bus') if n != 'kBusCodes'], ['kWire0', 'kWire1', 'kWire2', 'kSpi', 'kNone'])
        self.assertEqual(enum_names(self.h, 'Build'), ['kBuildDefault', 'kBuildDrillSpi', 'kBuildSynth'])
        self.assertEqual(dc.BUILDS, ('default', 'drill_spi', 'synth'))

    def test_limits_rates_addresses_and_defaults(self):
        h, cpp, cfg = self.h, self.cpp, config_numbers()
        self.assertIn(f'kFileName = "{dc.FILE_NAME}"', h)
        for name, value in (('kMaxFileBytes', dc.MAX_FILE_BYTES), ('kMaxLineChars', dc.MAX_LINE_CHARS),
                            ('kMaxProblems', dc.MAX_PROBLEMS), ('kMaxTokenChars', dc.MAX_TOKEN_CHARS)):
            self.assertRegex(h, rf'constexpr uint(?:8|32)_t {name} = {value};')
        self.assertIn(f'kLoadLimitNs = {dc.LOAD_LIMIT_NS}ULL', h)
        self.assertEqual(cfg['kPollTickUs'], dc.POLL_TICK_US)
        self.assertIn('return cfg::periodNs(hz) / (2200U * cfg::kPollTickUs);', h)            # pollTicks
        self.assertIn('return static_cast<uint64_t>(30 + 9 * dataBytes) * 2600ULL + 5000ULL;', cpp)   # transactionNs
        self.assertIn('6667ULL * transactionNs(12) / ismOdrDivider(hz)', cpp)
        self.assertIn('static_cast<uint64_t>(hz) * 2ULL * transactionNs(4)', cpp)
        self.assertEqual(c_numbers(cpp, 'kIsmRates')[:-1], list(dc.PART_RATES['ISM330DHCX']))
        self.assertEqual(c_numbers(cpp, 'kNauRates')[:-1], list(dc.PART_RATES['NAU7802']))
        self.assertEqual(c_numbers(cpp, 'kAcsRates')[:-1], list(dc.PART_RATES['ACS37800']))
        self.assertIn('constexpr uint16_t kSpiOnlyRate = 1666;', cpp)
        self.assertEqual(dc.SPI_ONLY_RATES, (1666,))
        divider = dict(re.findall(r'case (\d+): return (\d+);', cpp[cpp.index('uint32_t ismOdrDivider'):cpp.index('// One sensor line')]))
        self.assertEqual({int(k): int(v) for k, v in divider.items()}, {k: v for k, v in dc.ISM_ODR_DIVIDER.items() if k != 1666})
        self.assertIn('default: return 4;   // 1666', cpp)
        odr = re.search(r'constexpr uint8_t imuOdrCode\(uint16_t hz\) \{\s*return (.*?);\s*\}', h, re.S).group(1)
        self.assertEqual({int(a): int(b, 16) for a, b in re.findall(r'hz == (\d+) \? (0x\w)', odr)} | {1666: 0x8},
                         dc.ISM_ODR_CODE)
        crs = re.search(r'constexpr uint8_t nauCrsCode\(uint16_t hz\) \{ return (.*?); \}', h).group(1)
        self.assertEqual({int(a): int(b) for a, b in re.findall(r'hz == (\d+) \? (\d)', crs)} | {320: 7}, dc.NAU_CRS_CODE)
        # Built-in layouts: daqconfig.cpp kDefaultLayout / kSpiLayout = model.DEFAULTS, cfg rates resolved.
        names = {'kWire0': 0, 'kWire1': 1, 'kWire2': 2, 'kSpi': 3, 'kNone': 4}

        def layout(name):
            body = re.search(r'const RoleConfig ' + name + r'\[kRoleCount\] = \{(.*?)\};', cpp, re.S).group(1)
            rows = re.findall(r'\{(k\w+), (\w+), ([\w:]+), 0\}', body)
            return tuple((names[b], int(a, 0), cfg[r[5:]] if r.startswith('cfg::') else int(r)) for b, a, r in rows)
        self.assertEqual(layout('kDefaultLayout'), dc.DEFAULTS['default'])
        self.assertEqual(layout('kSpiLayout'), dc.DEFAULTS['drill_spi'])
        self.assertEqual(dc.DEFAULTS['synth'], dc.DEFAULTS['drill_spi'])
        self.assertIn('const RoleConfig *src = build == kBuildDefault ? kDefaultLayout : kSpiLayout;', cpp)
        rates = re.search(r'kRoleDefaultRate\[kRoleCount\] = \{(.*?)\};', cpp).group(1).split(', ')
        self.assertEqual(tuple(cfg[r[5:]] if r.startswith('cfg::') else int(r) for r in rates), dc.ROLE_DEFAULT_RATE)
        self.assertIn('constexpr uint16_t kSpiDefaultRate = 1666;', cpp)
        # The built-in default equals firmware 0.2.0's layout and config.h's default rates.
        self.assertEqual((cfg['kFrameHz'], cfg['kAdcHz'], cfg['kPowerHz']), (416, 320, 50))
        self.assertEqual([r[2] for r in dc.DEFAULTS['default']], [416, 833, 320, 320, 50])

    def test_classify_and_addresses(self):
        cpp = self.cpp
        self.assertIn('if (idOk && id == 0x6B) return kKindIsm330dhcx;', cpp)
        self.assertIn('if (idOk && id == 0x6C) return kKindLsm6dso;', cpp)
        self.assertIn("if (address == 0x2A) return idOk && (id & 0x0F) == 0x0F ? kKindNau7802 : kKindUnknown;", cpp)
        self.assertIn('if (address >= 0x60 && address <= 0x6F) return kKindAcs37800;', cpp)
        self.assertEqual(dc.AUTO_ADDRESSES['ACS37800'], tuple(a for a in range(0x60, 0x70) if a not in (0x6A, 0x6B)))
        self.assertIn('return a >= 0x60 && a <= 0x6F && a != 0x6A && a != 0x6B;   // skip the IMU addresses', cpp)
        scan = fw('bus_scan.cpp')
        self.assertIn('for (uint8_t addr = 0x08; addr <= 0x77; ++addr)', scan)
        self.assertIn('kImuWhoAmIReg = 0x0F', scan)
        self.assertIn('kNauRevisionReg = 0x1F', scan)
        # The only register the scan writes is the NAU7802's PU_CTRL (reset and power-up before its
        # REVISION_ID reads valid, bench 2026-12-01), and only for a device at 0x2A.
        code = re.sub(r'//[^\n]*', '', scan)
        writes = re.findall(r'writeReg\(([^;]*)\);', code)
        self.assertTrue(writes)
        for w in writes:
            self.assertRegex(w, r'^bus, addr, kNauPuCtrl, ')
        self.assertIn('if (addr == 0x2A) idOk = readNauRevision(bus, addr, id);', code)
        self.assertEqual(code.count('readNauRevision('), 2)   # its definition and the 0x2A call


class VectorTests(unittest.TestCase):
    """tools/daqconfig/vectors.json through the Python twin (the firmware runs the same at boot)."""

    def test_evaluate_vectors(self):
        self.assertGreaterEqual(len(VECTORS['evaluate']), 25)
        for v in VECTORS['evaluate']:
            with self.subTest(vector=v['name']):
                r = dc.evaluate(v['file_state'], firmware_vectors.vector_text(v), v['build'])
                e = v['expect']
                self.assertEqual((r['from_file'], r['reason'], r['problem_count']),
                                 (e['from_file'], e['reason'], e['problem_count']))
                self.assertEqual([list(p) for p in r['problems']], e['problems'])
                self.assertEqual([list(x[:3]) for x in r['roles']], e['roles'])

    def test_every_problem_code_and_reason_is_exercised(self):
        codes = {p[1] for v in VECTORS['evaluate'] for p in v['expect']['problems']}
        self.assertEqual(sorted(set(dc.PROBLEM_CODES) - codes), [])
        reasons = {v['expect']['reason'] for v in VECTORS['evaluate']}
        self.assertEqual(sorted(set(dc.REASONS) - reasons), ['SELFTEST_FAILED'])   # only reachable on the device
        self.assertEqual(dc.evaluate('PRESENT', b'version = 1', 'default', selftest_ok=False)['reason'], 'SELFTEST_FAILED')

    def test_match_classify_load_and_poll_vectors(self):
        for v in VECTORS['match']:
            with self.subTest(vector=v['name']):
                got = dc.match_role(v['role'], tuple(v['config']), [tuple(d) for d in v['detected']])
                self.assertEqual(list(got), v['expect'])
                self.assertLess(len(got[2]), 128)                          # fits dcfg::kNoteMax
        self.assertEqual({s for v in VECTORS['match'] for s in [v['expect'][0]]}, set(dc.MATCH_STATUSES))
        for address, ok, ident, kind in VECTORS['classify']:
            self.assertEqual(dc.classify(address, ok, ident), kind, (address, ok, ident))
        for v in VECTORS['load']:
            self.assertEqual([dc.bus_load_ns(v['roles'], b) for b in (0, 1, 2)], v['expect_ns'], v['name'])
        for hz, ticks in VECTORS['poll_ticks']:
            self.assertEqual(dc.poll_ticks(hz), ticks)

    def test_a_part_found_where_expected_is_found_and_a_failed_setup_says_so(self):
        """The real board on 2026-11-22 (firmware 0.3.0): the scan found the frame IMU on wire0 at 0x6A
        and nothing else, yet the hello said ABSENT with the note "frame IMU found on wire0 at 0x6A".
        Matching that exact scan must give FOUND (it did: the bug was in the setup that followed), and a
        setup that then fails must give SETUP_FAILED with the register in the note, never ABSENT."""
        board = [v for v in VECTORS['match'] if v['name'] == 'frame_found_alone_like_the_board']
        self.assertEqual(len(board), 1)
        self.assertEqual(board[0]['detected'], [[0, 0x6A, 'ISM330DHCX']])
        self.assertEqual(board[0]['expect'], ['FOUND', 0x6A, 'frame IMU found on wire0 at 0x6A'])
        self.assertEqual(dc.match_role(dc.FRAME, dc.DEFAULTS['default'][dc.FRAME], [(0, 0x6A, 'ISM330DHCX')]),
                         ('FOUND', 0x6A, 'frame IMU found on wire0 at 0x6A'))
        for v in VECTORS['setup']:
            with self.subTest(vector=v['name']):
                got = dc.setup_note(v['note'], v['failure'], v['register'], v['reg_address'], v['got'], v['expected'])
                self.assertEqual(list(got), v['expect'])
                self.assertLess(len(got[1]), dc.NOTE_MAX)
                self.assertNotEqual(got[0], 'ABSENT')
        self.assertEqual({v['failure'] for v in VECTORS['setup']}, set(dc.SETUP_FAILURES))
        silent = [v for v in VECTORS['setup'] if v['name'] == 'frame_found_then_silent_like_the_board'][0]
        self.assertEqual(silent['expect'], ['SETUP_FAILED', 'frame IMU found on wire0 at 0x6A; setup failed: '
                                                            'no answer reading WHO_AM_I (0x0F)'])
        # drivers.cpp: after a FOUND match the setup functions never report ABSENT, and begin() appends
        # the setup reason to the note of every part the scan found that did not end FOUND.
        drivers = fw('drivers.cpp')
        for fn, end in (('Status initImu(', 'Status initNau('), ('Status initNau(', 'Status initAcs('),
                        ('Status initAcs(', '// Runtime: bus jobs')):
            body = drivers[drivers.index(fn):drivers.index(end)]
            absent = [line.strip() for line in body.splitlines() if 'Status::kAbsent' in line]
            if fn == 'Status initImu(':
                self.assertEqual(absent, ['if (l.spi && (who == 0x00 || who == 0xFF)) return Status::kAbsent;   '
                                          '// MISO idle level: nothing on SPI'])   # SPI only: there is no scan
            else:
                self.assertEqual(absent, [], fn)
        begin = drivers[drivers.index('void begin(const dcfg::Result &config'):drivers.index('void beginSynthetic(')]
        self.assertIn('if (m.status == dcfg::kMatchFound && d.status != Status::kFound) {', begin)
        self.assertIn('dcfg::setupNote(d.matchNote, f.failure, f.reg, f.regAddress, f.got, f.expected);', begin)
        self.assertEqual(begin.count('Status::kAbsent'), 2)   # scan says ABSENT; SPI probe found nothing

    def test_firmware_vectors_header_is_current(self):
        self.assertEqual(firmware_vectors.render(), fw('daqconfig_vectors.h'),
                         'daqconfig_vectors.h is stale: run .venv\\Scripts\\python.exe -m tools.daqconfig vectors-header')
        cpp = fw('daqconfig.cpp')
        for loop in ('dcfgvec::kEvalCount', 'dcfgvec::kMatchCount', 'dcfgvec::kClassifyCount', 'dcfgvec::kLoadCount',
                     'dcfgvec::kPollCount', 'dcfgvec::kSetupCount'):
            self.assertIn(loop, cpp[cpp.index('SelfTestResult selfTest()'):])
        # The boot runs the self-test before the file is evaluated, and a failure means the defaults.
        ino = fw('orbital_daq_logger.ino')
        body = ino[ino.index('void configureSensors()'):]
        order = [body.index(s) for s in ('dcfg::selfTest()', 'sdw::readConfigFile(', 'dcfg::evaluate(', 'scan::run(',
                                        'drv::begin(')]
        self.assertEqual(order, sorted(order))
        self.assertIn('dcfg::g_selftest.failed == 0', body)
        self.assertLess(ino.index('configureSensors();'), ino.index('drv::startSampling();'))
        self.assertEqual(dc.selftest_check_count(), sum(len(VECTORS[k]) for k in dc.VECTOR_SECTIONS))
        self.assertEqual(set(VECTORS), set(dc.VECTOR_SECTIONS))

    def test_boot_starts_the_card_once_before_reading_daqconfig(self):
        """Firmware 0.3.0 on the real board said "no readable microSD card" while the SD writer logged to
        that card: configureSensors() read DAQCONFIG.TXT with its own single SdFat start, before the
        writer's start in sdw::begin(), and took one failed attempt as "no card". Since 0.3.1 setup()
        starts the card first (sdw::mountCard, with retries, the writer's own SdFs object), then reads
        the file through that mount, then sets up the sensors, then sdw::begin() writes the session."""
        ino = fw('orbital_daq_logger.ino')
        setup = ino[ino.index('void setup()'):ino.index('void loop()')]
        order = [setup.index(s) for s in ('sdw::mountCard();', 'configureSensors();', 'inputs::begin(0);',
                                         'sdw::begin(&g_session);', 'drv::startSampling();')]
        self.assertEqual(order, sorted(order))
        self.assertEqual(re.sub(r'//[^\n]*', '', ino).count('sdw::mountCard()'), 1)
        sd = fw('sd_writer.cpp')
        # SdFat is started in one place only (mountOnce), used by the boot mount and the writer's retries.
        code = re.sub(r'//[^\n]*', '', sd)
        self.assertEqual(code.count('SdioConfig(FIFO_SDIO)'), 1)
        self.assertNotIn('s_sd.begin(', code)
        once = code[code.index('uint8_t mountOnce()'):code.index('void tryOpen(')]
        self.assertIn('return dcfg::kNoCard;', once)        # the card itself did not start
        self.assertIn('return dcfg::kReadError;', once)     # it started but has no readable volume
        self.assertIn('if (!s_cardOk && mountOnce() != dcfg::kPresent) return;', code)
        mount = code[code.index('void mountCard()'):code.index('const MountInfo &mountInfo()')]
        self.assertIn('for (uint8_t i = 0; i < cfg::kSdMountTries; ++i)', mount)
        read = code[code.index('uint8_t readConfigFile('):code.index('void begin(const SessionInfo')]
        self.assertNotIn('mountOnce', read)                 # no second start: the boot mount is used
        self.assertIn('if (!code) return dcfg::kNoFile;', read)   # "not found" vs a failed read
        self.assertNotIn('exists(', read)                   # exists() maps a read error to "not found"
        for state in ('kNoCard', 'kNoFile', 'kReadError', 'kPresent'):
            self.assertIn('dcfg::' + state, read)
        self.assertEqual(config_numbers().get('kSdMountRetryMs'), 20)
        self.assertIn('constexpr uint8_t kSdMountTries = 3;', fw('config.h'))
        # every vector problem text fits the firmware's buffer
        for v in VECTORS['evaluate']:
            for line, _code, text in v['expect']['problems']:
                self.assertLess(len(text), 112, text)


class RulesTests(unittest.TestCase):
    def test_defaults_on_missing_invalid_and_overloaded_files(self):
        defaults = [list(r) for r in dc.DEFAULTS['default']]
        for state, data, reason in (('NO_CARD', b'', 'NO_CARD'), ('NO_FILE', b'', 'NO_FILE'),
                                    ('READ_ERROR', b'', 'READ_ERROR'), ('PRESENT', b'garbage', 'INVALID'),
                                    ('PRESENT', b'\xff' * 3000, 'INVALID')):
            r = dc.evaluate(state, data, 'default')
            self.assertFalse(r['from_file'])
            self.assertEqual(r['reason'], reason)
            self.assertEqual([list(x[:3]) for x in r['roles']], defaults)
            self.assertTrue(r['reason_text'].endswith('built-in defaults used'))
        over = dc.evaluate('PRESENT', b'version=1\nframe_imu=wire1,0x6b,833\ndrill_imu=wire1,0x6a\naxial_adc=wire0\n'
                                      b'torque_adc=wire2\npower=wire0\n', 'default')
        self.assertEqual((over['reason'], over['problems'][0][1]), ('OVERLOAD', 'BUS_LOAD'))
        self.assertIn('wire1 would be', over['problems'][0][2])
        self.assertEqual([list(x[:3]) for x in over['roles']], defaults)
        # a bad file never raises, whatever the bytes
        for junk in (b'\x00' * 50, b'=' * 2048, b'#' * 2048, (b'a' * 119 + b'\n') * 17, b'\r\r\r', b'version = 1\x00'):
            dc.evaluate('PRESENT', junk, 'default')

    def test_poll_period_rule_for_every_allowed_rate(self):
        """About 2.2x to 3x the output rate on the 100 us tick; a healthy gap stays at most 1.4 periods and a
        missed sample at least 1.6 periods, for a sensor oscillator up to 5 % off (team rule, 2026-11-22)."""
        for part in ('ISM330DHCX', 'NAU7802'):
            for hz in dc.PART_RATES[part]:
                with self.subTest(part=part, hz=hz):
                    ticks = dc.poll_ticks(hz)
                    ratio = dc.period_ns(hz) / (ticks * dc.POLL_TICK_US * 1000)
                    self.assertTrue(2.2 <= ratio <= 3.05, f'{hz} Hz: poll ratio {ratio:.3f}')
                    self.assertLessEqual(ticks, 65535)                     # Poller.periodTicks is uint16_t
                    for err in (-0.05, 0.0, 0.05):
                        r = ratio * (1 + err)
                        self.assertLessEqual(math.ceil(r) / ratio, 1.4)
                        self.assertGreaterEqual(math.floor(2 * r) / ratio, 1.6)
        cfg = config_numbers()
        self.assertEqual((dc.poll_ticks(416), dc.poll_ticks(833), dc.poll_ticks(320)),
                         (cfg['kFramePollTicks'], 5, cfg['kAdcPollTicks']))
        self.assertEqual(dc.poll_ticks(1666), 2)                           # config.h kDrillPollTicks on SPI

    def test_bus_load_estimate_reproduces_the_wiring_document(self):
        """docs/WIRING_BENCH.md "Bus-load budget": 25.8 / 59.8 / 11.5 % nominal, 27.6 / 64.1 / 12.5 % conservative."""
        roles = dc.DEFAULTS['default']
        nominal = [dc.load_tenths(dc.bus_load_ns(roles, b, 2500, 0)) for b in (0, 1, 2)]
        conservative = [dc.load_tenths(dc.bus_load_ns(roles, b)) for b in (0, 1, 2)]
        self.assertEqual((nominal, conservative), ([258, 598, 115], [276, 641, 125]))
        doc = (ROOT / 'docs' / 'WIRING_BENCH.md').read_text(encoding='utf-8')
        for text in ('25.8% (conservative 27.6%)', '59.8% (conservative 64.1%)', '11.5% (conservative 12.5%)'):
            self.assertIn(text, doc)
        self.assertEqual(dc.transaction_ns(1, 2500, 0), 97500)              # 39 bit-times at 2.5 us
        self.assertEqual(dc.transaction_ns(12, 2500, 0), 345000)
        # two IMUs at 833 Hz on one bus would be refused
        self.assertGreater(dc.bus_load_ns(((0, 0x6A, 833), (0, 0x6B, 833), (1, 0, 320), (2, 0, 320), (4, 0, 0)), 0),
                           dc.LOAD_LIMIT_NS)

    def test_generate_round_trip_and_project_schema(self):
        project = json.loads((ROOT / 'projects' / 'microgravity.json').read_text(encoding='utf-8'))
        text = dc.generate(project)
        self.assertLessEqual(len(text.encode('ascii')), dc.MAX_FILE_BYTES)
        self.assertLessEqual(max(len(line) for line in text.splitlines()), dc.MAX_LINE_CHARS)
        parsed = dc.parse(text, 'default')
        self.assertEqual(parsed['problem_count'], 0)
        self.assertEqual([r[:3] for r in parsed['roles']], list(dc.from_project(project)))
        self.assertEqual(dc.from_project(project), dc.DEFAULTS['default'])    # the project matches today's defaults
        self.assertNotIn('\u2014', text)
        # other layouts round-trip too, including addresses, none and spi
        variant = json.loads(json.dumps(project))
        roles = variant['device_config']['roles']
        roles['drill_imu'] = {'bus': 'spi', 'address': None, 'rate_hz': None}
        roles['frame_imu'] = {'bus': 'wire2', 'address': '0x6B', 'rate_hz': 208}
        roles['power'] = {'bus': 'none', 'address': None, 'rate_hz': None}
        text = dc.generate(variant)
        self.assertIn('drill_imu = spi, 1666', text)
        self.assertEqual([r[:3] for r in dc.parse(text, 'drill_spi')['roles']], list(dc.from_project(variant)))
        roles['drill_imu'] = {'bus': 'wire2', 'address': None, 'rate_hz': 833}    # clashes with the frame IMU
        with self.assertRaisesRegex(ValueError, 'clashes'):
            dc.generate(variant)
        bench = json.loads((ROOT / 'projects' / 'bench.json').read_text(encoding='utf-8'))
        with self.assertRaisesRegex(ValueError, 'no device_config'):
            dc.generate(bench)

    def test_command_line_check_and_generate(self):
        with tempfile.TemporaryDirectory() as folder:
            out = Path(folder) / 'DAQCONFIG.TXT'
            run = lambda *a: subprocess.run([sys.executable, '-m', 'tools.daqconfig', *a], cwd=ROOT,
                                           capture_output=True, text=True, timeout=60)
            made = run('generate', 'microgravity', '--out', str(out))
            self.assertEqual(made.returncode, 0, made.stderr)
            checked = run('check', str(out))
            self.assertEqual(checked.returncode, 0, checked.stdout + checked.stderr)
            self.assertIn('used by the default build', checked.stdout)
            out.write_text('version = 1\nfram_imu = wire0\n', encoding='ascii')
            bad = run('check', str(out))
            self.assertEqual(bad.returncode, 1)
            self.assertIn("line 2: unknown key 'fram_imu'", bad.stdout)
            self.assertIn('built-in defaults used', bad.stdout)


class DocumentationTests(unittest.TestCase):
    def test_sensor_config_doc_lists_every_message_and_the_vector_counts(self):
        doc = (ROOT / 'docs' / 'SENSOR_CONFIG.md').read_text(encoding='utf-8')
        for code, template in zip(dc.PROBLEM_CODES, dc.PROBLEM_TEMPLATES):
            self.assertIn(f'| {code} | `{template}` |', doc)
        for name, text in zip(dc.REASONS[1:], dc.REASON_TEXT[1:]):
            self.assertIn(f'| {name} | {text} |', doc)
        for template in dc.MATCH_TEMPLATES:
            self.assertIn(f'`{template}`', doc)
        for status, template in zip(dc.SETUP_STATUSES, dc.SETUP_TEMPLATES):
            self.assertIn(f'| {status} | `{template}` |', doc)
        counts = (len(VECTORS['evaluate']), len(VECTORS['match']), len(VECTORS['classify']), len(VECTORS['load']),
                  len(VECTORS['poll_ticks']), len(VECTORS['setup']))
        self.assertIn('holds %d config files' % counts[0], doc)
        self.assertIn('%d matching cases, %d identification cases, %d bus-load layouts, %d poll periods and '
                      '%d setup-failure notes' % counts[1:], doc)
        self.assertIn('runs all %d checks' % dc.selftest_check_count(), doc)
        for hz in (104, 208, 416, 833, 1666):
            ratio = dc.period_ns(hz) / (dc.poll_ticks(hz) * 100000)
            self.assertIn(f'| {hz} Hz{" (spi)" if hz == 1666 else ""} | {dc.poll_ticks(hz) / 10:.1f} ms | {ratio:.2f} |', doc)
        for hz in (10, 20, 40, 80, 320):
            ratio = dc.period_ns(hz) / (dc.poll_ticks(hz) * 100000)
            self.assertIn(f'| {hz} SPS | {dc.poll_ticks(hz) / 10:.1f} ms | {ratio:.2f} |', doc)
        for path in ('docs/SENSOR_CONFIG.md', 'docs/USB_PROTOCOL.md', 'docs/LOG_FORMAT.md', 'docs/DESIGN_CHOICES.md',
                     'tools/daqconfig/model.py', 'firmware/orbital_daq_logger/daqconfig.cpp'):
            self.assertNotIn('—', (ROOT / path).read_text(encoding='utf-8'), path)


class HelloTests(unittest.TestCase):
    def literals(self):
        text = fw('usb_protocol.h')
        found = dict(re.findall(r'constexpr char (\w+)\[\] = R"json\((.*?)\)json";', text, re.S))
        for name, value in re.findall(r'constexpr char (\w+)\[\] = "((?:[^"\\]|\\.)*)";', text):
            found[name] = bytes(value, 'utf-8').decode('unicode_escape')
        return found

    def test_worst_case_hello_fits_the_usb_buffer(self):
        """The hello must fit in usb_link.cpp s_line (6144 bytes, len + 11 checked) and in what the Teensy
        USB stack can ever accept at once (usb_serial_write_buffer_free: 3 x 2048 bytes)."""
        lit = self.literals()
        sys.path.insert(0, str(ROOT / 'tests'))
        from test_firmware_contract import c_to_py, channels as channel_table
        cfgtext = fw('config.h')
        name = lambda n: re.search(n + r' = "([^"]*)"', cfgtext).group(1)
        head = c_to_py(lit['kHelloHeadFormat']) % (name('kDeviceId'), '0' * 32, name('kFirmwareName'),
                                                   name('kFirmwareVersion'), 65535, 99999, 'false', 'false', 'SYNTHETIC')
        channels = [c_to_py(lit['kChannelFormat']) % (ch['id'], ch['name'], ch['unit'], 50, 1666, 'SYNTHETIC', ch['scale'],
                                                      ch['scaled_unit']) for ch in channel_table()]
        self.assertEqual(len(channels), 17)
        # The longest problem a file can produce, as JSON: a 2048-byte file has at most 2049 lines, and only
        # the quoted word (at most 16 characters) can hold quotes or backslashes, which JSON escaping doubles.
        word = '"' * dc.MAX_TOKEN_CHARS
        longest = max([t % (word,) for t in dc.PROBLEM_TEMPLATES if t.count('%s') == 1 and '%u' not in t]
                      + [dc.PROBLEM_TEMPLATES[dc.PROBLEM_CODES.index('BAD_RATE')] % (65535, 'ISM330DHCX',
                                                                                   dc.PART_RATE_TEXT['ISM330DHCX']),
                         dc.PROBLEM_TEMPLATES[dc.PROBLEM_CODES.index('MISSING_ROLE')] % ('torque_adc', 'torque_adc')],
                      key=lambda t: len(json.dumps(t)))
        problem = json.dumps('line 2049: ' + longest)
        reason = max(dc.REASON_TEXT, key=len)
        config = (c_to_py(lit['kConfigHeadFormat']) % 'default' + c_to_py(lit['kConfigReasonFormat']) % reason
                  + lit['kConfigProblemsHead'] + ','.join([problem] * dc.HELLO_MAX_PROBLEMS)
                  + c_to_py(lit['kConfigTailFormat']) % (255, 999, 9, 999, 9, 999, 9, 65535, 65535, 65535,
                                                         255, 0xFF, 0xFFFFFFFF))
        # The longest note: the power sensor not found, with four "found on" places (fixed words, no escaping),
        # or a FOUND note with the longest setup failure appended; never more than kNoteMax - 1 characters.
        absent = dc.MATCH_TEMPLATES[1] % ('power sensor', 'wire2', '0x60 to 0x6F', 'ACS37800',
                                          ', '.join(['wire0 0x60'] * dc.MAX_ELSEWHERE))
        setup = dc.setup_note(dc.MATCH_TEMPLATES[0] % ('power sensor', 'wire0', 0x6F), 'NOT_KEPT',
                              'INTERNAL_FREQ_FINE', 0x63, 0xFF, 0xFF)[1]
        note = json.dumps('x' * (dc.NOTE_MAX - 1))
        self.assertGreaterEqual(len(note), max(len(absent), len(setup)) + 2)
        self.assertGreaterEqual(len(note), max(len(v['expect'][2]) for v in VECTORS['match']) + 2)
        bus_map = ','.join(c_to_py(lit['kBusMapEntryFormat']) % ('torque_adc', 'wire0', '"0x6A"', 1666, 'CONFIG_MISMATCH')
                           + note + lit['kBusMapEntryTail'] for _ in range(5))
        stopped = re.search(r'kStoppedText = "([^"]+)"', fw('bus_scan.h')).group(1)
        part = max(dc.KIND_NAMES + (stopped,), key=len)
        detected = ','.join(c_to_py(lit['kDetectedEntryFormat']) % ('wire0', '"0x6A"', part)
                            for _ in range(dc.HELLO_MAX_DETECTED))         # "scan stopped" lines count too
        self.assertIn('shown < usbproto::kHelloMaxDetected; ++b)', fw('usb_link.cpp'))
        # Firmware 0.4.0: the two IMU clock trims (longest "-128") and the commands block (largest numbers).
        trims = c_to_py(lit['kImuTrimFormat']) % ('-128', '-128')
        commands = c_to_py(lit['kCommandsFormat']) % ('false', 65535, 65535)
        line = (head + lit['kChannelSeparator'].join(channels) + lit['kChannelsEnd'] + config + lit['kBusMapHead']
                + bus_map + lit['kDetectedHead'] + detected + lit['kDetectedTail'] + trims + commands + lit['kHelloTail'])
        json.loads(line)
        self.assertLessEqual(len(line) + 11, 6144, f'worst-case hello is {len(line)} bytes')
        link = fw('usb_link.cpp')
        self.assertIn('DMAMEM char s_line[6144];', link)
        self.assertIn('static_cast<size_t>(len) + kCrcSuffixChars + 1 > cap', link)
        self.assertIn('writeFramed(s_line, len, sizeof(s_line))', link)
        self.assertIn('constexpr uint8_t kHelloMaxProblems = %d;' % dc.HELLO_MAX_PROBLEMS, fw('usb_protocol.h'))
        self.assertIn('constexpr uint8_t kHelloMaxDetected = %d;' % dc.HELLO_MAX_DETECTED, fw('usb_protocol.h'))

    def test_hello_fields_are_parsed_by_the_host(self):
        from orbital_v2_stream import V2Stream
        plain = dp.manifest_v2(V2Stream().hello_packet(), 'microgravity')
        sc = plain['sensor_config']
        self.assertEqual((sc['source'], sc['problems'], sc['detected']), ('default', [], []))
        self.assertEqual(sc['selftest'], {'checks': dc.selftest_check_count(), 'failed': 0})
        self.assertEqual(sc['card'], {'attempts': 1, 'sd_error': '0x00', 'sd_error_data': '0x00000000'})
        self.assertEqual(set(sc['bus_map']), set(dc.ROLES))
        self.assertNotIn('device_config', plain['config'])
        example = dp.manifest_v2(V2Stream(sensor_example=True).hello_packet(), 'microgravity')['sensor_config']
        self.assertEqual(example['problems'], ['line 5: 640 Hz is not allowed for NAU7802 (allowed: 10, 20, 40, 80, 320)'])
        self.assertEqual(example['bus_map']['drill_imu']['status'], 'ABSENT')
        self.assertEqual(example['bus_map']['drill_imu']['note'],
                         'drill IMU expected on wire1 at 0x6A or 0x6B; ISM330DHCX found on wire0 0x6A, wire2 0x6A')
        self.assertEqual(len(example['detected']), 4)
        # older firmware without the fields still works (0.3.0 had no config.card)
        packet = V2Stream().hello_packet()
        packet['config'].pop('card')
        self.assertIsNone(dp.manifest_v2(packet, 'microgravity')['sensor_config']['card'])
        for key in ('config', 'bus_map', 'detected'):
            packet.pop(key)
        self.assertIsNone(dp.manifest_v2(packet, 'microgravity')['sensor_config'])
        # SETUP_FAILED (firmware 0.3.1) is a status the host accepts
        packet = V2Stream().hello_packet()
        packet['bus_map']['frame_imu'].update(status='SETUP_FAILED')
        self.assertEqual(dp.manifest_v2(packet, 'microgravity')['sensor_config']['bus_map']['frame_imu']['status'],
                         'SETUP_FAILED')
        # malformed fields are rejected like any other bad hello
        for change in (lambda p: p['config'].update(source='card'), lambda p: p['bus_map'].pop('power'),
                       lambda p: p['bus_map']['power'].update(address='96'), lambda p: p.update(detected={}),
                       lambda p: p['config'].pop('reason'), lambda p: p['config']['selftest'].update(failed=999),
                       lambda p: p['config']['card'].update(sd_error='23'),
                       lambda p: p['config']['card'].update(attempts=-1)):
            bad = V2Stream().hello_packet()
            change(bad)
            with self.assertRaises(ValueError):
                dp.manifest_v2(bad, 'microgravity')

    def test_listen_check_reports_config_problems_absent_roles_and_rpm_wording(self):
        from orbital_v2_stream import V2Stream
        from tools.bringup import live
        from tools.bringup.report import StageResult

        def run(stream, expect=()):
            stats = live.ListenStats()
            stats.feed(stream.hello())
            for _ in range(120):
                stats.feed(stream.sample() if hasattr(stream, 'sample') else b'')
            stats.feed(stream.health())
            res = StageResult('listen', 'test')
            session = mock.Mock(stats=stats, elapsed=3.0)
            live.listen_checks(res, session, expect, rehearsal=True)
            return {c.name: c for c in res.checks}

        checks = run(V2Stream(sensor_example=True, absent=('rpm_period_ticks',)), expect=('drill_imu',))
        self.assertEqual(checks['Sensor config'].status, 'WARN')
        self.assertIn('line 5: 640 Hz is not allowed for NAU7802', checks['Sensor config'].detail)
        self.assertIn('ISM330DHCX found on wire0 0x6A, wire2 0x6A', checks['Sensor map drill_imu'].detail)
        self.assertIn('ABSENT', checks['Sensor map torque_adc'].detail)
        self.assertIn('NAU7802 found on wire1 0x2A', checks['drill IMU live'].detail + checks['Sensor map torque_adc'].detail)
        self.assertIn('wire2 0x6A ISM330DHCX', checks['I2C scan'].detail)
        plain = run(V2Stream())
        self.assertEqual(plain['Sensor config'].status, 'INFO')
        self.assertIn('SYNTH build', plain['Sensor config'].detail)
        # RPM: REAL only means the capture is armed; with nothing on pin 22 it says so.
        stats = live.ListenStats()
        stats.definition = {'config': {'channels': [{'id': 'rpm_period_ticks', 'provenance': 'REAL'}]}}
        self.assertEqual(live.device_word(stats, 'rpm', 'REAL'), 'RPM input enabled, no pulses seen')
        stats.samples = [(1, 1, {'rpm_period_ticks': 5000})]
        self.assertIn('pulses seen', live.device_word(stats, 'rpm', 'REAL'))
        self.assertEqual(live.device_word(stats, 'frame_imu', 'REAL'), 'frame IMU REAL')
        text = (ROOT / 'tools' / 'bringup' / 'live.py').read_text(encoding='utf-8')
        self.assertNotIn("f'{decode.FRIENDLY[d]} {p}' for d, p in prov.items()", text)


class SaveSdConfigTests(unittest.TestCase):
    """Connect tab > Save SD config file: GET /api/sd-config, POST /api/app/save-sd-config with the app's
    native Save dialog (a mock here; no dialog opens)."""

    def setUp(self):
        self.server_module = importlib.import_module('portable_server')
        self.folder = tempfile.TemporaryDirectory()
        self.server = self.server_module.build_server(Path(self.folder.name), port=0, seed=False)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.base = 'http://127.0.0.1:' + str(self.server.server_port)

    def tearDown(self):
        self.server.shutdown()
        self.server.store.close()
        self.server.server_close()
        self.thread.join(timeout=5)
        self.folder.cleanup()

    def call(self, path, payload=None):
        body = json.dumps(payload).encode() if payload is not None else None
        request = urllib.request.Request(self.base + path, data=body, headers={'Content-Type': 'application/json'})
        try:
            with urllib.request.urlopen(request, timeout=5) as response:
                return response.status, json.loads(response.read())
        except urllib.error.HTTPError as error:
            return error.code, json.loads(error.read())

    def test_text_route_and_hidden_button_without_the_app_window(self):
        status, body = self.call('/api/sd-config?project=microgravity')
        self.assertEqual(status, 200)
        self.assertEqual(dc.parse(body['text'], 'default')['problem_count'], 0)
        self.assertEqual(body['file_name'], 'DAQCONFIG.TXT')
        self.assertEqual(self.call('/api/sd-config?project=bench')[0], 400)
        info = self.call('/api/app/info')[1]
        self.assertFalse(info['can_save_sd_config'])
        status, body = self.call('/api/app/save-sd-config', {'project': 'microgravity'})
        self.assertEqual(status, 501)
        self.assertIn('desktop window', body['error'])
        html = (ROOT / 'web' / 'connections.html').read_text(encoding='utf-8')
        self.assertRegex(html, r'<button id="saveSdConfig"[^>]*hidden')
        self.assertIn('copy it to the card root', html)
        js = (ROOT / 'web' / 'connections.js').read_text(encoding='utf-8')
        self.assertIn("q('saveSdConfig').hidden=!info.can_save_sd_config;", js)
        self.assertIn("request('/api/app/save-sd-config',{project:q('projectSelect').value})", js)

    def test_save_writes_the_file_where_the_dialog_says(self):
        target = Path(self.folder.name) / 'card' / 'DAQCONFIG.TXT'
        target.parent.mkdir()
        self.server.file_saver = mock.Mock(return_value=str(target))
        self.assertTrue(self.call('/api/app/info')[1]['can_save_sd_config'])
        status, body = self.call('/api/app/save-sd-config', {'project': 'microgravity'})
        self.assertEqual(status, 200, body)
        self.server.file_saver.assert_called_once_with('DAQCONFIG.TXT')
        self.assertTrue(body['saved'])
        self.assertIn('root of the Teensy microSD card', body['message'])
        self.assertEqual(dc.parse(target.read_bytes(), 'default')['problem_count'], 0)
        self.server.file_saver = mock.Mock(return_value=None)               # Cancel
        self.assertEqual(self.call('/api/app/save-sd-config', {'project': 'microgravity'}), (200, {'saved': False}))
        other = Path(self.folder.name) / 'card' / 'layout.txt'
        self.server.file_saver = mock.Mock(return_value=str(other))
        self.assertIn('rename it', self.call('/api/app/save-sd-config', {'project': 'microgravity'})[1]['message'])
        self.server.file_saver = mock.Mock(return_value=str(target))
        status, body = self.call('/api/app/save-sd-config', {'project': 'bench'})
        self.assertEqual(status, 400)
        self.server.file_saver.assert_not_called()                          # refused before any dialog

    def test_the_desktop_window_hands_the_server_a_save_dialog(self):
        app = importlib.import_module('tools.app.orbital_daq_app')
        fake = mock.Mock()
        window = fake.create_window.return_value
        server = mock.Mock(file_saver=None)
        with mock.patch.dict(sys.modules, {'webview': fake}), \
             mock.patch.object(app, 'webview2_available', return_value=True), \
             mock.patch.object(app, 'screen_size', return_value=None):
            self.assertTrue(app.open_webview_window('http://127.0.0.1:8767/', server))
            saver = server.file_saver
            window.create_file_dialog.return_value = ('E:\\DAQCONFIG.TXT',)
            self.assertEqual(saver('DAQCONFIG.TXT'), 'E:\\DAQCONFIG.TXT')
            args, kwargs = window.create_file_dialog.call_args
            self.assertEqual((args[0], kwargs['save_filename']), (fake.FileDialog.SAVE, 'DAQCONFIG.TXT'))
            window.create_file_dialog.return_value = None
            self.assertIsNone(saver('DAQCONFIG.TXT'))
        server_text = (ROOT / 'portable_server.py').read_text(encoding='utf-8')
        self.assertNotIn('create_file_dialog', server_text)
        source = (ROOT / 'tools' / 'app' / 'orbital_daq_app.py').read_text(encoding='utf-8')
        self.assertIn('server.file_saver = make_file_saver(window)', source)
        self.assertIn('server.file_saver = None', source)


class SensorMapRenderingTests(unittest.TestCase):
    """web/connections.js sensorMapModel(): the rows and sentences the Connect tab shows."""

    def model_source(self):
        js = (ROOT / 'web' / 'connections.js').read_text(encoding='utf-8')
        start = js.index(' const ROLE_LABELS=')
        return js[start:js.index(' window.connectionSensorMapModel')]

    def test_sensor_map_model(self):
        src = self.model_source()
        for text in ('Layout from DAQCONFIG.TXT on the microSD card.', 'Built-in default layout: ',
                     'Config parser self-test: ', 'Nothing answered on any I2C bus.',
                     'does not report a sensor map (logger firmware before 0.3.0'):
            self.assertIn(text, src)
        js = (ROOT / 'web' / 'connections.js').read_text(encoding='utf-8')
        self.assertIn('renderSensorMap(s);', js)
        html = (ROOT / 'web' / 'connections.html').read_text(encoding='utf-8')
        for ident in ('sensorConfigSource', 'sensorProblems', 'sensorRows', 'sensorDetected', 'saveSdConfig'):
            self.assertIn(f'id="{ident}"', html)
        node = shutil.which('node')
        if not node:      # the source checks above still ran; the behaviour check needs Node.js
            return
        from orbital_v2_stream import V2Stream
        manifest = dp.manifest_v2(V2Stream(sensor_example=True).hello_packet(), 'microgravity')
        old = dp.manifest_v2(V2Stream().hello_packet(), 'microgravity')
        old['sensor_config'] = None
        script = src + '\nconst out=[' + ','.join(
            f'sensorMapModel({json.dumps(s)})' for s in ({'state': 'STREAMING', 'manifest': manifest},
                                                         {'state': 'STREAMING', 'manifest': old},
                                                         {'state': 'DISCONNECTED', 'manifest': None})) + '];\n' \
            'process.stdout.write(JSON.stringify(out));'
        done = subprocess.run([node, '-e', script], capture_output=True, text=True, timeout=60)
        self.assertEqual(done.returncode, 0, done.stderr)
        example, before, closed = json.loads(done.stdout)
        self.assertTrue(example['source'].startswith('Built-in default layout: DAQCONFIG.TXT has problems'))
        self.assertIn('64.1%', example['source'])
        self.assertTrue(example['warn'])
        self.assertEqual(example['problems'], ['line 5: 640 Hz is not allowed for NAU7802 (allowed: 10, 20, 40, 80, 320)'])
        rows = {r['role']: r for r in example['rows']}
        self.assertEqual((rows['frame_imu']['status'], rows['frame_imu']['ok'], rows['frame_imu']['address']),
                         ('FOUND', True, '0x6A'))
        self.assertEqual((rows['drill_imu']['status'], rows['drill_imu']['ok'], rows['drill_imu']['address']),
                         ('ABSENT', False, 'not found'))
        self.assertEqual(rows['drill_imu']['bus'], 'wire1 (Wire1, SDA 17 / SCL 16)')
        self.assertIn('wire2 0x6A ISM330DHCX', example['detected'])
        self.assertIn('does not report a sensor map', before['source'])
        self.assertEqual(closed['rows'], [])


if __name__ == '__main__':
    unittest.main()
