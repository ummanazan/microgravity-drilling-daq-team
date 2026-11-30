// synth.h: ORBITAL_SYNTH=1 generator. Every sampled source, the RPM pulse train and the Hall
// edges are produced in interrupt context (PIT, 10 kHz tick at cfg::kPrioTimer) at their full
// configured rates, on exact nominal time grids, and pushed through the same counter, ring,
// packer and SD path as real data. All provenance is SYNTHETIC and every block carries the
// SYNTHETIC flag. Signals are plausible, not physical: a slow parabolic-flight g profile,
// spindle vibration at the RPM frequency, load-cell ramps with noise.
#pragma once

#include <stdint.h>

namespace synth {

void begin(uint32_t seed);   // no-op unless built with ORBITAL_SYNTH=1
constexpr uint32_t kPulsesPerRev = 6;   // synthetic pulse train only

}  // namespace synth
