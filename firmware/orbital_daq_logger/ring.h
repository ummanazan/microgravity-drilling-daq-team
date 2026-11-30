// ring.h: 256 kB byte ring of variable-length records in DMAMEM (RAM2).
//
// Many producers (interrupts at several priorities), one consumer (the SD writer in the main
// loop). A push is one bounds check plus one short copy with interrupts masked (at most 35
// bytes, well under 1 us), so producers at any priority are atomic with respect to each other.
// The consumer reads without masking and publishes freed space by advancing the tail.
//
// Ring entry layout: u8 type, u16 counter, u64 absolute time (us), then the record payload from
// log_format.h. The writer converts the absolute time to the block-relative dt_us.
//
// When a push does not fit, the record is dropped and counted per source type; the writer
// turns the tallies into DROP records (docs/LOG_FORMAT.md, writer rule 7).
#pragma once

#include <stdint.h>

namespace ring {

constexpr uint32_t kEntryHeader = 11;
constexpr uint32_t kMaxPayload = 24;

struct Entry {
  uint8_t type;
  uint16_t counter;
  uint64_t t;
  uint8_t payload[kMaxPayload];
  uint32_t size;      // bytes the entry occupies in the ring
};

void begin();
// Gate: when false, pushes are refused silently (not counted as drops). Used after clean close
// and when the golden self-test failed (no SD logging).
void setAccepting(bool on);
bool accepting();

// Push a sampled, RPM or health record whose counter the producer already assigned. Returns
// false and counts a drop when full.
bool push(uint8_t type, uint16_t counter, uint64_t t, const void *payload);
// Push an EVENT record; the shared event counter is assigned inside the critical section so
// event counters follow push order (docs/LOG_FORMAT.md, counter semantics). `force` bypasses
// the accepting gate (used once for the CLOSE event).
bool pushEvent(uint64_t t, uint8_t code, uint32_t arg, bool force = false);

// Consumer side (main loop only).
bool peek(Entry &e);
void pop(const Entry &e);

uint32_t used();
uint32_t highWater();
uint32_t totalDrops();
uint32_t takeLost(uint8_t type);   // returns and clears the per-type tally since last call

}  // namespace ring
