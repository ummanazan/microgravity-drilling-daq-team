// drivers.cpp: ISM330DHCX, NAU7802 and ACS37800 bring-up, and the status-polling scheduler
// (drivers.h).
//
// How a polled sample is taken (no data-ready wires; team rule, 2026-11-22):
//   1. The poll timer (pollTick, every cfg::kPollTickUs) counts ticks per sensor. When a sensor's
//      poll period has passed it sets that sensor's `due` flag and pends the sensor's bus interrupt.
//   2. The bus interrupt (i2c_engine.cpp) asks pickJob() what to do next. pickJob() prefers, in
//      order: a data read for a sample already found, the 50 Hz power read, then a due status poll.
//   3. A status poll reads one byte: ISM330DHCX STATUS_REG (bit XLDA) or NAU7802 PU_CTRL (bit CR).
//      When it finishes, jobDone() takes the time from the 64-bit clock. If the bit says "new data",
//      that time becomes the sample's timestamp and src::slotRequest() assigns the counter (and
//      notices missed samples); the data read is then picked straight away. If not, the poll is
//      counted as empty.
//   4. The data read finishes and jobDone() pushes the record into the ring.
// The timestamp error this rule gives is described in docs/LOG_FORMAT.md, "Status polling".
//
// Which bus, address and rate each sensor uses is decided at boot (firmware 0.3.0): begin() gets the
// effective layout from daqconfig (DAQCONFIG.TXT or the built-in defaults) and the boot-time scan
// (bus_scan), matches each role with dcfg::matchRole(), and only then sets the parts up.
#include <Arduino.h>
#include <IntervalTimer.h>
#include <SPI.h>
#include <stdio.h>
#include <string.h>

#include "bus_scan.h"
#include "clock64.h"
#include "config.h"
#include "daqconfig.h"
#include "drivers.h"
#include "i2c_engine.h"
#include "log_format.h"
#include "pins.h"
#include "sources.h"
#include "util.h"

namespace drv {

DeviceInfo g_dev[kDevCount];

namespace {

// ISM330DHCX registers, ST DS13012 Rev 7 section 8 (register mapping) and section 9.
constexpr uint8_t kImuWhoAmIReg = 0x0F;    // 9.11 WHO_AM_I (0Fh)
constexpr uint8_t kImuCtrl1Xl = 0x10;      // 9.12 CTRL1_XL (10h)
constexpr uint8_t kImuCtrl2G = 0x11;       // 9.13 CTRL2_G (11h)
constexpr uint8_t kImuCtrl3C = 0x12;       // 9.14 CTRL3_C (12h); bit 0 SW_RESET, self-clearing
constexpr uint8_t kImuStatusReg = 0x1E;    // 9.26 STATUS_REG (1Eh): XLDA bit 0, GDA bit 1, TDA bit 2
constexpr uint8_t kImuOutxLG = 0x22;       // 9.28 OUTX_L_G (22h): 12-byte burst gyro X,Y,Z then accel X,Y,Z
constexpr uint8_t kImuFreqFine = 0x63;     // 9.52 INTERNAL_FREQ_FINE (63h): ODR error, 0.15 % per LSB
constexpr uint8_t kImuSwReset = 0x01;

// NAU7802 registers, Nuvoton NAU7802 Rev 1.7 section 11.
constexpr uint8_t kNauPuCtrl = 0x00;       // 11.1 PU_CTRL
constexpr uint8_t kNauCtrl1 = 0x01;        // 11.2 CTRL1
constexpr uint8_t kNauCtrl2 = 0x02;        // 11.3 CTRL2
constexpr uint8_t kNauOcal1 = 0x03;        // 11.4: 3 bytes, offset calibration result
constexpr uint8_t kNauAdco = 0x12;         // 11.9 ADCO_B2, B1, B0 (0x12 to 0x14), 3-byte burst read
constexpr uint8_t kNauAdcReg = 0x15;
constexpr uint8_t kNauRevision = 0x1F;
constexpr uint8_t kPuRr = 0x01;
constexpr uint8_t kPuPud = 0x02;
constexpr uint8_t kPuPua = 0x04;
constexpr uint8_t kPuPur = 0x08;
constexpr uint8_t kPuAvdds = 0x80;
constexpr uint8_t kCtrl2Cals = 0x04;
constexpr uint8_t kCtrl2CalErr = 0x08;

// ACS37800 registers (read only in this firmware)
constexpr uint8_t kAcsReg20 = 0x20;        // vrms [15:0], irms [31:16]
constexpr uint8_t kAcsReg21 = 0x21;        // pactive [15:0], pimag [31:16]
constexpr uint8_t kAcsEepromFirst = 0x0B;
constexpr uint8_t kAcsEepromLast = 0x0F;

SPISettings s_spi(cfg::kSpiHz, MSBFIRST, SPI_MODE3);
IntervalTimer s_pollTimer;

volatile bool s_adcFirst[2] = {true, true};
// Address each role was found at (set by begin(), used by startSampling()), and the power sensor's bus.
uint8_t s_addr[kDevCount] = {0, 0, 0, 0, 0};
uint8_t s_powerBus = i2c::kBus0;
uint8_t s_powerAddr = 0;

// The default-rate register values in config.h must equal what the rate formulas give.
static_assert(((dcfg::imuOdrCode(cfg::kFrameHz) << 4) | cfg::kFrameAccelFsBits) == cfg::kFrameCtrl1Xl, "frame CTRL1_XL");
static_assert(((dcfg::imuOdrCode(cfg::kFrameHz) << 4) | cfg::kGyroFsBits) == cfg::kFrameCtrl2G, "frame CTRL2_G");
static_assert(((dcfg::imuOdrCode(cfg::kDrillHz) << 4) | cfg::kDrillAccelFsBits) == cfg::kDrillCtrl1Xl, "drill CTRL1_XL");
static_assert(((dcfg::imuOdrCode(cfg::kDrillHz) << 4) | cfg::kGyroFsBits) == cfg::kDrillCtrl2G, "drill CTRL2_G");
static_assert((dcfg::nauCrsCode(cfg::kAdcHz) << 4) == cfg::kAdcCtrl2, "NAU7802 CTRL2");
static_assert(dcfg::pollTicks(cfg::kFrameHz) == cfg::kFramePollTicks, "frame poll period");
static_assert(dcfg::pollTicks(cfg::kDrillHz) == cfg::kDrillPollTicks, "drill poll period");
static_assert(dcfg::pollTicks(cfg::kAdcHz) == cfg::kAdcPollTicks, "ADC poll period");

// One entry per polled sensor (indexed by DevIndex kFrame..kTorque, which equal src::SourceIndex).
struct Poller {
  bool active;            // device FOUND, so it is polled
  bool onSpi;             // drill IMU in the ORBITAL_DRILL_IMU_SPI build: polled by isrDrillSpiPoll
  uint8_t bus;            // i2c::BusId
  uint8_t addr;           // 7-bit I2C address
  uint8_t statusReg;      // register that holds the "new data" bit
  uint8_t readyMask;      // the "new data" bit
  uint8_t dataReg;        // first data register of the burst
  uint8_t dataLen;        // bytes in one data burst
  uint16_t periodTicks;   // poll period in timer ticks
  uint16_t ticks;         // ticks since the last poll (poll timer only)
  volatile bool due;      // set by the poll timer, cleared when the status read is started
};
constexpr uint8_t kPolled = 4;
Poller s_poll[kPolled];
// Priority when several jobs wait on one bus: the drill IMU has the shortest period, so it goes first.
constexpr uint8_t kPollOrder[kPolled] = {kDrill, kFrame, kAxial, kTorque};

struct ImuLink {
  bool spi;
  uint8_t bus;
  uint8_t addr;
};

void spiRead(uint8_t reg, uint8_t *dst, uint8_t n) {
  uint8_t buf[16];
  // DS13012 5.1.2: the first bit sent (the MSb) is RW, 1 = read; then the 7-bit address. Mode 3.
  buf[0] = static_cast<uint8_t>(reg | 0x80);
  memset(buf + 1, 0, n);
  SPI.beginTransaction(s_spi);
  digitalWriteFast(pins::kDrillCs, LOW);
  SPI.transfer(buf, static_cast<size_t>(n) + 1);
  digitalWriteFast(pins::kDrillCs, HIGH);
  SPI.endTransaction();
  memcpy(dst, buf + 1, n);
}

void spiWrite(uint8_t reg, uint8_t value) {
  uint8_t buf[2] = {static_cast<uint8_t>(reg & 0x7F), value};
  SPI.beginTransaction(s_spi);
  digitalWriteFast(pins::kDrillCs, LOW);
  SPI.transfer(buf, 2);
  digitalWriteFast(pins::kDrillCs, HIGH);
  SPI.endTransaction();
}

bool imuRead(const ImuLink &l, uint8_t reg, uint8_t *dst, uint8_t n) {
  if (l.spi) {
    spiRead(reg, dst, n);
    return true;
  }
  return i2c::readRegs(l.bus, l.addr, reg, dst, n);
}

bool imuWrite(const ImuLink &l, uint8_t reg, uint8_t value) {
  if (l.spi) {
    spiWrite(reg, value);
    return true;
  }
  return i2c::writeReg(l.bus, l.addr, reg, value);
}

void addReadback(DeviceInfo &d, const char *name, uint32_t value, uint8_t bytes) {
  if (d.nrb >= kMaxReadback) return;
  d.rbName[d.nrb] = name;
  d.rbValue[d.nrb] = value;
  d.rbBytes[d.nrb] = bytes;
  d.nrb++;
}

void resetInfo(DeviceInfo &d, const char *name, const char *part, const dcfg::RoleConfig &rc, int16_t address,
               bool polled) {
  d.name = name;
  d.part = part;
  d.bus = dcfg::headerBusName(rc.bus);
  d.busCode = rc.bus;
  d.address = address;
  d.rateHz = rc.rateHz;
  d.pollUs = (polled && rc.bus != dcfg::kNone) ? dcfg::pollTicks(rc.rateHz) * cfg::kPollTickUs : 0;
  d.matchNote[0] = 0;
  d.status = Status::kNotProbed;
  d.hasIdentity = false;
  d.identityName = "";
  d.identity = 0;
  d.nrb = 0;
  d.note = nullptr;
  d.freqFineKnown = false;
  d.freqFine = 0;
}

// Why a part's setup did not end FOUND (firmware 0.3.1): the first register that did not answer, did
// not hold the identity byte, or did not read back what was written. begin() appends it to the match
// note with dcfg::setupNote(), so the hello and the SD header name the register.
struct SetupFail {
  uint8_t failure;      // dcfg::SetupFailure
  const char *reg;      // register name as in the datasheet
  uint8_t regAddress;
  uint8_t got;
  uint8_t expected;
};

Status failWith(SetupFail &f, uint8_t failure, const char *reg, uint8_t regAddress, uint8_t got = 0,
                uint8_t expected = 0) {
  f = SetupFail{failure, reg, regAddress, got, expected};
  return failure == dcfg::kSetupNoAnswer ? Status::kSetupFailed
                                         : (failure == dcfg::kSetupWrongId ? Status::kWrongId : Status::kConfigMismatch);
}

// One register expected to read back a value (the comparison mask hides read-only status bits).
struct Expect {
  const char *name;
  uint8_t reg;
  uint8_t got;
  uint8_t want;
  uint8_t mask;
};

// The first register of `e` whose (masked) value differs from what was written, or nullptr.
const Expect *firstMismatch(const Expect *e, uint8_t n) {
  for (uint8_t i = 0; i < n; ++i) {
    if ((e[i].got & e[i].mask) != (e[i].want & e[i].mask)) return &e[i];
  }
  return nullptr;
}

// Identity, software reset, configuration and readback for one ISM330DHCX.
Status initImu(DeviceInfo &d, const ImuLink &l, uint8_t ctrl1, uint8_t ctrl2, SetupFail &f) {
  uint8_t who = 0;
  if (!imuRead(l, kImuWhoAmIReg, &who, 1)) return failWith(f, dcfg::kSetupNoAnswer, "WHO_AM_I", kImuWhoAmIReg);
  if (l.spi && (who == 0x00 || who == 0xFF)) return Status::kAbsent;   // MISO idle level: nothing on SPI
  d.hasIdentity = true;
  d.identityName = "WHO_AM_I";
  d.identity = who;
  if (who != cfg::kImuWhoAmI) {
    d.note = "WHO_AM_I is not 0x6B: not an ISM330DHCX (this firmware supports only the ISM330DHCX)";
    return failWith(f, dcfg::kSetupWrongId, "WHO_AM_I", kImuWhoAmIReg, who, cfg::kImuWhoAmI);
  }
  Status result = Status::kConfigMismatch;
  for (int attempt = 0; attempt < 2; ++attempt) {
    d.nrb = 0;
    imuWrite(l, kImuCtrl3C, kImuSwReset);   // SW_RESET; the bit clears itself when the reset is done
    for (int i = 0; i < 20; ++i) {
      uint8_t c3 = kImuSwReset;
      delay(1);
      if (imuRead(l, kImuCtrl3C, &c3, 1) && !(c3 & kImuSwReset)) break;
    }
    // After reset both sensors are powered down (ODR 0000) at +-2 g / 250 dps, so every value is
    // written and read back; the header records what the part actually holds.
    imuWrite(l, kImuCtrl3C, cfg::kImuCtrl3C);
    imuWrite(l, kImuCtrl1Xl, ctrl1);
    imuWrite(l, kImuCtrl2G, ctrl2);
    Expect e[3] = {{"CTRL1_XL", kImuCtrl1Xl, 0, ctrl1, 0xFF}, {"CTRL2_G", kImuCtrl2G, 0, ctrl2, 0xFF},
                   {"CTRL3_C", kImuCtrl3C, 0, cfg::kImuCtrl3C, 0xFF}};
    uint8_t fine = 0;
    const Expect *silent = nullptr;   // first register that did not answer
    for (Expect &x : e) {
      if (!imuRead(l, x.reg, &x.got, 1) && !silent) silent = &x;
    }
    const bool fineOk = imuRead(l, kImuFreqFine, &fine, 1);
    // Sorted key order for the header JSON. INTERNAL_FREQ_FINE is the chip's own ODR error (two's
    // complement, 0.15 % per LSB): recorded, never compared, and not needed to log. Firmware 0.4.0: a failed
    // read of it no longer fails the setup (0.2.0 to 0.3.1 ended SETUP_FAILED and did not log the IMU); the
    // key is left out of the readback and the trim is reported as unknown (hello imu_freq_fine null).
    addReadback(d, "CTRL1_XL", e[0].got, 1);
    addReadback(d, "CTRL2_G", e[1].got, 1);
    addReadback(d, "CTRL3_C", e[2].got, 1);
    if (fineOk) addReadback(d, "INTERNAL_FREQ_FINE", fine, 1);
    d.freqFineKnown = fineOk;
    d.freqFine = static_cast<int8_t>(fine);
    if (silent) {
      result = failWith(f, dcfg::kSetupNoAnswer, silent->name, silent->reg);
    } else if (const Expect *bad = firstMismatch(e, 3)) {
      result = failWith(f, dcfg::kSetupNotKept, bad->name, bad->reg, bad->got, bad->want);
    } else {
      uint8_t discard[12];
      imuRead(l, kImuOutxLG, discard, 12);   // clear any stale "new data" bits before polling starts
      if (!fineOk) d.note = "INTERNAL_FREQ_FINE (0x63) did not answer: logged, clock trim unknown";
      return Status::kFound;
    }
  }
  return result;
}

Status initNau(DeviceInfo &d, uint8_t bus, uint8_t ctrl2, SetupFail &f) {
  const uint8_t a = pins::kNau7802Addr;
  uint8_t rev = 0;
  // Reset and power up before the identity read: REVISION_ID is not valid on a sleeping chip (bus_scan.h).
  if (!scan::readNauRevision(bus, a, rev)) return failWith(f, dcfg::kSetupNoAnswer, "REVISION_ID", kNauRevision);
  d.hasIdentity = true;
  d.identityName = "REVISION_ID";
  d.identity = rev;
  if ((rev & 0x0F) != 0x0F) {
    return failWith(f, dcfg::kSetupWrongId, "REVISION_ID[3:0]", kNauRevision, static_cast<uint8_t>(rev & 0x0F), 0x0F);
  }
  Status result = Status::kConfigMismatch;
  for (int attempt = 0; attempt < 2; ++attempt) {
    d.nrb = 0;
    d.note = nullptr;
    // Power-on sequence (datasheet 9.1): register reset, power up digital, wait for PUR,
    // select the internal LDO, power up analog, configure, start conversions, calibrate.
    i2c::writeReg(bus, a, kNauPuCtrl, kPuRr);
    delay(1);
    i2c::writeReg(bus, a, kNauPuCtrl, kPuPud);
    uint8_t pu = 0;
    for (int i = 0; i < 100; ++i) {
      delay(1);
      if (i2c::readRegs(bus, a, kNauPuCtrl, &pu, 1) && (pu & kPuPur)) break;
    }
    i2c::writeReg(bus, a, kNauPuCtrl, kPuAvdds | kPuPua | kPuPud);
    i2c::writeReg(bus, a, kNauCtrl1, cfg::kAdcCtrl1);
    i2c::writeReg(bus, a, kNauCtrl2, ctrl2);
    i2c::writeReg(bus, a, kNauAdcReg, cfg::kAdcRegAdc);
    delay(10);   // LDO and analog front end settle
    i2c::writeReg(bus, a, kNauPuCtrl, cfg::kAdcPuCtrl);
    delay(20);
    // Internal offset calibration (CALMOD 00). CALS clears when done; CAL_ERR flags failure.
    i2c::writeReg(bus, a, kNauCtrl2, static_cast<uint8_t>(ctrl2 | kCtrl2Cals));
    uint8_t c2 = kCtrl2Cals;
    for (int i = 0; i < 1000; ++i) {
      delay(1);
      if (i2c::readRegs(bus, a, kNauCtrl2, &c2, 1) && !(c2 & kCtrl2Cals)) break;
    }
    uint8_t adcReg = 0, ocal[3] = {0, 0, 0};
    // CTRL2: CAL_ERR is reported in the note, not compared; PU_CTRL: the read-only PUR and CR bits are ignored.
    Expect e[3] = {{"CTRL1", kNauCtrl1, 0, cfg::kAdcCtrl1, 0xFF},
                   {"CTRL2", kNauCtrl2, 0, ctrl2, static_cast<uint8_t>(~kCtrl2CalErr)},
                   {"PU_CTRL", kNauPuCtrl, 0, cfg::kAdcPuCtrl, cfg::kAdcPuCtrlMask}};
    const char *silentName = nullptr;   // first register that did not answer, in read order
    uint8_t silentReg = 0;
    auto readOne = [&](const char *name, uint8_t reg, uint8_t *dst, uint8_t n) {
      if (!i2c::readRegs(bus, a, reg, dst, n) && !silentName) {
        silentName = name;
        silentReg = reg;
      }
    };
    readOne("ADC_REG15", kNauAdcReg, &adcReg, 1);
    readOne(e[0].name, e[0].reg, &e[0].got, 1);
    readOne(e[1].name, e[1].reg, &e[1].got, 1);
    readOne("OCAL1", kNauOcal1, ocal, 3);
    readOne(e[2].name, e[2].reg, &e[2].got, 1);
    c2 = e[1].got;
    pu = e[2].got;
    addReadback(d, "ADC_REG15", adcReg, 1);
    addReadback(d, "CTRL1", e[0].got, 1);
    addReadback(d, "CTRL2", c2, 1);
    addReadback(d, "OCAL1", (static_cast<uint32_t>(ocal[0]) << 16) | (static_cast<uint32_t>(ocal[1]) << 8) | ocal[2], 3);
    addReadback(d, "PU_CTRL", pu, 1);
    if (c2 & kCtrl2Cals) d.note = "offset calibration did not finish (CALS still set)";
    else if (c2 & kCtrl2CalErr) d.note = "offset calibration reported CAL_ERR";
    else d.note = "internal offset calibration at boot completed";
    if (silentName) {
      result = failWith(f, dcfg::kSetupNoAnswer, silentName, silentReg);
    } else if (const Expect *bad = firstMismatch(e, 3)) {
      result = failWith(f, dcfg::kSetupNotKept, bad->name, bad->reg, static_cast<uint8_t>(bad->got & bad->mask),
                        static_cast<uint8_t>(bad->want & bad->mask));
    } else {
      uint8_t discard[3];
      i2c::readRegs(bus, a, kNauAdco, discard, 3);   // clear CR so polling starts from a fresh conversion
      return Status::kFound;
    }
  }
  return result;
}

// ACS37800 at the address the scan matched: a successful read of register 0x20 confirms it answers
// like an ACS37800 (it has no identity register). Nothing is written.
Status initAcs(DeviceInfo &d, uint8_t bus, uint8_t a, SetupFail &f) {
  uint8_t buf[4];
  if (!i2c::readRegs(bus, a, kAcsReg20, buf, 4)) {
    d.note = "acknowledged during the scan but register 0x20 could not be read";
    return failWith(f, dcfg::kSetupNoAnswer, "VRMS_IRMS", kAcsReg20);
  }
  s_powerBus = bus;
  s_powerAddr = a;
  static const char *const kNames[5] = {"EEPROM_0B", "EEPROM_0C", "EEPROM_0D", "EEPROM_0E", "EEPROM_0F"};
  for (uint8_t r = kAcsEepromFirst; r <= kAcsEepromLast; ++r) {
    uint8_t w[4] = {0, 0, 0, 0};
    const bool ok = i2c::readRegs(bus, a, r, w, 4);
    addReadback(d, kNames[r - kAcsEepromFirst], ok ? util::getLe32(w) : 0xFFFFFFFFUL, 4);
  }
  d.note = "presence by I2C acknowledge (no identity register); read only, no register written";
  return Status::kFound;
}

// ---------------------------------------------------------------------------
// Runtime: bus jobs

void statusJob(i2c::Job &j, uint8_t dev, const Poller &p) {
  j.source = dev;
  j.kind = i2c::kJobStatusPoll;
  j.addr = p.addr;
  j.nsteps = 1;
  j.steps[0] = {p.statusReg, 1};
  j.steps[1] = {0, 0};
  j.t = 0;
  j.counter = 0;
}

void dataJob(i2c::Job &j, uint8_t dev, const Poller &p, uint64_t t, uint16_t c) {
  j.source = dev;
  j.kind = i2c::kJobData;
  j.addr = p.addr;
  j.nsteps = 1;
  j.steps[0] = {p.dataReg, p.dataLen};
  j.steps[1] = {0, 0};
  j.t = t;
  j.counter = c;
}

// One pick function serves all three buses: it only looks at sensors that sit on `bus`.
bool pickJob(uint8_t bus, i2c::Job &j) {
  uint64_t t;
  uint16_t c;
  // 1. Data reads first: a status read already found new data and stamped it.
  for (uint8_t dev : kPollOrder) {
    const Poller &p = s_poll[dev];
    if (p.active && !p.onSpi && p.bus == bus && src::slotTake(dev, t, c)) {
      dataJob(j, dev, p, t, c);
      return true;
    }
  }
  // 2. The 50 Hz power read (timed by housekeeping, not polled), on whichever bus it was found.
  if (bus == s_powerBus && sampled(kPower) && src::slotTake(src::kPower, t, c)) {
    j.source = src::kPower;
    j.kind = i2c::kJobData;
    j.addr = s_powerAddr;
    j.nsteps = 2;
    j.steps[0] = {kAcsReg20, 4};
    j.steps[1] = {kAcsReg21, 4};
    j.t = t;
    j.counter = c;
    return true;
  }
  // 3. Status polls the timer marked as due.
  for (uint8_t dev : kPollOrder) {
    Poller &p = s_poll[dev];
    if (p.active && !p.onSpi && p.bus == bus && p.due) {
      p.due = false;
      statusJob(j, dev, p);
      return true;
    }
  }
  return false;
}

// ISM330DHCX burst is gx gy gz ax ay az; the record layout is ax ay az gx gy gz.
void decodeImu(const uint8_t *raw, int16_t v[6]) {
  for (int i = 0; i < 3; ++i) {
    v[i] = util::getLe16s(raw + 6 + 2 * i);
    v[3 + i] = util::getLe16s(raw + 2 * i);
  }
}

void jobDone(uint8_t, const i2c::Job &j, const uint8_t *data) {
  if (j.kind == i2c::kJobStatusPoll) {
    // Timestamp rule: the time at which the status read that found new data completed.
    const uint64_t t = clk::nowUs();
    if (data[0] & s_poll[j.source].readyMask) {
      src::slotRequest(j.source, t);   // assigns the counter; the bus picks the data read next
    } else {
      src::noteEmptyPoll(j.source);
    }
    return;
  }
  if (j.source == src::kFrame || j.source == src::kDrill) {
    int16_t v[6];
    decodeImu(data, v);
    src::pushImu(j.source, j.counter, j.t, v);
  } else if (j.source == src::kAxial || j.source == src::kTorque) {
    const uint8_t k = j.source == src::kAxial ? 0 : 1;
    const uint32_t raw = (static_cast<uint32_t>(data[0]) << 16) | (static_cast<uint32_t>(data[1]) << 8) | data[2];
    const int32_t count = static_cast<int32_t>(raw << 8) >> 8;   // sign-extend 24 bits
    // CR was set: this read was started only because the status poll saw PU_CTRL.CR = 1.
    uint8_t status = odl::kAdcStatusCr;
    if (j.retries) status |= odl::kAdcStatusI2cRetry;
    const uint64_t halfPeriodUs = src::g_slot[j.source].periodNs / 2000U;
    if (j.startUs > j.t + halfPeriodUs) status |= odl::kAdcStatusLate;   // bus was busy for a long time
    if (s_adcFirst[k]) status |= odl::kAdcStatusFirst;
    s_adcFirst[k] = false;
    src::pushAdc(j.source, j.counter, j.t, count, status);
  } else if (j.source == src::kPower) {
    src::pushPower(j.counter, j.t, util::getLe32(data), util::getLe32(data + 4));
  }
}

// Drill IMU poll over SPI (ORBITAL_DRILL_IMU_SPI build): IRQ_SOFTWARE at cfg::kPrioDrillReader,
// pended by the poll timer. A 2-byte status transfer at 4 MHz takes about 4 us, the 13-byte data
// transfer about 26 us. Nothing else uses SPI after boot (the microSD card is on SDIO).
void isrDrillSpiPoll() {
  s_poll[kDrill].due = false;
  uint8_t st = 0;
  spiRead(kImuStatusReg, &st, 1);
  const uint64_t t = clk::nowUs();   // same timestamp rule as the I2C path
  if (!(st & cfg::kImuStatusXlda)) {
    src::noteEmptyPoll(src::kDrill);
    return;
  }
  src::slotRequest(src::kDrill, t);
  uint64_t tt;
  uint16_t c;
  if (!src::slotTake(src::kDrill, tt, c)) return;
  uint8_t raw[12];
  spiRead(kImuOutxLG, raw, 12);
  int16_t v[6];
  decodeImu(raw, v);
  src::pushImu(src::kDrill, c, tt, v);
}

// Poll timer (PIT, cfg::kPrioTimer): marks status reads as due. It never touches a bus itself.
void pollTick() {
  for (uint8_t dev = 0; dev < kPolled; ++dev) {
    Poller &p = s_poll[dev];
    if (!p.active) continue;
    if (++p.ticks < p.periodTicks) continue;
    p.ticks = 0;
    p.due = true;   // if the previous poll has not started yet, the two simply merge into one
    if (p.onSpi) {
      NVIC_SET_PENDING(IRQ_SOFTWARE);
    } else {
      i2c::kick(p.bus);
    }
  }
}

void setupPoller(uint8_t dev, uint8_t bus, uint8_t addr, uint8_t statusReg, uint8_t readyMask, uint8_t dataReg,
                 uint8_t dataLen, uint32_t periodTicks, bool onSpi) {
  Poller &p = s_poll[dev];
  p.active = sampled(dev);
  p.onSpi = onSpi;
  p.bus = bus;
  p.addr = addr;
  p.statusReg = statusReg;
  p.readyMask = readyMask;
  p.dataReg = dataReg;
  p.dataLen = dataLen;
  p.periodTicks = static_cast<uint16_t>(periodTicks);
  p.ticks = 0;
  p.due = false;
}

}  // namespace

const char *statusName(Status s) {
  switch (s) {
    case Status::kFound: return "FOUND";
    case Status::kAbsent: return "ABSENT";
    case Status::kWrongId: return "WRONG_ID";
    case Status::kConfigMismatch: return "CONFIG_MISMATCH";
    case Status::kSynthetic: return "SYNTHETIC";
    case Status::kDisabled: return "DISABLED";
    case Status::kSetupFailed: return "SETUP_FAILED";
    default: return "NOT_PROBED";
  }
}

bool sampled(uint8_t dev) {
  return dev < kDevCount && (g_dev[dev].status == Status::kFound || g_dev[dev].status == Status::kSynthetic);
}

const char *provenance(uint8_t dev) {
  if (dev >= kDevCount) return "ABSENT";
  if (g_dev[dev].status == Status::kSynthetic) return "SYNTHETIC";
  return g_dev[dev].status == Status::kFound ? "REAL" : "ABSENT";
}

void powerUpBuses() {
  i2c::begin();
  if (cfg::kDrillOnSpi) {
    pinMode(pins::kDrillCs, OUTPUT);
    digitalWriteFast(pins::kDrillCs, HIGH);
    SPI.begin();
  }
  delay(cfg::kImuTurnOnMs);   // ISM330DHCX turn-on time after the rails come up (DS13012 Table 3)
}

void begin(const dcfg::Result &config, const scan::Result &found) {
  static const char *const kNames[kDevCount] = {"frame_imu", "drill_imu", "axial_adc", "torque_adc", "power"};
  for (uint8_t dev = 0; dev < kDevCount; ++dev) {
    const dcfg::RoleConfig &rc = config.role[dev];
    const uint8_t part = dcfg::rolePart(dev);
    DeviceInfo &d = g_dev[dev];
    resetInfo(d, kNames[dev], dcfg::partName(part), rc, -1, part != dcfg::kPartAcs37800);
    src::setRate(dev, rc.rateHz);

    // 1. Where is this role, according to the scan? (No guessing: see dcfg::matchRole.)
    dcfg::MatchResult m;
    dcfg::matchRole(dev, rc, found.entries, found.count, m);
    memcpy(d.matchNote, m.note, sizeof(d.matchNote));
    if (m.status == dcfg::kMatchDisabled) {
      d.status = Status::kDisabled;
      continue;
    }
    if (m.status == dcfg::kMatchAbsent) {
      d.status = Status::kAbsent;
      continue;
    }
    if (m.status == dcfg::kMatchWrongId) {
      d.status = Status::kWrongId;
      d.address = m.address;
      continue;
    }

    // 2. Set the part up at the address that answered (or on SPI) and read its settings back.
    SetupFail f = {dcfg::kSetupNoAnswer, "", 0, 0, 0};
    if (part == dcfg::kPartIsm330dhcx) {
      const uint8_t fs = dev == kFrame ? cfg::kFrameAccelFsBits : cfg::kDrillAccelFsBits;
      const uint8_t odr = static_cast<uint8_t>(dcfg::imuOdrCode(rc.rateHz) << 4);
      const uint8_t ctrl1 = static_cast<uint8_t>(odr | fs);
      const uint8_t ctrl2 = static_cast<uint8_t>(odr | cfg::kGyroFsBits);
      if (m.status == dcfg::kMatchSpi) {
        d.status = initImu(d, ImuLink{true, 0, 0}, ctrl1, ctrl2, f);
        if (d.status == Status::kAbsent) d.note = "no answer on SPI (CS pin 10)";
      } else {
        d.address = m.address;
        d.status = initImu(d, ImuLink{false, rc.bus, m.address}, ctrl1, ctrl2, f);
      }
    } else if (part == dcfg::kPartNau7802) {
      d.address = m.address;
      d.status = initNau(d, rc.bus, static_cast<uint8_t>(dcfg::nauCrsCode(rc.rateHz) << 4), f);
    } else {
      d.address = m.address;
      d.status = initAcs(d, rc.bus, m.address, f);
    }
    // 3. A part the scan found that then failed its setup says so, with the register (never ABSENT
    //    with a "found" note): SETUP_FAILED, WRONG_ID or CONFIG_MISMATCH plus "; setup failed: ...".
    if (m.status == dcfg::kMatchFound && d.status != Status::kFound) {
      dcfg::setupNote(d.matchNote, f.failure, f.reg, f.regAddress, f.got, f.expected);
      if (d.status == Status::kSetupFailed && !d.note) d.note = "found by the boot-time scan, then did not answer during setup";
    }
    s_addr[dev] = m.address;
  }
}

void beginSynthetic(const dcfg::Result &config) {
  static const char *const kNote = "SYNTHETIC: chosen to match the configured settings, not read from hardware";
  static const char *const kNames[kDevCount] = {"frame_imu", "drill_imu", "axial_adc", "torque_adc", "power"};
  // The addresses the generated data pretends to come from (as in firmware 0.2.0).
  const int16_t kAddr[kDevCount] = {pins::kImuAddrDefault, -1, pins::kNau7802Addr, pins::kNau7802Addr,
                                    pins::kAcsAddrFirst};
  for (uint8_t dev = 0; dev < kDevCount; ++dev) {
    const dcfg::RoleConfig &rc = config.role[dev];
    const uint8_t part = dcfg::rolePart(dev);
    DeviceInfo &d = g_dev[dev];
    resetInfo(d, kNames[dev], dcfg::partName(part), rc, rc.bus == dcfg::kSpi ? -1 : kAddr[dev],
              part != dcfg::kPartAcs37800);
    src::setRate(dev, rc.rateHz);
    d.status = Status::kSynthetic;
    d.note = kNote;
    snprintf(d.matchNote, sizeof(d.matchNote), "%s: SYNTHETIC, no bus scan in the SYNTH build", dcfg::roleLabel(dev));
  }
  for (uint8_t i = kFrame; i <= kDrill; ++i) {
    DeviceInfo &d = g_dev[i];
    const uint8_t odr = static_cast<uint8_t>(dcfg::imuOdrCode(config.role[i].rateHz) << 4);
    d.hasIdentity = true;
    d.identityName = "WHO_AM_I";
    d.identity = cfg::kImuWhoAmI;
    addReadback(d, "CTRL1_XL", odr | (i == kFrame ? cfg::kFrameAccelFsBits : cfg::kDrillAccelFsBits), 1);
    addReadback(d, "CTRL2_G", odr | cfg::kGyroFsBits, 1);
    addReadback(d, "CTRL3_C", cfg::kImuCtrl3C, 1);
    addReadback(d, "INTERNAL_FREQ_FINE", 0x00, 1);
  }
  for (uint8_t i = kAxial; i <= kTorque; ++i) {
    DeviceInfo &d = g_dev[i];
    d.hasIdentity = true;
    d.identityName = "REVISION_ID";
    d.identity = 0x0F;
    addReadback(d, "CTRL1", cfg::kAdcCtrl1, 1);
    addReadback(d, "CTRL2", static_cast<uint32_t>(dcfg::nauCrsCode(config.role[i].rateHz) << 4), 1);
    addReadback(d, "PU_CTRL", cfg::kAdcPuCtrl, 1);
  }
}

void startSampling() {
  if (cfg::kSynthetic) return;
  for (uint8_t b = 0; b < i2c::kBusCount; ++b) {
    i2c::setHandlers(b, pickJob, jobDone);
    i2c::enableRuntime(b);
  }
  // Which register says "new data", which register holds it, and how often to ask. The bus, address
  // and poll period come from the effective layout (begin()); the registers are fixed per part.
  for (uint8_t dev = kFrame; dev <= kDrill; ++dev) {
    const DeviceInfo &d = g_dev[dev];
    setupPoller(dev, d.busCode, s_addr[dev], kImuStatusReg, cfg::kImuStatusXlda, kImuOutxLG, 12,
                dcfg::pollTicks(d.rateHz), d.busCode == dcfg::kSpi);
  }
  for (uint8_t dev = kAxial; dev <= kTorque; ++dev) {
    const DeviceInfo &d = g_dev[dev];
    setupPoller(dev, d.busCode, s_addr[dev], kNauPuCtrl, cfg::kAdcPuCtrlCr, kNauAdco, 3,
                dcfg::pollTicks(d.rateHz), false);
  }
  if (sampled(kDrill) && g_dev[kDrill].busCode == dcfg::kSpi) {
    attachInterruptVector(IRQ_SOFTWARE, isrDrillSpiPoll);
    NVIC_SET_PRIORITY(IRQ_SOFTWARE, cfg::kPrioDrillReader);
    NVIC_ENABLE_IRQ(IRQ_SOFTWARE);
  }
  s_pollTimer.priority(cfg::kPrioTimer);
  s_pollTimer.begin(pollTick, cfg::kPollTickUs);
}

void triggerPower(uint64_t nowUs) {
  if (cfg::kSynthetic || !sampled(kPower)) return;
  src::slotRequest(src::kPower, nowUs);
  i2c::kick(s_powerBus);
}

}  // namespace drv
