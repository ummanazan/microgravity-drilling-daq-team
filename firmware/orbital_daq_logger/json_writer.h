// json_writer.h: minimal append-only compact JSON builder for the segment header.
// Callers add keys in sorted order (docs/LOG_FORMAT.md: compact JSON, sorted keys).
#pragma once

#include <stdint.h>
#include <stdio.h>
#include <string.h>

class JsonWriter {
 public:
  JsonWriter(char *buf, uint32_t cap) : buf_(buf), cap_(cap) { reset(); }
  void reset() {
    len_ = 0;
    depth_ = 0;
    first_[0] = true;
    overflow_ = false;
    if (cap_) buf_[0] = 0;
  }
  uint32_t length() const { return len_; }
  bool overflow() const { return overflow_; }
  const char *c_str() const { return buf_; }

  void beginObject() { value(); put('{'); push(); }
  void endObject() { pop(); put('}'); }
  void beginArray() { value(); put('['); push(); }
  void endArray() { pop(); put(']'); }
  void key(const char *k) {
    sep();
    str(k);
    put(':');
    pendingValue_ = true;
  }
  void string(const char *s) { value(); str(s); }
  void raw(const char *s) { value(); puts(s); }       // pre-formatted number literal
  void u64(uint64_t v) {
    char t[24];
    snprintf(t, sizeof(t), "%llu", static_cast<unsigned long long>(v));
    raw(t);
  }
  void i64(int64_t v) {
    char t[24];
    snprintf(t, sizeof(t), "%lld", static_cast<long long>(v));
    raw(t);
  }
  void boolean(bool b) { raw(b ? "true" : "false"); }
  void null() { raw("null"); }
  void hex(uint32_t v, uint8_t bytes) {
    char t[16];
    snprintf(t, sizeof(t), "0x%0*lX", static_cast<int>(bytes * 2), static_cast<unsigned long>(v));
    string(t);
  }
  // Convenience: "key": value
  void kv(const char *k, const char *s) { key(k); string(s); }
  void kvRaw(const char *k, const char *s) { key(k); raw(s); }
  void kvU(const char *k, uint64_t v) { key(k); u64(v); }
  void kvI(const char *k, int64_t v) { key(k); i64(v); }
  void kvB(const char *k, bool b) { key(k); boolean(b); }
  void kvNull(const char *k) { key(k); null(); }
  void kvHex(const char *k, uint32_t v, uint8_t bytes) { key(k); hex(v, bytes); }

 private:
  void put(char c) {
    if (len_ + 1 >= cap_) {
      overflow_ = true;
      return;
    }
    buf_[len_++] = c;
    buf_[len_] = 0;
  }
  void puts(const char *s) {
    while (*s) put(*s++);
  }
  void str(const char *s) {
    put('"');
    for (; *s; ++s) {
      const char c = *s;
      if (c == '"' || c == '\\') {
        put('\\');
        put(c);
      } else if (c == '\n' || c == '\r' || c == '\t') {   // kept as JSON escapes (DAQCONFIG.TXT text)
        put('\\');
        put(c == '\n' ? 'n' : (c == '\r' ? 'r' : 't'));
      } else if (static_cast<unsigned char>(c) < 0x20) {
        put(' ');
      } else {
        put(c);
      }
    }
    put('"');
  }
  void sep() {
    if (!first_[depth_]) put(',');
    first_[depth_] = false;
  }
  void value() {
    if (pendingValue_) {
      pendingValue_ = false;
      return;
    }
    if (depth_ > 0) sep();
  }
  void push() {
    if (depth_ + 1 < kMaxDepth) depth_++;
    first_[depth_] = true;
  }
  void pop() {
    if (depth_ > 0) depth_--;
  }

  static constexpr int kMaxDepth = 8;
  char *buf_;
  uint32_t cap_;
  uint32_t len_ = 0;
  int depth_ = 0;
  bool first_[kMaxDepth] = {true};
  bool overflow_ = false;
  bool pendingValue_ = false;
};
