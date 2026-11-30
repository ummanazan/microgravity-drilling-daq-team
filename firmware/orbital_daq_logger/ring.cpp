// ring.cpp: interrupt-safe byte ring (see ring.h).
#include <Arduino.h>
#include <string.h>

#include "config.h"
#include "log_format.h"
#include "ring.h"
#include "util.h"

namespace ring {
namespace {
static_assert((cfg::kRingBytes & (cfg::kRingBytes - 1)) == 0, "ring size must be a power of two");
constexpr uint32_t kMask = cfg::kRingBytes - 1;

DMAMEM uint8_t s_buf[cfg::kRingBytes] __attribute__((aligned(32)));
volatile uint32_t s_head = 0;        // total bytes ever pushed (producers, under IrqGuard)
volatile uint32_t s_tail = 0;        // total bytes ever popped (consumer only)
volatile uint32_t s_highWater = 0;
volatile uint32_t s_totalDrops = 0;
volatile uint32_t s_lost[10] = {0};
volatile bool s_accepting = true;
volatile uint16_t s_eventCounter = 0;

inline uint32_t payloadSize(uint8_t type) {
  const uint8_t rs = odl::recordSize(type);
  return rs ? rs - odl::kRecordHeaderSize : 0;
}

// Caller holds IrqGuard.
bool pushLocked(uint8_t type, uint16_t counter, uint64_t t, const void *payload) {
  const uint32_t n = payloadSize(type);
  const uint32_t size = kEntryHeader + n;
  const uint32_t head = s_head;
  const uint32_t usedBytes = head - s_tail;
  if (n == 0 || cfg::kRingBytes - usedBytes < size) {
    if (type < 10) s_lost[type] = s_lost[type] + 1;
    s_totalDrops = s_totalDrops + 1;
    return false;
  }
  uint8_t tmp[kEntryHeader + kMaxPayload];
  tmp[0] = type;
  util::putLe16(tmp + 1, counter);
  util::putLe64(tmp + 3, t);
  memcpy(tmp + kEntryHeader, payload, n);
  const uint32_t pos = head & kMask;
  const uint32_t first = cfg::kRingBytes - pos;
  if (first >= size) {
    memcpy(s_buf + pos, tmp, size);
  } else {
    memcpy(s_buf + pos, tmp, first);
    memcpy(s_buf, tmp + first, size - first);
  }
  __asm__ volatile("dmb" ::: "memory");
  s_head = head + size;
  if (usedBytes + size > s_highWater) s_highWater = usedBytes + size;
  return true;
}
}  // namespace

void begin() {
  IrqGuard guard;
  s_head = 0;
  s_tail = 0;
  s_highWater = 0;
  s_totalDrops = 0;
  for (auto &v : s_lost) v = 0;
  s_eventCounter = 0;
}

void setAccepting(bool on) { s_accepting = on; }
bool accepting() { return s_accepting; }

bool push(uint8_t type, uint16_t counter, uint64_t t, const void *payload) {
  IrqGuard guard;
  if (!s_accepting) return false;
  return pushLocked(type, counter, t, payload);
}

bool pushEvent(uint64_t t, uint8_t code, uint32_t arg, bool force) {
  odl::EventPayload p;
  p.code = code;
  p.arg = arg;
  IrqGuard guard;
  if (!s_accepting && !force) return false;
  const bool ok = pushLocked(odl::kTypeEvent, s_eventCounter, t, &p);
  if (ok) s_eventCounter = static_cast<uint16_t>(s_eventCounter + 1);
  return ok;
}

bool peek(Entry &e) {
  const uint32_t tail = s_tail;
  const uint32_t head = s_head;
  __asm__ volatile("dmb" ::: "memory");
  if (head == tail) return false;
  uint8_t tmp[kEntryHeader + kMaxPayload];
  const uint32_t pos = tail & kMask;
  const uint8_t type = s_buf[pos];
  const uint32_t n = payloadSize(type);
  const uint32_t size = kEntryHeader + n;
  const uint32_t first = cfg::kRingBytes - pos;
  if (first >= size) {
    memcpy(tmp, s_buf + pos, size);
  } else {
    memcpy(tmp, s_buf + pos, first);
    memcpy(tmp + first, s_buf, size - first);
  }
  e.type = type;
  e.counter = static_cast<uint16_t>(tmp[1] | (tmp[2] << 8));
  uint64_t t = 0;
  for (int i = 7; i >= 0; --i) t = (t << 8) | tmp[3 + i];
  e.t = t;
  memcpy(e.payload, tmp + kEntryHeader, n);
  e.size = size;
  return true;
}

void pop(const Entry &e) {
  __asm__ volatile("dmb" ::: "memory");
  s_tail = s_tail + e.size;
}

uint32_t used() {
  IrqGuard guard;
  return s_head - s_tail;
}
uint32_t highWater() { return s_highWater; }
uint32_t totalDrops() { return s_totalDrops; }

uint32_t takeLost(uint8_t type) {
  if (type >= 10) return 0;
  IrqGuard guard;
  const uint32_t v = s_lost[type];
  s_lost[type] = 0;
  return v;
}

}  // namespace ring
