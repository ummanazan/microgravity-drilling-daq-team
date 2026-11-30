// cmd_link.h: the PC command channel (orbital-cmd/2, firmware 0.4.1; orbital-cmd/1 in 0.4.0), main loop only.
//
// Team rule 2026-11-22 (allowlisted PC commands only) and its first allowlist: list the sessions on the microSD card (ops
// "sessions" and "files"), download a session ("read", "crc"), upload DAQCONFIG.TXT ("put_config", used at
// the next power-up), and "cancel" for a running job. Requests are parsed by cmd_proto.cpp; anything else
// is answered with an error and counted, never acted on. This module never stops, pauses or closes the
// logger, never deletes a file, never flashes and drives no pin.
//
// Logging always wins:
//   - loop() runs sdw::service() and usb::service() before cmd::service() on every pass;
//   - each pass reads at most 512 request bytes and runs job steps for a limited time: a read may use its
//     slice budget (default 3 ms, 0.5 to 10 ms by the request's "budget") while the ring buffer between the
//     sampler and the SD writer holds under 16 kB, and falls back to the 0.4.0 slice of about 1.5 ms as soon
//     as it holds more (other jobs always use 1.5 ms);
//   - a job step (one data line, 4 kB of a CRC pass, or up to 16 directory entries) only starts while the
//     ring is under a quarter full; once past it the job pauses until the ring is back under an eighth
//     (counted in health cmd_pauses);
//   - a reply is written only when USB can take all of it and no telemetry line is waiting for room; a 50 Hz
//     sample, health or event line that finds no room waits (replies hold back) and goes next (usb_link.h);
//   - a job whose replies the PC stops reading for 5 s is dropped (health cmd_aborted).
// Reading the session being written is refused (first version). Format: docs/USB_PROTOCOL.md, "PC commands".
#pragma once

#include <stdint.h>

#include "cmd_proto.h"

namespace cmd {

void begin();      // parser self-test (the channel stays disabled for this boot if it fails)
void service();    // main loop, after sdw::service() and usb::service()

bool enabled();
const cmdp::SelfTestResult &selftest();
uint32_t okCount();
uint32_t rejectedCount();
uint64_t bytesSent();
uint32_t pauses();
uint32_t aborted();

}  // namespace cmd
