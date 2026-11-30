// sd_writer.h: session folder, preallocated 10-minute segments, header JSON, block writes,
// 1 s sync, rollover, SD error recovery and clean close. Runs in the main loop only.
//
// SD latency never stalls sampling: every sensor read happens in interrupt context and lands in
// the 256 kB ring; this writer is the ring's only consumer. A blocked write (hundreds of ms on
// some cards, or the 250 ms ORBITAL_STALL_TEST stall) only lets the ring fill; at about
// 55 kB/s the ring holds about 4.8 s.
#pragma once

#include <stdint.h>

#include "packer.h"

class SdFs;   // SdFat.h

namespace sdw {

struct SessionInfo {
  uint8_t id[16];
  char idHex[33];
  uint32_t resetCause;
  pack::GoldenResult golden;
};

// How the boot-time card start went (hello and SD header "card"; docs/SENSOR_CONFIG.md). Fixed once
// begin() runs, so the hello never changes during a boot; the writer's later retries are not counted.
struct MountInfo {
  uint8_t attempts;     // SdFat start attempts at boot (mountCard: 1 to cfg::kSdMountTries)
  uint8_t errorCode;    // SdFat sdErrorCode() of the last failed boot attempt or config read, 0 if none
  uint32_t errorData;   // SdFat sdErrorData() of that attempt
  uint8_t state;        // dcfg::FileState of the boot mount: kPresent (mounted), kNoCard, kReadError (no volume)
};

// Boot, first: start the card and mount its volume (up to cfg::kSdMountTries attempts, kSdMountRetryMs
// apart), with the same SdFs object and SDIO setup the writer uses; begin() then needs no second start.
void mountCard();
const MountInfo &mountInfo();
// Boot only, after mountCard() and before begin(): read up to `cap` bytes of /DAQCONFIG.TXT into buf.
// Returns a dcfg::FileState: kNoCard (the card did not start), kNoFile (card mounted, no such file),
// kReadError (no readable volume, or the open or read failed) or kPresent; len is the bytes read.
uint8_t readConfigFile(char *buf, uint32_t cap, uint32_t &len);
void begin(const SessionInfo *info);   // session folder and segment 0 (before sampling); retries the card
void service();                        // main loop
void close(uint8_t reason);            // EVENT_CLOSE, drain, FINAL, truncate, close
bool closed();
bool sdOk();                           // a segment is open and the last write succeeded
int32_t segmentIndex();                // -1 when no segment is open
uint32_t nextBlockSeq();
uint32_t sessionNumber();              // 0 until the session folder exists
uint32_t sdErrors();

// For the PC command channel (cmd_link.cpp, firmware 0.4.0), main loop only. The command channel shares
// this writer's SdFs object (one card, one volume, both used only from loop(), so they never run at the
// same time); it reads session files and writes only /DAQCONFIG.TMP, /DAQCONFIG.TXT and /CFGHIST.
SdFs &volume();
bool cardOk();                        // the card is started and its FAT/exFAT volume is mounted
uint32_t mountGeneration();           // +1 at every successful card start; files opened before a change are stale
const char *currentSessionName();     // "S00011_abcdef12" once this boot's session folder exists, else ""

}  // namespace sdw
