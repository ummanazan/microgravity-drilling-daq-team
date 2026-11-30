// clock64.cpp: GPT1-based 64-bit microsecond clock (see clock64.h for the design).
#include <Arduino.h>

#include "clock64.h"
#include "util.h"

namespace clk {
namespace {
volatile uint32_t s_high = 0;
volatile uint32_t s_last = 0;
uint32_t s_inputHz = 0;
uint32_t s_prescaler = 0;
uint32_t s_clkSrc = 0;
bool s_ok = false;

void startGpt(uint32_t clkSrc, uint32_t prescale) {
  GPT1_CR = 0;
  GPT1_IR = 0;
  GPT1_SR = 0x3F;
  GPT1_PR = GPT_PR_PRESCALER(prescale);   // PRESCALER24M stays 0 (divide by 1)
  // ENMOD resets the counter on enable, FRR = free running over the full 32 bits.
  uint32_t cr = GPT_CR_CLKSRC(clkSrc) | GPT_CR_FRR | GPT_CR_ENMOD;
  if (clkSrc == 5) cr |= GPT_CR_EN_24M;
  GPT1_CR = cr;
  GPT1_CR = cr | GPT_CR_EN;
}

// Raw input frequency of one clock source, measured against the ARM cycle counter over 2 ms.
uint64_t measureHz(uint32_t clkSrc) {
  startGpt(clkSrc, 0);
  const uint32_t cycles = F_CPU_ACTUAL / 500;
  const uint32_t c0 = ARM_DWT_CYCCNT;
  const uint32_t g0 = GPT1_CNT;
  while (ARM_DWT_CYCCNT - c0 < cycles) {
  }
  const uint32_t g1 = GPT1_CNT;
  const uint32_t c1 = ARM_DWT_CYCCNT;
  return static_cast<uint64_t>(g1 - g0) * F_CPU_ACTUAL / (c1 - c0);
}

bool wholeMhz(uint64_t hz, uint32_t &mhz) {
  mhz = static_cast<uint32_t>((hz + 500000ULL) / 1000000ULL);
  if (mhz < 1 || mhz > 4096) return false;
  const uint64_t ref = static_cast<uint64_t>(mhz) * 1000000ULL;
  const uint64_t err = hz > ref ? hz - ref : ref - hz;
  return err * 500ULL <= hz;   // within 0.2 %
}
}  // namespace

void begin() {
  CCM_CCGR1 |= CCM_CCGR1_GPT1_BUS(CCM_CCGR_ON) | CCM_CCGR1_GPT1_SERIAL(CCM_CCGR_ON);
  // Candidate inputs, all derived from the 24 MHz crystal: 1 = peripheral clock (ipg), 2 = high
  // frequency reference (perclk, 24 MHz in the core's clock setup), 5 = crystal oscillator.
  // The first one that measures as a whole number of MHz is used with a prescaler to 1 MHz.
  const uint32_t candidates[3] = {1, 2, 5};
  s_ok = false;
  for (uint32_t src : candidates) {
    uint32_t mhz = 0;
    if (wholeMhz(measureHz(src), mhz)) {
      s_clkSrc = src;
      s_inputHz = mhz * 1000000UL;
      s_prescaler = mhz - 1;
      s_ok = true;
      break;
    }
  }
  if (!s_ok) {   // keep a running counter even if no measurement was clean; reported in the header
    s_clkSrc = 5;
    s_inputHz = 24000000UL;
    s_prescaler = 23;
  }
  startGpt(s_clkSrc, s_prescaler);
  s_high = 0;
  s_last = 0;
}

uint64_t nowUs() {
  IrqGuard guard;
  const uint32_t lo = GPT1_CNT;
  if (lo < s_last) s_high = s_high + 1;
  s_last = lo;
  return (static_cast<uint64_t>(s_high) << 32) | lo;
}

uint32_t inputHz() { return s_inputHz; }
uint32_t prescaler() { return s_prescaler; }
uint32_t clockSource() { return s_clkSrc; }
bool ok() { return s_ok; }

}  // namespace clk
