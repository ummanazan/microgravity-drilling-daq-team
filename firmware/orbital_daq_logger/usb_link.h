// usb_link.h: orbital-daq/2 output over native USB serial (main loop only).
//
// A line is written only when Serial.availableForWrite() can take the whole framed line, so USB never
// blocks the sampler or the SD writer. There is no while(!Serial) gate. Sample sequence numbers advance for
// every 20 ms slot, including slots whose line was dropped because USB was full or the main loop was held by
// an SD write. Every byte sent goes through one function in usb_link.cpp (writeFramed).
//
// Firmware 0.4.1: a telemetry line (sample, health, event, hello) that does not fit is no longer dropped at
// once: it waits in its buffer, and while it waits no reply is written and no other telemetry line is built,
// so USB drains and the line goes next. A sample, health or event line waits at most 10 ms, a hello at most
// 250 ms (as in 0.4.0); after that it is dropped and counted in usb_dropped_lines exactly as before. Up to
// 0.4.0 a reply needed room for itself plus 2048 bytes, which with the core's 4 x 2048-byte transmit buffers
// meant every buffer had to be empty first: one data line per USB round trip (docs/DESIGN_CHOICES.md).
//
// The PC command channel (cmd_link.h) reads the requests and sends its replies through sendReply(). A reply
// is never dropped: when there is no room, or a telemetry line is waiting, it is kept and retried later.
#pragma once

#include <stddef.h>
#include <stdint.h>

namespace usb {

void begin(const char *bootIdHex, bool goldenOk);
void service();

// Frames buf[0..len) (appends '*', the CRC-32 and a newline; cap must be at least len + 11) and writes it if USB
// can take the whole line and no telemetry line is waiting. Returns false (nothing written, nothing counted)
// otherwise; the caller keeps the line and tries again later.
bool sendReply(char *buf, int len, size_t cap);
// True while a built telemetry line waits for USB room; replies hold back meanwhile.
bool telemetryWaiting();

}  // namespace usb
