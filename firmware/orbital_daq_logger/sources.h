// sources.h: per-source counters, sample slots, latest values for USB, record producers.
//
// Exactly one producer context per sampled source (frame IMU: Wire state machine; drill IMU:
// Wire1 state machine, or the SPI poll interrupt in the ORBITAL_DRILL_IMU_SPI build; axial:
// Wire1; torque: Wire2; power: Wire; RPM: FlexPWM capture interrupt; health: housekeeping timer).
// Events have several producers and share one counter assigned at ring push.
//
// A "slot" is the hand-off between "a new sample exists at time t" and "read its data now".
// For the polled sensors, slotRequest() is called at the completion of the status read that found
// new data; for the power sensor, by the 50 Hz housekeeping trigger; in the SYNTH build, by the
// generator. The counter is assigned right there, before the data read and before the ring push,
// so a failed read, an overwritten slot or a full ring all leave a counter gap.
//
// Suspected missed samples: when the time since the previous accepted sample is longer than
// 1.5 nominal periods, a sensor sample was probably overwritten before it was read. The counter
// is then advanced by the inferred number of missed samples, so logcheck reports COUNTER_GAP
// instead of hiding the loss, and the per-source total is kept for the USB health line.
// Status polls that found no new data are counted too (normal: about 1.2 to 2 per sample).
#pragma once

#include <stdint.h>

#include "log_format.h"

namespace src {

enum SourceIndex : uint8_t { kFrame = 0, kDrill = 1, kAxial = 2, kTorque = 3, kPower = 4, kSampledCount = 5 };

struct SampleSlot {
  volatile uint32_t req;        // incremented per request (new data found, timer tick, generator)
  volatile uint32_t taken;      // reader's copy of req
  volatile uint64_t t;          // time of the newest request
  volatile uint16_t counter;    // counter assigned to the newest request
  uint16_t next;                // next counter to assign
  uint64_t prev;                // previous request time
  bool havePrev;
  uint32_t periodNs;
  volatile uint32_t inferredMissed;   // cumulative suspected missed samples, for diagnostics
  volatile uint32_t emptyPolls;       // cumulative status polls that found no new data
};

extern SampleSlot g_slot[kSampledCount];

void begin();   // slots at the built-in default rates (config.h)
// The rate a source really runs at (from DAQCONFIG.TXT or the defaults); before sampling starts only.
void setRate(uint8_t index, uint32_t hz);
// Register "a new sample exists at time t". Safe from any interrupt priority.
void slotRequest(uint8_t index, uint64_t t);
// Reader: fetch the newest pending request. Returns false when nothing is pending.
bool slotTake(uint8_t index, uint64_t &t, uint16_t &counter);
bool slotPending(uint8_t index);

// Polling diagnostics (cumulative since boot, read by the USB health line).
void noteEmptyPoll(uint8_t index);
uint32_t emptyPolls(uint8_t index);
uint32_t missedSamples(uint8_t index);

// Producers: push into the ring and update the USB latest-value snapshot.
void pushImu(uint8_t index, uint16_t counter, uint64_t t, const int16_t v[6]);
void pushAdc(uint8_t index, uint16_t counter, uint64_t t, int32_t count, uint8_t status);
void pushPower(uint16_t counter, uint64_t t, uint32_t reg20, uint32_t reg21);
void pushRpm(uint64_t t, uint32_t periodTicks);      // single producer; assigns the counter
void pushHealth(uint64_t t, const odl::HealthPayload &h);
// Ring plus USB event queue. `force` bypasses the ring's accepting gate (CLOSE only).
void pushEvent(uint64_t t, uint8_t code, uint32_t arg, bool force = false);

// Latest-value snapshot for the 50 Hz USB stream (display only; the SD log is the record).
struct Latest {
  bool imuValid[2];
  int16_t imu[2][6];
  uint64_t imuT[2];
  bool adcValid[2];
  int32_t adc[2];
  uint64_t adcT[2];
  bool powerValid;
  uint32_t power[2];
  uint64_t powerT;
  bool rpmValid;
  uint32_t rpmPeriod;
  uint64_t rpmT;
};
void snapshot(Latest &out);

// USB event queue (filled by every event producer, drained by the USB link).
struct UsbEvent {
  uint64_t t;
  uint8_t code;
  uint32_t arg;
};
bool popUsbEvent(UsbEvent &e);
uint32_t usbEventsLost();

}  // namespace src
