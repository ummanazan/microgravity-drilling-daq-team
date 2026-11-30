// usb_link.cpp: orbital-daq/2 hello, sample, health and event lines (usb_link.h).
#include <Arduino.h>
#include <stdarg.h>
#include <stdio.h>
#include <string.h>

#include "bus_scan.h"
#include "clock64.h"
#include "cmd_link.h"
#include "cmd_proto.h"
#include "config.h"
#include "daqconfig.h"
#include "drivers.h"
#include "i2c_engine.h"
#include "inputs.h"
#include "log_format.h"
#include "packer.h"
#include "ring.h"
#include "sd_writer.h"
#include "sources.h"
#include "usb_protocol.h"

namespace usb {
namespace {

const char *s_boot = "";
bool s_golden = false;
uint64_t s_nextHello = 0;
uint64_t s_nextHealth = 0;
uint64_t s_slotBase = 0;
uint64_t s_nextSlot = 0;     // index of the next 20 ms sample slot
uint64_t s_sequence = 0;
uint32_t s_dropped = 0;
bool s_started = false;
bool s_lastGenerated = false;   // previous slot produced a line (readings exist)
int s_waitLen = 0;              // firmware 0.4.1: length of a built line in s_line that waits for USB room
uint64_t s_waitSince = 0;
uint64_t s_waitLimit = 0;
DMAMEM char s_line[6144];

constexpr int kCrcSuffixChars = 10;          // "*%08lx\n"
constexpr uint64_t kLineWaitUs = 10000;      // a sample, health or event line waits at most this long for room
constexpr uint64_t kHelloWaitUs = 250000;    // a hello waits at most this long for room, then is dropped as before

// The only place bytes are written to USB. Frames buf[0..len) with the CRC suffix and writes it only if
// USB can take the whole line. Serial.availableForWrite() counts the core's free 2048-byte transmit buffers
// other than the one being filled, so a line that fits never makes the core's write wait. The room is checked
// before the CRC is computed, so a line that waits for room costs almost nothing per pass. Returns the bytes
// written, or 0.
int writeFramed(char *buf, int len, size_t cap) {
  if (len <= 0 || static_cast<size_t>(len) + kCrcSuffixChars + 1 > cap) return 0;
  const int total = len + kCrcSuffixChars;
  if (Serial.availableForWrite() < total) return 0;
  const uint32_t crc = pack::crc32(reinterpret_cast<const uint8_t *>(buf), static_cast<uint32_t>(len));
  snprintf(buf + len, cap - static_cast<size_t>(len), usbproto::kCrcSuffixFormat, static_cast<unsigned long>(crc));
  Serial.write(reinterpret_cast<const uint8_t *>(buf), static_cast<size_t>(total));
  return total;
}

// Telemetry line in s_line: written now if USB can take all of it; otherwise it waits (replies hold back,
// no other line is built) for at most `limit` us, then is dropped and counted (writeWaiting()).
int sendLine(int len, uint64_t limit = kLineWaitUs) {
  const int sent = writeFramed(s_line, len, sizeof(s_line));
  if (sent) return sent;
  if (len <= 0) {   // did not fit s_line (cannot happen; the contract tests check the worst cases)
    s_dropped++;
    return 0;
  }
  s_waitLen = len;
  s_waitSince = clk::nowUs();
  s_waitLimit = limit;
  return 0;
}

// The waiting line, if any: sent when USB has room, dropped and counted after its limit. Returns true when
// no line waits any more.
bool writeWaiting(uint64_t now) {
  if (!s_waitLen) return true;
  if (!writeFramed(s_line, s_waitLen, sizeof(s_line))) {
    if (now - s_waitSince < s_waitLimit) return false;
    s_dropped++;
  }
  s_waitLen = 0;
  return true;
}

int append(int len, const char *fmt, ...) __attribute__((format(printf, 2, 3)));
int append(int len, const char *fmt, ...) {
  if (len < 0 || static_cast<size_t>(len) >= sizeof(s_line)) return -1;
  va_list ap;
  va_start(ap, fmt);
  const int n = vsnprintf(s_line + len, sizeof(s_line) - static_cast<size_t>(len), fmt, ap);
  va_end(ap);
  if (n < 0 || static_cast<size_t>(len + n) >= sizeof(s_line)) return -1;
  return len + n;
}

const char *channelProvenance(const usbproto::Channel &c) {
  if (cfg::kSynthetic) return "SYNTHETIC";
  if (c.device == 255) return inputs::rpmCaptureOk() ? "REAL" : "ABSENT";
  return drv::provenance(c.device);
}

bool channelPresent(const usbproto::Channel &c) { return strcmp(channelProvenance(c), "ABSENT") != 0; }

// The rate the sensor really runs at (DAQCONFIG.TXT or the built-in default; 0 when switched off).
uint32_t sourceRateHz(const usbproto::Channel &c) {
  if (c.device < drv::kDevCount) return drv::g_dev[c.device].rateHz;
  return 0;   // RPM is event driven: one value per pulse
}

// Appends text as a JSON string (quotes and backslashes escaped, control characters as spaces).
int appendJsonString(int len, const char *text) {
  len = append(len, "%s", "\"");
  for (const char *s = text; *s && len > 0; ++s) {
    const char c = *s;
    if (c == '"' || c == '\\') len = append(len, "\\%c", c);
    else len = append(len, "%c", static_cast<unsigned char>(c) < 0x20 ? ' ' : c);
  }
  return append(len, "%s", "\"");
}

// "config", "bus_map" and "detected" (docs/USB_PROTOCOL.md, "Sensor configuration").
int appendSensorConfig(int len) {
  const dcfg::Result &c = dcfg::g_active;
  len = append(len, usbproto::kConfigHeadFormat, c.fromFile ? "file" : "default");
  if (!c.fromFile) len = append(len, usbproto::kConfigReasonFormat, dcfg::reasonText(c.reason));
  len = append(len, "%s", usbproto::kConfigProblemsHead);
  for (uint8_t i = 0; i < c.problemStored && i < usbproto::kHelloMaxProblems; ++i) {
    char line[dcfg::kProblemTextMax + 16];
    if (c.problems[i].line) snprintf(line, sizeof(line), "line %u: %s", static_cast<unsigned>(c.problems[i].line), c.problems[i].text);
    else snprintf(line, sizeof(line), "%s", c.problems[i].text);
    if (i) len = append(len, "%s", ",");
    len = appendJsonString(len, line);
  }
  const scan::Result &s = scan::g_found;
  const sdw::MountInfo &card = sdw::mountInfo();
  len = append(len, usbproto::kConfigTailFormat, static_cast<unsigned>(c.problemCount),
               c.loadTenths[0] / 10U, c.loadTenths[0] % 10U, c.loadTenths[1] / 10U, c.loadTenths[1] % 10U,
               c.loadTenths[2] / 10U, c.loadTenths[2] % 10U, static_cast<unsigned>(dcfg::g_selftest.checks),
               static_cast<unsigned>(dcfg::g_selftest.failed), static_cast<unsigned>(s.total),
               static_cast<unsigned>(card.attempts), static_cast<unsigned>(card.errorCode),
               static_cast<unsigned long>(card.errorData));
  len = append(len, "%s", usbproto::kBusMapHead);
  for (uint8_t dev = 0; dev < drv::kDevCount; ++dev) {
    const drv::DeviceInfo &d = drv::g_dev[dev];
    char address[16];
    if (d.address >= 0) snprintf(address, sizeof(address), "\"0x%02X\"", static_cast<unsigned>(d.address));
    else snprintf(address, sizeof(address), "null");
    if (dev) len = append(len, "%s", ",");
    len = append(len, usbproto::kBusMapEntryFormat, dcfg::roleName(dev), dcfg::busName(d.busCode), address,
                 static_cast<unsigned>(d.rateHz), drv::statusName(d.status));
    len = appendJsonString(len, d.matchNote);
    len = append(len, "%s", usbproto::kBusMapEntryTail);
  }
  len = append(len, "%s", usbproto::kDetectedHead);
  // A bus whose scan stopped is listed first (it explains missing parts), then what answered; at most
  // kHelloMaxDetected lines in all, so the hello always fits the USB buffer. The SD header lists everything.
  uint8_t shown = 0;
  for (uint8_t b = 0; b < 3 && shown < usbproto::kHelloMaxDetected; ++b) {
    if (!s.stopped[b]) continue;
    if (shown++) len = append(len, "%s", ",");
    len = append(len, usbproto::kDetectedEntryFormat, dcfg::busName(b), "null", scan::kStoppedText);
  }
  for (uint8_t i = 0; i < s.count && shown < usbproto::kHelloMaxDetected; ++i) {
    char address[16];
    snprintf(address, sizeof(address), "\"0x%02X\"", static_cast<unsigned>(s.entries[i].address));
    if (shown++) len = append(len, "%s", ",");
    len = append(len, usbproto::kDetectedEntryFormat, dcfg::busName(s.entries[i].bus), address,
                 dcfg::kindName(s.entries[i].kind));
  }
  return len;
}

// "imu_freq_fine" (firmware 0.4.0): each IMU's INTERNAL_FREQ_FINE as a signed decimal, or null.
int appendImuTrim(int len) {
  char trim[2][8];
  for (uint8_t i = 0; i < 2; ++i) {
    const drv::DeviceInfo &d = drv::g_dev[i == 0 ? drv::kFrame : drv::kDrill];
    if (d.freqFineKnown && d.status == drv::Status::kFound) snprintf(trim[i], sizeof(trim[i]), "%d", static_cast<int>(d.freqFine));
    else snprintf(trim[i], sizeof(trim[i]), "null");
  }
  return append(len, usbproto::kImuTrimFormat, trim[0], trim[1]);
}

void sendHello() {
  int len = append(0, usbproto::kHelloHeadFormat, cfg::kDeviceId, s_boot, cfg::kFirmwareName, cfg::kFirmwareVersion,
                   static_cast<unsigned>(odl::kFormatVersion), static_cast<unsigned long>(sdw::sessionNumber()),
                   sdw::sdOk() ? "true" : "false", s_golden ? "true" : "false",
                   cfg::kSynthetic ? "SYNTHETIC" : "LIVE");
  for (uint32_t i = 0; i < usbproto::kChannelCount && len > 0; ++i) {
    const usbproto::Channel &c = usbproto::kChannels[i];
    if (i) len = append(len, "%s", usbproto::kChannelSeparator);
    len = append(len, usbproto::kChannelFormat, c.id, c.name, c.unit, static_cast<unsigned long>(cfg::kUsbRateHz),
                 static_cast<unsigned long>(sourceRateHz(c)), channelProvenance(c), c.scale, c.scaledUnit);
  }
  len = append(len, "%s", usbproto::kChannelsEnd);
  len = appendSensorConfig(len);
  len = append(len, "%s", usbproto::kDetectedTail);
  len = appendImuTrim(len);
  const cmdp::SelfTestResult &self = cmd::selftest();
  len = append(len, usbproto::kCommandsFormat, cmd::enabled() ? "true" : "false", static_cast<unsigned>(self.checks),
               static_cast<unsigned>(self.failed));
  len = append(len, "%s", usbproto::kHelloTail);
  sendLine(len, kHelloWaitUs);
}

bool fieldValue(const src::Latest &l, usbproto::Field f, int32_t &sv, uint32_t &uv, uint64_t &t) {
  using namespace usbproto;
  if (f <= kFrameGz) {
    if (!l.imuValid[0]) return false;
    sv = l.imu[0][f - kFrameAx];
    t = l.imuT[0];
  } else if (f <= kDrillGz) {
    if (!l.imuValid[1]) return false;
    sv = l.imu[1][f - kDrillAx];
    t = l.imuT[1];
  } else if (f == kAxialCounts || f == kTorqueCounts) {
    const int k = f == kAxialCounts ? 0 : 1;
    if (!l.adcValid[k]) return false;
    sv = l.adc[k];
    t = l.adcT[k];
  } else if (f == kPowerReg20 || f == kPowerReg21) {
    if (!l.powerValid) return false;
    uv = l.power[f == kPowerReg20 ? 0 : 1];
    t = l.powerT;
  } else {
    if (!l.rpmValid) return false;
    uv = l.rpmPeriod;
    t = l.rpmT;
  }
  return true;
}

bool anyChannelPresent() {
  for (uint32_t i = 0; i < usbproto::kChannelCount; ++i) {
    if (channelPresent(usbproto::kChannels[i])) return true;
  }
  return false;
}

// Builds and sends one sample line. Returns false when no channel has a reading yet (no line is
// generated and the sequence does not advance); true when a line was generated, sent or not.
bool sendSample(uint64_t sequence) {
  src::Latest l;
  src::snapshot(l);
  // Values first, so timestamp_us can be the newest underlying reading.
  char values[1024];
  int vlen = 0;
  uint64_t newest = 0;
  bool any = false;
  for (uint32_t i = 0; i < usbproto::kChannelCount; ++i) {
    const usbproto::Channel &c = usbproto::kChannels[i];
    if (!channelPresent(c)) continue;   // ABSENT channels are omitted
    int32_t sv = 0;
    uint32_t uv = 0;
    uint64_t t = 0;
    if (!fieldValue(l, c.field, sv, uv, t)) continue;   // no reading yet: nothing invented
    char item[64];
    const int n = c.isUnsigned ? snprintf(item, sizeof(item), usbproto::kSampleUnsignedFormat, c.id,
                                          static_cast<unsigned long>(uv))
                               : snprintf(item, sizeof(item), usbproto::kSampleSignedFormat, c.id,
                                          static_cast<long>(sv));
    if (n < 0 || static_cast<size_t>(n) >= sizeof(item)) continue;
    const int m = snprintf(values + vlen, sizeof(values) - static_cast<size_t>(vlen), "%s%s", any ? "," : "", item);
    if (m < 0 || static_cast<size_t>(vlen + m) >= sizeof(values)) break;
    vlen += m;
    any = true;
    if (t > newest) newest = t;
  }
  if (!any) return false;
  int len = append(0, usbproto::kSampleHeadFormat, s_boot, static_cast<unsigned long long>(sequence),
                   static_cast<unsigned long long>(newest));
  len = append(len, "%s", values);
  len = append(len, "%s", usbproto::kSampleTail);
  sendLine(len);
  return true;
}

void sendHealth(uint64_t now) {
  // Polling diagnostics per polled sensor (frame, drill, axial, torque), cumulative since boot.
  unsigned long empty[4];
  unsigned long missed[4];
  for (uint8_t i = 0; i < 4; ++i) {
    empty[i] = src::emptyPolls(i);
    missed[i] = src::missedSamples(i);
  }
  const int len = append(0, usbproto::kHealthFormat, s_boot, static_cast<unsigned long long>(now),
                         static_cast<unsigned long>(ring::highWater()), static_cast<unsigned long>(ring::totalDrops()),
                         static_cast<unsigned>(i2c::errors(i2c::kBus0)), static_cast<unsigned>(i2c::errors(i2c::kBus1)),
                         static_cast<unsigned>(i2c::errors(i2c::kBus2)), sdw::sdOk() ? "true" : "false",
                         static_cast<unsigned long>(inputs::takeSdMaxWriteUsb()), static_cast<unsigned long>(s_dropped),
                         static_cast<unsigned long>(sdw::nextBlockSeq()), static_cast<long>(sdw::segmentIndex()),
                         static_cast<unsigned long>(sdw::sdErrors()), empty[0], empty[1], empty[2], empty[3], missed[0],
                         missed[1], missed[2], missed[3], static_cast<unsigned long>(cmd::okCount()),
                         static_cast<unsigned long>(cmd::rejectedCount()),
                         static_cast<unsigned long long>(cmd::bytesSent()), static_cast<unsigned long>(cmd::pauses()),
                         static_cast<unsigned long>(cmd::aborted()));
  sendLine(len);
}

void sendEvent(const src::UsbEvent &e) {
  const int len = append(0, usbproto::kEventFormat, s_boot, static_cast<unsigned long long>(e.t),
                         static_cast<unsigned>(e.code), static_cast<unsigned long>(e.arg));
  sendLine(len);
}

}  // namespace

void begin(const char *bootIdHex, bool goldenOk) {
  s_boot = bootIdHex;
  s_golden = goldenOk;
  const uint64_t now = clk::nowUs();
  s_nextHello = now;   // hello at boot
  s_nextHealth = now + cfg::kUsbHealthUs;
  s_slotBase = now;
  s_nextSlot = 1;
  s_started = true;
}

void service() {
  if (!s_started) return;
  const uint64_t now = clk::nowUs();
  s_dropped += src::usbEventsLost();
  // A line that is waiting for room goes first; nothing new is built until it is sent or dropped (0.4.1).
  if (!writeWaiting(now)) return;
  src::UsbEvent e;
  while (src::popUsbEvent(e)) {
    sendEvent(e);
    if (s_waitLen) return;
  }
  if (now >= s_nextHello) {
    // A hello that does not fit yet (command replies just filled the buffers) waits up to kHelloWaitUs with
    // replies held back, as in 0.4.0; with no room after that it is dropped and counted.
    sendHello();
    s_nextHello = now + cfg::kUsbHelloUs;
    if (s_waitLen) return;
  }
  if (now >= s_nextHealth) {
    sendHealth(now);
    s_nextHealth += cfg::kUsbHealthUs;
    if (s_nextHealth <= now) s_nextHealth = now + cfg::kUsbHealthUs;
    if (s_waitLen) return;
  }
  const uint64_t slotNow = (now - s_slotBase) / cfg::kUsbSampleUs;
  if (slotNow >= s_nextSlot) {
    // Slots that elapsed while the main loop was busy (SD write) count as generated and dropped.
    const uint64_t missed = slotNow - s_nextSlot;
    if (missed && s_lastGenerated && anyChannelPresent()) {
      s_sequence += missed;
      s_dropped += static_cast<uint32_t>(missed);
    }
    s_lastGenerated = sendSample(s_sequence);
    if (s_lastGenerated) s_sequence++;
    s_nextSlot = slotNow + 1;
  }
}

bool sendReply(char *buf, int len, size_t cap) {
  if (!s_started || s_waitLen) return false;
  return writeFramed(buf, len, cap) > 0;
}

bool telemetryWaiting() { return s_waitLen != 0; }

}  // namespace usb
