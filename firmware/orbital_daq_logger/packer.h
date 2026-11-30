// packer.h: ODL1 block packer (docs/LOG_FORMAT.md sections 3, 4 and 7) and the golden-vector
// boot self-test (section 12). The same packer is used for the log and for the self-test.
#pragma once

#include <stdint.h>

#include "log_format.h"

namespace pack {

uint32_t crc32(const uint8_t *data, uint32_t len);   // FastCRC32 (zlib CRC-32); main loop only

class BlockPacker {
 public:
  void reset();
  bool empty() const { return count_ == 0; }
  uint16_t count() const { return count_; }
  // True when the record can be appended to the current block (writer rule 2).
  bool fits(uint8_t type, uint64_t t) const;
  // Appends one record; the caller checks fits() first. payload is the record payload only.
  void add(uint8_t type, uint16_t counter, uint64_t t, const uint8_t *payload);
  // Writes the complete 512-byte block (header, payload, zero fill, CRC) to out and resets.
  // An empty block takes base_time_us = baseWhenEmpty.
  void finish(uint8_t *out, const uint8_t sessionId[16], uint32_t seq, uint16_t flags, uint64_t baseWhenEmpty);

 private:
  uint8_t payload_[odl::kPayloadCapacity];
  uint16_t used_ = 0;
  uint16_t count_ = 0;
  uint64_t base_ = 0;
};

// HEADER block: bytes_used = len (<= 468) of segment header JSON text, record_count 0.
void headerBlock(uint8_t *out, const uint8_t sessionId[16], uint32_t seq, uint16_t flags, uint64_t baseTime,
                 const char *text, uint16_t len);

// Golden vector: encodes the records of docs/LOG_FORMAT.md section 12 with BlockPacker, compares
// all 512 bytes with odl::kGoldenBlock and the CRC with odl::kGoldenCrc, and checks the CRC-32
// check value. Returns true only when every comparison matches.
struct GoldenResult {
  bool ok;
  bool bytesMatch;
  bool crcMatch;
  bool checkValueMatch;
  uint32_t crc;
  int16_t firstMismatch;   // byte offset, -1 when all bytes match
};
GoldenResult goldenSelfTest();

}  // namespace pack
