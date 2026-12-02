// SPDX-License-Identifier: GPL-3.0-or-later
// orbital_daq_logger: Teensy 4.1 microgravity drilling DAQ logger (work package W2).
//
// Flashing is approved on USB power with no motor driver connected (team rule,
// 2026-11-15). The SYNTH build ran on the real Teensy (Stage A, 2026-11-22); the real-sensor polling
// build is compile-only until the team has checked the wiring. This firmware drives no motor, step,
// direction or enable pin. Since 0.4.0 it reads PC commands from a short allowlist only (cmd_link.h:
// list sessions, download a session, upload DAQCONFIG.TXT; team rule 2026-11-22); no command
// can stop or pause logging, flash, delete a file or drive an output.
//
// Data path: poll timer marks a status read due -> bus interrupt reads the status byte -> on new
// data: timestamp + counter, then the data read in interrupt context -> 256 kB RAM2 ring ->
// main-loop packer -> 512-byte ODL1 blocks -> preallocated 10-minute segment files on the
// built-in microSD (SdFat, SDIO FIFO mode). USB carries a 50 Hz orbital-daq/2 display copy.
// Format: docs/LOG_FORMAT.md and log_format.h. Pins: pins.h (PROVISIONAL). Variants: config.h.
#include <Arduino.h>
#include <Entropy.h>

#include "bus_scan.h"
#include "clock64.h"
#include "cmd_link.h"
#include "config.h"
#include "daqconfig.h"
#include "drivers.h"
#include "inputs.h"
#include "log_format.h"
#if ORBITAL_MOTOR
#include "motor.h"
#endif
#include "packer.h"
#include "ring.h"
#include "sd_writer.h"
#include "sources.h"
#include "synth.h"
#include "usb_link.h"
#include "util.h"

namespace {
sdw::SessionInfo g_session;

void makeSessionId() {
  Entropy.Initialize();   // hardware TRNG on the i.MX RT1062
  for (int i = 0; i < 4; ++i) util::putLe32(g_session.id + 4 * i, Entropy.random());
  static const char kHex[] = "0123456789abcdef";
  for (int i = 0; i < 16; ++i) {
    g_session.idHex[2 * i] = kHex[g_session.id[i] >> 4];
    g_session.idHex[2 * i + 1] = kHex[g_session.id[i] & 0x0F];
  }
  g_session.idHex[32] = 0;
}

// Sensor configuration at power-up (team rule 2026-11-22, docs/SENSOR_CONFIG.md). The card
// was already started by sdw::mountCard() in setup(), so the file is read through the writer's own,
// mounted SdFs object (firmware 0.3.0 read it before the writer's start and could report "no readable
// microSD card" on a working card):
//   1. self-test the config parser against the shared vectors (daqconfig_vectors.h);
//   2. read DAQCONFIG.TXT from the card root;
//   3. validate it: problems, a missing file or an overloaded bus mean the built-in defaults;
//   4. scan all three I2C buses and identify the parts that answer (not in the SYNTH build);
//   5. match each role against the scan and set the parts up. Sampling starts later in setup().
// Nothing here can stop the logger: every failure ends in the built-in defaults and is reported.
void configureSensors() {
  dcfg::g_selftest = dcfg::selfTest();
  uint32_t len = 0;
  const uint8_t fileState = sdw::readConfigFile(dcfg::g_fileText, dcfg::kMaxFileBytes + 1, len);
  dcfg::evaluate(fileState, dcfg::g_fileText, len, dcfg::thisBuild(), dcfg::g_selftest.failed == 0, dcfg::g_active);
  if (!cfg::kSynthetic) {
    drv::powerUpBuses();
    scan::run(scan::g_found);
  }
  // Keep a printable copy of the file for the SD header (at most kMaxFileBytes bytes).
  dcfg::g_fileTruncated = len > dcfg::kMaxFileBytes;
  dcfg::g_fileLen = dcfg::g_fileTruncated ? dcfg::kMaxFileBytes : len;
  for (uint32_t i = 0; i < dcfg::g_fileLen; ++i) {
    const unsigned char c = static_cast<unsigned char>(dcfg::g_fileText[i]);
    if (!((c >= 0x20 && c <= 0x7E) || c == '\n' || c == '\r' || c == '\t')) dcfg::g_fileText[i] = '?';
  }
  dcfg::g_fileText[dcfg::g_fileLen] = 0;
  if (cfg::kSynthetic) {
    drv::beginSynthetic(dcfg::g_active);
  } else {
    drv::begin(dcfg::g_active, scan::g_found);
  }
}
}  // namespace

void setup() {
  g_session.resetCause = SRC_SRSR;
  clk::begin();
  Serial.begin(115200);   // native USB; no while(!Serial) gate, the logger never waits for a host
  makeSessionId();
  g_session.golden = pack::goldenSelfTest();
  ring::begin();
  src::begin();
  sdw::mountCard();        // start the microSD card first: DAQCONFIG.TXT is read from it next
  configureSensors();      // read DAQCONFIG.TXT, validate, scan, match and set up (blocking, boot only)
  inputs::begin(0);        // LEDs, buttons, Hall and RPM capture (needed by the segment header)
  sdw::begin(&g_session);  // session folder, segment 0 header, before any sample exists (card already started)
  drv::startSampling();
  synth::begin(util::getLe32(g_session.id));
  inputs::startHousekeeping();
  src::pushEvent(clk::nowUs(), odl::kEventBoot, g_session.resetCause);
#if ORBITAL_MOTOR
  motor::begin();          // motor build: outputs already idle since startup_early_hook; inputs, core, step tick
#endif
  cmd::begin();            // command parser self-test (reported in the hello)
  usb::begin(g_session.idHex, g_session.golden.ok);
}

// Logging first on every pass: the SD writer, then the USB telemetry, then the PC command channel in a
// small time-budgeted slice (cmd_link.h).
void loop() {
  sdw::service();
  usb::service();
  cmd::service();
#if ORBITAL_MOTOR
  motor::service();        // motor build: 10 Hz motor telemetry line (skipped when USB is full)
#endif
  if (inputs::closeRequested() && !sdw::closed()) sdw::close(1);   // 1 = STOP long press
}
