// cmd_proto.h: the PC command channel "orbital-cmd/2" (firmware 0.4.1; orbital-cmd/1 was 0.4.0), request parser
// and helpers.
//
// Team rule, 2026-11-22: the PC may send commands from a short allowlist; everything else is
// refused here, on the Teensy. First allowlist (team-approved): list the sessions on the microSD card,
// download a session, upload DAQCONFIG.TXT (used at the next power-up). Nothing in this firmware can stop
// or pause logging, flash, delete a file or drive a motor, step, direction or enable pin, and no command
// below asks for that: an op that is not in kOpNames is answered "unknown_op" and never acted on.
//
// A request is one line, framed exactly like the orbital-daq/2 lines the Teensy sends: compact JSON, '*',
// 8 lowercase hex digits of CRC-32 (zlib polynomial) over the JSON bytes, then '\n'. The JSON is a strict
// subset so the parser stays small and has one meaning: one flat object, no spaces, keys of a to z and
// '_', values either a string of [A-Za-z0-9_.+/=-] or an unsigned decimal integer that fits 32 bits.
//   {"type":"cmd","id":7,"op":"read","session":"S00008_56a45d72","file":"SEG0000.odl","offset":0,"length":65536}*1a2b3c4d
// Everything here is plain logic with no hardware access. tools/daqlink/proto.py is the Python twin (same
// rules, same tables); the shared vectors in tools/daqlink/vectors.json are compiled into cmd_vectors.h and
// selfTest() runs them at every boot. If any vector fails, the command channel stays disabled for the boot
// and the hello says so. Format reference: docs/USB_PROTOCOL.md, "PC commands".
//
// orbital-cmd/2 (firmware 0.4.1) is orbital-cmd/1 plus two optional tuning arguments of "read" (no new op,
// no new power): "chunk" (file bytes per data line) and "budget" (microseconds of job work per loop pass
// while the ring buffer is nearly empty), each held inside hard limits below; reads up to 1 MB per request;
// and timing statistics in the "done" line. A PC that sees orbital-cmd/1 in the hello sends neither.
#pragma once

#include <stdint.h>

namespace cmdp {

constexpr char kProtocol[] = "orbital-cmd/2";
constexpr uint32_t kMaxLine = 3072;        // request bytes without the newline, CRC suffix included
constexpr uint32_t kMaxFields = 10;        // key/value pairs in one request (a read with both knobs has 9)
constexpr uint32_t kMaxKey = 16;           // characters in a key
constexpr uint32_t kMaxValue = 2800;       // characters in a string value (base64 of a 2048-byte file is 2732)
constexpr uint32_t kMaxRead = 1048576;     // largest "length" of one read request (a burst of data lines)
constexpr uint32_t kChunk = 2048;          // default file bytes per data line (4 microSD sectors, 2732 base64 chars)
constexpr uint32_t kChunkMin = 512;        // "chunk" limits: whole microSD sectors from 1 to 8
constexpr uint32_t kChunkMax = 4096;
constexpr uint32_t kChunkStep = 512;
constexpr uint32_t kBudgetUs = 3000;       // default "budget": job work per loop pass while the ring is nearly empty
constexpr uint32_t kBudgetMinUs = 500;     // "budget" limits; the upper one keeps every pass well inside the 20 ms
constexpr uint32_t kBudgetMaxUs = 10000;   // slot of the 50 Hz lines
constexpr uint32_t kMaxStart = 99999;      // largest "start" index for the paged lists
constexpr uint32_t kMaxConfigBytes = 2048; // = dcfg::kMaxFileBytes, the DAQCONFIG.TXT parser's limit
constexpr uint32_t kCrcSuffixChars = 9;    // '*' and 8 hex digits

// The allowlist. The order is the index into kOpNames and into OPS in tools/daqlink/proto.py.
enum Op : uint8_t { kOpSessions = 0, kOpFiles = 1, kOpRead = 2, kOpCrc = 3, kOpPutConfig = 4, kOpCancel = 5,
                    kOpCount = 6 };

// Error codes in replies. The order is the index into kErrorNames and ERRORS in proto.py.
enum Error : uint8_t {
  kErrNone = 0,
  kErrNoCrc,           // the line has no '*xxxxxxxx' CRC suffix
  kErrBadCrc,          // the CRC suffix is not 8 lowercase hex digits or does not match
  kErrTooLong,         // longer than kMaxLine
  kErrMalformed,       // not the strict JSON subset, or no valid "type", "id" or "op"
  kErrUnknownOp,       // "op" is not in the allowlist: refused, nothing done
  kErrBadArg,          // an argument is missing, unknown, of the wrong kind or out of range (reply names it)
  kErrBadData,         // put_config: the decoded file does not match its "crc"
  kErrBusy,            // a sessions, files, read or crc job is still running (only "cancel" is accepted)
  kErrDisabled,        // the boot-time self-test of this parser failed: no command is accepted this boot
  kErrNoCard,          // no mounted microSD card
  kErrNotFound,        // no such session folder or file
  kErrCurrentSession,  // the session being written now cannot be read (first version)
  kErrReadFailed,      // the card refused a read, or was restarted by the logger during the job
  kErrWriteFailed,     // put_config: writing, checking or renaming the file failed (reply says which step)
  kErrStalled,         // the PC stopped reading replies for kStallUs; the job was dropped
  kErrCount
};

struct Request {
  uint32_t id;               // 1 to 4294967295; 0 while unknown (a reply with id 0 answers an unreadable line)
  uint8_t op;                // Op, kOpCount while unknown
  char badArg[kMaxKey + 1];  // kErrBadArg: the argument at fault (a key name), else ""
  char session[16];          // S#####_xxxxxxxx (15 characters)
  char file[12];             // SEG####.odl (11 characters)
  uint32_t start;
  uint32_t offset;
  uint32_t length;
  uint32_t size;             // put_config: file bytes, decoded into the caller's buffer
  uint32_t crc;              // put_config: CRC-32 of those bytes
  uint32_t chunk;            // read (orbital-cmd/2): bytes per data line, 0 when not given (default kChunk)
  uint32_t budget;           // read (orbital-cmd/2): slice budget in us, 0 when not given (default kBudgetUs)
};

extern const char *const kOpNames[kOpCount];
extern const char *const kErrorNames[kErrCount];
extern const char *const kErrorText[kErrCount];

// zlib-compatible CRC-32 with a running value: crc32Update(crc32Update(0, a), b) == CRC-32 of a then b.
uint32_t crc32Update(uint32_t crc, const uint8_t *data, uint32_t len);

// Parse one request line (without '\n'; a trailing '\r' is ignored). For put_config the file bytes are
// decoded into config (capacity kMaxConfigBytes). Returns kErrNone or the first error found, in this
// order: length, CRC, JSON shape, type/id/op, op name, arguments, decoded data. out.id is filled as soon
// as the id is known, so most errors can be answered with the request's own id.
uint8_t parse(const char *line, uint32_t len, Request &out, uint8_t *config);

// Standard base64 with '=' padding. encode writes 4 * ceil(n / 3) characters (no terminating zero) and
// returns that count. decode returns the byte count, or -1 for a length, alphabet or padding error.
uint32_t base64Encode(const uint8_t *in, uint32_t n, char *out);
int32_t base64Decode(const char *in, uint32_t n, uint8_t *out, uint32_t cap);

bool validSession(const char *s, uint32_t n);   // S + 5 digits + '_' + 8 lowercase hex
bool validSegment(const char *s, uint32_t n);   // SEG + 4 digits + ".odl"

struct SelfTestResult {
  uint16_t checks;
  uint16_t failed;
  const char *firstFailed;
};
// Runs every vector of cmd_vectors.h through parse() (and the base64 and CRC helpers); in the ORBITAL_MOTOR=1
// build also every vector of motor_cmd_vectors.h through parseMotor().
SelfTestResult selfTest();

#if defined(ORBITAL_MOTOR) && ORBITAL_MOTOR
// Motor package commands (ORBITAL_MOTOR=1 build only; docs/USB_PROTOCOL.md "Motor package"). Same framing and
// JSON subset as the card commands; cmd_link.cpp tries parseMotor() only for a line that parse() answered
// unknown_op, so every card request is checked exactly as before. The motor build answers these ops; the
// default build has no code for them and answers unknown_op. Python twin: tools/daqlink/motor_proto.py.
enum MotorOp : uint8_t { kMOpStatus = 0, kMOpHb, kMOpArm, kMOpDisarm, kMOpStop, kMOpReset, kMOpJog, kMOpDrill,
                         kMOpSet, kMOpStart, kMOpCount };
struct MotorRequest {
  uint32_t id;
  uint8_t op;                // MotorOp, kMOpCount while unknown
  char badArg[kMaxKey + 1];
  char name[kMaxKey + 1];    // motor_set: the parameter name ([a-z_], checked against the table by the caller)
  uint8_t dir;               // motor_jog: 1 = down, 0 = up; motor_drill: 1 = rev, 0 = fwd
  uint32_t value;            // motor_set
  uint32_t um;               // motor_jog: distance
  uint32_t ums;              // motor_jog: speed
  uint32_t on;               // motor_drill: 0 or 1
};
extern const char *const kMotorOpNames[kMOpCount];
// Returns kErrNone or the first error in the same order as parse(): length, CRC, JSON shape, type/id/op, op
// name (kErrUnknownOp when it is not a motor op either), arguments (kErrBadArg naming the argument).
uint8_t parseMotor(const char *line, uint32_t len, MotorRequest &out);
#endif

}  // namespace cmdp
