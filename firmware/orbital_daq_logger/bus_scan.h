// bus_scan.h: boot-time I2C scan of Wire, Wire1 and Wire2 (team rule 2026-11-22, sensor configuration part B).
//
// Runs once in setup(), in thread mode, before sampling starts, with the blocking transfers of
// i2c_engine (cycle-counter timeouts, no interrupts, no yield). For every bus and every 7-bit
// address 0x08..0x77 it sends START, the address with the write bit, and STOP, and notes whether a
// device acknowledged: the usual "i2c scanner" check (Arduino i2c_scanner, Linux i2cdetect quick
// write). Where a known part has an identity register, one byte is read to identify it:
// WHO_AM_I (0x0F) at 0x6A/0x6B and REVISION_ID (0x1F) at 0x2A; dcfg::classify() names the result.
// No register is ever written.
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

}  // namespace scan
