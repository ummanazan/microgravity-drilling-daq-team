// bus_scan.h: boot-time I2C scan of Wire, Wire1 and Wire2 (team rule 2026-11-22, sensor configuration part B).
//
// Runs once in setup(), in thread mode, before sampling starts, with the blocking transfers of
// i2c_engine (cycle-counter timeouts, no interrupts, no yield). For every bus and every 7-bit
// address 0x08..0x77 it sends START, the address with the write bit, and STOP, and notes whether a
// device acknowledged: the usual "i2c scanner" check (Arduino i2c_scanner, Linux i2cdetect quick
// write). Where a known part has an identity register, one byte is read to identify it:
// WHO_AM_I (0x0F) at 0x6A/0x6B and REVISION_ID (0x1F) at 0x2A; dcfg::classify() names the result.
// The only register written is the NAU7802's PU_CTRL at 0x2A: its REVISION_ID does not read 0xF
// until the chip has been reset and powered up (found on the bench 2026-12-01: both boards read
// WRONG_ID; Adafruit_NAU7802::begin() also resets and powers up before checking the revision).
//
// A bus with a stuck or shorted line makes every transfer time out (up to about 8 ms each plus a bus
// recovery). After three such errors on one bus its scan stops, so a broken bus can delay boot by
// only a few tens of milliseconds, and the bus is reported as "scan stopped".
#pragma once

#include <stdint.h>

#include "daqconfig.h"

namespace scan {

constexpr uint8_t kMaxEntries = 24;     // devices remembered (all three buses); more are only counted
constexpr uint8_t kMaxBusFaults = 3;    // bus errors before the scan of that bus stops
// How a stopped bus is listed in the hello and the SD header "detected" list (address null).
constexpr const char *kStoppedText = "scan stopped: repeated bus errors (stuck or shorted line?)";

struct Result {
  dcfg::ScanEntry entries[kMaxEntries];   // in scan order: wire0 first, addresses rising
  uint8_t count;                          // entries in use
  uint16_t total;                         // devices that answered, including ones not remembered
  bool stopped[3];                        // scan of that bus stopped after kMaxBusFaults bus errors
  bool ran;                               // false in the SYNTH build (no bus traffic)
};

extern Result g_found;

void run(Result &out);

// NAU7802 wake-up before reading REVISION_ID (datasheet 9.1 power-on sequence, digital part only):
// register reset (RR), power up digital (PUD), wait up to 100 ms for power-up ready (PUR).
// If the revision still does not read 0xF, the analog part is powered up as well (PUA, 600 ms, as
// the Adafruit library does) and the revision is read again. Returns true when the read answered.
bool readNauRevision(uint8_t bus, uint8_t addr, uint8_t &rev);

}  // namespace scan
