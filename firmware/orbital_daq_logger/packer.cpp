// packer.cpp: block packer, header blocks and golden self-test (packer.h).
#include <Arduino.h>
#include <FastCRC.h>
#include <string.h>

#include "packer.h"
#include "util.h"

namespace pack {
namespace {
FastCRC32 s_crc;

void writeHeader(uint8_t *out, const uint8_t sessionId[16], uint32_t seq, uint16_t flags, uint16_t used,
                 uint16_t count, uint64_t base) {
  odl::BlockHeader h;
  memcpy(h.magic, odl::kMagic, 4);
  h.version = odl::kFormatVersion;
  h.flags = flags;
  memcpy(h.session_id, sessionId, odl::kSessionIdSize);
  h.block_seq = seq;
  h.bytes_used = used;
  h.record_count = count;
  h.base_time_us = base;
  memcpy(out, &h, sizeof(h));
}

void seal(uint8_t *out) { util::putLe32(out + odl::kCrcOffset, crc32(out, odl::kCrcOffset)); }
}  // namespace

uint32_t crc32(const uint8_t *data, uint32_t len) {
  // FastCRC32 takes a 16-bit length; chain chunks for longer inputs.
  if (len <= 0xFFFF) return s_crc.crc32(data, static_cast<uint16_t>(len));
  uint32_t c = s_crc.crc32(data, 0xFFFF);
  uint32_t off = 0xFFFF;
  while (off < len) {
    const uint32_t n = len - off > 0xFFFF ? 0xFFFF : len - off;
    c = s_crc.crc32_upd(data + off, static_cast<uint16_t>(n));
    off += n;
  }
  return c;
}

void BlockPacker::reset() {
  used_ = 0;
  count_ = 0;
  base_ = 0;
}

bool BlockPacker::fits(uint8_t type, uint64_t t) const {
  if (count_ == 0) return true;
  const uint32_t size = odl::recordSize(type);
  if (used_ + size > odl::kPayloadCapacity) return false;
  const int64_t dt = static_cast<int64_t>(t - base_);
  return dt >= INT32_MIN && dt <= INT32_MAX;
}

void BlockPacker::add(uint8_t type, uint16_t counter, uint64_t t, const uint8_t *payload) {
  const uint32_t size = odl::recordSize(type);
  if (size == 0 || used_ + size > odl::kPayloadCapacity) return;
  if (count_ == 0) base_ = t;
  odl::RecordHeader rh;
  rh.type = type;
  rh.counter = counter;
  rh.dt_us = static_cast<int32_t>(static_cast<int64_t>(t - base_));
  memcpy(payload_ + used_, &rh, sizeof(rh));
  memcpy(payload_ + used_ + sizeof(rh), payload, size - sizeof(rh));
  used_ = static_cast<uint16_t>(used_ + size);
  count_++;
}

void BlockPacker::finish(uint8_t *out, const uint8_t sessionId[16], uint32_t seq, uint16_t flags,
                         uint64_t baseWhenEmpty) {
  memset(out, 0, odl::kBlockSize);
  writeHeader(out, sessionId, seq, flags, used_, count_, count_ ? base_ : baseWhenEmpty);
  memcpy(out + odl::kPayloadOffset, payload_, used_);
  seal(out);
  reset();
}

void headerBlock(uint8_t *out, const uint8_t sessionId[16], uint32_t seq, uint16_t flags, uint64_t baseTime,
                 const char *text, uint16_t len) {
  if (len > odl::kPayloadCapacity) len = odl::kPayloadCapacity;
  memset(out, 0, odl::kBlockSize);
  writeHeader(out, sessionId, seq, flags, len, 0, baseTime);
  memcpy(out + odl::kPayloadOffset, text, len);
  seal(out);
}

GoldenResult goldenSelfTest() {
  // Inputs from docs/LOG_FORMAT.md section 12 (golden table); expected output is
  // odl::kGoldenBlock in log_format.h. tests/test_firmware_contract.py checks these literals
  // against tools/daqlog/codec.py GOLDEN_RECORDS.
  static const uint8_t kSession[16] = {0, 1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12, 13, 14, 15};
  const uint64_t b = odl::kGoldenBaseTimeUs;
  BlockPacker p;
  p.reset();
  {
    odl::ImuPayload v = {120, -340, 8197, -5, 12, 3};
    p.add(odl::kTypeFrameImu, 100, b + 0, reinterpret_cast<const uint8_t *>(&v));
  }
  {
    odl::ImuPayload v = {-2049, 1024, 32767, -32768, 0, 7};
    p.add(odl::kTypeDrillImu, 65535, b + 150, reinterpret_cast<const uint8_t *>(&v));
  }
  {
    odl::AdcPayload v = {123456, odl::kAdcStatusCr};
    p.add(odl::kTypeAxialAdc, 4000, b - 42, reinterpret_cast<const uint8_t *>(&v));
  }
  {
    odl::AdcPayload v = {-654321, odl::kAdcStatusCr | odl::kAdcStatusI2cRetry};
    p.add(odl::kTypeTorqueAdc, 4001, b + 600, reinterpret_cast<const uint8_t *>(&v));
  }
  {
    odl::PowerPayload v = {0x0FA05DC0UL, 0x00C812C0UL};
    p.add(odl::kTypePower, 9, b + 1000, reinterpret_cast<const uint8_t *>(&v));
  }
  {
    odl::RpmPayload v = {8571428UL};
    p.add(odl::kTypeRpm, 77, b + 1234, reinterpret_cast<const uint8_t *>(&v));
  }
  {
    odl::EventPayload v = {odl::kEventMark, 1};
    p.add(odl::kTypeEvent, 3, b + 2000, reinterpret_cast<const uint8_t *>(&v));
  }
  {
    odl::HealthPayload v = {16384, 0, 0, 1, 2, 12345, 4321, 60};
    p.add(odl::kTypeHealth, 60, b + 2500, reinterpret_cast<const uint8_t *>(&v));
  }
  {
    odl::DropPayload v = {odl::kTypeDrillImu, 5};
    p.add(odl::kTypeDrop, 0, b + 3000, reinterpret_cast<const uint8_t *>(&v));
  }
  static uint8_t block[odl::kBlockSize];
  p.finish(block, kSession, odl::kGoldenBlockSeq, odl::kGoldenFlags, 0);

  GoldenResult r;
  r.firstMismatch = -1;
  for (uint32_t i = 0; i < odl::kBlockSize; ++i) {
    if (block[i] != odl::kGoldenBlock[i]) {
      r.firstMismatch = static_cast<int16_t>(i);
      break;
    }
  }
  r.bytesMatch = r.firstMismatch < 0;
  r.crc = crc32(block, odl::kCrcOffset);
  r.crcMatch = r.crc == odl::kGoldenCrc;
  static const uint8_t kCheck[9] = {'1', '2', '3', '4', '5', '6', '7', '8', '9'};
  r.checkValueMatch = crc32(kCheck, 9) == odl::kCrc32Check;
  r.ok = r.bytesMatch && r.crcMatch && r.checkValueMatch;
  return r;
}

}  // namespace pack
