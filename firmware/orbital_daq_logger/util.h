// util.h: small helpers shared by the logger modules.
#pragma once

#include <stdint.h>

// Saves PRIMASK, disables interrupts, restores on scope exit. Safe to nest and to use from any
// interrupt priority. Keep the guarded region to a few dozen cycles.
class IrqGuard {
 public:
  IrqGuard() { __asm__ volatile("mrs %0, primask\n\tcpsid i" : "=r"(saved_)::"memory"); }
  ~IrqGuard() { __asm__ volatile("msr primask, %0" ::"r"(saved_) : "memory"); }
  IrqGuard(const IrqGuard &) = delete;
  IrqGuard &operator=(const IrqGuard &) = delete;

 private:
  uint32_t saved_;
};

namespace util {

inline void putLe16(uint8_t *p, uint16_t v) {
  p[0] = static_cast<uint8_t>(v);
  p[1] = static_cast<uint8_t>(v >> 8);
}
inline void putLe32(uint8_t *p, uint32_t v) {
  for (int i = 0; i < 4; ++i) p[i] = static_cast<uint8_t>(v >> (8 * i));
}
inline void putLe64(uint8_t *p, uint64_t v) {
  for (int i = 0; i < 8; ++i) p[i] = static_cast<uint8_t>(v >> (8 * i));
}
inline uint32_t getLe32(const uint8_t *p) {
  return static_cast<uint32_t>(p[0]) | (static_cast<uint32_t>(p[1]) << 8) |
         (static_cast<uint32_t>(p[2]) << 16) | (static_cast<uint32_t>(p[3]) << 24);
}
inline int16_t getLe16s(const uint8_t *p) {
  return static_cast<int16_t>(static_cast<uint16_t>(p[0] | (p[1] << 8)));
}

}  // namespace util
