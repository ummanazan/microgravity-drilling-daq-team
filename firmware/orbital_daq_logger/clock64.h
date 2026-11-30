// clock64.h: one 64-bit microsecond MCU clock for every timestamp in the log.
//
// Source: GPT1, a 32-bit free-running hardware counter, prescaled to exactly 1 MHz from its
// crystal-locked input clock. The input frequency is measured against the ARM cycle counter at
// boot so the prescaler does not depend on an assumption about the clock tree (begin()).
// Choice: GPT1 is unused by the core and libraries, counts in hardware with no interrupt load,
// is independent of the CPU clock, and gives the log's native 1 us resolution directly. The ARM
// cycle counter (600 MHz) is finer but wraps every 7.2 s and would need a periodic extender
// interrupt; micros() wraps after 71.6 minutes and depends on SysTick, which is masked inside
// higher-priority interrupts.
//
// Extension to 64 bits: nowUs() reads the counter with interrupts briefly masked and carries a
// wrap into the high word when the counter value went backwards. It is called at least every
// millisecond by the housekeeping timer, far more often than the 71.6-minute wrap, so no wrap
// can be missed. It is safe from thread mode and every interrupt priority.
#pragma once

#include <stdint.h>

namespace clk {

void begin();
uint64_t nowUs();
// GPT1 input clock as measured at boot (Hz, rounded to whole MHz) and the prescaler used.
uint32_t inputHz();
uint32_t prescaler();
uint32_t clockSource();   // GPT CLKSRC field value that was selected (1, 2 or 5)
bool ok();   // true when the measured input is a whole number of MHz (within 0.2%)

}  // namespace clk
