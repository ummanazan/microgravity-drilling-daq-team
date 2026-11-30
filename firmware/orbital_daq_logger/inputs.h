// inputs.h: MARK and STOP buttons, Hall sensor, RPM pulse capture, sync and status LEDs, and the
// 1 kHz housekeeping timer that ties them together with power triggering, I2C supervision and the
// 1 Hz health record. (Sensor status polling has its own timer in drivers.cpp.)
#pragma once

#include <stdint.h>

namespace inputs {

enum class LedMode : uint8_t { kLogging, kSdDown, kGoldenFail, kClosed };

void begin(uint32_t sessionNumberForSync);   // pins, edge ISRs, RPM capture (real builds)
void startHousekeeping();                     // 1 kHz PIT at cfg::kPrioTimer
void setSessionNumber(uint32_t n);            // sync LED word uses its low 8 bits
void setLedMode(LedMode m);
bool closeRequested();                        // STOP held for 2 s
void stopSyncLed();

// RPM capture (FreqMeasureMulti) facts for the header.
uint32_t rpmTickHz();
bool rpmCaptureOk();

// SD writer statistics shared with the health record.
void noteSdWrite(uint32_t us);   // main loop: one SD write or sync duration
void noteSdSync();               // main loop: one completed sync
uint32_t sdSyncCount();
uint32_t takeSdMaxWriteUsb();    // max SD write since the previous USB health line

// ORBITAL_SYNTH: synthetic Hall edges go through the same lockout and event path.
void synthHallEdge(uint64_t t);

int16_t lastTempCdeg();
uint32_t markCount();
uint32_t stopCount();

}  // namespace inputs
