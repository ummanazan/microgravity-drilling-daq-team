// synth.cpp: synthetic sources for the ORBITAL_SYNTH=1 build (synth.h).
#include <Arduino.h>
#include <IntervalTimer.h>
#include <math.h>

#include "clock64.h"
#include "config.h"
#include "inputs.h"
#include "sources.h"
#include "synth.h"

namespace synth {

#if ORBITAL_SYNTH

namespace {

IntervalTimer s_timer;
uint64_t s_t0 = 0;
uint32_t s_rng = 1;

struct Grid {
  uint32_t hz;
  uint64_t k;
  uint64_t due;
};
Grid s_grid[src::kSampledCount];
uint64_t s_rpmDue = 0;
uint64_t s_rpmPrev = 0;
bool s_rpmHavePrev = false;
uint32_t s_rpmPulses = 0;

constexpr double kTwoPi = 6.283185307179586;
constexpr uint32_t kTickHz = 150000000UL;   // declared tick rate of the synthetic RPM periods

inline uint64_t dueAt(uint64_t k, uint32_t hz) { return s_t0 + (k * 1000000ULL) / hz; }

float uniform() {
  s_rng ^= s_rng << 13;
  s_rng ^= s_rng >> 17;
  s_rng ^= s_rng << 5;
  return static_cast<float>(s_rng) * (1.0f / 4294967296.0f);
}

float gauss() { return (uniform() + uniform() + uniform() + uniform() - 2.0f) * 1.732f; }

int16_t clamp16(double v) {
  if (v > 32767.0) return 32767;
  if (v < -32768.0) return -32768;
  return static_cast<int16_t>(lround(v));
}

double seconds(uint64_t t) { return static_cast<double>(t - s_t0) * 1e-6; }
double gLevel(double s) { return 1.0 + 0.8 * sin(kTwoPi * s / 65.0); }          // 0.2 g to 1.8 g
double spindleHz(double s) { return 25.0 + 5.0 * sin(kTwoPi * s / 40.0); }      // 1200 to 1800 rpm
double spindlePhase(double s) { return kTwoPi * (25.0 * s - 5.0 * 40.0 / kTwoPi * cos(kTwoPi * s / 40.0)); }
double axialN(double s) {
  const double f = 40.0 + 25.0 * sin(kTwoPi * s / 30.0);
  return f < 0.0 ? 0.0 : f;
}

void emit(uint8_t index, uint64_t t) {
  src::slotRequest(index, t);
  uint64_t tt;
  uint16_t c;
  if (!src::slotTake(index, tt, c)) return;
  const double s = seconds(tt);
  switch (index) {
    case src::kFrame: {
      const double lsb = 1000.0 / 0.122;
      const int16_t v[6] = {clamp16((0.01 * gauss()) * lsb), clamp16((0.01 * gauss()) * lsb),
                            clamp16((gLevel(s) + 0.01 * gauss()) * lsb), clamp16(0.3 * gauss() / 0.0175),
                            clamp16(0.3 * gauss() / 0.0175), clamp16(0.3 * gauss() / 0.0175)};
      src::pushImu(index, c, tt, v);
      break;
    }
    case src::kDrill: {
      const double lsb = 1000.0 / 0.488;
      const double ph = spindlePhase(s);
      const double vib = 1.5 * sin(ph) + 0.4 * sin(3.0 * ph);
      const int16_t v[6] = {clamp16((vib + 0.05 * gauss()) * lsb), clamp16((0.6 * cos(ph) + 0.05 * gauss()) * lsb),
                            clamp16((gLevel(s) + 0.3 * sin(2.0 * ph) + 0.05 * gauss()) * lsb),
                            clamp16(2.0 * gauss() / 0.0175), clamp16(2.0 * gauss() / 0.0175),
                            clamp16((spindleHz(s) * 0.2 + 2.0 * gauss()) / 0.0175)};
      src::pushImu(index, c, tt, v);
      break;
    }
    case src::kAxial: {
      const int32_t count = static_cast<int32_t>(lround(-48000.0 + 15000.0 * axialN(s) + 40.0 * gauss()));
      src::pushAdc(index, c, tt, count, odl::kAdcStatusCr);
      break;
    }
    case src::kTorque: {
      const double nm = 0.8 + 0.4 * sin(kTwoPi * s / 30.0 + 1.0);
      const int32_t count = static_cast<int32_t>(lround(21000.0 + 400000.0 * nm + 30.0 * gauss()));
      src::pushAdc(index, c, tt, count, odl::kAdcStatusCr);
      break;
    }
    case src::kPower: {
      const uint32_t vrms = static_cast<uint32_t>(lround(24000.0 + 20.0 * gauss())) & 0xFFFFu;
      const uint32_t irms = static_cast<uint32_t>(lround(3000.0 + 1500.0 * axialN(s) / 65.0 + 15.0 * gauss())) & 0xFFFFu;
      const uint32_t pact = static_cast<uint32_t>(lround(irms * 1.2)) & 0xFFFFu;
      const uint32_t pimag = static_cast<uint32_t>(lround(200.0 + 5.0 * gauss())) & 0xFFFFu;
      src::pushPower(c, tt, (irms << 16) | vrms, (pimag << 16) | pact);
      break;
    }
    default:
      break;
  }
}

void tick() {
  const uint64_t now = clk::nowUs();
  for (uint8_t i = 0; i < src::kSampledCount; ++i) {
    Grid &g = s_grid[i];
    for (int guard = 0; guard < 64 && g.due <= now; ++guard) {
      emit(i, g.due);
      g.k++;
      g.due = dueAt(g.k, g.hz);
    }
  }
  for (int guard = 0; guard < 16 && s_rpmDue <= now; ++guard) {
    const uint64_t t = s_rpmDue;
    if (s_rpmHavePrev) src::pushRpm(t, static_cast<uint32_t>((t - s_rpmPrev) * (kTickHz / 1000000UL)));
    s_rpmPrev = t;
    s_rpmHavePrev = true;
    if (++s_rpmPulses % kPulsesPerRev == 0) inputs::synthHallEdge(t);
    const double f = spindleHz(seconds(t)) * kPulsesPerRev;
    s_rpmDue = t + static_cast<uint64_t>(lround(1e6 / f));
  }
}

}  // namespace

void begin(uint32_t seed) {
  s_rng = seed ? seed : 1;
  s_t0 = clk::nowUs() + 1000;
  const uint32_t rates[src::kSampledCount] = {cfg::kFrameHz, cfg::kDrillHz, cfg::kAdcHz, cfg::kAdcHz, cfg::kPowerHz};
  for (uint8_t i = 0; i < src::kSampledCount; ++i) {
    s_grid[i].hz = rates[i];
    s_grid[i].k = 0;
    s_grid[i].due = s_t0;
  }
  s_rpmDue = s_t0;
  s_timer.priority(cfg::kPrioTimer);
  s_timer.begin(tick, cfg::kSynthTickUs);
}

#else

void begin(uint32_t) {}

#endif

}  // namespace synth
