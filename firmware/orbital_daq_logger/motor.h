// motor.h: the motor package's hardware glue (ORBITAL_MOTOR=1 build only): pins, the 20 kHz step tick,
// motor telemetry on USB, motor events in the SD log and the motor commands (motor_core.h holds the logic).
//
// Logging always wins: the tick only reads inputs, runs the core and writes pins (a few microseconds); the
// telemetry line waits for USB room like a command reply and is skipped, never queued, when USB is full; the
// SD log gets motor events through the same ring as every other record. Nothing here can stop or pause
// logging, and a stop of the motors never touches the logger.
#pragma once

#include <stddef.h>
#include <stdint.h>

#include "config.h"

#if ORBITAL_MOTOR
#include "cmd_proto.h"

namespace motor {

void begin();      // setup(): pins (again), inputs, core, then the step tick
void service();    // loop(): the 10 Hz telemetry line
// One parsed motor request: run it and write the whole reply line (JSON, no CRC suffix) into buf. Returns its
// length, or -1 if it did not fit (cannot happen: the contract test checks the worst case).
int handle(const cmdp::MotorRequest &r, char *buf, size_t cap);
// A reply to a motor request that the parser refused (error code from cmd_proto.h).
int replyError(uint32_t id, const char *op, const char *error, const char *detail, const char *arg, char *buf,
               size_t cap);

}  // namespace motor
#endif
