// i2c_engine.h: register-level LPI2C master for Wire, Wire1 and Wire2.
//
// Why not Wire's transfer functions: in core 1.62.0 (libraries/Wire/WireIMXRT.cpp)
// endTransmission() and requestFrom() poll the peripheral, measure their timeouts with
// elapsedMillis (SysTick at priority 32, so frozen inside any interrupt at priority 32 or
// higher) and call yield() in the polling loop. That makes them unsuitable for interrupt
// context: a stuck bus would hang the interrupt forever and yield() would run main-loop event
// handlers from an ISR. They also block for the whole transfer, serialising the three buses.
//
// Design used here: TwoWire::begin() and setClock(400000) are still used once for clock gating,
// pin mux, pad configuration and bus timing. All transfers then use this engine:
//   * Boot (thread mode, before sampling starts): blocking transfers polled with ARM cycle-counter
//     timeouts (no SysTick, no yield).
//   * Runtime: one interrupt-driven state machine per bus (LPI2C1/3/4 vectors at cfg::kPrioI2c).
//     The poll timer (drivers.cpp) marks a status read as due and pends the bus interrupt; the bus
//     ISR asks the driver's pick function for the next job, feeds the 4-entry command FIFO and
//     drains the RX FIFO byte by byte, then hands the bytes to the driver's done function. The
//     driver decides what a finished status read means (new data: stamp the time, queue the data
//     read). The three buses run concurrently and keep running while the main loop is blocked in
//     an SD write.
//   * Supervision (1 kHz housekeeping timer, lower priority): a transaction older than
//     cfg::kI2cTimeoutUs is aborted with the bus interrupt masked, the master is reset, and SCL is
//     clocked up to nine times by GPIO followed by a STOP to free a slave holding SDA low.
//     Every failed attempt and every recovery increments the bus error counter (saturating).
#pragma once

#include <stdint.h>

namespace i2c {

enum BusId : uint8_t { kBus0 = 0, kBus1 = 1, kBus2 = 2, kBusCount = 3 };

struct Step {
  uint8_t reg;
  uint8_t len;
};

enum JobKind : uint8_t { kJobData = 0, kJobStatusPoll = 1 };

struct Job {
  uint8_t source;       // src::SourceIndex
  uint8_t kind;         // JobKind: a data read, or a 1-byte status poll (the engine does not care)
  uint8_t addr;
  uint8_t nsteps;
  Step steps[2];
  uint64_t t;           // data job: time the status read found new data (or the 50 Hz power trigger)
  uint16_t counter;     // data job: counter assigned at that moment
  uint64_t startUs;     // when the first attempt began
  uint8_t retries;
};

using PickFn = bool (*)(uint8_t bus, Job &job);
// Called from the bus interrupt only when every step succeeded (after at most one retry), right
// after the STOP condition was seen. A failed data job produces no record; its counter was already
// consumed when the status read found new data, so logcheck reports the loss as COUNTER_GAP and the
// bus error counter shows the cause. A failed status poll is simply retried at the next poll.
using DoneFn = void (*)(uint8_t bus, const Job &job, const uint8_t *data);

void begin();
void setHandlers(uint8_t bus, PickFn pick, DoneFn done);
void enableRuntime(uint8_t bus);    // attach vector, set priority, enable IRQ
void kick(uint8_t bus);             // pend the bus interrupt so it looks for work
void supervise();                   // housekeeping context only

// Blocking transfers for boot-time probing and configuration (thread mode only).
bool readRegs(uint8_t bus, uint8_t addr, uint8_t reg, uint8_t *dst, uint8_t n);
bool writeReg(uint8_t bus, uint8_t addr, uint8_t reg, uint8_t value);
// Address-only probe (START, address + write bit, STOP): true when a device acknowledged. Used by the
// boot-time scan (bus_scan.cpp). A "no acknowledge" is not counted as a bus error; a timeout is.
bool probe(uint8_t bus, uint8_t addr);

uint16_t errors(uint8_t bus);
uint32_t recoveries(uint8_t bus);

}  // namespace i2c
