// motor_config.h: the motor package (feed stepper and drill driver) of the ORBITAL_MOTOR=1 build only.
//
// PROVISIONAL: nothing here has been checked on the bench. Every value marked PROVISIONAL is a placeholder
// chosen to be conservative; change it here (and rebuild) once the parts are identified. Nothing in this
// file can be changed from the PC: the app only sends per-run operating parameters, and the firmware
// checks each one against the hard ceilings below and refuses (never clamps) anything above them.
//
// The default logger build (ORBITAL_MOTOR=0) does not compile any of this: it drives no motor pin.
//
// Hardware (BOM, and the labels of the delivered parts photographed 2026-12-01): feed axis NEMA 23 closed-loop
// stepper with a STEPPERONLINE CL57T driver (control terminals PUL+, PUL-, DIR+, DIR-, ENA+, ENA-, ALM, BRK, COM-;
// a "5V | 24V" signal-level selector that must be set to 5V for these 5 V signals); SFU1605 ball screw (5 mm per
// rev) on HGR15 rails, VERTICAL, not self-locking. Drill: 24 V geared BLDC with a BLD-510B driver (control
// terminals +5V, ALM, PG, SV, BK, EN, F/R, GND; inputs fully isolated); the Teensy drives only EN (F/R stays
// unwired for now); the speed comes from the driver's own R-SL potentiometer. One SN74AHCT125N (3.3 V in, 5 V out,
// non-inverting, VCC from the Teensy VIN pin = USB 5 V) buffers STEP, DIR, drill EN and drill F/R. Limit switches:
// snap-action, wired normally closed (open = tripped or broken wire). Future E-stop sense input: a normally closed
// contact (absent for now). Both drivers share one Jesverty SPS-3010 bench supply (0 to 30 V, 0 to 10 A).
//
// ENA is NOT wired (decision 2026-12-01): the CL57T manual gives "default no connection" for ENA, so the driver
// is enabled whenever it has power and holds the vertical carriage. Nothing in this build depends on ENA: pin 9
// is still set to the driver-disabled level at boot and follows arm/disarm (kEnaWired says it is unwired, and the
// status reply and the app say so), so with ENA unwired "Disarm" does NOT release the motor, and the feed driver
// is enabled (holding) from power-up, not from Arm.
//
// Pin table (PROVISIONAL; docs/WIRING_BENCH.md "Motor package wiring"). The pins avoid every pin the logger
// uses (2, 3, 4, 5, 6, 10 to 13, 16 to 19, 22, 24, 25, SDIO 42 to 47, USB) and Serial1 (0, 1).
//
// | Function            | Pin | Dir    | Goes to                                       | Idle level at boot        |
// |---------------------|-----|--------|-----------------------------------------------|---------------------------|
// | Feed STEP           | 7   | output | AHCT125 1A -> 1Y -> CL57T PUL+ (PUL- to GND)  | LOW (no pulse)            |
// | Feed DIR            | 8   | output | AHCT125 2A -> 2Y -> CL57T DIR+ (DIR- to GND)  | LOW                       |
// | Feed ENA            | 9   | output | NOT WIRED (CL57T ENA+/ENA- left open)         | driver-disabled level     |
// | Drill EN            | 14  | output | AHCT125 3A -> 3Y -> BLD-510B EN               | HIGH = drill off          |
// | Drill F/R           | 15  | output | AHCT125 4A -> 4Y -> BLD-510B F/R; unwired now | LOW                       |
// | Drill speed PWM     | 33  | output | not wired (BLD-510B SV is an analog input)    | LOW, never driven         |
// | Limit top (NC)      | 20  | input  | switch to GND, pull-up; open = tripped        |                           |
// | Limit bottom (NC)   | 21  | input  | switch to GND, pull-up; open = tripped        |                           |
// | Feed driver ALM     | 26  | input  | CL57T ALM (output referred to COM-); unwired  | absent by default         |
// | E-stop sense (NC)   | 27  | input  | E-stop contact to GND, pull-up                | absent until fitted       |
//
// The outputs are set to their idle level in startup_early_hook() (motor_impl.h), before the clocks, the
// memory and the 300 ms USB start-up delay, so they are defined microseconds after reset rather than at
// setup(). Before that (reset, bootloader) the pins float: fit pull resistors on the buffer inputs
// (10 kOhm STEP to GND, drill EN to 3.3 V = off) and tie the AHCT125 OE pins low (or to the future E-stop
// contact of the parked E-stop proposal, 2026-12-01).
#pragma once

#include <stdint.h>

#include "config.h"

// Hardware options that a build variant may override with -D (tools/compile_teensy_logger.py variants
// "motor", "motor_nolimits" and "motor_estop"). Defaults are the conservative choice.
#ifndef ORBITAL_MOTOR_LIMITS
#define ORBITAL_MOTOR_LIMITS 1     // 1: both NC limit switches are wired (a missing switch reads as tripped)
#endif
#ifndef ORBITAL_MOTOR_ALARM
#define ORBITAL_MOTOR_ALARM 0      // 0: the CL57T ALM output is not wired yet (polarity and level unverified)
#endif
#ifndef ORBITAL_MOTOR_ENA
#define ORBITAL_MOTOR_ENA 0        // 0: CL57T ENA not wired (driver enabled whenever powered); 1: pin 9 drives ENA
#endif
#ifndef ORBITAL_MOTOR_ESTOP
#define ORBITAL_MOTOR_ESTOP 0      // 0: no E-stop sense input; 1 (variant motor_estop): NC E-stop node on pin 27
#endif

// Pin numbers as macros as well, so motor_impl.h can paste them into the Teensy core's CORE_PIN<n>_* register
// macros for the early-boot idle setting.
#define MOTOR_PIN_STEP 7
#define MOTOR_PIN_DIR 8
#define MOTOR_PIN_ENA 9
#define MOTOR_PIN_DRILL_EN 14
#define MOTOR_PIN_DRILL_DIR 15
#define MOTOR_PIN_DRILL_PWM 33
#define MOTOR_PIN_LIMIT_TOP 20
#define MOTOR_PIN_LIMIT_BOTTOM 21
#define MOTOR_PIN_ALARM 26
#define MOTOR_PIN_ESTOP 27

namespace mcfg {

constexpr uint8_t kPinStep = MOTOR_PIN_STEP;
constexpr uint8_t kPinDir = MOTOR_PIN_DIR;
constexpr uint8_t kPinEna = MOTOR_PIN_ENA;
constexpr uint8_t kPinDrillEn = MOTOR_PIN_DRILL_EN;
constexpr uint8_t kPinDrillDir = MOTOR_PIN_DRILL_DIR;
constexpr uint8_t kPinDrillPwm = MOTOR_PIN_DRILL_PWM;
constexpr uint8_t kPinLimitTop = MOTOR_PIN_LIMIT_TOP;
constexpr uint8_t kPinLimitBottom = MOTOR_PIN_LIMIT_BOTTOM;
constexpr uint8_t kPinAlarm = MOTOR_PIN_ALARM;
constexpr uint8_t kPinEstop = MOTOR_PIN_ESTOP;

// ---------------------------------------------------------------------------------------------------------
// Hardware configuration (PROVISIONAL until the bench identifies the parts; edit here, rebuild)
constexpr bool kLimitsPresent = ORBITAL_MOTOR_LIMITS != 0;
constexpr bool kAlarmPresent = ORBITAL_MOTOR_ALARM != 0;
constexpr bool kEstopPresent = ORBITAL_MOTOR_ESTOP != 0;
constexpr bool kEnaWired = ORBITAL_MOTOR_ENA != 0;   // report only: the logic never depends on ENA being wired
// Input levels. Limits and E-stop are normally closed contacts to GND with the internal pull-up: closed reads
// LOW (healthy), open or a broken wire reads HIGH (tripped). ALM: the CL57T ALM output is referred to its COM-
// (no ALM+/ALM- pair); PROVISIONAL: COM- to Teensy GND, ALM to pin 26 with the pull-up, active (alarm) = LOW.
// UNVERIFIED (output type, polarity and level; measure in stage M1 before wiring).
constexpr uint8_t kLimitTrippedLevel = 1;     // HIGH = open = tripped
constexpr uint8_t kEstopActiveLevel = 1;      // HIGH = open = pressed or broken wire
constexpr uint8_t kAlarmActiveLevel = 0;      // PROVISIONAL, UNVERIFIED
constexpr uint32_t kInputFilterTicks = 4;     // an input must read the same for 4 ticks (200 us) to change
// Output levels at the Teensy pin (the AHCT125 does not invert). PROVISIONAL, UNVERIFIED:
//  - CL57T ENA (only if ever wired, ORBITAL_MOTOR_ENA=1): manual snippet "effective high level 3.5-24V,
//    effective low 0-0.5V, default no connection": a high level disables, so HIGH disables and LOW enables.
//  - BLD-510B EN: assumed "EN to GND = run" (search snippet; the logic page of its manual is not photographed
//    yet), so LOW runs the drill and HIGH (the boot level) stops it. BK to GND = brake (not wired).
//  - Feed DIR: which level moves the carriage down depends on the motor wiring; PROVISIONAL HIGH = down.
//  - Drill F/R: LOW = forward (the boot level), HIGH = reverse; PROVISIONAL.
constexpr uint8_t kStepActiveLevel = 1;
constexpr uint8_t kEnaEnableLevel = 0;
constexpr uint8_t kEnaDisableLevel = 1;
constexpr uint8_t kDrillRunLevel = 0;
constexpr uint8_t kDrillOffLevel = 1;
constexpr uint8_t kDirDownLevel = 1;
constexpr uint8_t kDrillReverseLevel = 1;
constexpr bool kDrillPwmEnabled = false;      // the speed PWM output stays off (speed from the driver's knob)

// Mechanics. CL57T DIP table (label): 1600 pulses per rev = SW1 on, SW2 off, SW3 on, SW4 on; SW5 direction,
// SW6 off closed loop, SW7 off PUL/DIR, SW8 off no pulse filter. The setting on the bench is not yet checked.
constexpr uint32_t kPulsesPerRev = 1600;      // PROVISIONAL (CL57T DIP switches)
constexpr uint32_t kLeadUm = 5000;            // SFU1605: 5 mm per rev
// 1600 / 5 mm = 320 steps per mm, 3.125 um per step.

// Step timing. One 20 kHz tick (50 us) drives the step generator; a pulse is one tick HIGH, so the pulse is
// 50 us wide, at least 450 us LOW at the 2 kHz ceiling, and DIR is set at least 2 ticks (100 us) before the
// first pulse of a move. Assumption: the CL57T needs at least 2.5 us pulse width and 5 us direction set-up
// (Leadshine figures for this driver family; UNVERIFIED for the V41); these margins are 10x or more.
constexpr uint32_t kTickUs = 50;
constexpr uint32_t kTickHz = 1000000 / kTickUs;
constexpr uint32_t kDirSetupTicks = 2;
constexpr uint32_t kEnableSettleUs = 300000;  // after ENA, wait 300 ms before the first pulse (PROVISIONAL)
constexpr uint32_t kAccelUms2 = 10000;        // 10 mm/s^2 ramp for every move (PROVISIONAL, not a run parameter)
constexpr uint32_t kMinStartUms = 50;         // ramps start from at most this speed (0.05 mm/s)

// ---------------------------------------------------------------------------------------------------------
// HARD CEILINGS. Compiled in; no command can raise them. Every run parameter is checked against them and a
// value above is refused with error over_ceiling (never clamped). PROVISIONAL placeholders, chosen low.
constexpr uint32_t kMaxStepRateHz = 2000;     // never more than 2,000 pulses per second (6.25 mm/s at 320/mm)
constexpr uint32_t kMaxFeedUms = 1000;        // drilling feed: at most 1 mm/s
constexpr uint32_t kMaxMoveUms = 5000;        // approach, retract and homing moves: at most 5 mm/s
constexpr uint32_t kMaxJogUms = 2000;         // jog speed: at most 2 mm/s
constexpr uint32_t kMaxJogUm = 10000;         // one jog moves at most 10 mm
constexpr uint32_t kMaxTravelUm = 150000;     // at most 150 mm from home (or from the power-up position)
constexpr uint32_t kMaxRunMs = 600000;        // a whole drilling sequence: at most 10 minutes
constexpr uint32_t kMaxDwellMs = 60000;       // dwell at depth: at most 60 s
constexpr uint32_t kMaxSpinupMs = 10000;      // spindle spin-up wait: at most 10 s
constexpr uint32_t kMaxForceLimitCounts = 4000000;   // force limit, raw axial ADC counts from the tare
static_assert(kMaxMoveUms * kPulsesPerRev / kLeadUm <= kMaxStepRateHz, "move ceiling above the step-rate ceiling");
static_assert(kMaxStepRateHz * 2 <= kTickHz, "a pulse needs at least one tick high and one tick low");

// Homing (sequence parameter home = 1): seek up to the top switch, then back off down until it closes again.
constexpr uint32_t kHomeSeekUms = 2000;
constexpr uint32_t kHomeBackoffUm = 1000;
constexpr uint32_t kHomeBackoffUms = 500;
constexpr uint32_t kSoftMinHomedUm = 2000;    // after homing, travel up to 2 mm above home is allowed

// Axial force check: the latest axial ADC count must be newer than this while it is in use.
constexpr uint32_t kForceStaleUs = 250000;

// ---------------------------------------------------------------------------------------------------------
// PC loss. The app sends a heartbeat (op motor_hb) every 200 ms; after kHeartbeatTimeoutMs without any motor
// request the PC counts as lost. 1 s = five missed heartbeats, so a busy Windows USB stack or a Python pause
// of a few hundred ms does not stop a run, while a carriage at the 5 mm/s move ceiling travels at most about
// 5 mm more before it stops (feed at 1 mm/s: 1 mm).
enum PcLossPolicy : uint8_t { kPcLossStop = 0, kPcLossContinue = 1 };
constexpr uint32_t kHeartbeatTimeoutMs = 1000;
// With no hardware E-stop, the app's STOP is the main stop, so a lost PC must stop the motors. "continue"
// (the team's stated preference) is only allowed once an E-stop sense input is fitted and configured.
constexpr PcLossPolicy kPcLossPolicy = kPcLossStop;
static_assert(kPcLossPolicy == kPcLossStop || kEstopPresent, "PC loss 'continue' needs a configured E-stop input");

// Telemetry and log cadence.
constexpr uint32_t kTelemetryUs = 100000;     // motor status line on USB at 10 Hz
constexpr uint32_t kLogPositionUs = 20000;    // position and rate events on the SD card at 50 Hz while moving

}  // namespace mcfg
