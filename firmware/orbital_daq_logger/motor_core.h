// motor_core.h: the motor package's logic (ORBITAL_MOTOR=1 build only): state machine, step planner,
// stop sources and parameter checks. Plain C++ with no hardware access, so it can be reasoned about and
// mirrored on the PC: tools/daqlink/motor_sim.py is its Python twin (same states, reasons, parameters and
// rules) and is what the simulator and the tests run. motor_impl.h is the hardware glue (pins, timer, USB, SD).
//
// Coordinates: position in steps, positive = DOWN (deeper into the sample). After homing, 0 = just below the
// top switch; without homing, 0 = the position at power-up.
//
// States (docs/USB_PROTOCOL.md "Motor package"):
//   IDLE      feed driver disabled, drill off. Arm enables the feed driver (it then holds the carriage).
//   ARMED     feed driver enabled and holding, nothing moving. Jog, drill on/off, parameters, start.
//   JOG       a capped move ordered by the app; back to ARMED when done.
//   HOMING    sequence: up to the top switch, then back off until it closes; that point is 0.
//   APPROACH  sequence: move to start_um at approach_ums.
//   DRILL     sequence: drill on, spin-up wait, then feed to depth_um at feed_ums (time limit time_ms).
//   DWELL     sequence: hold at depth for dwell_ms, drill still on.
//   RETRACT   sequence: back to the run origin at retract_ums, drill still on.
//   DONE      sequence finished, drill off, feed holding. Behaves like ARMED.
//   STOPPED   latched: the STOP command or PC loss. Drill off, no pulses, feed driver still ENABLED (holds).
//   FAULT     latched: limit switch, driver alarm, force, force sensor lost, soft limit, E-stop, run time,
//             homing failed. Drill off, no pulses, feed driver still enabled (holds).
// STOPPED and FAULT are left only by the reset command while the E-stop and driver alarm are healthy and the
// heartbeat is fresh; disarm turns the feed driver off but never clears the latch.
#pragma once

#include <stdint.h>

#include "config.h"
#include "motor_config.h"

namespace mcore {

enum State : uint8_t { kIdle, kArmed, kJog, kHoming, kApproach, kDrill, kDwell, kRetract, kDone, kStopped, kFault,
                       kStateCount };
enum Reason : uint8_t { kRNone, kRStopCmd, kRPcLost, kRLimitTop, kRLimitBottom, kRDriverAlarm, kRForce,
                        kRForceSensor, kRSoftLimit, kREstop, kRRunTime, kRHomingFailed, kRDepth, kRTimeLimit,
                        kRReasonCount };
// Run parameters (motor_set name=...). The order is the index in kParamNames and PARAMS in motor_sim.py.
enum Param : uint8_t { kPHome, kPStartUm, kPDepthUm, kPApproachUms, kPFeedUms, kPRetractUms, kPDwellMs, kPTimeMs,
                       kPForceLimit, kPDrill, kPDrillDir, kPSpinupMs, kParamCount };
// Command results (reply error codes besides the parser's own; "ok" is kOk).
enum Result : uint8_t { kOk, kNotAllowed, kOverCeiling, kBadValue, kInputs, kNoHeartbeat, kNotReady, kResultCount };

extern const char *const kStateNames[kStateCount];
extern const char *const kReasonNames[kRReasonCount];
extern const char *const kParamNames[kParamCount];
extern const char *const kResultNames[kResultCount];
extern const uint32_t kParamMin[kParamCount];
extern const uint32_t kParamMax[kParamCount];       // the hard ceilings, per parameter
extern const uint32_t kParamDefault[kParamCount];

// Debounced input picture, sampled by the glue every tick.
struct Inputs {
  bool topTripped;      // false when limits are absent
  bool bottomTripped;
  bool alarm;           // false when the ALM input is absent
  bool estop;           // false when the E-stop input is absent
  bool forceValid;      // the axial ADC is FOUND and has a sample
  int32_t force;        // latest raw axial count
  uint64_t forceT;      // its timestamp (us)
};

// Everything the telemetry line and the log need, copied out under an interrupt guard.
struct Status {
  uint8_t state;
  uint8_t reason;        // why STOPPED or FAULT now (kRNone otherwise)
  uint8_t lastReason;    // the latest stop reason, kept after reset for display
  uint8_t endReason;     // how the last run ended: kRDepth, kRTimeLimit, or a stop reason
  bool feedEnabled;
  bool drillOn;
  bool drillRev;
  bool homed;
  bool moving;
  bool dirDown;
  bool forceCheck;
  int32_t pos;           // steps
  int32_t target;        // steps of the current move (pos when not moving)
  int32_t origin;        // the run origin (steps); depth = pos - origin
  int32_t rateMilli;     // commanded rate, signed (down positive), milli-steps per second
  int32_t tare;
  int32_t forceDelta;    // latest force minus tare (0 when the check is off)
  uint32_t hbAgeMs;      // time since the last motor request (capped), 0xFFFFFFFF before the first one
  uint32_t runMs;        // time since the sequence started (0 when not running)
  uint32_t params[kParamCount];
  Inputs in;
};

using EventFn = void (*)(uint64_t t, uint8_t code, uint32_t arg);

class Core {
 public:
  void begin(uint64_t now, EventFn onEvent);
  // One step-generator tick (every mcfg::kTickUs). Returns true when a step pulse is due now; dirDown() is
  // then already the direction for at least kDirSetupTicks ticks.
  bool tick(uint64_t now, const Inputs &in);

  // Commands (main loop, under an interrupt guard). Every motor request also counts as a heartbeat.
  void heartbeat(uint64_t now);
  uint8_t arm(uint64_t now, const Inputs &in);
  uint8_t disarm(uint64_t now);
  uint8_t stop(uint64_t now);                       // always accepted
  uint8_t reset(uint64_t now, const Inputs &in);
  uint8_t jog(uint64_t now, const Inputs &in, bool down, uint32_t um, uint32_t ums, const char **detail);
  uint8_t drill(uint64_t now, bool on, bool rev, const char **detail);
  uint8_t set(uint64_t now, uint8_t param, uint32_t value, const char **detail);
  uint8_t start(uint64_t now, const Inputs &in, const char **detail);

  void status(uint64_t now, Status &out) const;
  bool dirDown() const { return dirDown_; }
  bool feedEnabled() const { return feedEnabled_; }
  bool drillOn() const { return drillOn_; }
  bool drillRev() const { return drillRev_; }
  bool moving() const { return moving_; }
  int32_t pos() const { return pos_; }
  int32_t rateMilli() const;
  uint8_t state() const { return state_; }

  static int32_t umToSteps(int64_t um);
  static int64_t stepsToUm(int64_t steps);
  static float umsToSteps(uint32_t ums);

 private:
  void setState(uint64_t now, uint8_t s, uint8_t reason);
  void latch(uint64_t now, bool fault, uint8_t reason);
  void startMove(int32_t target, float vmax);
  bool hbFresh(uint64_t now) const;
  bool running() const;
  bool softOk(int32_t p) const;
  int32_t softMin() const;
  int32_t softMax() const;
  void moveDone(uint64_t now, const Inputs &in);
  void emit(uint64_t now, uint8_t code, uint32_t arg);

  EventFn onEvent_ = nullptr;
  uint8_t state_ = kIdle;
  uint8_t reason_ = kRNone;
  uint8_t lastReason_ = kRNone;
  uint8_t endReason_ = kRNone;
  uint8_t homePhase_ = 0;     // 1 seek, 2 back off
  bool feedEnabled_ = false;
  bool drillOn_ = false;
  bool drillRev_ = false;
  bool homed_ = false;
  bool moving_ = false;
  bool dirDown_ = false;
  bool forceCheck_ = false;
  bool hbSeen_ = false;
  bool feeding_ = false;      // DRILL: the feed move has started (after spin-up)
  int32_t pos_ = 0;
  int32_t target_ = 0;
  int32_t origin_ = 0;
  int32_t tare_ = 0;
  int32_t lastForceDelta_ = 0;
  uint32_t settleTicks_ = 0;
  float v_ = 0.0f;            // steps per second, magnitude
  float vmax_ = 0.0f;
  float acc_ = 0.0f;          // fraction of a step accumulated
  uint64_t lastHb_ = 0;
  uint64_t enableAt_ = 0;
  uint64_t runStart_ = 0;
  uint64_t phaseAt_ = 0;      // DRILL start, feed start, DWELL start
  uint32_t params_[kParamCount];
};

}  // namespace mcore
