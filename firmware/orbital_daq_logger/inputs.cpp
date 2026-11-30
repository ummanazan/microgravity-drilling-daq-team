// inputs.cpp: buttons, Hall, RPM capture, LEDs and the 1 kHz housekeeping timer (inputs.h).
#include <Arduino.h>
#include <FreqMeasureMulti.h>
#include <IntervalTimer.h>

#include "clock64.h"
#include "config.h"
#include "drivers.h"
#include "i2c_engine.h"
#include "inputs.h"
#include "log_format.h"
#include "pins.h"
#include "ring.h"
#include "sources.h"
#include "util.h"

namespace inputs {
namespace {

IntervalTimer s_timer;
FreqMeasureMulti s_rpm;
void (*s_fmmIsr)() = nullptr;
bool s_rpmOk = false;
bool s_rpmFirst = true;
uint64_t s_rpmLastT = 0;

enum ButtonState : uint8_t { kReleased = 0, kCandidate = 1, kPressed = 2, kReleaseCandidate = 3 };

struct Button {
  uint8_t pin;
  uint8_t code;
  volatile uint8_t state;
  volatile uint64_t lastEdge;
  volatile uint64_t pressT;
  volatile uint32_t count;
  bool longFired;
};

Button s_mark = {pins::kMarkButton, odl::kEventMark, kReleased, 0, 0, 0, false};
Button s_stop = {pins::kStopButton, odl::kEventStop, kReleased, 0, 0, 0, false};

volatile uint32_t s_hallCount = 0;
volatile uint64_t s_hallLast = 0;
volatile bool s_hallHave = false;
volatile bool s_closeRequested = false;
volatile LedMode s_ledMode = LedMode::kSdDown;
volatile uint32_t s_sessionNumber = 0;
volatile bool s_syncEnabled = true;

uint32_t s_ms = 0;
uint32_t s_syncIndex = 0;
uint32_t s_syncWord = 0;
bool s_syncLevel = false;
bool s_statusLevel = false;
uint32_t s_powerDiv = 0;
uint32_t s_healthDiv = 0;

volatile uint32_t s_sdMaxWriteHealth = 0;
volatile uint32_t s_sdMaxWriteUsb = 0;
volatile uint32_t s_sdSyncs = 0;
volatile int16_t s_tempCdeg = -32768;   // unknown until the first temperature reading

// ---------------------------------------------------------------------------
// Buttons: CHANGE interrupt records every edge time; the 1 kHz timer accepts a press once the
// pin has been quiet for 20 ms and stamps it with the first falling edge of the burst.
void buttonEdge(Button &b) {
  const uint64_t t = clk::nowUs();
  b.lastEdge = t;
  const bool low = digitalReadFast(b.pin) == LOW;
  if (b.state == kReleased && low) {
    b.state = kCandidate;
    b.pressT = t;
  } else if (b.state == kPressed && !low) {
    b.state = kReleaseCandidate;
  }
}

void isrMark() { buttonEdge(s_mark); }
void isrStop() { buttonEdge(s_stop); }

void serviceButton(Button &b, uint64_t now, bool isStop) {
  IrqGuard guard;   // a few hundred nanoseconds; keeps the edge ISR and this check consistent
  if (now - b.lastEdge < cfg::kButtonDebounceUs) return;
  const bool low = digitalReadFast(b.pin) == LOW;
  switch (b.state) {
    case kCandidate:
      if (low) {
        b.state = kPressed;
        b.count = b.count + 1;
        b.longFired = false;
        src::pushEvent(b.pressT, b.code, b.count);
      } else {
        b.state = kReleased;   // glitch shorter than the debounce window
      }
      break;
    case kReleaseCandidate:
      b.state = low ? kPressed : kReleased;
      break;
    case kPressed:
      if (!low) b.state = kReleased;
      break;
    default:
      break;
  }
  if (isStop && b.state == kPressed && !b.longFired && now - b.pressT >= cfg::kStopLongPressUs) {
    b.longFired = true;
    s_closeRequested = true;
  }
}

// ---------------------------------------------------------------------------
// Hall: falling edge, 1 ms lockout, one HALL_EDGE event per accepted edge.
void hallAccept(uint64_t t) {
  if (s_hallHave && t - s_hallLast < cfg::kHallLockoutUs) return;
  s_hallHave = true;
  s_hallLast = t;
  s_hallCount = s_hallCount + 1;
  src::pushEvent(t, odl::kEventHallEdge, s_hallCount);
}

void isrHall() { hallAccept(clk::nowUs()); }

// ---------------------------------------------------------------------------
// RPM: FreqMeasureMulti captures the period in FlexPWM ticks (F_BUS_ACTUAL, 150 MHz at 600 MHz
// CPU). Its vector is wrapped so each period is stamped with the 64-bit clock at interrupt
// entry and pushed from this single producer. The first capture has no previous edge and is
// skipped. Gaps longer than the 32-bit capture span are saturated to 0xFFFFFFFF.
void rpmVector() {
  const uint64_t t = clk::nowUs();
  s_fmmIsr();
  while (s_rpm.available()) {
    uint32_t period = s_rpm.read();
    if (s_rpmFirst) {
      s_rpmFirst = false;
      s_rpmLastT = t;
      continue;
    }
    if (t - s_rpmLastT >= cfg::kRpmMaxSpanUs) period = 0xFFFFFFFFUL;
    s_rpmLastT = t;
    src::pushRpm(t, period);
  }
}

// ---------------------------------------------------------------------------
// LEDs
bool syncLevelAt(uint32_t phaseMs, uint32_t word) {
  if (phaseMs < cfg::kSyncStartMs) return true;
  if (phaseMs < cfg::kSyncStartMs + cfg::kSyncGapMs) return false;
  const uint32_t bit = (phaseMs - cfg::kSyncStartMs - cfg::kSyncGapMs) / cfg::kSyncBitMs;
  if (bit < cfg::kSyncBits) return (word >> (cfg::kSyncBits - 1 - bit)) & 1u;
  return false;
}

bool statusLevelAt(uint32_t ms, LedMode m) {
  switch (m) {
    case LedMode::kLogging: return ms % 1000 < 50;
    case LedMode::kSdDown: return ms % 200 < 100;
    case LedMode::kGoldenFail: return true;
    case LedMode::kClosed: {
      const uint32_t p = ms % 2000;
      return p < 600 && (p / 100) % 2 == 0;
    }
  }
  return false;
}

void serviceLeds() {
  const uint32_t phase = s_ms % cfg::kSyncPeriodMs;
  if (phase == 0) {
    if (s_ms != 0) s_syncIndex++;
    s_syncWord = ((s_sessionNumber & 0xFFu) << 8) | (s_syncIndex & 0xFFu);
  }
  const bool want = s_syncEnabled && syncLevelAt(phase, s_syncWord);
  if (want != s_syncLevel) {
    digitalWriteFast(pins::kSyncLed, want ? HIGH : LOW);
    const uint64_t t = clk::nowUs();   // time of the pin write
    s_syncLevel = want;
    src::pushEvent(t, odl::kEventSyncLed, s_syncIndex);
  }
  const bool st = statusLevelAt(s_ms, s_ledMode);
  if (st != s_statusLevel) {
    digitalWriteFast(pins::kStatusLed, st ? HIGH : LOW);
    s_statusLevel = st;
  }
}

void emitHealth(uint64_t now) {
  if (TEMPMON_TEMPSENSE0 & 0x4U) {   // a finished measurement exists; no busy wait
    const float c = tempmonGetTemp();
    s_tempCdeg = static_cast<int16_t>(c * 100.0f + (c >= 0 ? 0.5f : -0.5f));
  }
  odl::HealthPayload h;
  h.ring_high_water = ring::highWater();
  h.total_drops = ring::totalDrops();
  h.i2c_err_wire = i2c::errors(i2c::kBus0);
  h.i2c_err_wire1 = i2c::errors(i2c::kBus1);
  h.i2c_err_wire2 = i2c::errors(i2c::kBus2);
  {
    IrqGuard guard;
    h.sd_max_write_us = s_sdMaxWriteHealth;
    s_sdMaxWriteHealth = 0;
  }
  h.mcu_temp_cdeg = s_tempCdeg;
  h.sd_sync_count = s_sdSyncs;
  src::pushHealth(now, h);
}

void housekeepingTick() {
  const uint64_t now = clk::nowUs();
  serviceButton(s_mark, now, false);
  serviceButton(s_stop, now, true);
  serviceLeds();
  i2c::supervise();
  if (++s_powerDiv >= cfg::kPowerDivider) {
    s_powerDiv = 0;
    drv::triggerPower(now);
  }
  if (++s_healthDiv >= cfg::kHealthDivider) {
    s_healthDiv = 0;
    emitHealth(now);
  }
  s_ms++;
}

}  // namespace

void begin(uint32_t sessionNumberForSync) {
  s_sessionNumber = sessionNumberForSync;
  pinMode(pins::kSyncLed, OUTPUT);
  digitalWriteFast(pins::kSyncLed, LOW);
  pinMode(pins::kStatusLed, OUTPUT);
  digitalWriteFast(pins::kStatusLed, LOW);
  // Operator buttons stay real in every build (MARK a parabola, STOP for a clean close).
  pinMode(pins::kMarkButton, INPUT_PULLUP);
  pinMode(pins::kStopButton, INPUT_PULLUP);
  attachInterrupt(pins::kMarkButton, isrMark, CHANGE);
  attachInterrupt(pins::kStopButton, isrStop, CHANGE);
  if (!cfg::kSynthetic) {
    pinMode(pins::kHall, INPUT_PULLUP);
    attachInterrupt(pins::kHall, isrHall, FALLING);
    pinMode(pins::kRpm, INPUT_PULLUP);   // pull-up only, 3.3 V; FreqMeasureMulti sets the mux
    s_rpmOk = s_rpm.begin(pins::kRpm, FREQMEASUREMULTI_RAISING);
    if (s_rpmOk) {
      IrqGuard guard;
      s_fmmIsr = _VectorsRam[IRQ_FLEXPWM4_0 + 16];
      attachInterruptVector(IRQ_FLEXPWM4_0, rpmVector);
      NVIC_SET_PRIORITY(IRQ_FLEXPWM4_0, cfg::kPrioRpm);
    }
  }
  NVIC_SET_PRIORITY(IRQ_GPIO6789, cfg::kPrioEdge);
}

void startHousekeeping() {
  s_timer.priority(cfg::kPrioTimer);
  s_timer.begin(housekeepingTick, cfg::kHousekeepingUs);
}

void setSessionNumber(uint32_t n) { s_sessionNumber = n; }
void setLedMode(LedMode m) { s_ledMode = m; }
bool closeRequested() { return s_closeRequested; }
void stopSyncLed() { s_syncEnabled = false; }

uint32_t rpmTickHz() { return F_BUS_ACTUAL; }
bool rpmCaptureOk() { return s_rpmOk; }

void noteSdWrite(uint32_t us) {
  IrqGuard guard;
  if (us > s_sdMaxWriteHealth) s_sdMaxWriteHealth = us;
  if (us > s_sdMaxWriteUsb) s_sdMaxWriteUsb = us;
}

void noteSdSync() { s_sdSyncs = s_sdSyncs + 1; }
uint32_t sdSyncCount() { return s_sdSyncs; }

int16_t lastTempCdeg() { return s_tempCdeg; }
uint32_t markCount() { return s_mark.count; }
uint32_t stopCount() { return s_stop.count; }

uint32_t takeSdMaxWriteUsb() {
  IrqGuard guard;
  const uint32_t v = s_sdMaxWriteUsb;
  s_sdMaxWriteUsb = 0;
  return v;
}

void synthHallEdge(uint64_t t) { hallAccept(t); }

}  // namespace inputs
