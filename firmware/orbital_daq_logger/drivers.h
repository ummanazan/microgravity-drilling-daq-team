// drivers.h: register-level drivers for the ISM330DHCX (I2C, or SPI after soldering), NAU7802 and
// ACS37800, plus the status-polling scheduler that reads them without data-ready wires.
//
// Written from the datasheets (ST DS13012 Rev 7 ISM330DHCX, Nuvoton NAU7802, Allegro ACS37800).
// Since firmware 0.3.0 the layout (which bus, which address, which rate) comes from the effective
// configuration chosen at boot (daqconfig.h: DAQCONFIG.TXT on the microSD card, or the built-in
// defaults). begin() checks every role against the boot-time I2C scan (bus_scan.h) with
// dcfg::matchRole(), then sets up the parts that answered: identity is read (WHO_AM_I 0x6B, NAU7802
// REVISION_ID low nibble 0xF, ACS37800 address acknowledge), configuration is written and read back,
// and the result is FOUND, ABSENT, WRONG_ID, CONFIG_MISMATCH, SETUP_FAILED or DISABLED (switched off
// with "none"). ABSENT means the scan did not find the part where the layout puts it; a part the scan
// found that then fails its setup is SETUP_FAILED (no answer), WRONG_ID or CONFIG_MISMATCH, and its
// note names the register (firmware 0.3.1). Only FOUND devices are polled; every other status produces
// no records (the default build never invents data), and a missing device never stops the others.
#pragma once

#include <stdint.h>

#include "bus_scan.h"
#include "daqconfig.h"

namespace drv {

enum DevIndex : uint8_t { kFrame = 0, kDrill = 1, kAxial = 2, kTorque = 3, kPower = 4, kDevCount = 5 };

enum class Status : uint8_t { kNotProbed, kFound, kAbsent, kWrongId, kConfigMismatch, kSynthetic, kDisabled,
                              kSetupFailed };

constexpr uint8_t kMaxReadback = 8;

struct DeviceInfo {
  const char *name;           // header source name
  const char *part;
  const char *bus;            // "Wire", "Wire1", "Wire2", "SPI", "none" (SD header names)
  uint8_t busCode;            // dcfg::Bus
  int16_t address;            // 7-bit I2C address, -1 for SPI, none or not found
  uint16_t rateHz;            // configured output rate (0 when switched off)
  uint32_t pollUs;            // status poll period in microseconds, 0 if not polled
  Status status;
  bool hasIdentity;
  const char *identityName;
  uint8_t identity;
  uint8_t nrb;
  const char *rbName[kMaxReadback];
  uint32_t rbValue[kMaxReadback];
  uint8_t rbBytes[kMaxReadback];
  const char *note;           // short human note from the part setup (nullptr if none)
  // ISM330DHCX only (firmware 0.4.0): INTERNAL_FREQ_FINE (0x63), the chip's factory clock trim, signed,
  // 0.15 % per step (DS13012 section 9.52). Known only when that read answered; an IMU whose trim read
  // fails is still set up and logged, and its trim is reported as unknown (null in the USB hello, no
  // INTERNAL_FREQ_FINE key in the SD header readback).
  bool freqFineKnown;
  int8_t freqFine;
  char matchNote[dcfg::kNoteMax];   // where the role was looked for and what was found there
};

extern DeviceInfo g_dev[kDevCount];

const char *statusName(Status s);
bool sampled(uint8_t dev);          // FOUND or SYNTHETIC
const char *provenance(uint8_t dev);   // "REAL", "SYNTHETIC" or "ABSENT"

void powerUpBuses();        // I2C (and SPI in the drill_spi build) on, then the IMU turn-on wait
// Match every role of `config` against the scan and set up the parts (thread mode, before sampling).
void begin(const dcfg::Result &config, const scan::Result &found);
// Fill device info for the ORBITAL_SYNTH build from `config` (no bus traffic).
void beginSynthetic(const dcfg::Result &config);
void startSampling();       // enable the bus state machines and start the poll timer
void triggerPower(uint64_t nowUs);   // housekeeping, 50 Hz: request one ACS37800 read

}  // namespace drv
