// usb_protocol.h: orbital-daq/2 line literals and channel table.
//
// Line format: compact JSON object, then '*', then 8 lowercase hex digits of CRC-32 (zlib
// polynomial, FastCRC32::crc32) over the JSON bytes, then '\n'. Firmware 0.4.0 also sends "reply" lines
// (answers to PC commands, same framing; their formats are in cmd_link.cpp and docs/USB_PROTOCOL.md).
// tests/test_firmware_contract.py extracts every literal below, fills it with sample values,
// frames it with Python's zlib.crc32 and checks the result against the protocol and the brief.
// The host side (daq_protocol.py, written separately) parses the same text.
#pragma once

#include <stdint.h>

namespace usbproto {

constexpr char kProtocol[] = "orbital-daq/2";

constexpr char kHelloHeadFormat[] = R"json({"type":"hello","protocol":"orbital-daq/2","device_id":"%s","boot_id":"%s","firmware":"%s/%s","log_format":%u,"session":"S%05lu","sd_ok":%s,"golden_ok":%s,"provenance":"%s","channels":[)json";
constexpr char kChannelFormat[] = R"json({"id":"%s","name":"%s","unit":"%s","rate_hz":%lu,"source_rate_hz":%lu,"provenance":"%s","calibration_id":"UNCALIBRATED","scale":%s,"scaled_unit":%s})json";
constexpr char kChannelSeparator[] = ",";
constexpr char kChannelsEnd[] = "]";

// Sensor configuration in the hello (firmware 0.3.0; docs/USB_PROTOCOL.md, "Sensor configuration").
// After the channels: "config" (where the layout came from and why, problems, bus-load estimate,
// parser self-test), "bus_map" (per role: bus, address, rate, status, note) and "detected" (what the
// boot-time I2C scan found). Strings marked %s here are fixed words; the free-text items (problems,
// notes) are written with JSON escaping by usb_link.cpp appendJsonString(). Firmware 0.3.1 adds
// config.card: SdFat start attempts at boot and the SdFat error of the last failed one (0x00 if none);
// fixed for the boot like the other fields.
constexpr char kConfigHeadFormat[] = R"json(,"config":{"source":"%s")json";
constexpr char kConfigReasonFormat[] = R"json(,"reason":"%s")json";
constexpr char kConfigProblemsHead[] = R"json(,"problems":[)json";
constexpr char kConfigTailFormat[] = R"json(],"problem_count":%u,"bus_load_pct":[%u.%u,%u.%u,%u.%u],"selftest":{"checks":%u,"failed":%u},"detected_total":%u,"card":{"attempts":%u,"sd_error":"0x%02X","sd_error_data":"0x%08lX"}})json";
constexpr char kBusMapHead[] = R"json(,"bus_map":{)json";
constexpr char kBusMapEntryFormat[] = R"json("%s":{"bus":"%s","address":%s,"rate_hz":%u,"status":"%s","note":)json";
constexpr char kBusMapEntryTail[] = "}";
constexpr char kDetectedHead[] = R"json(},"detected":[)json";
constexpr char kDetectedEntryFormat[] = R"json({"bus":"%s","address":%s,"part":"%s"})json";
constexpr char kDetectedTail[] = "]";
// Firmware 0.4.0. "imu_freq_fine": each ISM330DHCX's factory clock trim INTERNAL_FREQ_FINE (0x63, DS13012
// section 9.52, signed, 0.15 % per step) as read at boot, or null (not FOUND, not readable, or the SYNTH build).
// "commands": the PC command channel and its protocol version (orbital-cmd/2 since 0.4.1, cmd_proto.h) and the boot
// self-test of the request parser; "enabled" is false when that self-test failed. The protocol version fixes
// the allowlist and the limits (docs/USB_PROTOCOL.md, "PC commands"); they are not repeated here because the
// worst-case hello must stay under the 6144 bytes USB can take at once (tests/test_daqconfig.py).
constexpr char kImuTrimFormat[] = R"json(,"imu_freq_fine":{"frame_imu":%s,"drill_imu":%s})json";
constexpr char kCommandsFormat[] = R"json(,"commands":{"protocol":"orbital-cmd/2","enabled":%s,"selftest":{"checks":%u,"failed":%u}})json";
constexpr char kHelloTail[] = "}";
constexpr uint8_t kHelloMaxProblems = 3;    // the SD header lists up to 8; problem_count has the total
constexpr uint8_t kHelloMaxDetected = 6;    // including "scan stopped" lines; the SD header lists all

constexpr char kSampleHeadFormat[] = R"json({"type":"sample","boot_id":"%s","sequence":%llu,"timestamp_us":%llu,"values":{)json";
constexpr char kSampleSignedFormat[] = R"json("%s":%ld)json";
constexpr char kSampleUnsignedFormat[] = R"json("%s":%lu)json";
constexpr char kSampleTail[] = "}}";

// polls_empty and samples_missed: cumulative since boot, one number per polled sensor in the order
// frame_imu, drill_imu, axial_adc, torque_adc (see sources.h and docs/USB_PROTOCOL.md).
// Firmware 0.4.0 appends the command channel counters, cumulative since boot: requests answered ok (a
// finished sessions, files, read, crc or put_config job, or a cancel), requests rejected (any error reply,
// and a put_config the parser refused), file bytes sent in data replies, times a job paused because the
// ring buffer passed a quarter full, and jobs dropped because the PC stopped reading for 5 s.
constexpr char kHealthFormat[] = R"json({"type":"health","boot_id":"%s","timestamp_us":%llu,"ring_high_water":%lu,"drops":%lu,"i2c_errors":[%u,%u,%u],"sd_ok":%s,"sd_max_write_us":%lu,"usb_dropped_lines":%lu,"block_seq":%lu,"segment":%ld,"sd_errors":%lu,"polls_empty":[%lu,%lu,%lu,%lu],"samples_missed":[%lu,%lu,%lu,%lu],"cmd_ok":%lu,"cmd_rejected":%lu,"cmd_bytes":%llu,"cmd_pauses":%lu,"cmd_aborted":%lu})json";

constexpr char kEventFormat[] = R"json({"type":"event","boot_id":"%s","timestamp_us":%llu,"code":%u,"arg":%lu})json";

constexpr char kCrcSuffixFormat[] = "*%08lx\n";

// Which latest-value field feeds a channel.
enum Field : uint8_t {
  kFrameAx, kFrameAy, kFrameAz, kFrameGx, kFrameGy, kFrameGz,
  kDrillAx, kDrillAy, kDrillAz, kDrillGx, kDrillGy, kDrillGz,
  kAxialCounts, kTorqueCounts, kPowerReg20, kPowerReg21, kRpmPeriod,
};

struct Channel {
  const char *id;
  const char *name;
  const char *unit;
  Field field;
  uint8_t device;          // drv::DevIndex, or 255 for the RPM input
  bool isUnsigned;
  const char *scale;       // JSON number literal or "null"
  const char *scaledUnit;  // JSON string literal (quoted) or "null"
};

// Scale: frame accel 0.122 mg/LSB at +-4 g, drill accel 0.488 mg/LSB at +-16 g, gyro 17.5 mdps/LSB
// at +-500 dps (ISM330DHCX DS13012 Rev 7 Table 2 nominal sensitivities, not calibrated).
constexpr Channel kChannels[] = {
    {"frame_ax", "Frame IMU accel X", "counts", kFrameAx, 0, false, "0.000122", "\"g\""},
    {"frame_ay", "Frame IMU accel Y", "counts", kFrameAy, 0, false, "0.000122", "\"g\""},
    {"frame_az", "Frame IMU accel Z", "counts", kFrameAz, 0, false, "0.000122", "\"g\""},
    {"frame_gx", "Frame IMU gyro X", "counts", kFrameGx, 0, false, "0.0175", "\"dps\""},
    {"frame_gy", "Frame IMU gyro Y", "counts", kFrameGy, 0, false, "0.0175", "\"dps\""},
    {"frame_gz", "Frame IMU gyro Z", "counts", kFrameGz, 0, false, "0.0175", "\"dps\""},
    {"drill_ax", "Drill IMU accel X", "counts", kDrillAx, 1, false, "0.000488", "\"g\""},
    {"drill_ay", "Drill IMU accel Y", "counts", kDrillAy, 1, false, "0.000488", "\"g\""},
    {"drill_az", "Drill IMU accel Z", "counts", kDrillAz, 1, false, "0.000488", "\"g\""},
    {"drill_gx", "Drill IMU gyro X", "counts", kDrillGx, 1, false, "0.0175", "\"dps\""},
    {"drill_gy", "Drill IMU gyro Y", "counts", kDrillGy, 1, false, "0.0175", "\"dps\""},
    {"drill_gz", "Drill IMU gyro Z", "counts", kDrillGz, 1, false, "0.0175", "\"dps\""},
    {"axial_counts", "Axial load cell ADC", "counts", kAxialCounts, 2, false, "null", "null"},
    {"torque_counts", "Torque load cell ADC", "counts", kTorqueCounts, 3, false, "null", "null"},
    {"power_reg20", "ACS37800 register 0x20 (vrms, irms)", "raw", kPowerReg20, 4, true, "null", "null"},
    {"power_reg21", "ACS37800 register 0x21 (pactive, pimag)", "raw", kPowerReg21, 4, true, "null", "null"},
    {"rpm_period_ticks", "RPM pulse period", "ticks", kRpmPeriod, 255, true, "null", "null"},
};
constexpr uint32_t kChannelCount = sizeof(kChannels) / sizeof(kChannels[0]);

}  // namespace usbproto
