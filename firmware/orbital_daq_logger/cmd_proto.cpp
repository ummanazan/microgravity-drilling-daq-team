// cmd_proto.cpp: orbital-cmd/2 request parser, CRC-32 and base64 (cmd_proto.h). No hardware access.
// Python twin: tools/daqlink/proto.py (same order of checks, same tables); shared vectors: cmd_vectors.h.
#include <string.h>

#include "cmd_proto.h"
#include "cmd_vectors.h"
#if defined(ORBITAL_MOTOR) && ORBITAL_MOTOR
#include "motor_cmd_vectors.h"
#endif

namespace cmdp {

const char *const kOpNames[kOpCount] = {"sessions", "files", "read", "crc", "put_config", "cancel"};
const char *const kErrorNames[kErrCount] = {
    "none",      "no_crc",    "bad_crc",  "too_long",        "malformed",   "unknown_op",   "bad_arg", "bad_data",
    "busy",      "disabled",  "no_card",  "not_found",       "current_session", "read_failed", "write_failed",
    "stalled"};
const char *const kErrorText[kErrCount] = {
    "",
    "the request has no *xxxxxxxx CRC-32 suffix",
    "the CRC-32 suffix does not match the request (or is not 8 lowercase hex digits)",
    "the request is longer than 3072 bytes",
    "the request is not one flat JSON object of the allowed form with type cmd, an id and an op",
    "this command is not on the Teensy's allowlist; nothing was done",
    "an argument is missing, unknown, of the wrong kind or out of range",
    "the uploaded file does not match its CRC-32",
    "another command is still running; wait for its reply or send cancel",
    "the command parser failed its boot self-test, so no command is accepted until the next boot",
    "no microSD card is mounted",
    "no such session folder or file on the card",
    "this session is being written now and cannot be read",
    "the microSD card refused a read, or the logger restarted the card during the command",
    "writing DAQCONFIG.TXT failed",
    "the PC stopped reading replies, so the command was dropped"};

namespace {

// Arguments besides type, id and op. The order is the order in which they are checked (and ARGS in proto.py).
// chunk and budget (orbital-cmd/2) come last, so every orbital-cmd/1 request is checked exactly as before.
enum Arg : uint8_t { kArgSession, kArgFile, kArgStart, kArgOffset, kArgLength, kArgSize, kArgCrc, kArgData,
                     kArgChunk, kArgBudget, kArgCount };
const char *const kArgNames[kArgCount] = {"session", "file",  "start", "offset", "length",
                                          "size",    "crc",   "data",  "chunk",  "budget"};
constexpr bool kArgIsNumber[kArgCount] = {false, false, true, true, true, true, false, false, true, true};
constexpr uint16_t argBit(uint8_t a) { return static_cast<uint16_t>(1u << a); }
struct OpArgs {
  uint16_t allowed;
  uint16_t required;
};
constexpr uint16_t kReadRequired =
    static_cast<uint16_t>(argBit(kArgSession) | argBit(kArgFile) | argBit(kArgOffset) | argBit(kArgLength));
const OpArgs kOpArgs[kOpCount] = {
    {argBit(kArgStart), 0},                                                                       // sessions
    {static_cast<uint16_t>(argBit(kArgSession) | argBit(kArgStart)), argBit(kArgSession)},        // files
    {static_cast<uint16_t>(kReadRequired | argBit(kArgChunk) | argBit(kArgBudget)), kReadRequired},   // read
    {static_cast<uint16_t>(argBit(kArgSession) | argBit(kArgFile)),
     static_cast<uint16_t>(argBit(kArgSession) | argBit(kArgFile))},                              // crc
    {static_cast<uint16_t>(argBit(kArgSize) | argBit(kArgCrc) | argBit(kArgData)),
     static_cast<uint16_t>(argBit(kArgSize) | argBit(kArgCrc) | argBit(kArgData))},               // put_config
    {0, 0},                                                                                       // cancel
};

uint32_t s_table[256];
bool s_tableReady = false;

void makeTable() {
  for (uint32_t i = 0; i < 256; ++i) {
    uint32_t c = i;
    for (int k = 0; k < 8; ++k) c = (c & 1u) ? 0xEDB88320u ^ (c >> 1) : c >> 1;
    s_table[i] = c;
  }
  s_tableReady = true;
}

struct Field {
  const char *key;
  uint32_t keyLen;
  bool isNumber;
  const char *str;
  uint32_t strLen;
  uint32_t number;
};

bool keyChar(char c) { return (c >= 'a' && c <= 'z') || c == '_'; }
bool strChar(char c) {
  return (c >= 'A' && c <= 'Z') || (c >= 'a' && c <= 'z') || (c >= '0' && c <= '9') || c == '_' || c == '.' ||
         c == '+' || c == '/' || c == '=' || c == '-';
}
bool digit(char c) { return c >= '0' && c <= '9'; }
int lowerHex(char c) {
  if (c >= '0' && c <= '9') return c - '0';
  if (c >= 'a' && c <= 'f') return c - 'a' + 10;
  return -1;
}
bool keyIs(const Field &f, const char *name) { return strlen(name) == f.keyLen && memcmp(f.key, name, f.keyLen) == 0; }
bool strIs(const Field &f, const char *text) {
  return !f.isNumber && strlen(text) == f.strLen && memcmp(f.str, text, f.strLen) == 0;
}

void setBadArg(Request &r, const char *key, uint32_t n) {
  if (n > kMaxKey) n = kMaxKey;
  memcpy(r.badArg, key, n);
  r.badArg[n] = 0;
}
#if defined(ORBITAL_MOTOR) && ORBITAL_MOTOR
void setBadArg(char *dst, const char *key, uint32_t n) {
  if (n > kMaxKey) n = kMaxKey;
  memcpy(dst, key, n);
  dst[n] = 0;
}
#endif

// The strict JSON subset (cmd_proto.h). Returns the number of fields, or -1 when the text is not of that form.
int parseObject(const char *b, uint32_t n, Field *fields) {
  if (n < 2 || b[0] != '{') return -1;
  uint32_t p = 1;
  int count = 0;
  while (true) {
    if (count == static_cast<int>(kMaxFields)) return -1;
    Field f = {nullptr, 0, false, nullptr, 0, 0};
    if (p >= n || b[p] != '"') return -1;
    const uint32_t ks = ++p;
    while (p < n && keyChar(b[p])) ++p;
    f.key = b + ks;
    f.keyLen = p - ks;
    if (f.keyLen == 0 || f.keyLen > kMaxKey || p >= n || b[p] != '"') return -1;
    ++p;
    if (p >= n || b[p] != ':') return -1;
    ++p;
    if (p >= n) return -1;
    if (b[p] == '"') {
      const uint32_t vs = ++p;
      while (p < n && strChar(b[p])) ++p;
      f.str = b + vs;
      f.strLen = p - vs;
      if (f.strLen > kMaxValue || p >= n || b[p] != '"') return -1;
      ++p;
    } else if (digit(b[p])) {
      if (b[p] == '0' && p + 1 < n && digit(b[p + 1])) return -1;   // no leading zeros
      uint64_t v = 0;
      uint32_t digits = 0;
      while (p < n && digit(b[p])) {
        if (++digits > 10) return -1;
        v = v * 10u + static_cast<uint32_t>(b[p] - '0');
        ++p;
      }
      if (v > 0xFFFFFFFFull) return -1;
      f.isNumber = true;
      f.number = static_cast<uint32_t>(v);
    } else {
      return -1;
    }
    for (int i = 0; i < count; ++i) {
      if (fields[i].keyLen == f.keyLen && memcmp(fields[i].key, f.key, f.keyLen) == 0) return -1;   // duplicate key
    }
    fields[count++] = f;
    if (p >= n) return -1;
    if (b[p] == ',') {
      ++p;
      continue;
    }
    if (b[p] == '}' && p + 1 == n) return count;
    return -1;
  }
}

int8_t b64Value(char c) {
  if (c >= 'A' && c <= 'Z') return static_cast<int8_t>(c - 'A');
  if (c >= 'a' && c <= 'z') return static_cast<int8_t>(c - 'a' + 26);
  if (c >= '0' && c <= '9') return static_cast<int8_t>(c - '0' + 52);
  if (c == '+') return 62;
  if (c == '/') return 63;
  return -1;
}

}  // namespace

uint32_t crc32Update(uint32_t crc, const uint8_t *data, uint32_t len) {
  if (!s_tableReady) makeTable();
  uint32_t c = crc ^ 0xFFFFFFFFu;
  for (uint32_t i = 0; i < len; ++i) c = s_table[(c ^ data[i]) & 0xFFu] ^ (c >> 8);
  return c ^ 0xFFFFFFFFu;
}

uint32_t base64Encode(const uint8_t *in, uint32_t n, char *out) {
  static const char kAlphabet[] = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/";
  uint32_t o = 0;
  uint32_t i = 0;
  for (; i + 3 <= n; i += 3) {
    const uint32_t v = (static_cast<uint32_t>(in[i]) << 16) | (static_cast<uint32_t>(in[i + 1]) << 8) | in[i + 2];
    out[o++] = kAlphabet[(v >> 18) & 63];
    out[o++] = kAlphabet[(v >> 12) & 63];
    out[o++] = kAlphabet[(v >> 6) & 63];
    out[o++] = kAlphabet[v & 63];
  }
  if (n - i == 1) {
    const uint32_t v = static_cast<uint32_t>(in[i]) << 16;
    out[o++] = kAlphabet[(v >> 18) & 63];
    out[o++] = kAlphabet[(v >> 12) & 63];
    out[o++] = '=';
    out[o++] = '=';
  } else if (n - i == 2) {
    const uint32_t v = (static_cast<uint32_t>(in[i]) << 16) | (static_cast<uint32_t>(in[i + 1]) << 8);
    out[o++] = kAlphabet[(v >> 18) & 63];
    out[o++] = kAlphabet[(v >> 12) & 63];
    out[o++] = kAlphabet[(v >> 6) & 63];
    out[o++] = '=';
  }
  return o;
}

int32_t base64Decode(const char *in, uint32_t n, uint8_t *out, uint32_t cap) {
  if (n % 4) return -1;
  uint32_t o = 0;
  for (uint32_t i = 0; i < n; i += 4) {
    const bool last = i + 4 == n;
    int8_t v[4];
    uint8_t pad = 0;
    for (int k = 0; k < 4; ++k) {
      const char c = in[i + k];
      if (c == '=' && last && k >= 2) {
        v[k] = 0;
        pad++;
        continue;
      }
      if (pad) return -1;   // a character after '='
      v[k] = b64Value(c);
      if (v[k] < 0) return -1;
    }
    const uint32_t bits = (static_cast<uint32_t>(v[0]) << 18) | (static_cast<uint32_t>(v[1]) << 12) |
                          (static_cast<uint32_t>(v[2]) << 6) | static_cast<uint32_t>(v[3]);
    const uint32_t bytes = 3u - pad;
    if (o + bytes > cap) return -1;
    out[o++] = static_cast<uint8_t>(bits >> 16);
    if (bytes > 1) out[o++] = static_cast<uint8_t>(bits >> 8);
    if (bytes > 2) out[o++] = static_cast<uint8_t>(bits);
  }
  return static_cast<int32_t>(o);
}

bool validSession(const char *s, uint32_t n) {
  if (n != 15 || s[0] != 'S' || s[6] != '_') return false;
  for (uint32_t i = 1; i <= 5; ++i) {
    if (!digit(s[i])) return false;
  }
  for (uint32_t i = 7; i < 15; ++i) {
    if (lowerHex(s[i]) < 0) return false;
  }
  return true;
}

bool validSegment(const char *s, uint32_t n) {
  if (n != 11 || memcmp(s, "SEG", 3) != 0 || memcmp(s + 7, ".odl", 4) != 0) return false;
  for (uint32_t i = 3; i < 7; ++i) {
    if (!digit(s[i])) return false;
  }
  return true;
}

uint8_t parse(const char *line, uint32_t len, Request &r, uint8_t *config) {
  memset(&r, 0, sizeof(r));
  r.op = kOpCount;
  if (len && line[len - 1] == '\r') len--;
  if (len > kMaxLine) return kErrTooLong;
  // 1. CRC suffix: '*' and 8 lowercase hex digits over everything before the '*'.
  if (len < kCrcSuffixChars + 2 || line[len - kCrcSuffixChars] != '*') return kErrNoCrc;
  uint32_t want = 0;
  for (uint32_t i = len - 8; i < len; ++i) {
    const int h = lowerHex(line[i]);
    if (h < 0) return kErrBadCrc;
    want = (want << 4) | static_cast<uint32_t>(h);
  }
  const uint32_t bodyLen = len - kCrcSuffixChars;
  if (crc32Update(0, reinterpret_cast<const uint8_t *>(line), bodyLen) != want) return kErrBadCrc;
  // 2. JSON shape.
  Field fields[kMaxFields];
  const int count = parseObject(line, bodyLen, fields);
  if (count < 0) return kErrMalformed;
  // 3. type, id, op.
  const Field *type = nullptr, *id = nullptr, *op = nullptr;
  for (int i = 0; i < count; ++i) {
    if (keyIs(fields[i], "type")) type = &fields[i];
    else if (keyIs(fields[i], "id")) id = &fields[i];
    else if (keyIs(fields[i], "op")) op = &fields[i];
  }
  if (id && id->isNumber) r.id = id->number;
  if (!type || !strIs(*type, "cmd") || !id || !id->isNumber || id->number == 0 || !op || op->isNumber) {
    return kErrMalformed;
  }
  for (uint8_t k = 0; k < kOpCount; ++k) {
    if (strIs(*op, kOpNames[k])) r.op = k;
  }
  if (r.op == kOpCount) return kErrUnknownOp;
  // 4. Arguments: every other key must be allowed for this op (in request order), then the required
  //    ones must be there, then each must be of its kind and in range (in kArgNames order).
  const OpArgs &rules = kOpArgs[r.op];
  const Field *args[kArgCount] = {nullptr};
  for (int i = 0; i < count; ++i) {
    const Field &f = fields[i];
    if (&f == type || &f == id || &f == op) continue;
    uint8_t a = kArgCount;
    for (uint8_t k = 0; k < kArgCount; ++k) {
      if (keyIs(f, kArgNames[k])) a = k;
    }
    if (a == kArgCount || !(rules.allowed & argBit(a))) {
      setBadArg(r, f.key, f.keyLen);
      return kErrBadArg;
    }
    args[a] = &f;
  }
  for (uint8_t a = 0; a < kArgCount; ++a) {
    if ((rules.required & argBit(a)) && !args[a]) {
      setBadArg(r, kArgNames[a], strlen(kArgNames[a]));
      return kErrBadArg;
    }
  }
  for (uint8_t a = 0; a < kArgCount; ++a) {
    const Field *f = args[a];
    if (!f) continue;
    bool ok = f->isNumber == kArgIsNumber[a];
    if (ok) {
      switch (a) {
        case kArgSession:
          ok = validSession(f->str, f->strLen);
          if (ok) memcpy(r.session, f->str, f->strLen);
          break;
        case kArgFile:
          ok = validSegment(f->str, f->strLen);
          if (ok) memcpy(r.file, f->str, f->strLen);
          break;
        case kArgStart:
          ok = f->number <= kMaxStart;
          r.start = f->number;
          break;
        case kArgOffset:
          r.offset = f->number;
          break;
        case kArgLength:
          ok = f->number >= 1 && f->number <= kMaxRead;
          r.length = f->number;
          break;
        case kArgSize:
          ok = f->number >= 1 && f->number <= kMaxConfigBytes;
          r.size = f->number;
          break;
        case kArgChunk:
          ok = f->number >= kChunkMin && f->number <= kChunkMax && f->number % kChunkStep == 0;
          r.chunk = f->number;
          break;
        case kArgBudget:
          ok = f->number >= kBudgetMinUs && f->number <= kBudgetMaxUs;
          r.budget = f->number;
          break;
        case kArgCrc:
          ok = f->strLen == 8;
          for (uint32_t i = 0; ok && i < 8; ++i) {
            const int h = lowerHex(f->str[i]);
            ok = h >= 0;
            r.crc = (r.crc << 4) | static_cast<uint32_t>(h < 0 ? 0 : h);
          }
          break;
        default:   // kArgData: checked with size below
          break;
      }
    }
    if (!ok) {
      setBadArg(r, kArgNames[a], strlen(kArgNames[a]));
      return kErrBadArg;
    }
  }
  // 5. put_config: the base64 text must be exactly the 4 * ceil(size / 3) characters of `size` bytes.
  if (r.op == kOpPutConfig) {
    const Field *d = args[kArgData];
    const int32_t got = (d->strLen == 4 * ((r.size + 2) / 3)) ? base64Decode(d->str, d->strLen, config, kMaxConfigBytes) : -1;
    if (got != static_cast<int32_t>(r.size)) {
      setBadArg(r, "data", 4);
      return kErrBadArg;
    }
    if (crc32Update(0, config, r.size) != r.crc) return kErrBadData;
  }
  return kErrNone;
}

SelfTestResult selfTest() {
  SelfTestResult out = {0, 0, nullptr};
  auto check = [&](bool ok, const char *name) {
    out.checks++;
    if (!ok) {
      out.failed++;
      if (!out.firstFailed) out.firstFailed = name;
    }
  };
  static uint8_t config[kMaxConfigBytes];
  static Request r;
  // CRC-32 check value of "123456789" (zlib polynomial) and one base64 round trip.
  check(crc32Update(0, reinterpret_cast<const uint8_t *>("123456789"), 9) == 0xCBF43926u, "crc32_check_value");
  {
    const uint8_t raw[5] = {0x00, 0xFF, 0x10, 0x80, 0x7E};
    char text[8];
    uint8_t back[5];
    const uint32_t n = base64Encode(raw, 5, text);
    check(n == 8 && memcmp(text, "AP8QgH4=", 8) == 0 && base64Decode(text, n, back, 5) == 5 && memcmp(back, raw, 5) == 0,
          "base64_round_trip");
  }
  for (uint32_t v = 0; v < cmdvec::kCount; ++v) {
    const cmdvec::Vector &e = cmdvec::kVectors[v];
    const uint8_t err = parse(e.line, e.len, r, config);
    bool ok = err == e.error && r.id == e.id && r.op == e.op && strcmp(r.badArg, e.badArg) == 0;
    if (ok && err == kErrNone) {
      ok = strcmp(r.session, e.session) == 0 && strcmp(r.file, e.file) == 0 && r.start == e.start &&
           r.offset == e.offset && r.length == e.length && r.size == e.size && r.chunk == e.chunk &&
           r.budget == e.budget;
    }
    check(ok, e.name);
  }
#if defined(ORBITAL_MOTOR) && ORBITAL_MOTOR
  static MotorRequest m;
  for (uint32_t v = 0; v < mcmdvec::kCount; ++v) {
    const mcmdvec::Vector &e = mcmdvec::kVectors[v];
    const uint8_t err = parseMotor(e.line, e.len, m);
    bool ok = err == e.error && m.id == e.id && m.op == e.op && strcmp(m.badArg, e.badArg) == 0;
    if (ok && err == kErrNone) {
      ok = strcmp(m.name, e.name_arg) == 0 && m.dir == e.dir && m.value == e.value && m.um == e.um &&
           m.ums == e.ums && m.on == e.on;
    }
    check(ok, e.name);
  }
#endif
  return out;
}

#if defined(ORBITAL_MOTOR) && ORBITAL_MOTOR
// ---------------------------------------------------------------------------------------------------------
// Motor package requests (ORBITAL_MOTOR=1 build only). Python twin: tools/daqlink/motor_proto.py.
const char *const kMotorOpNames[kMOpCount] = {"motor_status", "motor_hb",    "motor_arm", "motor_disarm",
                                              "motor_stop",   "motor_reset", "motor_jog", "motor_drill",
                                              "motor_set",    "motor_start"};
namespace {
enum MotorArg : uint8_t { kMArgName, kMArgValue, kMArgDir, kMArgUm, kMArgUms, kMArgOn, kMArgCount };
const char *const kMotorArgNames[kMArgCount] = {"name", "value", "dir", "um", "ums", "on"};
constexpr bool kMotorArgIsNumber[kMArgCount] = {false, true, false, true, true, true};
const OpArgs kMotorOpArgs[kMOpCount] = {
    {0, 0}, {0, 0}, {0, 0}, {0, 0}, {0, 0}, {0, 0},                                                  // no arguments
    {static_cast<uint16_t>(argBit(kMArgDir) | argBit(kMArgUm) | argBit(kMArgUms)),
     static_cast<uint16_t>(argBit(kMArgDir) | argBit(kMArgUm) | argBit(kMArgUms))},                   // motor_jog
    {static_cast<uint16_t>(argBit(kMArgOn) | argBit(kMArgDir)), argBit(kMArgOn)},                     // motor_drill
    {static_cast<uint16_t>(argBit(kMArgName) | argBit(kMArgValue)),
     static_cast<uint16_t>(argBit(kMArgName) | argBit(kMArgValue))},                                  // motor_set
    {0, 0},                                                                                           // motor_start
};
}  // namespace

uint8_t parseMotor(const char *line, uint32_t len, MotorRequest &r) {
  memset(&r, 0, sizeof(r));
  r.op = kMOpCount;
  if (len && line[len - 1] == '\r') len--;
  if (len > kMaxLine) return kErrTooLong;
  if (len < kCrcSuffixChars + 2 || line[len - kCrcSuffixChars] != '*') return kErrNoCrc;
  uint32_t want = 0;
  for (uint32_t i = len - 8; i < len; ++i) {
    const int h = lowerHex(line[i]);
    if (h < 0) return kErrBadCrc;
    want = (want << 4) | static_cast<uint32_t>(h);
  }
  const uint32_t bodyLen = len - kCrcSuffixChars;
  if (crc32Update(0, reinterpret_cast<const uint8_t *>(line), bodyLen) != want) return kErrBadCrc;
  Field fields[kMaxFields];
  const int count = parseObject(line, bodyLen, fields);
  if (count < 0) return kErrMalformed;
  const Field *type = nullptr, *id = nullptr, *op = nullptr;
  for (int i = 0; i < count; ++i) {
    if (keyIs(fields[i], "type")) type = &fields[i];
    else if (keyIs(fields[i], "id")) id = &fields[i];
    else if (keyIs(fields[i], "op")) op = &fields[i];
  }
  if (id && id->isNumber) r.id = id->number;
  if (!type || !strIs(*type, "cmd") || !id || !id->isNumber || id->number == 0 || !op || op->isNumber) {
    return kErrMalformed;
  }
  for (uint8_t k = 0; k < kMOpCount; ++k) {
    if (strIs(*op, kMotorOpNames[k])) r.op = k;
  }
  if (r.op == kMOpCount) return kErrUnknownOp;
  const OpArgs &rules = kMotorOpArgs[r.op];
  const Field *args[kMArgCount] = {nullptr};
  for (int i = 0; i < count; ++i) {
    const Field &f = fields[i];
    if (&f == type || &f == id || &f == op) continue;
    uint8_t a = kMArgCount;
    for (uint8_t k = 0; k < kMArgCount; ++k) {
      if (keyIs(f, kMotorArgNames[k])) a = k;
    }
    if (a == kMArgCount || !(rules.allowed & argBit(a))) {
      setBadArg(r.badArg, f.key, f.keyLen);
      return kErrBadArg;
    }
    args[a] = &f;
  }
  for (uint8_t a = 0; a < kMArgCount; ++a) {
    if ((rules.required & argBit(a)) && !args[a]) {
      setBadArg(r.badArg, kMotorArgNames[a], strlen(kMotorArgNames[a]));
      return kErrBadArg;
    }
  }
  for (uint8_t a = 0; a < kMArgCount; ++a) {
    const Field *f = args[a];
    if (!f) continue;
    bool ok = f->isNumber == kMotorArgIsNumber[a];
    if (ok) {
      switch (a) {
        case kMArgName:
          ok = f->strLen >= 1 && f->strLen <= kMaxKey;
          for (uint32_t i = 0; ok && i < f->strLen; ++i) ok = keyChar(f->str[i]);
          if (ok) memcpy(r.name, f->str, f->strLen);
          break;
        case kMArgValue: r.value = f->number; break;
        case kMArgDir:
          if (r.op == kMOpJog) {
            ok = strIs(*f, "up") || strIs(*f, "down");
            r.dir = strIs(*f, "down") ? 1 : 0;
          } else {
            ok = strIs(*f, "fwd") || strIs(*f, "rev");
            r.dir = strIs(*f, "rev") ? 1 : 0;
          }
          break;
        case kMArgUm: r.um = f->number; break;
        case kMArgUms: r.ums = f->number; break;
        default:   // kMArgOn
          ok = f->number <= 1;
          r.on = f->number;
          break;
      }
    }
    if (!ok) {
      setBadArg(r.badArg, kMotorArgNames[a], strlen(kMotorArgNames[a]));
      return kErrBadArg;
    }
  }
  return kErrNone;
}
#endif

}  // namespace cmdp
