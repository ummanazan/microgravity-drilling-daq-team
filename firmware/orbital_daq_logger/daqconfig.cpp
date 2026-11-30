// daqconfig.cpp: DAQCONFIG.TXT parser and checks, built-in defaults, bus-load estimate and sensor
// matching (daqconfig.h). Mirrors tools/daqconfig/model.py function by function; when you change
// one, change the other and the vectors (tests/test_daqconfig.py compares the tables and the
// generated daqconfig_vectors.h).
#include <stdio.h>
#include <string.h>

#include "daqconfig.h"
#include "daqconfig_vectors.h"

namespace dcfg {

Result g_active;
SelfTestResult g_selftest = {0, 0, nullptr};
char g_fileText[kMaxFileBytes + 1];
uint32_t g_fileLen = 0;
bool g_fileTruncated = false;

namespace {

// ---------------------------------------------------------------------------
// Tables (same text and order as model.py; tests/test_daqconfig.py checks them)
const char *const kBusNames[kBusCodes] = {"wire0", "wire1", "wire2", "spi", "none"};
const char *const kHeaderBusNames[kBusCodes] = {"Wire", "Wire1", "Wire2", "SPI", "none"};
const char *const kRoleNames[kRoleCount] = {"frame_imu", "drill_imu", "axial_adc", "torque_adc", "power"};
const char *const kRoleLabels[kRoleCount] = {"frame IMU", "drill IMU", "axial ADC", "torque ADC", "power sensor"};
const uint8_t kRolePart[kRoleCount] = {kPartIsm330dhcx, kPartIsm330dhcx, kPartNau7802, kPartNau7802, kPartAcs37800};
const char *const kPartNames[3] = {"ISM330DHCX", "NAU7802", "ACS37800"};
const char *const kPartAddressText[3] = {"0x6A or 0x6B", "0x2A", "0x60 to 0x6F"};
const char *const kPartRateText[3] = {"104, 208, 416, 833, or 1666 on spi", "10, 20, 40, 80, 320", "50"};
// Allowed rates (0 ends a list). ISM330DHCX: DS13012 Table 43 (accelerometer) and Table 46 (gyroscope)
// ODR codes; NAU7802: CTRL2 CRS (11.3).
const uint16_t kIsmRates[] = {104, 208, 416, 833, 1666, 0};
const uint16_t kNauRates[] = {10, 20, 40, 80, 320, 0};
const uint16_t kAcsRates[] = {50, 0};
const uint16_t *const kPartRates[3] = {kIsmRates, kNauRates, kAcsRates};
constexpr uint16_t kSpiOnlyRate = 1666;
// The rate used when a line gives none: the role's usual I2C rate, or 1666 Hz on spi.
const uint16_t kRoleDefaultRate[kRoleCount] = {cfg::kFrameHz, 833, cfg::kAdcHz, cfg::kAdcHz, cfg::kPowerHz};
constexpr uint16_t kSpiDefaultRate = 1666;

const char *const kProblemTemplates[kProblemCodeCount] = {
    "file is larger than %u bytes",
    "line is longer than %u characters",
    "unexpected character (use plain ASCII text)",
    "expected key = value",
    "missing key before =",
    "missing value after =",
    "unknown key '%s'",
    "version must be 1",
    "%s given twice (first on line %u)",
    "too many items (use bus, address, rate)",
    "empty item in the value",
    "unknown bus '%s' (use wire0, wire1, wire2 or none)",
    "none takes no address or rate",
    "only drill_imu can use spi",
    "spi needs the drill_spi build",
    "cannot read '%s' (an address is hex like 0x6A, a rate is a number)",
    "spi takes no address",
    "two addresses given",
    "the address must come before the rate",
    "%s address must be %s",
    "two rates given",
    "%u Hz is not allowed for %s (allowed: %s)",
    "1666 Hz needs spi (I2C is too slow for it)",
    "version = 1 is missing",
    "%s is missing (write %s = none to switch it off)",
    "%s clashes with %s on %s at 0x%02X",
    "%s would be %u.%u%% busy (limit 70%%)",
};

const char *const kReasonNames[kReasonCount] = {"NONE", "NO_CARD", "NO_FILE", "READ_ERROR", "INVALID", "OVERLOAD",
                                                "SELFTEST_FAILED", "SYNTH_NO_FILE", "SYNTH_CHECKED"};
const char *const kReasonText[kReasonCount] = {
    "",
    "no readable microSD card, built-in defaults used",
    "no DAQCONFIG.TXT on the card, built-in defaults used",
    "DAQCONFIG.TXT could not be read, built-in defaults used",
    "DAQCONFIG.TXT has problems (listed), built-in defaults used",
    "DAQCONFIG.TXT refused: a bus would be over 70% busy, built-in defaults used",
    "the config parser failed its boot self-test, built-in defaults used",
    "SYNTH build: data is generated with the built-in layout",
    "SYNTH build: DAQCONFIG.TXT was checked but not applied; data is generated with the built-in layout",
};

const char *const kKindNames[5] = {"ISM330DHCX", "LSM6DSO-family IMU, unsupported", "NAU7802",
                                   "assumed ACS37800 (no ID register)", "unknown device"};
const char *const kMatchStatusNames[5] = {"FOUND", "ABSENT", "WRONG_ID", "DISABLED", "SPI"};
const char *const kMatchTemplates[6] = {
    "%s found on %s at 0x%02X",
    "%s expected on %s at %s; %s found on %s",
    "%s expected on %s at %s; no %s found on any bus",
    "%s expected on %s at %s; found %s at 0x%02X instead",
    "%s switched off (none)",
    "%s on spi (CS pin 10)",
};
constexpr uint8_t kMaxElsewhere = 4;
// A part the scan FOUND whose setup then failed (firmware 0.3.1): the setup's reason is appended to the
// FOUND note, so a "found" note never comes with ABSENT. Order of enum SetupFailure.
const char *const kSetupStatusNames[3] = {"SETUP_FAILED", "WRONG_ID", "CONFIG_MISMATCH"};
const char *const kSetupTemplates[3] = {
    "%s; setup failed: no answer reading %s (0x%02X)",
    "%s; setup failed: %s (0x%02X) read 0x%02X, expected 0x%02X",
    "%s; setup failed: %s (0x%02X) read back 0x%02X, expected 0x%02X",
};

// Built-in layouts, role by role {bus, address, rate, line}: firmware 0.2.0's fixed mapping.
const RoleConfig kDefaultLayout[kRoleCount] = {
    {kWire0, 0, cfg::kFrameHz, 0}, {kWire1, 0, 833, 0}, {kWire1, 0, cfg::kAdcHz, 0},
    {kWire2, 0, cfg::kAdcHz, 0}, {kWire0, 0, cfg::kPowerHz, 0}};
const RoleConfig kSpiLayout[kRoleCount] = {   // drill_spi build, and the SYNTH build (as in Stage A)
    {kWire0, 0, cfg::kFrameHz, 0}, {kSpi, 0, 1666, 0}, {kWire1, 0, cfg::kAdcHz, 0},
    {kWire2, 0, cfg::kAdcHz, 0}, {kWire0, 0, cfg::kPowerHz, 0}};

// ---------------------------------------------------------------------------
// Small helpers

bool isSpace(char c) { return c == ' ' || c == '\t'; }
bool isHex(char c) { return (c >= '0' && c <= '9') || (c >= 'a' && c <= 'f'); }
bool isDigit(char c) { return c >= '0' && c <= '9'; }
uint8_t hexValue(char c) { return static_cast<uint8_t>(isDigit(c) ? c - '0' : c - 'a' + 10); }

// A piece of a line: [p, p + n).
struct Span {
  const char *p;
  uint32_t n;
};

Span trim(Span s) {
  while (s.n && isSpace(s.p[0])) {
    s.p++;
    s.n--;
  }
  while (s.n && isSpace(s.p[s.n - 1])) s.n--;
  return s;
}

bool equals(Span s, const char *word) { return strlen(word) == s.n && memcmp(s.p, word, s.n) == 0; }

// The word quoted back in a message, cut to kMaxTokenChars.
void token(Span s, char out[kMaxTokenChars + 1]) {
  const uint32_t n = s.n < kMaxTokenChars ? s.n : kMaxTokenChars;
  memcpy(out, s.p, n);
  out[n] = 0;
}

// Adds one problem: counted always, its text kept for the first kMaxProblems (model.py _Problems.add).
template <typename... Args>
void add(Result &r, uint16_t line, uint8_t code, Args... args) {
  if (r.problemCount < 255) r.problemCount++;
  if (r.problemStored >= kMaxProblems) return;
  Problem &p = r.problems[r.problemStored++];
  p.line = line;
  p.code = code;
  snprintf(p.text, sizeof(p.text), kProblemTemplates[code], args...);
}

void addPlain(Result &r, uint16_t line, uint8_t code) {   // a template without conversions
  if (r.problemCount < 255) r.problemCount++;
  if (r.problemStored >= kMaxProblems) return;
  Problem &p = r.problems[r.problemStored++];
  p.line = line;
  p.code = code;
  strncpy(p.text, kProblemTemplates[code], sizeof(p.text) - 1);
  p.text[sizeof(p.text) - 1] = 0;
}

bool rateAllowed(uint8_t part, uint32_t hz) {
  for (const uint16_t *r = kPartRates[part]; *r; ++r) {
    if (*r == hz) return true;
  }
  return false;
}

bool addressAllowed(uint8_t part, uint8_t a) {
  if (part == kPartIsm330dhcx) return a == 0x6A || a == 0x6B;
  if (part == kPartNau7802) return a == 0x2A;
  return a >= 0x60 && a <= 0x6F;
}

// The usual addresses when the file gives none (model.py AUTO_ADDRESSES).
bool autoAddress(uint8_t part, uint8_t a) {
  if (part == kPartIsm330dhcx) return a == 0x6A || a == 0x6B;
  if (part == kPartNau7802) return a == 0x2A;
  return a >= 0x60 && a <= 0x6F && a != 0x6A && a != 0x6B;   // skip the IMU addresses
}

// May this role answer at address a? (model.py _candidates)
bool candidate(uint8_t role, uint8_t configured, uint8_t a) {
  return configured ? a == configured : autoAddress(kRolePart[role], a);
}

uint64_t transactionNs(uint32_t dataBytes) {   // conservative: 2.6 us per bit, 5 us per transaction
  return static_cast<uint64_t>(30 + 9 * dataBytes) * 2600ULL + 5000ULL;
}

uint32_t ismOdrDivider(uint16_t hz) {   // real ODR = 6667 Hz / divider (DS13012 Table 139)
  switch (hz) {
    case 104: return 64;
    case 208: return 32;
    case 416: return 16;
    case 833: return 8;
    default: return 4;   // 1666
  }
}

// ---------------------------------------------------------------------------
// One sensor line's value (model.py _parse_role). Returns true and fills rc, or adds one problem.
bool parseRole(Result &r, uint16_t line, uint8_t role, Span value, bool spiOk, RoleConfig &rc) {
  const uint8_t part = kRolePart[role];
  Span items[3];
  uint32_t count = 1;
  for (uint32_t i = 0; i < value.n; ++i) {
    if (value.p[i] == ',') count++;
  }
  if (count > 3) {
    addPlain(r, line, kTooManyItems);
    return false;
  }
  uint32_t start = 0, k = 0;
  for (uint32_t i = 0; i <= value.n; ++i) {
    if (i == value.n || value.p[i] == ',') {
      items[k++] = trim(Span{value.p + start, i - start});
      start = i + 1;
    }
  }
  for (uint32_t i = 0; i < count; ++i) {
    if (items[i].n == 0) {
      addPlain(r, line, kEmptyItem);
      return false;
    }
  }
  char tok[kMaxTokenChars + 1];
  uint8_t bus = kBusCodes;
  for (uint8_t b = 0; b < kBusCodes; ++b) {
    if (equals(items[0], kBusNames[b])) bus = b;
  }
  if (bus == kBusCodes) {
    token(items[0], tok);
    add(r, line, kBadBus, tok);
    return false;
  }
  if (bus == kNone) {
    if (count > 1) {
      addPlain(r, line, kNoneExtra);
      return false;
    }
    rc = RoleConfig{kNone, 0, 0, line};
    return true;
  }
  if (bus == kSpi) {
    if (role != kDrillImu) {
      addPlain(r, line, kSpiRole);
      return false;
    }
    if (!spiOk) {
      addPlain(r, line, kSpiBuild);
      return false;
    }
  }
  uint8_t address = 0;
  uint32_t rate = 0;
  for (uint32_t i = 1; i < count; ++i) {
    const Span it = items[i];
    if (it.n >= 2 && it.p[0] == '0' && it.p[1] == 'x') {
      const uint32_t nd = it.n - 2;
      bool hex = nd >= 1 && nd <= 2;
      for (uint32_t d = 0; hex && d < nd; ++d) hex = isHex(it.p[2 + d]);
      if (!hex) {
        token(it, tok);
        add(r, line, kBadItem, tok);
        return false;
      }
      if (bus == kSpi) {
        addPlain(r, line, kSpiAddress);
        return false;
      }
      if (address) {
        addPlain(r, line, kTwoAddresses);
        return false;
      }
      if (rate) {
        addPlain(r, line, kAddressAfterRate);
        return false;
      }
      uint8_t v = 0;
      for (uint32_t d = 0; d < nd; ++d) v = static_cast<uint8_t>(v * 16 + hexValue(it.p[2 + d]));
      if (!addressAllowed(part, v)) {
        add(r, line, kBadAddress, kPartNames[part], kPartAddressText[part]);
        return false;
      }
      address = v;
    } else {
      bool digits = it.n <= 5;
      for (uint32_t d = 0; digits && d < it.n; ++d) digits = isDigit(it.p[d]);
      if (!digits) {
        token(it, tok);
        add(r, line, kBadItem, tok);
        return false;
      }
      if (rate) {
        addPlain(r, line, kTwoRates);
        return false;
      }
      uint32_t v = 0;
      for (uint32_t d = 0; d < it.n; ++d) v = v * 10 + static_cast<uint32_t>(it.p[d] - '0');
      if (!rateAllowed(part, v)) {
        add(r, line, kBadRate, static_cast<unsigned>(v), kPartNames[part], kPartRateText[part]);
        return false;
      }
      if (v == kSpiOnlyRate && bus != kSpi) {
        addPlain(r, line, kRateNeedsSpi);
        return false;
      }
      rate = v;
    }
  }
  if (rate == 0) rate = bus == kSpi ? kSpiDefaultRate : kRoleDefaultRate[role];
  rc = RoleConfig{bus, address, static_cast<uint16_t>(rate), line};
  return true;
}

void clearResult(Result &r) {
  memset(&r, 0, sizeof(r));
}

}  // namespace

// ---------------------------------------------------------------------------
// Names and tables

uint8_t thisBuild() {
  if (cfg::kSynthetic) return kBuildSynth;
  return cfg::kDrillOnSpi ? kBuildDrillSpi : kBuildDefault;
}
uint8_t rolePart(uint8_t role) { return kRolePart[role]; }
const char *roleName(uint8_t role) { return role < kRoleCount ? kRoleNames[role] : "?"; }
const char *roleLabel(uint8_t role) { return role < kRoleCount ? kRoleLabels[role] : "?"; }
const char *busName(uint8_t bus) { return bus < kBusCodes ? kBusNames[bus] : "?"; }
const char *headerBusName(uint8_t bus) { return bus < kBusCodes ? kHeaderBusNames[bus] : "?"; }
const char *partName(uint8_t part) { return part < 3 ? kPartNames[part] : "?"; }
const char *kindName(uint8_t kind) { return kind < 5 ? kKindNames[kind] : "?"; }
const char *matchStatusName(uint8_t status) { return status < 5 ? kMatchStatusNames[status] : "?"; }
const char *reasonText(uint8_t reason) { return reason < kReasonCount ? kReasonText[reason] : "?"; }
const char *reasonName(uint8_t reason) { return reason < kReasonCount ? kReasonNames[reason] : "?"; }

void defaults(uint8_t build, RoleConfig out[kRoleCount]) {
  const RoleConfig *src = build == kBuildDefault ? kDefaultLayout : kSpiLayout;
  for (uint8_t i = 0; i < kRoleCount; ++i) out[i] = src[i];
}

// Estimated bus time per second of every role on `bus` (model.py bus_load_ns, conservative figures).
uint64_t busLoadNs(const RoleConfig roles[kRoleCount], uint8_t bus) {
  const uint64_t pollsNumerator = 1000000ULL / cfg::kPollTickUs;   // polls per second = this / ticks
  const uint64_t tPoll = transactionNs(1);
  uint64_t total = 0;
  for (uint8_t r = 0; r < kRoleCount; ++r) {
    if (roles[r].bus != bus) continue;
    const uint16_t hz = roles[r].rateHz;
    if (kRolePart[r] == kPartIsm330dhcx) {
      total += pollsNumerator * tPoll / pollTicks(hz);
      total += 6667ULL * transactionNs(12) / ismOdrDivider(hz);
    } else if (kRolePart[r] == kPartNau7802) {
      total += pollsNumerator * tPoll / pollTicks(hz);
      total += static_cast<uint64_t>(hz) * transactionNs(3);
    } else {
      total += static_cast<uint64_t>(hz) * 2ULL * transactionNs(4);
    }
  }
  return total;
}

uint16_t loadTenths(uint64_t ns) { return static_cast<uint16_t>((ns + 500000ULL) / 1000000ULL); }

// ---------------------------------------------------------------------------
// Parsing (model.py parse). One problem at most per line; the rest of that line is skipped.
void parse(const char *text, uint32_t len, uint8_t build, Result &r) {
  clearResult(r);
  const bool spiOk = build != kBuildDefault;
  if (len > kMaxFileBytes) {
    add(r, 0, kFileTooBig, static_cast<unsigned>(kMaxFileBytes));
    return;
  }
  uint16_t versionLine = 0;
  uint16_t roleLine[kRoleCount] = {0, 0, 0, 0, 0};
  bool parsed[kRoleCount] = {false, false, false, false, false};
  uint16_t number = 0;
  uint32_t start = 0;
  for (uint32_t i = 0; i <= len; ++i) {
    if (i < len && text[i] != '\n') continue;
    // One line: text[start .. i)
    number++;
    Span raw{text + start, i - start};
    start = i + 1;
    if (raw.n && raw.p[raw.n - 1] == '\r') raw.n--;
    if (raw.n > kMaxLineChars) {
      add(r, number, kLineTooLong, static_cast<unsigned>(kMaxLineChars));
      continue;
    }
    Span body = raw;                                   // '#' starts a comment
    for (uint32_t k = 0; k < raw.n; ++k) {
      if (raw.p[k] == '#') {
        body.n = k;
        break;
      }
    }
    bool plain = true;
    for (uint32_t k = 0; k < body.n; ++k) {
      const unsigned char c = static_cast<unsigned char>(body.p[k]);
      if (!((c >= 0x20 && c <= 0x7E) || c == 0x09)) plain = false;
    }
    if (!plain) {
      addPlain(r, number, kBadChar);
      continue;
    }
    body = trim(body);
    if (body.n == 0) continue;                         // blank or comment-only line
    char lower[kMaxLineChars + 1];
    for (uint32_t k = 0; k < body.n; ++k) {
      const char c = body.p[k];
      lower[k] = (c >= 'A' && c <= 'Z') ? static_cast<char>(c - 'A' + 'a') : c;
    }
    lower[body.n] = 0;
    const char *eq = static_cast<const char *>(memchr(lower, '=', body.n));
    if (!eq) {
      addPlain(r, number, kNoEquals);
      continue;
    }
    const uint32_t eqAt = static_cast<uint32_t>(eq - lower);
    const Span key = trim(Span{lower, eqAt});
    const Span value = trim(Span{lower + eqAt + 1, body.n - eqAt - 1});
    if (key.n == 0) {
      addPlain(r, number, kNoKey);
      continue;
    }
    if (value.n == 0) {
      addPlain(r, number, kNoValue);
      continue;
    }
    if (equals(key, "version")) {
      if (versionLine) {
        add(r, number, kDuplicate, "version", static_cast<unsigned>(versionLine));
        continue;
      }
      versionLine = number;
      if (!equals(value, "1")) addPlain(r, number, kBadVersion);
      continue;
    }
    uint8_t role = kRoleCount;
    for (uint8_t k = 0; k < kRoleCount; ++k) {
      if (equals(key, kRoleNames[k])) role = k;
    }
    if (role == kRoleCount) {
      char tok[kMaxTokenChars + 1];
      token(key, tok);
      add(r, number, kUnknownKey, tok);
      continue;
    }
    if (roleLine[role]) {
      add(r, number, kDuplicate, kRoleNames[role], static_cast<unsigned>(roleLine[role]));
      continue;
    }
    roleLine[role] = number;
    parsed[role] = parseRole(r, number, role, value, spiOk, r.role[role]);
  }
  if (!versionLine) addPlain(r, 0, kMissingVersion);
  for (uint8_t k = 0; k < kRoleCount; ++k) {
    if (!roleLine[k]) add(r, 0, kMissingRole, kRoleNames[k], kRoleNames[k]);
  }
  // Two roles on one I2C bus must not be able to answer at the same address (smallest one reported).
  for (uint8_t j = 0; j < kRoleCount; ++j) {
    for (uint8_t i = 0; i < j; ++i) {
      const RoleConfig &a = r.role[i];
      const RoleConfig &b = r.role[j];
      if (!parsed[i] || !parsed[j] || a.bus != b.bus || a.bus > kWire2) continue;
      for (uint8_t addr = 0x08; addr <= 0x77; ++addr) {
        if (candidate(i, a.address, addr) && candidate(j, b.address, addr)) {
          add(r, roleLine[j], kClash, kRoleNames[j], kRoleNames[i], kBusNames[a.bus], static_cast<unsigned>(addr));
          break;
        }
      }
    }
  }
  // The bus-load check runs only on a file that is otherwise correct.
  if (r.problemCount == 0) {
    for (uint8_t bus = kWire0; bus <= kWire2; ++bus) {
      const uint64_t ns = busLoadNs(r.role, bus);
      if (ns > kLoadLimitNs) {
        const unsigned tenths = loadTenths(ns);
        add(r, 0, kBusLoad, kBusNames[bus], tenths / 10, tenths % 10);
        r.overload = true;
      }
    }
  }
}

// model.py evaluate()
void evaluate(uint8_t fileState, const char *text, uint32_t len, uint8_t build, bool selftestOk, Result &r) {
  clearResult(r);
  bool present = false;
  if (fileState == kPresent) {
    parse(text, len, build, r);   // fills problems; r.role holds the file layout if it is clean
    present = true;
  }
  const bool clean = present && r.problemCount == 0;
  if (build == kBuildSynth) {
    r.reason = present ? kReasonSynthChecked : kReasonSynthNoFile;
  } else if (!selftestOk) {
    r.reason = kReasonSelftestFailed;
  } else if (!present) {
    r.reason = fileState == kNoCard ? kReasonNoCard : (fileState == kNoFile ? kReasonNoFile : kReasonReadError);
  } else if (clean) {
    r.fromFile = true;
    r.reason = kReasonNone;
  } else {
    r.reason = r.overload ? kReasonOverload : kReasonInvalid;
  }
  if (!r.fromFile) defaults(build, r.role);
  for (uint8_t bus = kWire0; bus <= kWire2; ++bus) r.loadTenths[bus] = loadTenths(busLoadNs(r.role, bus));
}

// ---------------------------------------------------------------------------
// Scan identification and matching (model.py classify, match_role)

uint8_t classify(uint8_t address, bool idOk, uint8_t id) {
  if (address == 0x6A || address == 0x6B) {
    if (idOk && id == 0x6B) return kKindIsm330dhcx;   // DS13012 Table 40 WHO_AM_I
    if (idOk && id == 0x6C) return kKindLsm6dso;      // LSM6DSO family: not supported
    return kKindUnknown;
  }
  if (address == 0x2A) return idOk && (id & 0x0F) == 0x0F ? kKindNau7802 : kKindUnknown;   // 11.15.3
  if (address >= 0x60 && address <= 0x6F) return kKindAcs37800;   // no identity register: assumed
  return kKindUnknown;
}

void matchRole(uint8_t role, const RoleConfig &rc, const ScanEntry *entries, uint8_t count, MatchResult &m) {
  m.status = kMatchAbsent;
  m.address = 0;
  m.note[0] = 0;
  const char *label = kRoleLabels[role];
  const uint8_t part = kRolePart[role];
  if (rc.bus == kNone) {
    m.status = kMatchDisabled;
    snprintf(m.note, sizeof(m.note), kMatchTemplates[4], label);
    return;
  }
  if (rc.bus == kSpi) {
    m.status = kMatchSpi;
    snprintf(m.note, sizeof(m.note), kMatchTemplates[5], label);
    return;
  }
  // The kinds that count as this role's part (model.py _wanted_kinds).
  auto wanted = [&](uint8_t kind) {
    if (part == kPartIsm330dhcx) return kind == kKindIsm330dhcx;
    if (part == kPartNau7802) return kind == kKindNau7802;
    return kind == kKindAcs37800 || (rc.address != 0 && kind == kKindUnknown);
  };
  auto kindAt = [&](uint8_t a) -> int {
    for (uint8_t i = 0; i < count; ++i) {
      if (entries[i].bus == rc.bus && entries[i].address == a) return entries[i].kind;
    }
    return -1;
  };
  // Candidate addresses in order: the one configured, else the part's usual ones, lowest first.
  for (uint8_t a = 0x08; a <= 0x77; ++a) {
    if (!candidate(role, rc.address, a)) continue;
    const int k = kindAt(a);
    if (k >= 0 && wanted(static_cast<uint8_t>(k))) {
      m.status = kMatchFound;
      m.address = a;
      snprintf(m.note, sizeof(m.note), kMatchTemplates[0], label, kBusNames[rc.bus], static_cast<unsigned>(a));
      return;
    }
  }
  char expect[16];
  if (rc.address) snprintf(expect, sizeof(expect), "0x%02X", static_cast<unsigned>(rc.address));
  else snprintf(expect, sizeof(expect), "%s", kPartAddressText[part]);
  for (uint8_t a = 0x08; a <= 0x77; ++a) {
    if (!candidate(role, rc.address, a)) continue;
    const int k = kindAt(a);
    if (k >= 0) {
      m.status = kMatchWrongId;
      m.address = a;
      snprintf(m.note, sizeof(m.note), kMatchTemplates[3], label, kBusNames[rc.bus], expect,
               kKindNames[k], static_cast<unsigned>(a));
      return;
    }
  }
  // Where this part type was found instead (the scan kind numbers of the three parts: 0, 2, 3).
  const uint8_t listKind = part == kPartIsm330dhcx ? kKindIsm330dhcx : (part == kPartNau7802 ? kKindNau7802 : kKindAcs37800);
  char places[64];
  places[0] = 0;
  uint8_t listed = 0;
  for (uint8_t i = 0; i < count && listed < kMaxElsewhere; ++i) {
    if (entries[i].kind != listKind) continue;
    const size_t used = strlen(places);
    snprintf(places + used, sizeof(places) - used, "%s%s 0x%02X", listed ? ", " : "", kBusNames[entries[i].bus],
             static_cast<unsigned>(entries[i].address));
    listed++;
  }
  m.status = kMatchAbsent;
  if (listed) {
    snprintf(m.note, sizeof(m.note), kMatchTemplates[1], label, kBusNames[rc.bus], expect, kPartNames[part], places);
  } else {
    snprintf(m.note, sizeof(m.note), kMatchTemplates[2], label, kBusNames[rc.bus], expect, kPartNames[part]);
  }
}

// model.py setup_note()
void setupNote(char *note, uint8_t failure, const char *reg, uint8_t regAddress, uint8_t got, uint8_t expected) {
  if (failure > kSetupNotKept) failure = kSetupNoAnswer;
  char found[kNoteMax];
  snprintf(found, sizeof(found), "%s", note);
  // Format into a buffer with room for the longest reason, then cut to kNoteMax - 1 characters, the
  // same cut model.py setup_note() makes (and no snprintf truncation for the compiler to warn about).
  char full[kNoteMax + 96];
  if (failure == kSetupNoAnswer) {
    snprintf(full, sizeof(full), kSetupTemplates[failure], found, reg, static_cast<unsigned>(regAddress));
  } else {
    snprintf(full, sizeof(full), kSetupTemplates[failure], found, reg, static_cast<unsigned>(regAddress),
             static_cast<unsigned>(got), static_cast<unsigned>(expected));
  }
  const size_t n = strnlen(full, kNoteMax - 1);
  memcpy(note, full, n);
  note[n] = 0;
}

const char *setupStatusName(uint8_t failure) { return kSetupStatusNames[failure > kSetupNotKept ? 0 : failure]; }

// ---------------------------------------------------------------------------
// Boot self-test: the shared vectors (tools/daqconfig/vectors.json) through this C code.
SelfTestResult selfTest() {
  SelfTestResult out = {0, 0, nullptr};
  auto check = [&](bool ok, const char *name) {
    out.checks++;
    if (!ok) {
      out.failed++;
      if (!out.firstFailed) out.firstFailed = name;
    }
  };
  static Result r;   // about 1 kB: static, not on the stack
  for (uint32_t v = 0; v < dcfgvec::kEvalCount; ++v) {
    const dcfgvec::EvalVector &e = dcfgvec::kEval[v];
    evaluate(e.fileState, e.text, e.textLen, e.build, true, r);
    bool ok = r.fromFile == e.fromFile && r.reason == e.reason && r.problemCount == e.problemCount &&
              r.problemStored == e.problemStored;
    for (uint8_t i = 0; ok && i < e.problemStored; ++i) {
      ok = r.problems[i].line == e.problems[i].line && r.problems[i].code == e.problems[i].code &&
           strcmp(r.problems[i].text, e.problems[i].text) == 0;
    }
    for (uint8_t i = 0; ok && i < kRoleCount; ++i) {
      ok = r.role[i].bus == e.roles[i][0] && r.role[i].address == e.roles[i][1] && r.role[i].rateHz == e.roles[i][2];
    }
    check(ok, e.name);
  }
  for (uint32_t v = 0; v < dcfgvec::kMatchCount; ++v) {
    const dcfgvec::MatchVector &e = dcfgvec::kMatch[v];
    MatchResult m;
    const RoleConfig rc{e.bus, e.address, e.rateHz, 0};
    matchRole(e.role, rc, e.detected, e.detectedCount, m);
    check(m.status == e.status && m.address == e.foundAddress && strcmp(m.note, e.note) == 0, e.name);
  }
  for (uint32_t v = 0; v < dcfgvec::kClassifyCount; ++v) {
    const dcfgvec::ClassifyVector &e = dcfgvec::kClassify[v];
    check(classify(e.address, e.idOk, e.id) == e.kind, "classify");
  }
  for (uint32_t v = 0; v < dcfgvec::kLoadCount; ++v) {
    const dcfgvec::LoadVector &e = dcfgvec::kLoad[v];
    RoleConfig roles[kRoleCount];
    for (uint8_t i = 0; i < kRoleCount; ++i) {
      roles[i] = RoleConfig{static_cast<uint8_t>(e.roles[i][0]), static_cast<uint8_t>(e.roles[i][1]), e.roles[i][2], 0};
    }
    bool ok = true;
    for (uint8_t bus = kWire0; bus <= kWire2; ++bus) ok = ok && busLoadNs(roles, bus) == e.ns[bus];
    check(ok, e.name);
  }
  for (uint32_t v = 0; v < dcfgvec::kPollCount; ++v) {
    check(pollTicks(dcfgvec::kPoll[v].hz) == dcfgvec::kPoll[v].ticks, "poll_ticks");
  }
  for (uint32_t v = 0; v < dcfgvec::kSetupCount; ++v) {
    const dcfgvec::SetupVector &e = dcfgvec::kSetup[v];
    char note[kNoteMax];
    snprintf(note, sizeof(note), "%s", e.note);
    setupNote(note, e.failure, e.reg, e.regAddress, e.got, e.expected);
    check(strcmp(note, e.expectNote) == 0 && strcmp(setupStatusName(e.failure), e.status) == 0, e.name);
  }
  return out;
}

}  // namespace dcfg
