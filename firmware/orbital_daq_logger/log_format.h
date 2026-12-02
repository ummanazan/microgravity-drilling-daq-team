// log_format.h: ODL1 microSD log format, format version 1, for the Teensy 4.1 logger (W2).
//
// Authoritative specification: docs/LOG_FORMAT.md
// Python reference codec:       tools/daqlog/codec.py
// tests/test_daqlog.py parses this file and checks every constant, enum value, struct
// layout and the golden vector against the Python codec. Change all three together.
//
// All fields are little-endian (native on Cortex-M7) and packed. Records never span blocks.
// Block CRC: CRC-32 (IEEE 802.3 / zlib polynomial 0x04C11DB7 reflected, init 0xFFFFFFFF,
// xorout 0xFFFFFFFF; FastCRC32::crc32) over bytes 0..507, stored little-endian at 508..511.
#pragma once

#include <stddef.h>
#include <stdint.h>

namespace odl {

// ---------------------------------------------------------------------------
// Block geometry
constexpr char kMagic[4] = {'O', 'D', 'L', '1'};
constexpr uint16_t kFormatVersion = 1;
constexpr uint32_t kBlockSize = 512;
constexpr uint32_t kBlockHeaderSize = 40;
constexpr uint32_t kPayloadOffset = 40;
constexpr uint32_t kCrcOffset = 508;
constexpr uint32_t kPayloadCapacity = 468;
constexpr uint32_t kSessionIdSize = 16;
constexpr uint32_t kRecordHeaderSize = 7;
constexpr uint32_t kClockHz = 1000000;           // base_time_us and dt_us are microseconds
constexpr uint32_t kCounterModulus = 65536;      // per-source u16 counters wrap
constexpr uint32_t kCrc32Check = 0xCBF43926;     // crc32("123456789")
constexpr int32_t kAdcClip = 8388607;            // |count| >= this is treated as clipped
constexpr uint32_t kStuckRun = 50;               // host check threshold, identical consecutive samples
constexpr uint32_t kSegmentSeconds = 600;        // one segment file per 10 minutes

// ---------------------------------------------------------------------------
// Block flags (BlockHeader::flags)
constexpr uint16_t kFlagHeader = 0x0001;         // payload is segment header JSON text, record_count 0
constexpr uint16_t kFlagContinuation = 0x0002;   // header JSON continues from the previous block
constexpr uint16_t kFlagSegmentEnd = 0x0004;     // last block of a normally closed segment
constexpr uint16_t kFlagFinal = 0x0008;          // last block of the session (clean close), with SegmentEnd
constexpr uint16_t kFlagSynthetic = 0x0010;      // at least one source is SYNTHETIC (set on every block)
constexpr uint16_t kFlagsKnown = 0x001F;

// ---------------------------------------------------------------------------
// Record types (RecordHeader::type). 0x00 is never valid, so zero padding never parses.
enum RecordType : uint8_t {
  kTypeFrameImu = 0x01,
  kTypeDrillImu = 0x02,
  kTypeAxialAdc = 0x03,
  kTypeTorqueAdc = 0x04,
  kTypePower = 0x05,
  kTypeRpm = 0x06,
  kTypeEvent = 0x07,
  kTypeHealth = 0x08,
  kTypeDrop = 0x09,
};

// Event codes (EventPayload::code); the argument meaning is in docs/LOG_FORMAT.md.
enum EventCode : uint8_t {
  kEventBoot = 1,
  kEventMark = 2,
  kEventStop = 3,
  kEventHallEdge = 4,
  kEventSyncLed = 5,
  kEventSdError = 6,
  kEventClose = 7,
  // Motor package, ORBITAL_MOTOR=1 builds only (docs/LOG_FORMAT.md, "Motor events"). The default build never
  // writes them; every decoder reads them as ordinary event records.
  kEventMotorState = 8,    // arg: state | reason << 8 | end reason << 16 | homed << 24 (motor_core.h tables)
  kEventMotorPos = 9,      // arg: position in steps, int32 two's complement (down positive)
  kEventMotorRate = 10,    // arg: commanded rate, int32 milli-steps per second (down positive)
  kEventMotorCmd = 11,     // arg: motor op | result << 8 | accepted ? 1 << 16 : 0
  kEventMotorParam = 12,   // arg: parameter index << 24 | value (low 24 bits)
};

// ADC status bits (AdcPayload::status)
constexpr uint8_t kAdcStatusCr = 0x01;           // NAU7802 PU_CTRL.CR set when the conversion was read
constexpr uint8_t kAdcStatusI2cRetry = 0x02;     // read needed a retry or bus recovery
constexpr uint8_t kAdcStatusLate = 0x04;         // read began more than half a period after DRDY
constexpr uint8_t kAdcStatusFirst = 0x08;        // first conversion after power-up or reconfiguration

// ---------------------------------------------------------------------------
// Packed layouts
struct __attribute__((packed)) BlockHeader {
  char magic[4];
  uint16_t version;
  uint16_t flags;
  uint8_t session_id[16];
  uint32_t block_seq;
  uint16_t bytes_used;
  uint16_t record_count;
  uint64_t base_time_us;
};
static_assert(sizeof(BlockHeader) == 40, "BlockHeader must be 40 bytes");

struct __attribute__((packed)) RecordHeader {
  uint8_t type;
  uint16_t counter;
  int32_t dt_us;
};
static_assert(sizeof(RecordHeader) == 7, "RecordHeader must be 7 bytes");

struct __attribute__((packed)) ImuPayload {      // kTypeFrameImu, kTypeDrillImu: raw ISM330DHCX output
  int16_t ax;
  int16_t ay;
  int16_t az;
  int16_t gx;
  int16_t gy;
  int16_t gz;
};
static_assert(sizeof(ImuPayload) == 12, "ImuPayload must be 12 bytes");

struct __attribute__((packed)) AdcPayload {      // kTypeAxialAdc, kTypeTorqueAdc: NAU7802 24-bit count
  int32_t count;                                 // sign-extended from 24 bits
  uint8_t status;
};
static_assert(sizeof(AdcPayload) == 5, "AdcPayload must be 5 bytes");

struct __attribute__((packed)) PowerPayload {    // kTypePower: raw ACS37800 register words
  uint32_t reg20;                                // 0x20: vrms [15:0], irms [31:16]
  uint32_t reg21;                                // 0x21: pactive [15:0], pimag [31:16]
};
static_assert(sizeof(PowerPayload) == 8, "PowerPayload must be 8 bytes");

struct __attribute__((packed)) RpmPayload {      // kTypeRpm: pulse period in timer ticks
  uint32_t period_ticks;                         // tick rate declared in the header (sources.rpm.tick_hz)
};
static_assert(sizeof(RpmPayload) == 4, "RpmPayload must be 4 bytes");

struct __attribute__((packed)) EventPayload {    // kTypeEvent
  uint8_t code;
  uint32_t arg;
};
static_assert(sizeof(EventPayload) == 5, "EventPayload must be 5 bytes");

struct __attribute__((packed)) HealthPayload {   // kTypeHealth, 1 Hz
  uint32_t ring_high_water;                      // bytes, maximum since boot
  uint32_t total_drops;                          // records dropped since boot, all sources
  uint16_t i2c_err_wire;                         // cumulative, saturating
  uint16_t i2c_err_wire1;
  uint16_t i2c_err_wire2;
  uint32_t sd_max_write_us;                      // maximum since the previous health record
  int16_t mcu_temp_cdeg;                         // centi-degrees Celsius
  uint32_t sd_sync_count;                        // cumulative
};
static_assert(sizeof(HealthPayload) == 24, "HealthPayload must be 24 bytes");

struct __attribute__((packed)) DropPayload {     // kTypeDrop
  uint8_t source_type;                           // RecordType of the source that lost records
  uint32_t lost;                                 // records lost since the previous notice for it
};
static_assert(sizeof(DropPayload) == 5, "DropPayload must be 5 bytes");

// Full record size by type (header plus payload); 0 marks an invalid type.
constexpr uint8_t kRecordSize[10] = {0, 19, 19, 12, 12, 15, 11, 12, 31, 12};
static_assert(sizeof(RecordHeader) + sizeof(ImuPayload) == 19, "IMU record size");
static_assert(sizeof(RecordHeader) + sizeof(AdcPayload) == 12, "ADC record size");
static_assert(sizeof(RecordHeader) + sizeof(PowerPayload) == 15, "power record size");
static_assert(sizeof(RecordHeader) + sizeof(RpmPayload) == 11, "RPM record size");
static_assert(sizeof(RecordHeader) + sizeof(EventPayload) == 12, "event record size");
static_assert(sizeof(RecordHeader) + sizeof(HealthPayload) == 31, "health record size");
static_assert(sizeof(RecordHeader) + sizeof(DropPayload) == 12, "drop record size");
static_assert(kBlockHeaderSize + kPayloadCapacity + 4 == kBlockSize, "block geometry");

inline constexpr uint8_t recordSize(uint8_t type) { return type < 10 ? kRecordSize[type] : 0; }

// ---------------------------------------------------------------------------
// Golden vector (docs/LOG_FORMAT.md, "Golden vector"). The boot self-test encodes the
// records listed in the spec with the firmware encoder, compares the 512 bytes with
// kGoldenBlock, and checks FastCRC32 over bytes 0..507 equals kGoldenCrc.
constexpr uint32_t kGoldenBlockSeq = 7;
constexpr uint64_t kGoldenBaseTimeUs = 1234567890ULL;
constexpr uint16_t kGoldenFlags = 0x0010;
constexpr uint16_t kGoldenBytesUsed = 143;
constexpr uint16_t kGoldenRecordCount = 9;
constexpr uint32_t kGoldenCrc = 0x56FC4EF8;
constexpr uint8_t kGoldenBlock[512] = {
    0x4F, 0x44, 0x4C, 0x31, 0x01, 0x00, 0x10, 0x00, 0x00, 0x01, 0x02, 0x03, 0x04, 0x05, 0x06, 0x07,
    0x08, 0x09, 0x0A, 0x0B, 0x0C, 0x0D, 0x0E, 0x0F, 0x07, 0x00, 0x00, 0x00, 0x8F, 0x00, 0x09, 0x00,
    0xD2, 0x02, 0x96, 0x49, 0x00, 0x00, 0x00, 0x00, 0x01, 0x64, 0x00, 0x00, 0x00, 0x00, 0x00, 0x78,
    0x00, 0xAC, 0xFE, 0x05, 0x20, 0xFB, 0xFF, 0x0C, 0x00, 0x03, 0x00, 0x02, 0xFF, 0xFF, 0x96, 0x00,
    0x00, 0x00, 0xFF, 0xF7, 0x00, 0x04, 0xFF, 0x7F, 0x00, 0x80, 0x00, 0x00, 0x07, 0x00, 0x03, 0xA0,
    0x0F, 0xD6, 0xFF, 0xFF, 0xFF, 0x40, 0xE2, 0x01, 0x00, 0x01, 0x04, 0xA1, 0x0F, 0x58, 0x02, 0x00,
    0x00, 0x0F, 0x04, 0xF6, 0xFF, 0x03, 0x05, 0x09, 0x00, 0xE8, 0x03, 0x00, 0x00, 0xC0, 0x5D, 0xA0,
    0x0F, 0xC0, 0x12, 0xC8, 0x00, 0x06, 0x4D, 0x00, 0xD2, 0x04, 0x00, 0x00, 0x24, 0xCA, 0x82, 0x00,
    0x07, 0x03, 0x00, 0xD0, 0x07, 0x00, 0x00, 0x02, 0x01, 0x00, 0x00, 0x00, 0x08, 0x3C, 0x00, 0xC4,
    0x09, 0x00, 0x00, 0x00, 0x40, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x01, 0x00, 0x02,
    0x00, 0x39, 0x30, 0x00, 0x00, 0xE1, 0x10, 0x3C, 0x00, 0x00, 0x00, 0x09, 0x00, 0x00, 0xB8, 0x0B,
    0x00, 0x00, 0x02, 0x05, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00,
    0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00,
    0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00,
    0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00,
    0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00,
    0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00,
    0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00,
    0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00,
    0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00,
    0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00,
    0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00,
    0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00,
    0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00,
    0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00,
    0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00,
    0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00,
    0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00,
    0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00,
    0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00,
    0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00,
    0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0xF8, 0x4E, 0xFC, 0x56,
};

}  // namespace odl
