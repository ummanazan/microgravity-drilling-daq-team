// daqconfig.h: DAQCONFIG.TXT, the sensor configuration file on the microSD card (team rule
// 2026-11-22, "B+C"), plus the sensor matching after the boot-time I2C scan.
//
// What happens at power-up (orbital_daq_logger.ino setup()):
//   1. bus_scan.cpp probes every 7-bit address 0x08..0x77 on Wire, Wire1 and Wire2 and identifies
//      known parts (classify() below).
//   2. sd_writer.cpp reads DAQCONFIG.TXT from the card root (at most kMaxFileBytes + 1 bytes).
//   3. evaluate() parses and checks the file. Any problem, a missing file or card, or a layout that
//      would keep a bus over 70 % busy: the built-in defaults are used instead, and the reason and
//      every problem (with its line number) are kept for the USB hello and the SD header.
//   4. drivers.cpp checks each role against the scan with matchRole(), sets up the parts that
//      answered, and starts sampling. A role that is missing is ABSENT; the others keep logging.
//
// Everything in this file is plain logic with no hardware access, so it can be checked against the
// Python twin tools/daqconfig/model.py (same tables, same messages, same steps; see that file) and
// against the shared test vectors in daqconfig_vectors.h, which selfTest() runs at every boot.
// Format reference with every message: docs/SENSOR_CONFIG.md.
#pragma once

#include <stdint.h>

#include "config.h"

namespace dcfg {

// ---------------------------------------------------------------------------
// Limits
constexpr const char *kFileName = "DAQCONFIG.TXT";
constexpr uint32_t kMaxFileBytes = 2048;     // a bigger file is refused
constexpr uint32_t kMaxLineChars = 120;      // a longer line is refused
constexpr uint8_t kMaxProblems = 8;          // problems kept with their text (all are counted)
constexpr uint32_t kMaxTokenChars = 16;      // a wrong word is quoted back, cut to this length
constexpr uint32_t kProblemTextMax = 112;    // longest problem text plus the terminating zero
constexpr uint32_t kNoteMax = 128;           // longest match note plus the terminating zero
constexpr uint64_t kLoadLimitNs = 700000000ULL;   // 70 % of each second may be bus time

// ---------------------------------------------------------------------------
// Codes. The order of every enum is the index into the matching Python tuple in model.py.
enum Bus : uint8_t { kWire0 = 0, kWire1 = 1, kWire2 = 2, kSpi = 3, kNone = 4, kBusCodes = 5 };
// Roles use the same numbers as drv::DevIndex (drivers.h) and src::SourceIndex (sources.h).
enum Role : uint8_t { kFrameImu = 0, kDrillImu = 1, kAxialAdc = 2, kTorqueAdc = 3, kPower = 4, kRoleCount = 5 };
enum Part : uint8_t { kPartIsm330dhcx = 0, kPartNau7802 = 1, kPartAcs37800 = 2 };
enum Build : uint8_t { kBuildDefault = 0, kBuildDrillSpi = 1, kBuildSynth = 2 };
enum FileState : uint8_t { kNoCard = 0, kNoFile = 1, kReadError = 2, kPresent = 3 };

enum ProblemCode : uint8_t {
  kFileTooBig, kLineTooLong, kBadChar, kNoEquals, kNoKey, kNoValue, kUnknownKey, kBadVersion,
  kDuplicate, kTooManyItems, kEmptyItem, kBadBus, kNoneExtra, kSpiRole, kSpiBuild, kBadItem,
  kSpiAddress, kTwoAddresses, kAddressAfterRate, kBadAddress, kTwoRates, kBadRate, kRateNeedsSpi,
  kMissingVersion, kMissingRole, kClash, kBusLoad, kProblemCodeCount
};

enum Reason : uint8_t {
  kReasonNone, kReasonNoCard, kReasonNoFile, kReasonReadError, kReasonInvalid, kReasonOverload,
  kReasonSelftestFailed, kReasonSynthNoFile, kReasonSynthChecked, kReasonCount
};

// What answered at an address during the scan (classify()).
enum Kind : uint8_t { kKindIsm330dhcx = 0, kKindLsm6dso = 1, kKindNau7802 = 2, kKindAcs37800 = 3, kKindUnknown = 4 };

enum MatchStatus : uint8_t { kMatchFound = 0, kMatchAbsent = 1, kMatchWrongId = 2, kMatchDisabled = 3, kMatchSpi = 4 };

// Why a part that matched (FOUND in the scan) did not end FOUND after its setup in drivers.cpp:
// no answer to a read (status SETUP_FAILED), a different identity byte (WRONG_ID), or a setting that
// did not read back (CONFIG_MISMATCH). setupNote() appends the reason, with the register, to the note.
enum SetupFailure : uint8_t { kSetupNoAnswer = 0, kSetupWrongId = 1, kSetupNotKept = 2 };

// ---------------------------------------------------------------------------
// Data
struct RoleConfig {
  uint8_t bus;        // Bus
  uint8_t address;    // 7-bit I2C address, 0 = the part's usual addresses (autoAddresses())
  uint16_t rateHz;    // output rate; 0 only for a role switched off (bus none)
  uint16_t line;      // line in the file, 0 for a built-in default
};

struct Problem {
  uint16_t line;      // 0 = the whole file
  uint8_t code;       // ProblemCode
  char text[kProblemTextMax];
};

struct Result {
  RoleConfig role[kRoleCount];      // the effective layout (file or built-in defaults)
  bool fromFile;
  uint8_t reason;                   // Reason (kReasonNone when fromFile)
  uint8_t problemCount;             // all problems found (saturates at 255)
  uint8_t problemStored;            // problems[] entries in use (at most kMaxProblems)
  bool overload;                    // the only problems were bus load
  Problem problems[kMaxProblems];
  uint16_t loadTenths[3];           // bus-load estimate of the effective layout, tenths of a percent
};

struct ScanEntry {
  uint8_t bus;        // kWire0..kWire2
  uint8_t address;
  uint8_t kind;       // Kind
  uint8_t id;         // identity byte read (WHO_AM_I or REVISION_ID), 0 if none
};

struct MatchResult {
  uint8_t status;     // MatchStatus
  uint8_t address;    // the address that answered (FOUND or WRONG_ID), else 0
  char note[kNoteMax];
};

struct SelfTestResult {
  uint16_t checks;
  uint16_t failed;
  const char *firstFailed;   // vector name, or nullptr
};

// ---------------------------------------------------------------------------
// Poll period rule (team rule, 2026-11-22): the largest whole number of 100 us ticks that still polls
// at least 2.2 times per sample period. 416 Hz -> 10 (1000 us), 833 Hz -> 5, 320 SPS -> 14, 1666 Hz -> 2.
constexpr uint32_t pollTicks(uint32_t hz) { return cfg::periodNs(hz) / (2200U * cfg::kPollTickUs); }

// ---------------------------------------------------------------------------
// Functions
uint8_t thisBuild();                                    // the Build of this firmware variant
uint8_t rolePart(uint8_t role);                         // Part
const char *roleName(uint8_t role);                     // "frame_imu", ...
const char *roleLabel(uint8_t role);                    // "frame IMU", ...
const char *busName(uint8_t bus);                       // "wire0", ..., "spi", "none"
const char *headerBusName(uint8_t bus);                 // "Wire", "Wire1", "Wire2", "SPI", "none"
const char *partName(uint8_t part);                     // "ISM330DHCX", ...
const char *kindName(uint8_t kind);                     // "ISM330DHCX", "unknown device", ...
const char *matchStatusName(uint8_t status);            // "FOUND", ...
const char *reasonText(uint8_t reason);                 // plain text, "" for kReasonNone
const char *reasonName(uint8_t reason);                 // "NONE", "NO_FILE", ...

void defaults(uint8_t build, RoleConfig out[kRoleCount]);
// ISM330DHCX CTRL1_XL / CTRL2_G ODR code, bits 7..4 (DS13012 Tables 41 and 44 layout; codes in Table 43
// accel, Table 46 gyro): 0100 = 104 Hz ... 1000 = 1.66 kHz.
constexpr uint8_t imuOdrCode(uint16_t hz) {
  return hz == 104 ? 0x4 : hz == 208 ? 0x5 : hz == 416 ? 0x6 : hz == 833 ? 0x7 : 0x8;
}
// NAU7802 CTRL2 CRS code, bits 6..4 (datasheet 11.3): 000 = 10 SPS ... 011 = 80 SPS, 111 = 320 SPS.
constexpr uint8_t nauCrsCode(uint16_t hz) { return hz == 10 ? 0 : hz == 20 ? 1 : hz == 40 ? 2 : hz == 80 ? 3 : 7; }
uint64_t busLoadNs(const RoleConfig roles[kRoleCount], uint8_t bus);
uint16_t loadTenths(uint64_t ns);

// Parse and check a file (no defaults applied). out.role is meaningful only when problemCount == 0.
void parse(const char *text, uint32_t len, uint8_t build, Result &out);
// Decide the effective layout (file or defaults) and why.
void evaluate(uint8_t fileState, const char *text, uint32_t len, uint8_t build, bool selftestOk, Result &out);

uint8_t classify(uint8_t address, bool idOk, uint8_t id);
void matchRole(uint8_t role, const RoleConfig &rc, const ScanEntry *entries, uint8_t count, MatchResult &out);
// Appends a SetupFailure to a FOUND note in place (note holds kNoteMax bytes): "<note>; setup failed: ...".
// `got` and `expected` are used for kSetupWrongId and kSetupNotKept only.
void setupNote(char *note, uint8_t failure, const char *reg, uint8_t regAddress, uint8_t got, uint8_t expected);
const char *setupStatusName(uint8_t failure);           // "SETUP_FAILED", "WRONG_ID", "CONFIG_MISMATCH"

// Runs every vector of daqconfig_vectors.h through parse/evaluate/matchRole/classify/busLoadNs/pollTicks
// and setupNote.
SelfTestResult selfTest();

// The result the firmware is running with (set once in setup(), read by the USB hello and SD header).
extern Result g_active;
extern SelfTestResult g_selftest;
extern char g_fileText[kMaxFileBytes + 1];   // the file as read (bytes outside printable ASCII shown as '?')
extern uint32_t g_fileLen;                   // bytes kept in g_fileText
extern bool g_fileTruncated;                 // the file was longer than kMaxFileBytes

}  // namespace dcfg
