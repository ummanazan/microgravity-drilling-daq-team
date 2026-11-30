// i2c_engine.cpp: register-level LPI2C master (see i2c_engine.h for the design and reasons).
#include <Arduino.h>
#include <Wire.h>

#include "clock64.h"
#include "config.h"
#include "i2c_engine.h"
#include "pins.h"
#include "util.h"

namespace i2c {
namespace {

constexpr uint32_t kErrFlags = LPI2C_MSR_NDF | LPI2C_MSR_ALF | LPI2C_MSR_FEF | LPI2C_MSR_PLTF;
constexpr uint32_t kRunIrqs = LPI2C_MIER_TDIE | LPI2C_MIER_RDIE | LPI2C_MIER_SDIE | LPI2C_MIER_NDIE |
                              LPI2C_MIER_ALIE | LPI2C_MIER_FEIE | LPI2C_MIER_PLTIE;
constexpr uint32_t kClearFlags = 0x00007F00;

struct BusHw {
  IMXRT_LPI2C_t *port;
  TwoWire *wire;
  IRQ_NUMBER_t irq;
  uint8_t sda;
  uint8_t scl;
  uint32_t sdaMux;   // pad mux values from the Wire hardware tables (ALT + SION)
  uint32_t sclMux;
};

enum State : uint8_t { kIdle = 0, kBusy = 1 };

struct Bus {
  BusHw hw;
  PickFn pick;
  DoneFn done;
  volatile uint8_t state;
  Job job;
  uint8_t step;
  uint32_t cmd[6];
  uint8_t ncmd;
  uint8_t icmd;
  uint8_t data[16];
  uint8_t ndata;
  uint8_t irx;
  uint8_t nrx;
  volatile uint32_t startCyc;
  volatile uint16_t errors;
  volatile uint32_t recoveries;
  volatile bool needRecovery;
  uint64_t lastRecoveryUs;
  bool runtime;
};

Bus s_bus[kBusCount];

inline uint32_t cyclesPerUs() { return F_CPU_ACTUAL / 1000000UL; }

void bumpError(Bus &b) {
  if (b.errors < 0xFFFF) b.errors = static_cast<uint16_t>(b.errors + 1);
}

void configFifo(Bus &b) {
  // RX watermark 0: RDF as soon as one byte arrives. TX watermark 1: refill when nearly empty.
  b.hw.port->MFCR = LPI2C_MFCR_RXWATER(0) | LPI2C_MFCR_TXWATER(1);
  b.hw.port->MIER = 0;
  b.hw.port->MSR = kClearFlags;
}

void resetMaster(Bus &b) {
  IMXRT_LPI2C_t *p = b.hw.port;
  p->MIER = 0;
  p->MCR = LPI2C_MCR_RST;
  p->MCR = 0;
  b.hw.wire->setClock(cfg::kI2cHz);   // rewrites timing registers and sets MEN
  configFifo(b);
}

// Free a slave that holds SDA low: up to nine SCL clocks by GPIO, then a STOP. Pads keep the
// open-drain setting from Wire's PINCONFIG, so driving "high" only releases the line.
bool busClear(Bus &b) {
  const uint8_t sda = b.hw.sda;
  const uint8_t scl = b.hw.scl;
  const uint32_t sdaMask = digitalPinToBitMask(sda);
  const uint32_t sclMask = digitalPinToBitMask(scl);
  *portModeRegister(sda) &= ~sdaMask;
  *portConfigRegister(sda) = 5 | 0x10;
  *portSetRegister(scl) = sclMask;
  *portModeRegister(scl) |= sclMask;
  *portConfigRegister(scl) = 5 | 0x10;
  delayMicroseconds(5);
  for (int i = 0; i < 9; ++i) {
    if (*portInputRegister(sda) & sdaMask) break;
    *portClearRegister(scl) = sclMask;
    delayMicroseconds(5);
    *portSetRegister(scl) = sclMask;
    delayMicroseconds(5);
  }
  // STOP: SDA low while SCL high, then release SDA.
  *portClearRegister(sda) = sdaMask;
  *portModeRegister(sda) |= sdaMask;
  delayMicroseconds(5);
  *portSetRegister(sda) = sdaMask;
  delayMicroseconds(5);
  const bool ok = (*portInputRegister(sda) & sdaMask) && (*portInputRegister(scl) & sclMask);
  *portModeRegister(sda) &= ~sdaMask;
  *portModeRegister(scl) &= ~sclMask;
  *portConfigRegister(sda) = b.hw.sdaMux;
  *portConfigRegister(scl) = b.hw.sclMux;
  return ok;
}

void recover(Bus &b) {
  resetMaster(b);
  busClear(b);
  resetMaster(b);
  b.recoveries = b.recoveries + 1;
  bumpError(b);
}

void waitIdle(Bus &b, uint32_t us) {
  const uint32_t c0 = ARM_DWT_CYCCNT;
  const uint32_t limit = us * cyclesPerUs();
  while ((b.hw.port->MSR & LPI2C_MSR_BBF) && ARM_DWT_CYCCNT - c0 < limit) {
  }
}

// Ends a transfer that failed with a NACK (NDF) or a pin-low timeout (PLTF) with a STOP, and waits
// until the bus is free. Returns false if the bus is still busy after `us` (the caller recovers it).
//
// Why the explicit STOP (firmware 0.3.1): flushing the FIFOs also throws away the STOP this transfer
// had queued, and the LPI2C master then keeps the bus (SCL held low) instead of releasing it. On the
// real board (2026-11-22) the boot-time scan ended each bus with a NACK at 0x77; about 15 ms later the
// pin-low timeout that Wire.setClock() programs (MCFGR3 PINLOW) fired, and the first transfer after the
// scan, the frame IMU's WHO_AM_I read, failed with PLTF (1 Wire error) although the scan had just
// identified the chip. Teensy's Wire (WireIMXRT.cpp endTransmission) and NXP's fsl_lpi2c driver both
// queue a STOP after a NACK for the same reason; the STOP may be queued while NDF is still set (the
// master only refuses a new START until NDF is cleared).
bool endWithStop(Bus &b, uint32_t us) {
  IMXRT_LPI2C_t *p = b.hw.port;
  p->MCR |= LPI2C_MCR_RTF | LPI2C_MCR_RRF;
  p->MTDR = LPI2C_MTDR_CMD_STOP;
  const uint32_t c0 = ARM_DWT_CYCCNT;
  const uint32_t limit = us * cyclesPerUs();
  while ((p->MSR & (LPI2C_MSR_MBF | LPI2C_MSR_BBF)) && ARM_DWT_CYCCNT - c0 < limit) {
  }
  p->MSR = kClearFlags;
  return !(p->MSR & (LPI2C_MSR_MBF | LPI2C_MSR_BBF));
}

void buildRead(Bus &b, uint8_t addr, uint8_t reg, uint8_t n) {
  b.cmd[0] = LPI2C_MTDR_CMD_START | static_cast<uint32_t>(addr << 1);
  b.cmd[1] = LPI2C_MTDR_CMD_TRANSMIT | reg;
  b.cmd[2] = LPI2C_MTDR_CMD_START | static_cast<uint32_t>(addr << 1) | 1u;
  b.cmd[3] = LPI2C_MTDR_CMD_RECEIVE | static_cast<uint32_t>(n - 1);
  b.cmd[4] = LPI2C_MTDR_CMD_STOP;
  b.ncmd = 5;
  b.icmd = 0;
  b.nrx = n;
  b.irx = 0;
}

void feed(Bus &b) {
  IMXRT_LPI2C_t *p = b.hw.port;
  while (b.icmd < b.ncmd && (p->MFSR & 0x7) < 4) p->MTDR = b.cmd[b.icmd++];
}

void drain(Bus &b) {
  IMXRT_LPI2C_t *p = b.hw.port;
  while ((p->MFSR >> 16) & 0x7) {
    const uint32_t d = p->MRDR;
    if (b.irx < b.nrx && b.ndata < sizeof(b.data)) {
      b.data[b.ndata++] = static_cast<uint8_t>(d);
      b.irx++;
    }
  }
}

bool startStep(Bus &b) {
  IMXRT_LPI2C_t *p = b.hw.port;
  const uint32_t msr = p->MSR;
  if ((msr & LPI2C_MSR_BBF) && !(msr & LPI2C_MSR_MBF)) {
    b.needRecovery = true;   // another driver of the bus or a stuck line
    return false;
  }
  p->MCR |= LPI2C_MCR_RTF | LPI2C_MCR_RRF;
  p->MSR = kClearFlags;
  const Step &s = b.job.steps[b.step];
  buildRead(b, b.job.addr, s.reg, s.len);
  feed(b);
  p->MIER = b.icmd < b.ncmd ? kRunIrqs : (kRunIrqs & ~LPI2C_MIER_TDIE);
  return true;
}

void finishJob(Bus &b, uint8_t id, bool ok) {
  b.hw.port->MIER = 0;
  b.state = kIdle;
  if (ok && b.done) b.done(id, b.job, b.data);
}

bool beginJob(Bus &b) {
  b.step = 0;
  b.ndata = 0;
  b.startCyc = ARM_DWT_CYCCNT;
  return startStep(b);
}

void failAttempt(Bus &b, uint8_t id, uint32_t msr) {
  IMXRT_LPI2C_t *p = b.hw.port;
  p->MIER = 0;
  // After a NACK or a pin-low timeout end the transfer with a STOP (endWithStop explains why); after
  // arbitration loss, a FIFO error or an early STOP send nothing (Wire does the same for FEF).
  bool idle = true;
  if (msr & (LPI2C_MSR_NDF | LPI2C_MSR_PLTF)) {
    idle = endWithStop(b, 100);
  } else {
    p->MCR |= LPI2C_MCR_RTF | LPI2C_MCR_RRF;
    p->MSR = kClearFlags;
    waitIdle(b, 100);
  }
  bumpError(b);
  if ((msr & LPI2C_MSR_PLTF) || !idle) b.needRecovery = true;
  if (b.job.retries == 0 && !b.needRecovery) {
    b.job.retries = 1;
    if (beginJob(b)) return;
    bumpError(b);
  }
  finishJob(b, id, false);
}

void scheduleNext(Bus &b, uint8_t id) {
  if (!b.pick || b.needRecovery) return;
  Job j;
  if (!b.pick(id, j)) return;
  b.job = j;
  b.job.retries = 0;
  b.job.startUs = clk::nowUs();
  b.state = kBusy;
  if (!beginJob(b)) {
    bumpError(b);
    finishJob(b, id, false);
  }
}

void serviceIsr(uint8_t id) {
  Bus &b = s_bus[id];
  IMXRT_LPI2C_t *p = b.hw.port;
  if (b.state == kBusy) {
    const uint32_t msr = p->MSR;
    if (msr & kErrFlags) {
      failAttempt(b, id, msr);
    } else {
      feed(b);
      if (b.icmd >= b.ncmd) p->MIER &= ~LPI2C_MIER_TDIE;
      drain(b);
      if (b.irx >= b.nrx && (p->MSR & LPI2C_MSR_SDF)) {
        p->MSR = LPI2C_MSR_SDF;
        b.step++;
        if (b.step < b.job.nsteps) {
          if (!startStep(b)) {
            bumpError(b);
            finishJob(b, id, false);
          }
        } else {
          finishJob(b, id, true);
        }
      } else if ((p->MSR & LPI2C_MSR_SDF) && b.icmd >= b.ncmd) {
        // STOP seen before every byte arrived: never leave a level-triggered SDF pending.
        failAttempt(b, id, 0);
      }
    }
  }
  if (b.state == kIdle) scheduleNext(b, id);
}

void isrBus0() { serviceIsr(0); }
void isrBus1() { serviceIsr(1); }
void isrBus2() { serviceIsr(2); }

bool blockingXfer(uint8_t bus, uint8_t addr, const uint8_t *tx, uint8_t ntx, uint8_t *rx, uint8_t nrx) {
  Bus &b = s_bus[bus];
  IMXRT_LPI2C_t *p = b.hw.port;
  const uint32_t limit = cfg::kI2cTimeoutUs * 4 * cyclesPerUs();
  const uint32_t c0 = ARM_DWT_CYCCNT;
  while ((p->MSR & LPI2C_MSR_BBF) && !(p->MSR & LPI2C_MSR_MBF)) {
    if (ARM_DWT_CYCCNT - c0 > limit) {
      recover(b);
      return false;
    }
  }
  p->MCR |= LPI2C_MCR_RTF | LPI2C_MCR_RRF;
  p->MSR = kClearFlags;
  uint32_t cmd[8];
  uint8_t n = 0;
  cmd[n++] = LPI2C_MTDR_CMD_START | static_cast<uint32_t>(addr << 1);
  for (uint8_t i = 0; i < ntx && n < 5; ++i) cmd[n++] = LPI2C_MTDR_CMD_TRANSMIT | tx[i];
  if (nrx) {
    cmd[n++] = LPI2C_MTDR_CMD_START | static_cast<uint32_t>(addr << 1) | 1u;
    cmd[n++] = LPI2C_MTDR_CMD_RECEIVE | static_cast<uint32_t>(nrx - 1);
  }
  cmd[n++] = LPI2C_MTDR_CMD_STOP;
  uint8_t idx = 0;
  uint8_t got = 0;
  const uint32_t c1 = ARM_DWT_CYCCNT;
  for (;;) {
    while (idx < n && (p->MFSR & 0x7) < 4) p->MTDR = cmd[idx++];
    while ((p->MFSR >> 16) & 0x7) {
      const uint32_t d = p->MRDR;
      if (got < nrx) rx[got++] = static_cast<uint8_t>(d);
    }
    const uint32_t msr = p->MSR;
    if (msr & kErrFlags) {
      // A NACK (an absent device) is not counted as a bus error; a pin-low timeout is, and so is a
      // bus that stays busy after the STOP (it is then recovered: nine SCL clocks and a STOP).
      bool idle = true;
      if (msr & (LPI2C_MSR_NDF | LPI2C_MSR_PLTF)) {
        idle = endWithStop(b, 200);
      } else {
        p->MCR |= LPI2C_MCR_RTF | LPI2C_MCR_RRF;
        p->MSR = kClearFlags;
        waitIdle(b, 100);
      }
      if (msr & LPI2C_MSR_PLTF) bumpError(b);
      if (!idle) recover(b);
      return false;
    }
    if (idx >= n && got >= nrx && (msr & LPI2C_MSR_SDF) && (p->MFSR & 0x7) == 0) {
      p->MSR = LPI2C_MSR_SDF;
      return true;
    }
    if (ARM_DWT_CYCCNT - c1 > limit) {
      bumpError(b);
      recover(b);
      return false;
    }
  }
}

}  // namespace

void begin() {
  s_bus[0].hw = {reinterpret_cast<IMXRT_LPI2C_t *>(IMXRT_LPI2C1_ADDRESS), &Wire, IRQ_LPI2C1, pins::kWireSda,
                 pins::kWireScl, 3 | 0x10, 3 | 0x10};
  s_bus[1].hw = {reinterpret_cast<IMXRT_LPI2C_t *>(IMXRT_LPI2C3_ADDRESS), &Wire1, IRQ_LPI2C3, pins::kWire1Sda,
                 pins::kWire1Scl, 1 | 0x10, 1 | 0x10};
  s_bus[2].hw = {reinterpret_cast<IMXRT_LPI2C_t *>(IMXRT_LPI2C4_ADDRESS), &Wire2, IRQ_LPI2C4, pins::kWire2Sda,
                 pins::kWire2Scl, 0 | 0x10, 0 | 0x10};
  for (uint8_t i = 0; i < kBusCount; ++i) {
    Bus &b = s_bus[i];
    b.pick = nullptr;
    b.done = nullptr;
    b.state = kIdle;
    b.errors = 0;
    b.recoveries = 0;
    b.needRecovery = false;
    b.lastRecoveryUs = 0;
    b.runtime = false;
    b.hw.wire->begin();
    b.hw.wire->setClock(cfg::kI2cHz);
    configFifo(b);
  }
}

void setHandlers(uint8_t bus, PickFn pick, DoneFn done) {
  s_bus[bus].pick = pick;
  s_bus[bus].done = done;
}

void enableRuntime(uint8_t bus) {
  Bus &b = s_bus[bus];
  void (*vec)() = bus == 0 ? isrBus0 : (bus == 1 ? isrBus1 : isrBus2);
  attachInterruptVector(b.hw.irq, vec);
  NVIC_SET_PRIORITY(b.hw.irq, cfg::kPrioI2c);
  b.runtime = true;
  NVIC_ENABLE_IRQ(b.hw.irq);
}

void kick(uint8_t bus) { NVIC_SET_PENDING(s_bus[bus].hw.irq); }

void supervise() {
  const uint32_t timeoutCyc = cfg::kI2cTimeoutUs * cyclesPerUs();
  for (uint8_t i = 0; i < kBusCount; ++i) {
    Bus &b = s_bus[i];
    if (!b.runtime) continue;
    NVIC_DISABLE_IRQ(b.hw.irq);
    __asm__ volatile("dsb\n\tisb" ::: "memory");
    bool restart = false;
    if (b.state == kBusy && ARM_DWT_CYCCNT - b.startCyc > timeoutCyc) {
      bumpError(b);
      finishJob(b, i, false);
      resetMaster(b);
      b.needRecovery = true;
      restart = true;
    }
    if (b.needRecovery && b.state == kIdle) {
      const uint64_t now = clk::nowUs();
      if (now - b.lastRecoveryUs >= cfg::kI2cRecoveryBackoffUs) {
        recover(b);
        b.lastRecoveryUs = now;
        b.needRecovery = false;
        restart = true;
      }
    }
    NVIC_ENABLE_IRQ(b.hw.irq);
    if (restart) kick(i);
  }
}

bool readRegs(uint8_t bus, uint8_t addr, uint8_t reg, uint8_t *dst, uint8_t n) {
  const uint8_t tx[1] = {reg};
  return blockingXfer(bus, addr, tx, 1, dst, n);
}

bool writeReg(uint8_t bus, uint8_t addr, uint8_t reg, uint8_t value) {
  const uint8_t tx[2] = {reg, value};
  return blockingXfer(bus, addr, tx, 2, nullptr, 0);
}

bool probe(uint8_t bus, uint8_t addr) { return blockingXfer(bus, addr, nullptr, 0, nullptr, 0); }

uint16_t errors(uint8_t bus) { return s_bus[bus].errors; }
uint32_t recoveries(uint8_t bus) { return s_bus[bus].recoveries; }

}  // namespace i2c
