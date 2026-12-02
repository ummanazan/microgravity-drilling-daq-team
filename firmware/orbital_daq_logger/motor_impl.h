// motor_impl.h: motor package hardware glue (motor.h). ORBITAL_MOTOR=1 build only: cmd_link.cpp includes this
// file (and motor_core_impl.h) at its end in the motor build and nowhere else, so the default build compiles no
// motor code, drives no motor pin and links exactly the same object files as before the motor package (its HEX
// is bit-identical to the 0.4.1 build; a separate motor .cpp, even empty, reorders the linker veneers).
#pragma once
//
// Telemetry and reply formats are below; docs/USB_PROTOCOL.md "Motor package" describes every field and
// tests/test_motor.py fills these literals in and checks them against tools/daqlink/motor_proto.py.
#include "config.h"
#if ORBITAL_MOTOR

#include <Arduino.h>
#include <IntervalTimer.h>
#include <stdarg.h>
#include <stdio.h>
#include <string.h>

#include "clock64.h"
#include "log_format.h"
#include "motor.h"
#include "motor_config.h"
#include "motor_core.h"
#include "ring.h"
#include "sources.h"
#include "usb_link.h"
#include "util.h"

// ---------------------------------------------------------------------------------------------------------
// Safe idle outputs from the first instructions after reset. The Teensy core calls startup_early_hook() before
// it sets up memory, clocks or USB (and about 300 ms before setup()), so this runs from flash and only writes
// registers: each motor output is set to its idle level, made an output and handed to the pad. Fast GPIO
// (GPIO6 to 9) is used because the core switches every pin to it a moment later (IOMUXC_GPR_GPR26 to 29).
#define MOTOR_EARLY_OUT_(pin, level)                                                    \
  do {                                                                                  \
    if (level) CORE_PIN##pin##_PORTSET = CORE_PIN##pin##_BITMASK;                       \
    else CORE_PIN##pin##_PORTCLEAR = CORE_PIN##pin##_BITMASK;                           \
    CORE_PIN##pin##_DDRREG |= CORE_PIN##pin##_BITMASK;                                  \
    CORE_PIN##pin##_PADCONFIG = IOMUXC_PAD_DSE(7);                                      \
    CORE_PIN##pin##_CONFIG = 5;                                                         \
  } while (0)
#define MOTOR_EARLY_OUT(pin, level) MOTOR_EARLY_OUT_(pin, level)

extern "C" void startup_early_hook(void) FLASHMEM;
extern "C" void startup_early_hook(void) {
  // Pins 7, 8, 9 are on GPIO7 (GPR27), 14 and 15 on GPIO6 (GPR26), 33 on GPIO9 (GPR29); bit = CORE_PINn_BIT.
  IOMUXC_GPR_GPR27 |= CORE_PIN7_BITMASK | CORE_PIN8_BITMASK | CORE_PIN9_BITMASK;
  IOMUXC_GPR_GPR26 |= CORE_PIN14_BITMASK | CORE_PIN15_BITMASK;
  IOMUXC_GPR_GPR29 |= CORE_PIN33_BITMASK;
  MOTOR_EARLY_OUT(MOTOR_PIN_STEP, !mcfg::kStepActiveLevel);
  MOTOR_EARLY_OUT(MOTOR_PIN_DIR, 0);
  MOTOR_EARLY_OUT(MOTOR_PIN_ENA, mcfg::kEnaDisableLevel);
  MOTOR_EARLY_OUT(MOTOR_PIN_DRILL_EN, mcfg::kDrillOffLevel);
  MOTOR_EARLY_OUT(MOTOR_PIN_DRILL_DIR, !mcfg::kDrillReverseLevel);
  MOTOR_EARLY_OUT(MOTOR_PIN_DRILL_PWM, 0);
}
static_assert(MOTOR_PIN_STEP == 7 && MOTOR_PIN_DIR == 8 && MOTOR_PIN_ENA == 9 && MOTOR_PIN_DRILL_EN == 14 &&
                  MOTOR_PIN_DRILL_DIR == 15 && MOTOR_PIN_DRILL_PWM == 33,
              "startup_early_hook's GPR bits assume these pins; update them together");

namespace motor {

// Formats (docs/USB_PROTOCOL.md, "Motor package"). Telemetry rides in a reply line with id 0 and op "motor",
// so a host older than the motor package hands it to its command sinks, which ignore unknown ops.
constexpr char kTelemetryFormat[] =
    R"json({"type":"reply","id":0,"op":"motor","status":"telemetry","t":%llu,"seq":%lu,"state":"%s","reason":"%s",)json"
    R"json("last_reason":"%s","end":"%s","homed":%s,"pos":%ld,"pos_um":%ld,"depth_um":%ld,"target":%ld,"rate":%ld,)json"
    R"json("feed_en":%s,"drill":%s,"drill_rev":%s,"in":{"top":"%s","bottom":"%s","alarm":"%s","estop":"%s"},)json"
    R"json("force":{"check":%s,"tare":%ld,"delta":%ld,"limit":%lu},"hb_ms":%ld,"pc_loss":"%s","run_ms":%lu})json";
constexpr char kReplyHead[] = R"json({"type":"reply","id":%lu,"op":"%s","status":"%s")json";
constexpr char kOkTail[] = R"json(,"state":"%s","reason":"%s"})json";
constexpr char kErrorTail[] = R"json(,"error":"%s","detail":"%s","arg":"%s","state":"%s"})json";
constexpr char kStatusConfig[] =
    R"json(,"state":"%s","reason":"%s","config":{"build":"motor","firmware":"%s","pulses_per_rev":%lu,"lead_um":%lu,)json"
    R"json("limits":"%s","alarm":"%s","estop":"%s","ena":"%s","pc_loss":"%s","hb_timeout_ms":%lu,"tick_us":%lu,"accel_ums2":%lu,)json"
    R"json("pins":{"step":%u,"dir":%u,"ena":%u,"drill_en":%u,"drill_dir":%u,"drill_pwm":%u,"limit_top":%u,)json"
    R"json("limit_bottom":%u,"alarm":%u,"estop":%u}},"ceilings":{"max_step_rate_hz":%lu,"max_feed_ums":%lu,)json"
    R"json("max_move_ums":%lu,"max_jog_ums":%lu,"max_jog_um":%lu,"max_travel_um":%lu,"max_run_ms":%lu,)json"
    R"json("max_dwell_ms":%lu,"max_spinup_ms":%lu,"max_force_limit_counts":%lu},"params":{)json";
constexpr char kParamEntry[] = R"json("%s":%lu)json";
constexpr char kStatusTail[] = "}}";

namespace {

IntervalTimer s_timer;
mcore::Core s_core;

struct Debounce {
  uint8_t pin;
  uint8_t activeLevel;
  bool present;
  bool state;     // debounced: true = tripped / active
  uint8_t count;
};
Debounce s_top = {mcfg::kPinLimitTop, mcfg::kLimitTrippedLevel, mcfg::kLimitsPresent, false, 0};
Debounce s_bottom = {mcfg::kPinLimitBottom, mcfg::kLimitTrippedLevel, mcfg::kLimitsPresent, false, 0};
Debounce s_alarm = {mcfg::kPinAlarm, mcfg::kAlarmActiveLevel, mcfg::kAlarmPresent, false, 0};
Debounce s_estop = {mcfg::kPinEstop, mcfg::kEstopActiveLevel, mcfg::kEstopPresent, false, 0};

mcore::Inputs s_in = {};          // written by the tick, copied under a guard by commands and telemetry
uint32_t s_tickCount = 0;
bool s_stepHigh = false;
int32_t s_loggedPos = 0;
int32_t s_loggedRate = 0;
bool s_started = false;
uint64_t s_nextTelemetry = 0;
uint32_t s_seq = 0;
DMAMEM char s_line[1024];

void onEvent(uint64_t t, uint8_t code, uint32_t arg) {
  // State changes also go to the USB event lines (rare); everything else only to the SD log.
  if (code == odl::kEventMotorState) src::pushEvent(t, code, arg);
  else ring::pushEvent(t, code, arg);
}

void sample(Debounce &d) {
  if (!d.present) return;
  const bool raw = digitalReadFast(d.pin) == d.activeLevel;
  if (raw == d.state) {
    d.count = 0;
  } else if (++d.count >= mcfg::kInputFilterTicks) {
    d.state = raw;
    d.count = 0;
  }
}

void writeOutputs() {
  digitalWriteFast(mcfg::kPinDir, s_core.dirDown() ? mcfg::kDirDownLevel : !mcfg::kDirDownLevel);
  digitalWriteFast(mcfg::kPinEna, s_core.feedEnabled() ? mcfg::kEnaEnableLevel : mcfg::kEnaDisableLevel);
  digitalWriteFast(mcfg::kPinDrillDir, s_core.drillRev() ? mcfg::kDrillReverseLevel : !mcfg::kDrillReverseLevel);
  digitalWriteFast(mcfg::kPinDrillEn, s_core.drillOn() ? mcfg::kDrillRunLevel : mcfg::kDrillOffLevel);
}

// The 20 kHz tick (PIT, cfg::kPrioTimer): end the previous pulse, read the inputs, run the core, write pins.
void tick() {
  if (s_stepHigh) {
    digitalWriteFast(mcfg::kPinStep, !mcfg::kStepActiveLevel);
    s_stepHigh = false;
  }
  const uint64_t now = clk::nowUs();
  sample(s_top);
  sample(s_bottom);
  sample(s_alarm);
  sample(s_estop);
  s_in.topTripped = s_top.state;
  s_in.bottomTripped = s_bottom.state;
  s_in.alarm = s_alarm.state;
  s_in.estop = s_estop.state;
  if (s_tickCount % 20 == 0) {   // the axial ADC runs at 320 SPS: its latest value is read at 1 kHz
    src::Latest l;
    src::snapshot(l);
    s_in.forceValid = l.adcValid[0];
    s_in.force = l.adc[0];
    s_in.forceT = l.adcT[0];
  }
  const bool step = s_core.tick(now, s_in);
  writeOutputs();   // DIR first: the core never asks for a pulse in the tick that changed the direction
  if (step) {
    digitalWriteFast(mcfg::kPinStep, mcfg::kStepActiveLevel);
    s_stepHigh = true;
  }
  if (++s_tickCount % (mcfg::kLogPositionUs / mcfg::kTickUs) == 0) {
    const int32_t pos = s_core.pos();
    const int32_t rate = s_core.rateMilli();
    if (pos != s_loggedPos) ring::pushEvent(now, odl::kEventMotorPos, static_cast<uint32_t>(pos));
    if (rate != s_loggedRate) ring::pushEvent(now, odl::kEventMotorRate, static_cast<uint32_t>(rate));
    s_loggedPos = pos;
    s_loggedRate = rate;
  }
}

mcore::Inputs inputs() {
  IrqGuard guard;
  return s_in;
}

const char *inputWord(const Debounce &d) { return !d.present ? "absent" : d.state ? "tripped" : "ok"; }

int32_t stepsToUm(int32_t steps) { return static_cast<int32_t>(mcore::Core::stepsToUm(steps)); }

int put(char *buf, size_t cap, int len, const char *fmt, ...) __attribute__((format(printf, 4, 5)));
int put(char *buf, size_t cap, int len, const char *fmt, ...) {
  if (len < 0 || static_cast<size_t>(len) >= cap) return -1;
  va_list ap;
  va_start(ap, fmt);
  const int n = vsnprintf(buf + len, cap - static_cast<size_t>(len), fmt, ap);
  va_end(ap);
  if (n < 0 || static_cast<size_t>(len + n) >= cap) return -1;
  return len + n;
}

int telemetry(char *buf, size_t cap) {
  const uint64_t now = clk::nowUs();
  mcore::Status st;
  {
    IrqGuard guard;
    s_core.status(now, st);
  }
  const int32_t rateUms = static_cast<int32_t>(static_cast<int64_t>(st.rateMilli) * mcfg::kLeadUm /
                                               (static_cast<int64_t>(mcfg::kPulsesPerRev) * 1000));
  return put(buf, cap, 0, kTelemetryFormat, static_cast<unsigned long long>(now), static_cast<unsigned long>(s_seq++),
             mcore::kStateNames[st.state], mcore::kReasonNames[st.reason], mcore::kReasonNames[st.lastReason],
             mcore::kReasonNames[st.endReason], st.homed ? "true" : "false", static_cast<long>(st.pos),
             static_cast<long>(stepsToUm(st.pos)), static_cast<long>(stepsToUm(st.pos - st.origin)),
             static_cast<long>(st.target), static_cast<long>(rateUms), st.feedEnabled ? "true" : "false",
             st.drillOn ? "true" : "false", st.drillRev ? "true" : "false", inputWord(s_top), inputWord(s_bottom),
             inputWord(s_alarm), inputWord(s_estop), st.forceCheck ? "true" : "false", static_cast<long>(st.tare),
             static_cast<long>(st.forceDelta), static_cast<unsigned long>(st.params[mcore::kPForceLimit]),
             st.hbAgeMs == 0xFFFFFFFFu ? -1L : static_cast<long>(st.hbAgeMs),
             mcfg::kPcLossPolicy == mcfg::kPcLossStop ? "stop" : "continue", static_cast<unsigned long>(st.runMs));
}

int statusReply(uint32_t id, char *buf, size_t cap) {
  mcore::Status st;
  {
    IrqGuard guard;
    s_core.status(clk::nowUs(), st);
  }
  int len = put(buf, cap, 0, kReplyHead, static_cast<unsigned long>(id), "motor_status", "ok");
  len = put(buf, cap, len, kStatusConfig, mcore::kStateNames[st.state], mcore::kReasonNames[st.reason],
            cfg::kFirmwareVersion, static_cast<unsigned long>(mcfg::kPulsesPerRev),
            static_cast<unsigned long>(mcfg::kLeadUm), mcfg::kLimitsPresent ? "present" : "absent",
            mcfg::kAlarmPresent ? "present" : "absent", mcfg::kEstopPresent ? "present" : "absent",
            mcfg::kEnaWired ? "wired" : "not wired",
            mcfg::kPcLossPolicy == mcfg::kPcLossStop ? "stop" : "continue",
            static_cast<unsigned long>(mcfg::kHeartbeatTimeoutMs), static_cast<unsigned long>(mcfg::kTickUs),
            static_cast<unsigned long>(mcfg::kAccelUms2), mcfg::kPinStep, mcfg::kPinDir, mcfg::kPinEna,
            mcfg::kPinDrillEn, mcfg::kPinDrillDir, mcfg::kPinDrillPwm, mcfg::kPinLimitTop, mcfg::kPinLimitBottom,
            mcfg::kPinAlarm, mcfg::kPinEstop, static_cast<unsigned long>(mcfg::kMaxStepRateHz),
            static_cast<unsigned long>(mcfg::kMaxFeedUms), static_cast<unsigned long>(mcfg::kMaxMoveUms),
            static_cast<unsigned long>(mcfg::kMaxJogUms), static_cast<unsigned long>(mcfg::kMaxJogUm),
            static_cast<unsigned long>(mcfg::kMaxTravelUm), static_cast<unsigned long>(mcfg::kMaxRunMs),
            static_cast<unsigned long>(mcfg::kMaxDwellMs), static_cast<unsigned long>(mcfg::kMaxSpinupMs),
            static_cast<unsigned long>(mcfg::kMaxForceLimitCounts));
  for (uint8_t p = 0; p < mcore::kParamCount; ++p) {
    if (p) len = put(buf, cap, len, "%s", ",");
    len = put(buf, cap, len, kParamEntry, mcore::kParamNames[p], static_cast<unsigned long>(st.params[p]));
  }
  return put(buf, cap, len, "%s", kStatusTail);
}

}  // namespace

void begin() {
  // The outputs already hold their idle levels (startup_early_hook); pinMode keeps the level just written.
  digitalWriteFast(mcfg::kPinStep, !mcfg::kStepActiveLevel);
  digitalWriteFast(mcfg::kPinEna, mcfg::kEnaDisableLevel);
  digitalWriteFast(mcfg::kPinDrillEn, mcfg::kDrillOffLevel);
  digitalWriteFast(mcfg::kPinDrillDir, !mcfg::kDrillReverseLevel);
  digitalWriteFast(mcfg::kPinDrillPwm, 0);
  pinMode(mcfg::kPinStep, OUTPUT);
  pinMode(mcfg::kPinDir, OUTPUT);
  pinMode(mcfg::kPinEna, OUTPUT);
  pinMode(mcfg::kPinDrillEn, OUTPUT);
  pinMode(mcfg::kPinDrillDir, OUTPUT);
  pinMode(mcfg::kPinDrillPwm, OUTPUT);   // the speed PWM is never driven in this version (kDrillPwmEnabled)
  if (mcfg::kLimitsPresent) {
    pinMode(mcfg::kPinLimitTop, INPUT_PULLUP);
    pinMode(mcfg::kPinLimitBottom, INPUT_PULLUP);
  }
  if (mcfg::kAlarmPresent) pinMode(mcfg::kPinAlarm, INPUT_PULLUP);
  if (mcfg::kEstopPresent) pinMode(mcfg::kPinEstop, INPUT_PULLUP);
  s_core.begin(clk::nowUs(), onEvent);
  writeOutputs();
  s_timer.priority(cfg::kPrioTimer);
  s_timer.begin(tick, mcfg::kTickUs);
  s_started = true;
}

void service() {
  if (!s_started) return;
  const uint64_t now = clk::nowUs();
  if (now < s_nextTelemetry) return;
  const int len = telemetry(s_line, sizeof(s_line));
  // A telemetry line that finds no USB room is skipped (the next one is 100 ms later and newer).
  if (len > 0) usb::sendReply(s_line, len, sizeof(s_line));
  s_nextTelemetry = now + mcfg::kTelemetryUs;
}

int replyError(uint32_t id, const char *op, const char *error, const char *detail, const char *arg, char *buf,
               size_t cap) {
  mcore::Status st;
  {
    IrqGuard guard;
    s_core.status(clk::nowUs(), st);
  }
  const int len = put(buf, cap, 0, kReplyHead, static_cast<unsigned long>(id), op, "error");
  return put(buf, cap, len, kErrorTail, error, detail, arg, mcore::kStateNames[st.state]);
}

int handle(const cmdp::MotorRequest &r, char *buf, size_t cap) {
  const uint64_t now = clk::nowUs();
  const char *opName = cmdp::kMotorOpNames[r.op];
  const char *detail = "";
  const char *arg = "";
  uint8_t result = mcore::kOk;
  const mcore::Inputs in = inputs();
  {
    IrqGuard guard;   // a few microseconds: the tick never sees a half-applied command
    s_core.heartbeat(now);
    switch (r.op) {
      case cmdp::kMOpStop: result = s_core.stop(now); break;
      case cmdp::kMOpArm: result = s_core.arm(now, in); break;
      case cmdp::kMOpDisarm: result = s_core.disarm(now); break;
      case cmdp::kMOpReset: result = s_core.reset(now, in); break;
      case cmdp::kMOpJog: result = s_core.jog(now, in, r.dir != 0, r.um, r.ums, &detail); break;
      case cmdp::kMOpDrill: result = s_core.drill(now, r.on != 0, r.dir != 0, &detail); break;
      case cmdp::kMOpStart: result = s_core.start(now, in, &detail); break;
      case cmdp::kMOpSet: {
        uint8_t p = mcore::kParamCount;
        for (uint8_t k = 0; k < mcore::kParamCount; ++k) {
          if (strcmp(r.name, mcore::kParamNames[k]) == 0) p = k;
        }
        arg = r.name;
        if (p == mcore::kParamCount) {
          ring::pushEvent(now, odl::kEventMotorCmd, r.op | (0xFFu << 8));
          return replyError(r.id, opName, cmdp::kErrorNames[cmdp::kErrBadArg], "no such run parameter", "name",
                            buf, cap);
        }
        result = s_core.set(now, p, r.value, &detail);
        break;
      }
      default: break;   // motor_status, motor_hb: the heartbeat above is all
    }
  }
  ring::pushEvent(now, odl::kEventMotorCmd,
                  static_cast<uint32_t>(r.op) | (static_cast<uint32_t>(result) << 8) | (result == mcore::kOk ? 1u << 16 : 0u));
  if (result != mcore::kOk) {
    if (!detail[0]) {
      detail = result == mcore::kNoHeartbeat ? "no heartbeat from the PC in the last second"
               : result == mcore::kInputs    ? "the E-stop or the driver alarm is active"
               : result == mcore::kNotAllowed ? "not allowed in this state"
                                              : "refused";
    }
    return replyError(r.id, opName, mcore::kResultNames[result], detail, arg, buf, cap);
  }
  if (r.op == cmdp::kMOpStatus) return statusReply(r.id, buf, cap);
  mcore::Status st;
  {
    IrqGuard guard;
    s_core.status(now, st);
  }
  const int len = put(buf, cap, 0, kReplyHead, static_cast<unsigned long>(r.id), opName, "ok");
  return put(buf, cap, len, kOkTail, mcore::kStateNames[st.state], mcore::kReasonNames[st.reason]);
}

}  // namespace motor

#endif  // ORBITAL_MOTOR
