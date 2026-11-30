// sd_writer.cpp: ODL1 microSD writer (sd_writer.h, docs/LOG_FORMAT.md sections 5 to 7).
#include <Arduino.h>
#include <SdFat.h>
#include <stdio.h>
#include <string.h>

#include "bus_scan.h"
#include "clock64.h"
#include "config.h"
#include "daqconfig.h"
#include "drivers.h"
#include "inputs.h"
#include "json_writer.h"
#include "log_format.h"
#include "pins.h"
#include "ring.h"
#include "sd_writer.h"
#include "sources.h"
#include "synth.h"
#include "util.h"

namespace sdw {
namespace {

SdFs s_sd;
FsFile s_file;
const SessionInfo *s_info = nullptr;

bool s_cardOk = false;
uint32_t s_mountGen = 0;                        // mountGeneration(): +1 per successful card start
MountInfo s_mount = {0, 0, 0, dcfg::kNoCard};   // the boot mount (mountCard, readConfigFile)
bool s_bootDone = false;                        // set by begin(): later attempts are the writer's retries
bool s_dirOk = false;
bool s_segOpen = false;
bool s_closed = false;
bool s_prealloc = false;
char s_dir[48] = {0};
uint32_t s_number = 0;
uint32_t s_nextIndex = 0;     // index of the next segment file to create
int32_t s_curSeg = -1;
uint32_t s_seq = 0;           // next block_seq, continuous across segments
uint64_t s_open0 = 0;
bool s_haveOpen0 = false;
uint64_t s_deadline = 0;
uint64_t s_nextSync = 0;
uint64_t s_nextRetry = 0;
uint64_t s_nextStall = 0;
uint64_t s_segBytes = 0;
uint32_t s_sdErrors = 0;
uint32_t s_failStreak = 0;
uint16_t s_dropCounter = 0;
uint32_t s_pendingLost[10] = {0};
const uint16_t kBaseFlags = cfg::kSynthetic ? odl::kFlagSynthetic : 0;

pack::BlockPacker s_packer;
DMAMEM uint8_t s_stage[cfg::kStageBlocks * odl::kBlockSize] __attribute__((aligned(32)));
uint32_t s_staged = 0;
// The header is about 5 kB, plus up to about 6 kB for the sensor configuration (bus map, scan list,
// problems and the DAQCONFIG.TXT text, at most 2 kB). Overflow would be reported as len 0.
constexpr uint32_t kJsonCap = 16384;
DMAMEM char s_json[kJsonCap];

void sdFailure(uint64_t now) {
  const uint32_t code = s_sd.sdErrorCode();
  const uint32_t data = s_sd.sdErrorData();
  src::pushEvent(now, odl::kEventSdError, (code & 0xFFu) | (data << 8));
  s_sdErrors++;
  s_staged = 0;   // unwritten blocks are discarded; their block_seq stays consumed (visible gap)
  if (s_segOpen) s_file.close();
  s_segOpen = false;
  s_curSeg = -1;
  s_failStreak++;
  if (s_failStreak >= 2) s_cardOk = false;   // re-initialise the card on the next attempt
  s_nextRetry = now + (s_failStreak > 1 ? cfg::kSdRetryUs : 0);
  inputs::setLedMode(inputs::LedMode::kSdDown);
}

void writeStaged() {
  if (!s_staged || !s_segOpen) return;
  const uint64_t t0 = clk::nowUs();
  if (cfg::kStallTest && t0 >= s_nextStall) {
    // ORBITAL_STALL_TEST: emulate a card that blocks a write for 250 ms every 10 s. The busy
    // wait is part of the measured write, so health sd_max_write_us shows it.
    s_nextStall = t0 + cfg::kStallPeriodUs;
    while (clk::nowUs() - t0 < cfg::kStallUs) {
    }
  }
  const size_t n = s_staged * odl::kBlockSize;
  const bool ok = s_file.write(s_stage, n) == n;
  const uint64_t now = clk::nowUs();
  inputs::noteSdWrite(static_cast<uint32_t>(now - t0));
  s_staged = 0;
  if (!ok) sdFailure(now);
}

// Finishes the current partial block (possibly empty) into the stage. Returns false when the
// segment closed because a write failed; the packer keeps its records for the next segment.
bool completeBlock(uint16_t extraFlags) {
  if (s_staged >= cfg::kStageBlocks) {
    writeStaged();
    if (!s_segOpen) return false;
  }
  s_packer.finish(s_stage + s_staged * odl::kBlockSize, s_info->id, s_seq, kBaseFlags | extraFlags, clk::nowUs());
  s_seq++;
  s_staged++;
  s_segBytes += odl::kBlockSize;
  return true;
}

bool addRecord(uint8_t type, uint16_t counter, uint64_t t, const uint8_t *payload) {
  if (!s_packer.fits(type, t) && !completeBlock(0)) return false;
  s_packer.add(type, counter, t, payload);
  return true;
}

void emitDrops(uint64_t now) {
  for (uint8_t ty = 1; ty < 10; ++ty) s_pendingLost[ty] += ring::takeLost(ty);
  for (uint8_t ty = 1; ty < 10; ++ty) {
    if (!s_pendingLost[ty]) continue;
    odl::DropPayload p;
    p.source_type = ty;
    p.lost = s_pendingLost[ty];
    if (!addRecord(odl::kTypeDrop, s_dropCounter, now, reinterpret_cast<const uint8_t *>(&p))) return;
    s_dropCounter++;
    s_pendingLost[ty] = 0;
  }
}

// Moves up to maxEntries ring entries into blocks. Returns false if the segment closed.
bool drain(uint32_t maxEntries) {
  ring::Entry e;
  for (uint32_t i = 0; i < maxEntries && ring::peek(e); ++i) {
    if (!addRecord(e.type, e.counter, e.t, e.payload)) return false;
    ring::pop(e);
  }
  return s_segOpen;
}

// ---------------------------------------------------------------------------
// Segment header JSON (keys sorted at every level)

// Configured rate as a JSON number ("416.0"), or null for a sensor switched off.
void rateJson(JsonWriter &j, uint16_t hz) {
  if (!hz) {
    j.kvNull("rate_hz");
    return;
  }
  char t[16];
  snprintf(t, sizeof(t), "%u.0", static_cast<unsigned>(hz));
  j.kvRaw("rate_hz", t);
}

// The sensor configuration (team rule, 2026-11-22): where it came from, why, every problem, the
// layout per role, what the boot-time scan found and the file text itself, so a log always says how
// the logger was configured. docs/LOG_FORMAT.md, "Sensor configuration".
void writeConfig(JsonWriter &j) {
  const dcfg::Result &c = dcfg::g_active;
  char t[24];
  j.key("config");
  j.beginObject();
  j.key("bus_load_pct");
  j.beginArray();
  for (uint8_t b = 0; b < 3; ++b) {
    snprintf(t, sizeof(t), "%u.%u", static_cast<unsigned>(c.loadTenths[b] / 10), static_cast<unsigned>(c.loadTenths[b] % 10));
    j.raw(t);
  }
  j.endArray();
  j.key("bus_map");
  j.beginObject();
  static const uint8_t kSortedRoles[drv::kDevCount] = {drv::kAxial, drv::kDrill, drv::kFrame, drv::kPower, drv::kTorque};
  for (uint8_t dev : kSortedRoles) {
    const drv::DeviceInfo &d = drv::g_dev[dev];
    j.key(dcfg::roleName(dev));
    j.beginObject();
    if (d.address >= 0) j.kvHex("address", static_cast<uint32_t>(d.address), 1);
    else j.kvNull("address");
    j.kv("bus", dcfg::busName(d.busCode));
    j.kv("note", d.matchNote);
    if (d.rateHz) j.kvU("rate_hz", d.rateHz);
    else j.kvNull("rate_hz");
    j.kv("status", drv::statusName(d.status));
    j.endObject();
  }
  j.endObject();
  // How the card started at boot: SdFat attempts and the SdFat error of the last failed one (firmware 0.3.1).
  j.key("card");
  j.beginObject();
  j.kvU("attempts", s_mount.attempts);
  j.kvHex("sd_error", s_mount.errorCode, 1);
  j.kvHex("sd_error_data", s_mount.errorData, 4);
  j.endObject();
  j.key("detected");
  j.beginArray();
  const scan::Result &s = scan::g_found;
  for (uint8_t i = 0; i < s.count; ++i) {
    const dcfg::ScanEntry &e = s.entries[i];
    j.beginObject();
    j.kvHex("address", e.address, 1);
    j.kv("bus", dcfg::busName(e.bus));
    if (e.address == 0x6A || e.address == 0x6B || e.address == 0x2A) j.kvHex("id", e.id, 1);
    else j.kvNull("id");
    j.kv("part", dcfg::kindName(e.kind));
    j.endObject();
  }
  for (uint8_t b = 0; b < 3; ++b) {
    if (!s.stopped[b]) continue;
    j.beginObject();
    j.kvNull("address");
    j.kv("bus", dcfg::busName(b));
    j.kvNull("id");
    j.kv("part", scan::kStoppedText);
    j.endObject();
  }
  j.endArray();
  j.kvU("detected_total", s.total);
  j.kvU("file_bytes", dcfg::g_fileLen);
  if (dcfg::g_fileLen) j.kv("file_text", dcfg::g_fileText);
  else j.kvNull("file_text");
  j.kvB("file_truncated", dcfg::g_fileTruncated);
  j.kvU("problem_count", c.problemCount);
  j.key("problems");
  j.beginArray();
  for (uint8_t i = 0; i < c.problemStored; ++i) {
    char line[dcfg::kProblemTextMax + 16];
    if (c.problems[i].line) snprintf(line, sizeof(line), "line %u: %s", static_cast<unsigned>(c.problems[i].line), c.problems[i].text);
    else snprintf(line, sizeof(line), "%s", c.problems[i].text);
    j.string(line);
  }
  j.endArray();
  if (!c.fromFile) j.kv("reason", dcfg::reasonText(c.reason));
  j.kv("reason_code", dcfg::reasonName(c.reason));
  j.key("selftest");
  j.beginObject();
  j.kvU("checks", dcfg::g_selftest.checks);
  j.kvU("failed", dcfg::g_selftest.failed);
  if (dcfg::g_selftest.firstFailed) j.kv("first_failed", dcfg::g_selftest.firstFailed);
  j.endObject();
  j.kv("source", c.fromFile ? "file" : "default");
  j.endObject();
}
// How each polled source is sampled, for the header (docs/LOG_FORMAT.md, "Status polling").
const char *samplingText(bool imu) {
  if (cfg::kSynthetic) return "SYNTHETIC: generated on a fixed time grid in interrupt context";
  return imu ? "status polling: STATUS_REG XLDA, then a 12-byte burst from OUTX_L_G; time = end of that status read"
             : "status polling: PU_CTRL CR, then a 3-byte burst from ADCO_B2; time = end of that status read";
}

void writeImuSource(JsonWriter &j, uint8_t dev, bool frame) {
  const drv::DeviceInfo &d = drv::g_dev[dev];
  const bool spi = d.busCode == dcfg::kSpi;
  j.key(d.name);
  j.beginObject();
  j.kvRaw("accel_mg_per_lsb", frame ? cfg::kFrameAccelMgPerLsb : cfg::kDrillAccelMgPerLsb);
  j.kvU("accel_range_g", frame ? 4 : 16);
  if (d.address >= 0) j.kvHex("address", static_cast<uint32_t>(d.address), 1);
  else j.kvNull("address");
  j.kv("bus", d.bus);
  j.key("config_readback");
  j.beginObject();
  for (uint8_t i = 0; i < d.nrb; ++i) j.kvHex(d.rbName[i], d.rbValue[i], d.rbBytes[i]);
  j.endObject();
  if (spi) j.kvU("cs_pin", pins::kDrillCs);
  j.kvRaw("gyro_mdps_per_lsb", cfg::kGyroMdpsPerLsb);
  j.kvU("gyro_range_dps", 500);
  j.key("identity");
  j.beginObject();
  if (d.hasIdentity) j.kvHex(d.identityName, d.identity, 1);
  j.endObject();
  j.kv("match", d.matchNote);
  if (d.note) j.kv("note", d.note);
  j.kv("part", d.part);
  j.kvU("poll_period_us", d.pollUs);
  j.kv("provenance", drv::provenance(dev));
  rateJson(j, d.rateHz);
  if (cfg::kSynthetic) j.kv("readback_note", "SYNTHETIC: readback values are the configured values, not read from hardware");
  j.kv("sampling", samplingText(true));
  if (spi) {
    j.kvU("spi_hz", cfg::kSpiHz);
    j.kvU("spi_mode", 3);
  }
  j.kv("status", drv::statusName(d.status));
  j.kvU("type", frame ? odl::kTypeFrameImu : odl::kTypeDrillImu);
  j.endObject();
}

void writeAdcSource(JsonWriter &j, uint8_t dev, uint8_t type) {
  const drv::DeviceInfo &d = drv::g_dev[dev];
  j.key(d.name);
  j.beginObject();
  if (d.address >= 0) j.kvHex("address", static_cast<uint32_t>(d.address), 1);
  else j.kvNull("address");
  j.kv("bus", d.bus);
  j.key("config_readback");
  j.beginObject();
  for (uint8_t i = 0; i < d.nrb; ++i) j.kvHex(d.rbName[i], d.rbValue[i], d.rbBytes[i]);
  j.endObject();
  j.kvU("counts_full_scale", static_cast<uint64_t>(odl::kAdcClip));
  j.kvU("gain", 128);
  j.key("identity");
  j.beginObject();
  if (d.hasIdentity) j.kvHex(d.identityName, d.identity, 1);
  j.endObject();
  j.kvRaw("ldo_v", "3.0");
  j.kv("match", d.matchNote);
  if (d.note) j.kv("note", d.note);
  j.kv("part", d.part);
  j.kvU("poll_period_us", d.pollUs);
  j.kv("provenance", drv::provenance(dev));
  rateJson(j, d.rateHz);
  if (cfg::kSynthetic) j.kv("readback_note", "SYNTHETIC: readback values are the configured values, not read from hardware");
  j.kv("sampling", samplingText(false));
  j.kv("status", drv::statusName(d.status));
  j.kvU("type", type);
  j.endObject();
}

void writePowerSource(JsonWriter &j) {
  const drv::DeviceInfo &d = drv::g_dev[drv::kPower];
  j.key("power");
  j.beginObject();
  if (d.address >= 0) j.kvHex("address", static_cast<uint32_t>(d.address), 1);
  else j.kvNull("address");
  j.kv("bus", d.bus);
  j.key("config_readback");
  j.beginObject();
  for (uint8_t i = 0; i < d.nrb; ++i) j.kvHex(d.rbName[i], d.rbValue[i], d.rbBytes[i]);
  j.endObject();
  j.key("identity");
  j.beginObject();
  j.endObject();
  j.kv("match", d.matchNote);
  if (d.note) j.kv("note", d.note);
  j.kv("part", d.part);
  j.kv("provenance", drv::provenance(drv::kPower));
  rateJson(j, d.rateHz);
  if (cfg::kSynthetic) j.kv("readback_note", "SYNTHETIC: readback values are the configured values, not read from hardware");
  j.key("scale");
  j.beginObject();
  j.kvNull("irms_a_per_lsb");
  j.kvNull("pactive_w_per_lsb");
  j.kvNull("pimag_var_per_lsb");
  j.kvNull("vrms_v_per_lsb");
  j.endObject();
  j.kv("scale_note", "depends on the fitted board divider and current range; set by host calibration");
  j.kv("status", drv::statusName(d.status));
  j.kvU("type", odl::kTypePower);
  j.endObject();
}

const char *simpleProv(bool realPresent) {
  if (cfg::kSynthetic) return "SYNTHETIC";
  return realPresent ? "REAL" : "ABSENT";
}

uint32_t buildHeader(uint32_t segIndex, uint32_t firstSeq, uint64_t openUs) {
  JsonWriter j(s_json, kJsonCap);
  const bool rpmPresent = cfg::kSynthetic || inputs::rpmCaptureOk();
  // Provenance summary over the declared sources that are not ABSENT.
  bool anyReal = false, anySynth = false;
  for (uint8_t i = 0; i < drv::kDevCount; ++i) {
    const char *p = drv::provenance(i);
    if (!strcmp(p, "REAL")) anyReal = true;
    if (!strcmp(p, "SYNTHETIC")) anySynth = true;
  }
  if (cfg::kSynthetic) anySynth = true;
  else anyReal = true;   // event, health and drop are REAL in the default build
  const char *summary = anyReal && anySynth ? "MIXED" : (anySynth ? "SYNTHETIC" : "REAL");

  j.beginObject();
  j.key("boot");
  j.beginObject();
  j.kvHex("reset_cause", s_info->resetCause, 4);
  j.endObject();
  j.kvU("clock_hz", odl::kClockHz);
  j.key("clock_source");
  j.beginObject();
  j.kvU("clksrc", clk::clockSource());
  j.kv("counter", "GPT1 32-bit, extended to 64 bits in software");
  j.kvB("input_check_ok", clk::ok());
  j.kvU("input_hz", clk::inputHz());
  j.kvU("prescaler", clk::prescaler() + 1);
  j.endObject();
  writeConfig(j);
  j.key("firmware");
  j.beginObject();
  j.kv("build", cfg::kBuildFlags);
  j.kv("name", cfg::kFirmwareName);
  j.kv("version", cfg::kFirmwareVersion);
  j.endObject();
  j.kvU("first_block_seq", firstSeq);
  j.kv("format", "ODL1");
  j.kvU("format_version", odl::kFormatVersion);
  if (cfg::kSynthetic) {
    j.key("generator");
    j.beginObject();
    j.key("faults");
    j.beginArray();
    j.endArray();
    j.kv("label", "SYNTHETIC data, not a measurement");
    j.kvU("seed", util::getLe32(s_info->id));
    j.kv("tool", "firmware ORBITAL_SYNTH=1 (interrupt-context generator, real ring and SD path)");
    j.kv("version", cfg::kFirmwareVersion);
    j.endObject();
  }
  j.key("golden");
  j.beginObject();
  j.kvHex("crc", s_info->golden.crc, 4);
  j.kvB("ok", s_info->golden.ok);
  j.endObject();
  j.key("pins");
  j.beginObject();
  j.kvU("drill_cs", pins::kDrillCs);
  j.kvU("hall", pins::kHall);
  j.kvU("mark", pins::kMarkButton);
  j.kvU("rpm", pins::kRpm);
  j.kv("status", "PROVISIONAL, not physically verified");
  j.kvU("status_led", pins::kStatusLed);
  j.kvU("stop", pins::kStopButton);
  j.kvU("sync_led", pins::kSyncLed);
  j.endObject();
  j.kv("provenance", summary);
  j.kvU("ring_bytes", cfg::kRingBytes);
  j.key("sampling");
  j.beginObject();
  j.kv("method", cfg::kSynthetic ? "SYNTHETIC fixed time grid" : "status polling, no data-ready wires");
  j.kvU("poll_tick_us", cfg::kPollTickUs);
  j.kv("timestamp", "64-bit clock at the completion of the status read that found new data; "
                    "power: the 50 Hz trigger; rpm: capture interrupt entry");
  j.endObject();
  j.kvU("segment_index", segIndex);
  j.kvU("segment_open_us", openUs);
  j.kvU("segment_preallocated_bytes", s_prealloc ? cfg::kSegmentPreallocBytes : 0);
  j.kvU("segment_seconds", odl::kSegmentSeconds);
  j.kv("session_id", s_info->idHex);
  j.kvU("session_number", s_number);
  j.key("sources");
  j.beginObject();
  writeAdcSource(j, drv::kAxial, odl::kTypeAxialAdc);
  writeImuSource(j, drv::kDrill, false);
  j.key("drop");
  j.beginObject();
  j.kv("provenance", simpleProv(true));
  j.kvNull("rate_hz");
  j.kvU("type", odl::kTypeDrop);
  j.endObject();
  j.key("event");
  j.beginObject();
  j.kv("provenance", simpleProv(true));
  j.kvNull("rate_hz");
  j.kvU("type", odl::kTypeEvent);
  j.endObject();
  writeImuSource(j, drv::kFrame, true);
  j.key("health");
  j.beginObject();
  if (cfg::kSynthetic) j.kv("note", "counters are measured on the real ring and SD path of the synthetic build");
  j.kv("provenance", simpleProv(true));
  j.kvRaw("rate_hz", "1.0");
  j.kvU("type", odl::kTypeHealth);
  j.endObject();
  writePowerSource(j);
  j.key("rpm");
  j.beginObject();
  j.kv("capture", cfg::kSynthetic ? "SYNTHETIC pulse train" : "FreqMeasureMulti, FlexPWM4_0_A capture, rising edge");
  j.kv("edge", "rising");
  j.kv("part", "motor driver pulse output");
  j.kvU("pin", pins::kRpm);
  j.kv("provenance", simpleProv(rpmPresent));
  if (cfg::kSynthetic) j.kvU("pulses_per_rev", synth::kPulsesPerRev);   // synthetic train only
  else j.kvNull("pulses_per_rev");                                       // unknown until bench test
  j.kvNull("rate_hz");
  j.kvU("tick_hz", cfg::kSynthetic ? 150000000UL : inputs::rpmTickHz());
  j.kv("time_note", "record time is the capture interrupt entry; first edge skipped; spans over 28 s saturate");
  j.kvU("type", odl::kTypeRpm);
  j.endObject();
  writeAdcSource(j, drv::kTorque, odl::kTypeTorqueAdc);
  j.endObject();
  j.key("sync_led");
  j.beginObject();
  j.kvU("bit_ms", cfg::kSyncBitMs);
  j.kvU("bits", cfg::kSyncBits);
  j.kvU("gap_ms", cfg::kSyncGapMs);
  j.kvU("period_s", cfg::kSyncPeriodMs / 1000);
  j.kvU("pin", pins::kSyncLed);
  j.kvU("start_ms", cfg::kSyncStartMs);
  j.kv("word", "(session_number & 0xFF) << 8 | (word_index & 0xFF), MSB first, LED on = 1");
  j.endObject();
  j.endObject();
  return j.overflow() ? 0 : j.length();
}

bool openSegment() {
  char path[72];
  snprintf(path, sizeof(path), "%s/SEG%04lu.odl", s_dir, static_cast<unsigned long>(s_nextIndex));
  const uint64_t tOpen = clk::nowUs();
  if (!s_file.open(path, O_RDWR | O_CREAT | O_TRUNC)) {
    sdFailure(tOpen);
    return false;
  }
  const uint32_t index = s_nextIndex++;
  s_prealloc = s_file.preAllocate(cfg::kSegmentPreallocBytes);
  const uint64_t now = clk::nowUs();
  if (!s_haveOpen0) {
    s_open0 = now;
    s_haveOpen0 = true;
  }
  s_deadline = s_open0 + ((now - s_open0) / cfg::kSegmentUs + 1) * cfg::kSegmentUs;
  s_segOpen = true;
  s_curSeg = static_cast<int32_t>(index);
  s_segBytes = 0;
  s_staged = 0;
  const uint32_t firstSeq = s_seq;
  uint32_t len = buildHeader(index, firstSeq, now);
  if (len == 0) {
    // Should never happen (buffer is about twice the header size); keep the file decodable.
    const int n = snprintf(s_json, kJsonCap,
                           "{\"clock_hz\":%lu,\"first_block_seq\":%lu,\"format\":\"ODL1\",\"format_version\":%u,"
                           "\"header_overflow\":true,\"provenance\":\"%s\",\"ring_bytes\":%lu,\"segment_index\":%lu,"
                           "\"segment_open_us\":%llu,\"segment_seconds\":%lu,\"session_id\":\"%s\",\"session_number\":%lu,"
                           "\"sources\":{}}",
                           static_cast<unsigned long>(odl::kClockHz), static_cast<unsigned long>(firstSeq),
                           static_cast<unsigned>(odl::kFormatVersion), cfg::kSynthetic ? "SYNTHETIC" : "REAL",
                           static_cast<unsigned long>(cfg::kRingBytes), static_cast<unsigned long>(index),
                           static_cast<unsigned long long>(now), static_cast<unsigned long>(odl::kSegmentSeconds),
                           s_info->idHex, static_cast<unsigned long>(s_number));
    len = n > 0 ? static_cast<uint32_t>(n) : 0;
  }
  uint32_t off = 0;
  uint32_t nblk = 0;
  do {
    const uint32_t chunk = len - off > odl::kPayloadCapacity ? odl::kPayloadCapacity : len - off;
    if (s_staged >= cfg::kStageBlocks) {
      writeStaged();
      if (!s_segOpen) return false;
    }
    const uint16_t flags = kBaseFlags | odl::kFlagHeader | (nblk ? odl::kFlagContinuation : 0);
    pack::headerBlock(s_stage + s_staged * odl::kBlockSize, s_info->id, s_seq, flags, now, s_json + off,
                      static_cast<uint16_t>(chunk));
    s_seq++;
    s_staged++;
    s_segBytes += odl::kBlockSize;
    off += chunk;
    nblk++;
  } while (off < len);
  writeStaged();
  if (!s_segOpen) return false;
  s_nextSync = now + cfg::kSyncIntervalUs;
  s_failStreak = 0;
  inputs::setLedMode(inputs::LedMode::kLogging);
  return true;
}

bool createSessionDir() {
  if (!s_sd.exists("/ODL") && !s_sd.mkdir("/ODL")) return false;
  FsFile dir;
  if (!dir.open("/ODL", O_RDONLY)) return false;
  uint32_t highest = 0;
  FsFile e;
  char name[64];
  while (e.openNext(&dir, O_RDONLY)) {
    if (e.isDir() && e.getName(name, sizeof(name)) && name[0] == 'S') {
      uint32_t v = 0;
      int k = 1;
      for (; k <= 5 && name[k] >= '0' && name[k] <= '9'; ++k) v = v * 10 + static_cast<uint32_t>(name[k] - '0');
      if (k == 6 && (name[6] == '_' || name[6] == 0) && v > highest) highest = v;
    }
    e.close();
  }
  dir.close();
  const uint32_t number = highest >= 99999 ? 99999 : highest + 1;
  snprintf(s_dir, sizeof(s_dir), "/ODL/S%05lu_%.8s", static_cast<unsigned long>(number), s_info->idHex);
  if (!s_sd.mkdir(s_dir)) return false;
  s_number = number;
  s_dirOk = true;
  inputs::setSessionNumber(number);
  return true;
}

// The SdFat error of a failed attempt, kept only for the boot mount (before begin()): the hello and the
// SD header report the boot, and must not change during it (docs/USB_PROTOCOL.md). Later card trouble
// shows in sd_ok, sd_errors and EVENT_SD_ERROR as before.
void noteMountError() {
  if (s_bootDone) return;
  s_mount.errorCode = s_sd.sdErrorCode();
  s_mount.errorData = s_sd.sdErrorData();
}

// One attempt to start the card and mount its FAT/exFAT volume, the only place SdFat is started (boot
// mount, writer retries).
uint8_t mountOnce() {
  if (!s_bootDone && s_mount.attempts < 255) s_mount.attempts++;
  if (!s_sd.cardBegin(SdioConfig(FIFO_SDIO))) {
    noteMountError();
    return dcfg::kNoCard;
  }
  if (!s_sd.volumeBegin()) {
    noteMountError();
    return dcfg::kReadError;   // the card answered but holds no readable FAT/exFAT volume
  }
  s_cardOk = true;
  s_mountGen++;
  return dcfg::kPresent;
}

void tryOpen(uint64_t now) {
  if (now < s_nextRetry) return;
  s_nextRetry = now + cfg::kSdRetryUs;
  if (!s_cardOk && mountOnce() != dcfg::kPresent) return;
  if (!s_dirOk && !createSessionDir()) {
    s_cardOk = false;
    return;
  }
  openSegment();
}

void rollover() {
  if (!completeBlock(odl::kFlagSegmentEnd)) return;
  writeStaged();
  if (!s_segOpen) return;
  const uint64_t now = clk::nowUs();
  const bool truncated = s_file.truncate();
  const bool closedOk = s_file.close();
  if (!truncated || !closedOk) {
    src::pushEvent(now, odl::kEventSdError, (s_sd.sdErrorCode() & 0xFFu) | (s_sd.sdErrorData() << 8));
    s_sdErrors++;
  }
  s_segOpen = false;
  s_curSeg = -1;
  openSegment();
}

}  // namespace

void mountCard() {
  s_mount = MountInfo{0, 0, 0, dcfg::kNoCard};
  for (uint8_t i = 0; i < cfg::kSdMountTries; ++i) {
    if (i) delay(cfg::kSdMountRetryMs);
    s_mount.state = mountOnce();
    if (s_mount.state == dcfg::kPresent) return;
  }
}

const MountInfo &mountInfo() { return s_mount; }

uint8_t readConfigFile(char *buf, uint32_t cap, uint32_t &len) {
  len = 0;
  // No second start here: mountCard() ran first in setup() with the writer's own SdFs object.
  if (!s_cardOk) return s_mount.state == dcfg::kReadError ? dcfg::kReadError : dcfg::kNoCard;
  char path[24];
  snprintf(path, sizeof(path), "/%s", dcfg::kFileName);
  FsFile f;
  if (!f.open(path, O_RDONLY)) {
    // SdFat reports "not found" and a failed directory read the same way (open() false); only the
    // card error code tells them apart (a successful mount leaves it at 0, SD_CARD_ERROR_NONE).
    const uint8_t code = s_sd.sdErrorCode();
    if (!code) return dcfg::kNoFile;
    s_mount.errorCode = code;
    s_mount.errorData = s_sd.sdErrorData();
    return dcfg::kReadError;
  }
  if (f.isDir()) {
    f.close();
    return dcfg::kReadError;
  }
  const int n = f.read(buf, cap);   // at most cap bytes: a bigger file is caught as "too big"
  f.close();
  if (n < 0) return dcfg::kReadError;
  len = static_cast<uint32_t>(n);
  return dcfg::kPresent;
}

void begin(const SessionInfo *info) {
  s_bootDone = true;
  s_info = info;
  s_packer.reset();
  if (cfg::kStallTest) s_nextStall = clk::nowUs() + cfg::kStallPeriodUs;
  if (!info->golden.ok) {
    // The encoder, struct packing or CRC is wrong: never write a log (LOG_FORMAT.md section 12).
    ring::setAccepting(false);
    inputs::setLedMode(inputs::LedMode::kGoldenFail);
    return;
  }
  s_nextRetry = 0;
  tryOpen(clk::nowUs());
}

void service() {
  if (s_closed || !s_info || !s_info->golden.ok) return;
  uint64_t now = clk::nowUs();
  if (!s_segOpen) {
    tryOpen(now);
    if (!s_segOpen) return;
  }
  emitDrops(now);
  if (!drain(cfg::kDrainEntriesPerPass)) return;
  now = clk::nowUs();
  if (now >= s_deadline || s_segBytes + (cfg::kStageBlocks + 2) * odl::kBlockSize > cfg::kSegmentPreallocBytes) {
    rollover();
    if (!s_segOpen) return;
  }
  if (s_staged >= cfg::kWriteBatchBlocks) {
    writeStaged();
    if (!s_segOpen) return;
  }
  if (now >= s_nextSync) {
    writeStaged();
    if (!s_segOpen) return;
    const uint64_t t0 = clk::nowUs();
    const bool ok = s_file.sync();
    const uint64_t t1 = clk::nowUs();
    inputs::noteSdWrite(static_cast<uint32_t>(t1 - t0));
    if (!ok) {
      sdFailure(t1);
      return;
    }
    inputs::noteSdSync();
    s_nextSync += cfg::kSyncIntervalUs;
    if (s_nextSync <= t1) s_nextSync = t1 + cfg::kSyncIntervalUs;
  }
}

void close(uint8_t reason) {
  if (s_closed) return;
  ring::setAccepting(false);                 // no producer may push after this point
  inputs::stopSyncLed();
  const bool logging = s_segOpen && s_info && s_info->golden.ok;
  if (logging) {
    emitDrops(clk::nowUs());
    while (s_segOpen && ring::used()) {
      if (!drain(cfg::kDrainEntriesPerPass)) break;
    }
  }
  // CLOSE is the last record of the session, immediately before the FINAL block.
  src::pushEvent(clk::nowUs(), odl::kEventClose, reason, true);
  if (logging && s_segOpen) {
    while (s_segOpen && ring::used()) {
      if (!drain(cfg::kDrainEntriesPerPass)) break;
    }
    if (s_segOpen && completeBlock(odl::kFlagSegmentEnd | odl::kFlagFinal)) {
      writeStaged();
      if (s_segOpen) {
        s_file.sync();
        s_file.truncate();
        s_file.close();
      }
    }
  }
  s_segOpen = false;
  s_curSeg = -1;
  s_closed = true;
  inputs::setLedMode(inputs::LedMode::kClosed);
}

bool closed() { return s_closed; }
bool sdOk() { return s_segOpen && !s_closed; }
int32_t segmentIndex() { return s_curSeg; }
uint32_t nextBlockSeq() { return s_seq; }
uint32_t sessionNumber() { return s_number; }
uint32_t sdErrors() { return s_sdErrors; }
SdFs &volume() { return s_sd; }
bool cardOk() { return s_cardOk; }
uint32_t mountGeneration() { return s_mountGen; }
// s_dir is "/ODL/S#####_xxxxxxxx" (createSessionDir); the name starts after "/ODL/".
const char *currentSessionName() { return s_dirOk ? s_dir + 5 : ""; }

}  // namespace sdw
