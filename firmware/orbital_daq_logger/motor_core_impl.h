// motor_core_impl.h: motor package logic (motor_core.h). ORBITAL_MOTOR=1 build only (compiled through cmd_link.cpp,
// see motor_impl.h for why it is not a .cpp file); no hardware access.
#pragma once
// Python twin: tools/daqlink/motor_sim.py (keep the two in step: states, reasons, parameters, rules).
#include "config.h"
#if ORBITAL_MOTOR

#include "log_format.h"
#include "motor_core.h"

namespace mcore {

const char *const kStateNames[kStateCount] = {"IDLE", "ARMED", "JOG", "HOMING", "APPROACH", "DRILL",
                                              "DWELL", "RETRACT", "DONE", "STOPPED", "FAULT"};
const char *const kReasonNames[kRReasonCount] = {
    "none",  "stop_cmd",     "pc_lost",    "limit_top", "limit_bottom", "driver_alarm",   "force",
    "force_sensor", "soft_limit", "estop", "run_time",  "homing_failed", "depth_reached", "time_limit"};
const char *const kParamNames[kParamCount] = {"home",      "start_um", "depth_um", "approach_ums",
                                              "feed_ums",  "retract_ums", "dwell_ms", "time_ms",
                                              "force_limit", "drill",  "drill_dir", "spinup_ms"};
const char *const kResultNames[kResultCount] = {"ok",     "not_allowed",  "over_ceiling", "bad_value",
                                                "inputs", "no_heartbeat", "not_ready"};
// Per parameter: smallest value, hard ceiling (largest value; above it the request is refused over_ceiling,
// except for the 0/1 switches, which are bad_value) and the value at power-up (PROVISIONAL).
const uint32_t kParamMin[kParamCount] = {0, 0, 1, 1, 1, 1, 0, 1, 1, 0, 0, 0};
const uint32_t kParamMax[kParamCount] = {1,
                                         mcfg::kMaxTravelUm,
                                         mcfg::kMaxTravelUm,
                                         mcfg::kMaxMoveUms,
                                         mcfg::kMaxFeedUms,
                                         mcfg::kMaxMoveUms,
                                         mcfg::kMaxDwellMs,
                                         mcfg::kMaxRunMs,
                                         mcfg::kMaxForceLimitCounts,
                                         1,
                                         1,
                                         mcfg::kMaxSpinupMs};
const uint32_t kParamDefault[kParamCount] = {mcfg::kLimitsPresent ? 1u : 0u, 0, 5000, 1000, 100, 2000, 1000,
                                             120000, 500000, 1, 0, 1500};

namespace {
constexpr float kDt = static_cast<float>(mcfg::kTickUs) * 1e-6f;
bool isFlag(uint8_t p) { return p == kPHome || p == kPDrill || p == kPDrillDir; }
int32_t absI(int32_t v) { return v < 0 ? -v : v; }
// Age of a timestamp. The axial sample can be stamped by a higher-priority interrupt after the tick read `now`,
// so a timestamp slightly in the future counts as age 0 (never as a huge unsigned age).
uint64_t ageUs(uint64_t now, uint64_t t) { return now > t ? now - t : 0; }
}  // namespace

int32_t Core::umToSteps(int64_t um) {
  const int64_t num = um * static_cast<int64_t>(mcfg::kPulsesPerRev);
  const int64_t half = mcfg::kLeadUm / 2;
  return static_cast<int32_t>(num >= 0 ? (num + half) / mcfg::kLeadUm : -((-num + half) / mcfg::kLeadUm));
}

int64_t Core::stepsToUm(int64_t steps) {
  const int64_t num = steps * static_cast<int64_t>(mcfg::kLeadUm);
  const int64_t half = mcfg::kPulsesPerRev / 2;
  return num >= 0 ? (num + half) / mcfg::kPulsesPerRev : -((-num + half) / mcfg::kPulsesPerRev);
}

float Core::umsToSteps(uint32_t ums) {
  return static_cast<float>(ums) * static_cast<float>(mcfg::kPulsesPerRev) / static_cast<float>(mcfg::kLeadUm);
}

void Core::begin(uint64_t now, EventFn onEvent) {
  onEvent_ = onEvent;
  for (uint8_t p = 0; p < kParamCount; ++p) params_[p] = kParamDefault[p];
  state_ = kIdle;
  enableAt_ = now;
  emit(now, odl::kEventMotorState, kIdle);
}

void Core::emit(uint64_t now, uint8_t code, uint32_t arg) {
  if (onEvent_) onEvent_(now, code, arg);
}

void Core::setState(uint64_t now, uint8_t s, uint8_t reason) {
  state_ = s;
  reason_ = reason;
  emit(now, odl::kEventMotorState,
       static_cast<uint32_t>(s) | (static_cast<uint32_t>(reason) << 8) | (static_cast<uint32_t>(endReason_) << 16) |
           (static_cast<uint32_t>(homed_ ? 1 : 0) << 24));
}

bool Core::running() const { return state_ >= kHoming && state_ <= kRetract; }

bool Core::hbFresh(uint64_t now) const {
  return hbSeen_ && now - lastHb_ <= static_cast<uint64_t>(mcfg::kHeartbeatTimeoutMs) * 1000u;
}

int32_t Core::softMin() const {
  return homed_ ? -umToSteps(mcfg::kSoftMinHomedUm) : -umToSteps(mcfg::kMaxTravelUm);
}
int32_t Core::softMax() const { return umToSteps(mcfg::kMaxTravelUm); }
bool Core::softOk(int32_t p) const { return p >= softMin() && p <= softMax(); }

int32_t Core::rateMilli() const {
  if (!moving_) return 0;
  const int32_t r = static_cast<int32_t>(v_ * 1000.0f);
  return dirDown_ ? r : -r;
}

void Core::latch(uint64_t now, bool fault, uint8_t reason) {
  const bool wasRunning = running();
  moving_ = false;
  v_ = 0.0f;
  acc_ = 0.0f;
  target_ = pos_;
  drillOn_ = false;
  feeding_ = false;
  homePhase_ = 0;
  lastReason_ = reason;
  if (wasRunning) endReason_ = reason;
  if (reason == kRDriverAlarm) homed_ = false;   // the driver may have lost position
  setState(now, fault ? kFault : kStopped, reason);
}

void Core::startMove(int32_t target, float vmax) {
  target_ = target;
  const bool down = target > pos_;
  dirDown_ = down;
  settleTicks_ = mcfg::kDirSetupTicks;   // DIR is written now; the first pulse comes at least 2 ticks later
  v_ = 0.0f;
  acc_ = 0.0f;
  vmax_ = vmax;
  moving_ = true;
}

void Core::moveDone(uint64_t now, const Inputs &in) {
  switch (state_) {
    case kJog:
      setState(now, kArmed, kRNone);
      break;
    case kHoming:
      if (homePhase_ == 1 || in.topTripped) {   // seek ran out without the switch, or it never closed again
        latch(now, true, kRHomingFailed);
        break;
      }
      pos_ = 0;
      target_ = 0;
      origin_ = 0;
      homed_ = true;
      homePhase_ = 0;
      startMove(origin_ + umToSteps(params_[kPStartUm]), umsToSteps(params_[kPApproachUms]));
      setState(now, kApproach, kRNone);
      break;
    case kApproach:
      drillOn_ = params_[kPDrill] != 0;
      drillRev_ = params_[kPDrillDir] != 0;
      feeding_ = false;
      phaseAt_ = now;
      setState(now, kDrill, kRNone);
      break;
    case kDrill:
      endReason_ = kRDepth;
      phaseAt_ = now;
      setState(now, kDwell, kRNone);
      break;
    case kRetract:
      drillOn_ = false;
      setState(now, kDone, kRNone);
      break;
    default:
      break;
  }
}

bool Core::tick(uint64_t now, const Inputs &in) {
  const bool latched = state_ == kStopped || state_ == kFault;
  if (!latched) {
    const bool homingSeek = state_ == kHoming && homePhase_ == 1;
    const bool downward = (moving_ && dirDown_) || state_ == kDrill || state_ == kDwell;
    if (mcfg::kEstopPresent && in.estop) {
      latch(now, true, kREstop);
    } else if (mcfg::kAlarmPresent && in.alarm && feedEnabled_) {
      latch(now, true, kRDriverAlarm);
    } else if (mcfg::kPcLossPolicy == mcfg::kPcLossStop && state_ != kIdle && !hbFresh(now)) {
      latch(now, false, kRPcLost);
    } else if (homingSeek && in.topTripped) {
      // Homing: the top switch opened. Stop at once, then back off down until it closes again.
      homePhase_ = 2;
      startMove(pos_ + umToSteps(mcfg::kHomeBackoffUm), umsToSteps(mcfg::kHomeBackoffUms));
    } else if (moving_ && !dirDown_ && in.topTripped && state_ != kHoming) {
      latch(now, true, kRLimitTop);
    } else if (moving_ && dirDown_ && in.bottomTripped) {
      latch(now, true, kRLimitBottom);
    } else if (running() && state_ != kHoming && (in.topTripped || in.bottomTripped)) {
      latch(now, true, in.bottomTripped ? kRLimitBottom : kRLimitTop);
    } else if (moving_ && state_ != kHoming && !softOk(pos_)) {
      latch(now, true, kRSoftLimit);
    } else if (forceCheck_ && downward && (!in.forceValid || ageUs(now, in.forceT) > mcfg::kForceStaleUs)) {
      latch(now, true, kRForceSensor);
    } else if (forceCheck_ && downward &&
               static_cast<uint32_t>(absI(in.force - tare_)) > params_[kPForceLimit]) {
      latch(now, true, kRForce);
    } else if (running() && now - runStart_ > static_cast<uint64_t>(mcfg::kMaxRunMs) * 1000u) {
      latch(now, true, kRRunTime);
    } else if (state_ == kDrill && !feeding_ &&
               now - phaseAt_ >= static_cast<uint64_t>(params_[kPDrill] ? params_[kPSpinupMs] : 0) * 1000u) {
      feeding_ = true;
      phaseAt_ = now;
      startMove(origin_ + umToSteps(params_[kPDepthUm]), umsToSteps(params_[kPFeedUms]));
    } else if (state_ == kDrill && feeding_ && now - phaseAt_ > static_cast<uint64_t>(params_[kPTimeMs]) * 1000u) {
      moving_ = false;   // feed time limit: stop feeding and retract (not a fault)
      v_ = 0.0f;
      endReason_ = kRTimeLimit;
      startMove(origin_, umsToSteps(params_[kPRetractUms]));
      setState(now, kRetract, kRNone);
    } else if (state_ == kDwell && now - phaseAt_ >= static_cast<uint64_t>(params_[kPDwellMs]) * 1000u) {
      startMove(origin_, umsToSteps(params_[kPRetractUms]));
      setState(now, kRetract, kRNone);
    }
  }
  if (forceCheck_ && in.forceValid) lastForceDelta_ = in.force - tare_;

  // Step generator: trapezoidal ramp, one phase accumulator, at most one pulse per tick.
  if (!moving_) return false;
  if (settleTicks_) {
    settleTicks_--;
    return false;
  }
  if (now - enableAt_ < mcfg::kEnableSettleUs) return false;
  const int32_t remaining = dirDown_ ? target_ - pos_ : pos_ - target_;
  if (remaining <= 0) {
    moving_ = false;
    v_ = 0.0f;
    acc_ = 0.0f;
    moveDone(now, in);
    return false;
  }
  const float a = umsToSteps(mcfg::kAccelUms2);
  if (v_ * v_ / (2.0f * a) >= static_cast<float>(remaining)) v_ -= a * kDt;
  else if (v_ < vmax_) v_ += a * kDt;
  if (v_ > vmax_) v_ = vmax_;
  float vmin = umsToSteps(mcfg::kMinStartUms);
  if (vmin > vmax_) vmin = vmax_;
  if (v_ < vmin) v_ = vmin;
  acc_ += v_ * kDt;
  if (acc_ >= 1.0f) {
    acc_ -= 1.0f;
    pos_ += dirDown_ ? 1 : -1;
    return true;
  }
  return false;
}

void Core::heartbeat(uint64_t now) {
  hbSeen_ = true;
  lastHb_ = now;
}

uint8_t Core::arm(uint64_t now, const Inputs &in) {
  if (state_ != kIdle) return kNotAllowed;
  if ((mcfg::kEstopPresent && in.estop) || (mcfg::kAlarmPresent && in.alarm)) return kInputs;
  if (!hbFresh(now)) return kNoHeartbeat;
  feedEnabled_ = true;
  enableAt_ = now;
  forceCheck_ = in.forceValid && ageUs(now, in.forceT) <= mcfg::kForceStaleUs;
  tare_ = forceCheck_ ? in.force : 0;
  lastForceDelta_ = 0;
  setState(now, kArmed, kRNone);
  return kOk;
}

uint8_t Core::disarm(uint64_t now) {
  if (moving_ || running()) return kNotAllowed;
  drillOn_ = false;
  feedEnabled_ = false;
  homed_ = false;   // with the driver off the carriage may move: the position is no longer known
  forceCheck_ = false;
  if (state_ != kStopped && state_ != kFault) setState(now, kIdle, kRNone);
  else setState(now, state_, reason_);
  return kOk;
}

uint8_t Core::stop(uint64_t now) {
  if (state_ == kStopped || state_ == kFault) {
    moving_ = false;
    v_ = 0.0f;
    drillOn_ = false;
    return kOk;
  }
  latch(now, false, kRStopCmd);
  return kOk;
}

uint8_t Core::reset(uint64_t now, const Inputs &in) {
  if (state_ != kStopped && state_ != kFault) return kNotAllowed;
  if ((mcfg::kEstopPresent && in.estop) || (mcfg::kAlarmPresent && in.alarm)) return kInputs;
  if (!hbFresh(now)) return kNoHeartbeat;
  setState(now, feedEnabled_ ? kArmed : kIdle, kRNone);
  return kOk;
}

uint8_t Core::jog(uint64_t now, const Inputs &in, bool down, uint32_t um, uint32_t ums, const char **detail) {
  if ((state_ != kArmed && state_ != kDone) || moving_) {
    *detail = "jog needs the ARMED (or DONE) state with nothing moving";
    return kNotAllowed;
  }
  if (um == 0) { *detail = "um must be at least 1"; return kBadValue; }
  if (um > mcfg::kMaxJogUm) { *detail = "um is above the jog ceiling"; return kOverCeiling; }
  if (ums == 0) { *detail = "ums must be at least 1"; return kBadValue; }
  if (ums > mcfg::kMaxJogUms) { *detail = "ums is above the jog speed ceiling"; return kOverCeiling; }
  if (!hbFresh(now)) return kNoHeartbeat;
  if (now - enableAt_ < mcfg::kEnableSettleUs) { *detail = "the feed driver was enabled less than 300 ms ago"; return kNotReady; }
  if (down && in.bottomTripped) { *detail = "the bottom limit switch is open (tripped or not wired)"; return kInputs; }
  if (!down && in.topTripped) { *detail = "the top limit switch is open (tripped or not wired)"; return kInputs; }
  if (down && forceCheck_ && static_cast<uint32_t>(absI(lastForceDelta_)) > params_[kPForceLimit]) {
    *detail = "the axial force is over force_limit: only jog up";
    return kInputs;
  }
  const int32_t steps = umToSteps(um);
  const int32_t target = pos_ + (down ? steps : -steps);
  if (!softOk(target)) { *detail = "the move would leave the soft travel range"; return kOverCeiling; }
  startMove(target, umsToSteps(ums));
  setState(now, kJog, kRNone);
  return kOk;
}

uint8_t Core::drill(uint64_t now, bool on, bool rev, const char **detail) {
  (void)now;
  if (running()) { *detail = "the sequence controls the drill; use STOP"; return kNotAllowed; }
  if (!on) {
    drillOn_ = false;
    return kOk;
  }
  if (state_ != kArmed && state_ != kDone) { *detail = "drill on needs the ARMED (or DONE) state"; return kNotAllowed; }
  if (drillOn_ && rev != drillRev_) { *detail = "turn the drill off before changing direction"; return kNotAllowed; }
  drillRev_ = rev;
  drillOn_ = true;
  return kOk;
}

uint8_t Core::set(uint64_t now, uint8_t param, uint32_t value, const char **detail) {
  if (param >= kParamCount) { *detail = "unknown parameter"; return kBadValue; }
  if (running()) { *detail = "parameters cannot change during a run"; return kNotAllowed; }
  if (value < kParamMin[param]) { *detail = "below the smallest allowed value"; return kBadValue; }
  if (value > kParamMax[param]) {
    *detail = isFlag(param) ? "must be 0 or 1" : "above the hard ceiling compiled into the firmware";
    return isFlag(param) ? kBadValue : kOverCeiling;
  }
  params_[param] = value;
  emit(now, odl::kEventMotorParam, (static_cast<uint32_t>(param) << 24) | (value & 0xFFFFFFu));
  return kOk;
}

uint8_t Core::start(uint64_t now, const Inputs &in, const char **detail) {
  if ((state_ != kArmed && state_ != kDone) || moving_) { *detail = "start needs the ARMED (or DONE) state"; return kNotAllowed; }
  if (drillOn_) { *detail = "turn the drill off first; the sequence switches it on"; return kNotAllowed; }
  if (!hbFresh(now)) return kNoHeartbeat;
  if (now - enableAt_ < mcfg::kEnableSettleUs) { *detail = "the feed driver was enabled less than 300 ms ago"; return kNotReady; }
  const uint32_t *p = params_;
  if (p[kPDepthUm] <= p[kPStartUm]) { *detail = "depth_um must be deeper than start_um"; return kBadValue; }
  if (p[kPHome] && !mcfg::kLimitsPresent) { *detail = "homing needs the limit switches (this build has none)"; return kBadValue; }
  // Planned duration, homing not counted: approach + spin-up + feed + dwell + retract, each at its set speed.
  const uint64_t ms = static_cast<uint64_t>(p[kPStartUm]) * 1000u / p[kPApproachUms] +
                      (p[kPDrill] ? p[kPSpinupMs] : 0) +
                      static_cast<uint64_t>(p[kPDepthUm] - p[kPStartUm]) * 1000u / p[kPFeedUms] + p[kPDwellMs] +
                      static_cast<uint64_t>(p[kPDepthUm]) * 1000u / p[kPRetractUms];
  if (ms > mcfg::kMaxRunMs) { *detail = "the planned run is longer than the run-time ceiling"; return kOverCeiling; }
  if (in.bottomTripped) { *detail = "the bottom limit switch is open (tripped or not wired)"; return kInputs; }
  if (in.topTripped && !p[kPHome]) { *detail = "the top limit switch is open (tripped or not wired)"; return kInputs; }
  if (forceCheck_ && static_cast<uint32_t>(absI(lastForceDelta_)) > p[kPForceLimit]) {
    *detail = "the axial force is already over force_limit";
    return kInputs;
  }
  if (!p[kPHome] && (!softOk(pos_ + umToSteps(p[kPDepthUm])))) {
    *detail = "depth_um from here would leave the soft travel range";
    return kOverCeiling;
  }
  runStart_ = now;
  endReason_ = kRNone;
  if (p[kPHome]) {
    homePhase_ = 1;
    startMove(pos_ - umToSteps(static_cast<int64_t>(mcfg::kMaxTravelUm) + 10000), umsToSteps(mcfg::kHomeSeekUms));
    setState(now, kHoming, kRNone);
  } else {
    origin_ = pos_;
    startMove(origin_ + umToSteps(p[kPStartUm]), umsToSteps(p[kPApproachUms]));
    setState(now, kApproach, kRNone);
  }
  return kOk;
}

void Core::status(uint64_t now, Status &out) const {
  out.state = state_;
  out.reason = reason_;
  out.lastReason = lastReason_;
  out.endReason = endReason_;
  out.feedEnabled = feedEnabled_;
  out.drillOn = drillOn_;
  out.drillRev = drillRev_;
  out.homed = homed_;
  out.moving = moving_;
  out.dirDown = dirDown_;
  out.forceCheck = forceCheck_;
  out.pos = pos_;
  out.target = moving_ ? target_ : pos_;
  out.origin = origin_;
  out.rateMilli = rateMilli();
  out.tare = tare_;
  out.forceDelta = forceCheck_ ? lastForceDelta_ : 0;
  if (!hbSeen_) out.hbAgeMs = 0xFFFFFFFFu;
  else {
    const uint64_t age = (now - lastHb_) / 1000u;
    out.hbAgeMs = age > 999999u ? 999999u : static_cast<uint32_t>(age);
  }
  out.runMs = running() ? static_cast<uint32_t>((now - runStart_) / 1000u) : 0;
  for (uint8_t p = 0; p < kParamCount; ++p) out.params[p] = params_[p];
}

}  // namespace mcore

#endif  // ORBITAL_MOTOR
