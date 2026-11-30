// sources.cpp: counters, sample slots and record producers (see sources.h).
#include <Arduino.h>

#include "config.h"
#include "ring.h"
#include "sources.h"
#include "util.h"

namespace src {

SampleSlot g_slot[kSampledCount];

namespace {
volatile Latest s_latest;
volatile uint16_t s_rpmCounter = 0;
volatile uint16_t s_healthCounter = 0;

constexpr uint32_t kUsbEventSlots = 32;
UsbEvent s_usbEvents[kUsbEventSlots];
volatile uint32_t s_usbHead = 0;
volatile uint32_t s_usbTail = 0;
volatile uint32_t s_usbLost = 0;

constexpr uint8_t kTypeOf[kSampledCount] = {odl::kTypeFrameImu, odl::kTypeDrillImu, odl::kTypeAxialAdc,
                                            odl::kTypeTorqueAdc, odl::kTypePower};

void initSlot(uint8_t i, uint32_t hz) {
  SampleSlot &s = g_slot[i];
  s.req = 0;
  s.taken = 0;
  s.t = 0;
  s.counter = 0;
  s.next = 0;
  s.prev = 0;
  s.havePrev = false;
  s.periodNs = cfg::periodNs(hz);
  s.inferredMissed = 0;
  s.emptyPolls = 0;
}
}  // namespace

void begin() {
  initSlot(kFrame, cfg::kFrameHz);
  initSlot(kDrill, cfg::kDrillHz);
  initSlot(kAxial, cfg::kAdcHz);
  initSlot(kTorque, cfg::kAdcHz);
  initSlot(kPower, cfg::kPowerHz);
  IrqGuard guard;
  s_latest.imuValid[0] = s_latest.imuValid[1] = false;
  s_latest.adcValid[0] = s_latest.adcValid[1] = false;
  s_latest.powerValid = false;
  s_latest.rpmValid = false;
}

void setRate(uint8_t index, uint32_t hz) {
  if (index >= kSampledCount || hz == 0) return;   // 0 = switched off: keep the default period
  initSlot(index, hz);
}

void slotRequest(uint8_t index, uint64_t t) {
  SampleSlot &s = g_slot[index];
  IrqGuard guard;
  if (s.havePrev && t > s.prev) {
    const uint64_t gapNs = (t - s.prev) * 1000ULL;
    if (gapNs * 2ULL > 3ULL * s.periodNs) {
      // Gap longer than 1.5 periods: samples were probably missed (overwritten in the sensor
      // before a poll read them). Nearest whole number of periods, minus the one this sample is.
      const uint64_t periods = (gapNs + s.periodNs / 2) / s.periodNs;
      if (periods > 1) {
        const uint64_t missed = periods - 1;
        s.next = static_cast<uint16_t>(s.next + missed);
        s.inferredMissed = s.inferredMissed + static_cast<uint32_t>(missed);
      }
    }
  }
  s.counter = s.next;
  s.next = static_cast<uint16_t>(s.next + 1);
  s.t = t;
  s.prev = t;
  s.havePrev = true;
  s.req = s.req + 1;
}

bool slotTake(uint8_t index, uint64_t &t, uint16_t &counter) {
  SampleSlot &s = g_slot[index];
  IrqGuard guard;
  if (s.req == s.taken) return false;
  t = s.t;
  counter = s.counter;
  s.taken = s.req;
  return true;
}

bool slotPending(uint8_t index) {
  const SampleSlot &s = g_slot[index];
  return s.req != s.taken;
}

// Each counter has exactly one writer (the bus or SPI interrupt of that source), and 32-bit reads
// are atomic on the Cortex-M7, so no guard is needed.
void noteEmptyPoll(uint8_t index) { g_slot[index].emptyPolls = g_slot[index].emptyPolls + 1; }
uint32_t emptyPolls(uint8_t index) { return g_slot[index].emptyPolls; }
uint32_t missedSamples(uint8_t index) { return g_slot[index].inferredMissed; }

void pushImu(uint8_t index, uint16_t counter, uint64_t t, const int16_t v[6]) {
  odl::ImuPayload p;
  p.ax = v[0];
  p.ay = v[1];
  p.az = v[2];
  p.gx = v[3];
  p.gy = v[4];
  p.gz = v[5];
  ring::push(kTypeOf[index], counter, t, &p);
  const uint8_t k = index == kFrame ? 0 : 1;
  IrqGuard guard;
  for (int i = 0; i < 6; ++i) s_latest.imu[k][i] = v[i];
  s_latest.imuT[k] = t;
  s_latest.imuValid[k] = true;
}

void pushAdc(uint8_t index, uint16_t counter, uint64_t t, int32_t count, uint8_t status) {
  odl::AdcPayload p;
  p.count = count;
  p.status = status;
  ring::push(kTypeOf[index], counter, t, &p);
  const uint8_t k = index == kAxial ? 0 : 1;
  IrqGuard guard;
  s_latest.adc[k] = count;
  s_latest.adcT[k] = t;
  s_latest.adcValid[k] = true;
}

void pushPower(uint16_t counter, uint64_t t, uint32_t reg20, uint32_t reg21) {
  odl::PowerPayload p;
  p.reg20 = reg20;
  p.reg21 = reg21;
  ring::push(odl::kTypePower, counter, t, &p);
  IrqGuard guard;
  s_latest.power[0] = reg20;
  s_latest.power[1] = reg21;
  s_latest.powerT = t;
  s_latest.powerValid = true;
}

void pushRpm(uint64_t t, uint32_t periodTicks) {
  odl::RpmPayload p;
  p.period_ticks = periodTicks;
  const uint16_t c = s_rpmCounter;
  s_rpmCounter = static_cast<uint16_t>(c + 1);   // advances even when the push is dropped
  ring::push(odl::kTypeRpm, c, t, &p);
  IrqGuard guard;
  s_latest.rpmPeriod = periodTicks;
  s_latest.rpmT = t;
  s_latest.rpmValid = true;
}

void pushHealth(uint64_t t, const odl::HealthPayload &h) {
  const uint16_t c = s_healthCounter;
  s_healthCounter = static_cast<uint16_t>(c + 1);
  ring::push(odl::kTypeHealth, c, t, &h);
}

void pushEvent(uint64_t t, uint8_t code, uint32_t arg, bool force) {
  ring::pushEvent(t, code, arg, force);
  IrqGuard guard;
  const uint32_t head = s_usbHead;
  if (head - s_usbTail >= kUsbEventSlots) {
    s_usbLost = s_usbLost + 1;
    return;
  }
  UsbEvent &e = s_usbEvents[head % kUsbEventSlots];
  e.t = t;
  e.code = code;
  e.arg = arg;
  s_usbHead = head + 1;
}

void snapshot(Latest &out) {
  IrqGuard guard;
  for (int k = 0; k < 2; ++k) {
    out.imuValid[k] = s_latest.imuValid[k];
    for (int i = 0; i < 6; ++i) out.imu[k][i] = s_latest.imu[k][i];
    out.imuT[k] = s_latest.imuT[k];
    out.adcValid[k] = s_latest.adcValid[k];
    out.adc[k] = s_latest.adc[k];
    out.adcT[k] = s_latest.adcT[k];
  }
  out.powerValid = s_latest.powerValid;
  out.power[0] = s_latest.power[0];
  out.power[1] = s_latest.power[1];
  out.powerT = s_latest.powerT;
  out.rpmValid = s_latest.rpmValid;
  out.rpmPeriod = s_latest.rpmPeriod;
  out.rpmT = s_latest.rpmT;
}

bool popUsbEvent(UsbEvent &e) {
  IrqGuard guard;
  const uint32_t tail = s_usbTail;
  if (tail == s_usbHead) return false;
  e = s_usbEvents[tail % kUsbEventSlots];
  s_usbTail = tail + 1;
  return true;
}

uint32_t usbEventsLost() {
  IrqGuard guard;
  const uint32_t v = s_usbLost;
  s_usbLost = 0;
  return v;
}

}  // namespace src
