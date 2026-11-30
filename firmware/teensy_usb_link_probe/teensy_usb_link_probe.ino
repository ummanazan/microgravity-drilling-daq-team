// SPDX-License-Identifier: GPL-3.0-or-later
// COMPILE-ONLY BENCH PROBE. Flashing/replacing controller firmware is NOT authorized.
// Emits actual MCU timers if later flashed and run. Does not read sensors, access
// motor/driver pins, write microSD, receive commands, or establish wiring safety.
#include <Arduino.h>
#include <Entropy.h>
#include <stdint.h>
#include <stdio.h>
#include "protocol_manifest.h"

namespace {
char bootId[33];
uint32_t previousMicros = 0;
uint64_t microsEpoch = 0;
uint64_t sequence = 0;
uint64_t lastSample = 0;
uint64_t lastHello = 0;
bool helloSent = false;
constexpr uint32_t kSampleIntervalUs = 50000;
constexpr uint32_t kHelloIntervalUs = 1000000;

uint64_t sourceMicros() {
  const uint32_t current = micros();
  if (current < previousMicros) microsEpoch += (uint64_t{1} << 32);
  previousMicros = current;
  return microsEpoch + current;
}

void emitHello() {
  Serial.print(kManifestPrefix);
  Serial.print(bootId);
  Serial.println(kManifestSuffix);
}
}

void setup() {
  Serial.begin(115200); // Native USB; this is not the sensor sampling rate.
  // No while(!Serial) / DTR gate: the passive host defaults DTR to false.
  Entropy.Initialize(); // Bundled library uses the hardware RNG on Teensy 4.1.
  for (uint8_t i = 0; i < 4; ++i) {
    snprintf(bootId + i * 8, 9, "%08lx", static_cast<unsigned long>(Entropy.random()));
  }
  previousMicros = micros();
  lastSample = sourceMicros();
}

void loop() {
  const uint64_t now = sourceMicros();
  if (Serial.availableForWrite() < 1) {
    helloSent = false;
    return;
  }
  if (!helloSent || now - lastHello >= kHelloIntervalUs) {
    emitHello();
    lastHello = now;
    helloSent = true;
  }
  if (now - lastSample < kSampleIntervalUs) return;
  const uint32_t interval = static_cast<uint32_t>(now - lastSample);
  lastSample = now;
  char packet[384];
  const int length = snprintf(packet, sizeof(packet), kSampleFormat, bootId,
      static_cast<unsigned long long>(sequence++),
      static_cast<unsigned long long>(now),
      static_cast<unsigned long long>(now / 1000),
      static_cast<unsigned long>(interval));
  if (length > 0 && static_cast<size_t>(length) < sizeof(packet)) {
    Serial.write(reinterpret_cast<const uint8_t *>(packet), static_cast<size_t>(length));
    Serial.write('\n');
  }
}
