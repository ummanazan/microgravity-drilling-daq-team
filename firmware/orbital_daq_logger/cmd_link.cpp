// cmd_link.cpp: the PC command channel, requests in and replies out (cmd_link.h, cmd_proto.h).
//
// Replies are orbital-daq/2 lines of type "reply" (framed by usb_link.cpp with the same CRC-32 suffix):
//   {"type":"reply","id":7,"op":"read","status":"data","offset":0,"len":2048,"crc":"1a2b3c4d","data":"<base64>"}
// Firmware 0.4.1 (orbital-cmd/2): a read takes the optional knobs "chunk" and "budget" and its "done" line
// carries "stats", where the burst's time went on the Teensy (docs/READING_THE_CHECKS.md section 8).
// status is "ok" (a finished command), "data" (one chunk of a read), "done" (the end of a read burst),
// "refused" (put_config: the file has problems, nothing written) or "error" (with "error" and "detail").
// Every format literal is below; tests/test_firmware_contract.py fills them in and parses the result.
#include <Arduino.h>
#include <SdFat.h>
#include <stdarg.h>
#include <stdio.h>
#include <string.h>

#include "clock64.h"
#include "cmd_link.h"
#include "cmd_proto.h"
#include "config.h"
#include "daqconfig.h"
#include "ring.h"
#include "sd_writer.h"
#include "usb_link.h"
#if ORBITAL_MOTOR
#include "motor.h"
#endif

namespace cmd {

// Reply formats (docs/USB_PROTOCOL.md, "PC commands"). kReplyHead starts every reply; the op's tail ends it.
constexpr char kReplyHead[] = R"json({"type":"reply","id":%lu,"op":"%s","status":"%s")json";
constexpr char kErrorTail[] = R"json(,"error":"%s","detail":"%s")json";
constexpr char kArgTail[] = R"json(,"arg":"%s")json";
constexpr char kEnd[] = "}";
constexpr char kSessionsHead[] = R"json(,"current":%s,"start":%lu,"sessions":[)json";
constexpr char kSessionEntry[] = R"json({"name":"%s","files":%lu,"bytes":%llu,"current":%s})json";
constexpr char kSessionsTail[] = R"json(],"total":%lu,"more":%s})json";
constexpr char kFilesHead[] = R"json(,"session":"%s","current":%s,"start":%lu,"files":[)json";
constexpr char kFileEntry[] = R"json({"name":"%s","bytes":%llu})json";
constexpr char kFilesTail[] = R"json(],"total":%lu,"more":%s})json";
constexpr char kDataHead[] = R"json(,"offset":%llu,"len":%lu,"crc":"%08lx","data":")json";
constexpr char kDataTail[] = R"json("})json";
constexpr char kDoneTail[] = R"json(,"offset":%llu,"len":%llu,"size":%llu,"eof":%s,"file_crc":%s)json";
constexpr char kDoneStats[] =
    R"json(,"stats":{"us":%lu,"lines":%lu,"chunk":%lu,"budget_us":%lu,"sd_us":%lu,"sd_max_us":%lu,"enc_us":%lu,)json"
    R"json("usb_wait_us":%lu,"usb_waits":%lu,"pause_us":%lu,"pauses":%lu,"passes":%lu,"budget_ends":%lu,)json"
    R"json("ring_max":%lu}})json";
constexpr char kCrcTail[] = R"json(,"session":"%s","file":"%s","size":%llu,"crc":"%08lx"})json";
constexpr char kCancelTail[] = R"json(,"cancelled":%lu})json";
constexpr char kConfigHead[] = R"json(,"written":%s,"bytes":%lu,"used_at_next_boot":%s,"source":"%s","reason":)json";
constexpr char kConfigProblems[] = R"json(,"problem_count":%u,"problems":[)json";
constexpr char kConfigTail[] = R"json(],"bus_load_pct":[%u.%u,%u.%u,%u.%u],"old_file":%s,"applies":"at the next power-up"})json";

namespace {

constexpr uint32_t kRxPerPass = 512;                          // request bytes read per loop pass
constexpr uint64_t kSliceUs = 1500;                           // job steps per pass stop after this (0.4.0 slice)
constexpr uint64_t kStallUs = 5000000;                        // a reply nobody reads for this long drops the job
constexpr uint32_t kRingCalmBytes = cfg::kRingBytes / 16;     // a read may use its whole budget only below this (16 kB)
constexpr uint32_t kPauseHighBytes = cfg::kRingBytes / 4;     // job steps pause above this ring fill (64 kB)
constexpr uint32_t kPauseLowBytes = cfg::kRingBytes / 8;      // and resume below this (32 kB)
constexpr uint32_t kDirEntriesPerStep = 16;
constexpr uint32_t kSessionsPerPage = 16;
constexpr uint32_t kFilesPerPage = 48;
constexpr uint32_t kCrcStep = 4096;
constexpr uint32_t kDataBytes = kCrcStep > cmdp::kChunkMax ? kCrcStep : cmdp::kChunkMax;
constexpr uint32_t kHistoryMax = 9999;
constexpr const char *kConfigPath = "/DAQCONFIG.TXT";
constexpr const char *kTempPath = "/DAQCONFIG.TMP";
constexpr const char *kHistoryDir = "/CFGHIST";

enum class Job : uint8_t { kNone, kSessions, kFiles, kRead, kCrc };

// One outgoing reply. `main` carries job replies and put_config; `quick` the short immediate ones (errors
// and the cancel acknowledgement), so a list being built in `main` is never overwritten.
struct Out {
  char *buf;
  uint32_t cap;
  int len;
  bool pending;
  uint64_t since;
};

DMAMEM char s_rx[cmdp::kMaxLine + 2];
DMAMEM char s_mainBuf[6144];   // the longest data line (a 4096-byte chunk) is about 5.6 kB
DMAMEM char s_quickBuf[640];
DMAMEM uint8_t s_cfg[cmdp::kMaxConfigBytes];
DMAMEM uint8_t s_data[kDataBytes] __attribute__((aligned(32)));
Out s_main = {s_mainBuf, sizeof(s_mainBuf), 0, false, 0};
Out s_quick = {s_quickBuf, sizeof(s_quickBuf), 0, false, 0};
#if ORBITAL_MOTOR
// Motor build: replies to motor requests have their own buffer, so a motor request (STOP above all) is read
// and acted on even while a download's data line waits for USB room in s_main.
DMAMEM char s_motorBuf[1536];
Out s_motor = {s_motorBuf, sizeof(s_motorBuf), 0, false, 0};
cmdp::MotorRequest s_mreq;
#endif

uint32_t s_rxLen = 0;
bool s_rxDiscard = false;
bool s_started = false;
bool s_enabled = false;
bool s_paused = false;
cmdp::SelfTestResult s_self = {0, 0, nullptr};
cmdp::Request s_req;
dcfg::Result s_verdict;   // put_config: the parser's verdict on the uploaded file (about 1 kB)

Job s_job = Job::kNone;
uint32_t s_jobId = 0;
uint32_t s_jobGen = 0;
FsFile s_file;
FsFile s_dir;
char s_session[16];
char s_fileName[12];
uint64_t s_pos = 0;
uint64_t s_left = 0;
uint64_t s_size = 0;
uint64_t s_burst = 0;
uint32_t s_crc = 0;
uint32_t s_index = 0;
uint32_t s_listed = 0;
uint32_t s_start = 0;
// Whole-file CRC-32 of a file read from offset 0 without gaps, possibly over several read requests.
char s_runName[80] = {0};
uint64_t s_runOffset = 0;
uint32_t s_runCrc = 0;
// The running read's knobs (orbital-cmd/2; defaults when the request leaves them out) and its timing.
uint32_t s_chunk = cmdp::kChunk;
uint32_t s_budgetUs = cmdp::kBudgetUs;
struct ReadStats {
  uint64_t start;        // request accepted
  uint32_t lines;        // data lines built
  uint32_t sdUs;         // time in s_file.read()
  uint32_t sdMaxUs;      // the longest single read
  uint32_t encUs;        // CRC-32s, JSON, base64, and the line CRC plus copy into USB when written
  uint32_t usbWaitUs;    // time a built data line waited for USB room (or for a waiting telemetry line)
  uint32_t usbWaits;     // data lines that could not be written at once
  uint32_t pauseUs;      // time the job paused for the ring buffer
  uint32_t pauses;
  uint32_t passes;       // loop passes that ran at least one step of this read
  uint32_t budgetEnds;   // passes whose steps stopped at the time limit (not at USB backpressure)
  uint32_t ringMax;      // the fullest ring seen before a step (bytes)
};
ReadStats s_st = {};
uint64_t s_pauseSince = 0;

uint32_t s_ok = 0;
uint32_t s_rejected = 0;
uint64_t s_bytes = 0;
uint32_t s_pauses = 0;
uint32_t s_aborted = 0;

int put(Out &o, int len, const char *fmt, ...) __attribute__((format(printf, 3, 4)));
int put(Out &o, int len, const char *fmt, ...) {
  if (len < 0 || static_cast<uint32_t>(len) >= o.cap) return -1;
  va_list ap;
  va_start(ap, fmt);
  const int n = vsnprintf(o.buf + len, o.cap - static_cast<uint32_t>(len), fmt, ap);
  va_end(ap);
  if (n < 0 || static_cast<uint32_t>(len + n) >= o.cap) return -1;
  return len + n;
}

// A JSON string with quotes and backslashes escaped and control characters as spaces.
int putString(Out &o, int len, const char *text) {
  len = put(o, len, "%s", "\"");
  for (const char *s = text; *s && len > 0; ++s) {
    if (*s == '"' || *s == '\\') len = put(o, len, "\\%c", *s);
    else len = put(o, len, "%c", static_cast<unsigned char>(*s) < 0x20 ? ' ' : *s);
  }
  return put(o, len, "%s", "\"");
}

const char *opName(uint8_t op) { return op < cmdp::kOpCount ? cmdp::kOpNames[op] : "?"; }

bool tryFlush(Out &o) {
  if (!o.pending) return true;
  const uint64_t a = clk::nowUs();
  if (!usb::sendReply(o.buf, o.len, o.cap)) return false;
  o.pending = false;
  if (&o == &s_main && s_job == Job::kRead) {   // a data line of the running read
    s_st.usbWaitUs += static_cast<uint32_t>(a - o.since);
    s_st.encUs += static_cast<uint32_t>(clk::nowUs() - a);
  }
  return true;
}

void endJob() {
  if (s_file.isOpen()) s_file.close();
  if (s_dir.isOpen()) s_dir.close();
  s_job = Job::kNone;
  s_jobId = 0;
}

void queue(Out &o, int len) {
  if (len < 0) return;   // cannot happen: every reply fits its buffer (the contract test checks the worst cases)
  o.len = len;
  o.pending = true;
  o.since = clk::nowUs();
  if (!tryFlush(o) && &o == &s_main && s_job == Job::kRead) s_st.usbWaits++;
}

void replyError(Out &o, uint32_t id, uint8_t op, uint8_t err, const char *badArg, const char *detail) {
  int len = put(o, 0, kReplyHead, static_cast<unsigned long>(id), opName(op), "error");
  len = put(o, len, kErrorTail, cmdp::kErrorNames[err], detail ? detail : cmdp::kErrorText[err]);
  if (badArg && badArg[0]) len = put(o, len, kArgTail, badArg);
  len = put(o, len, "%s", kEnd);
  queue(o, len);
  s_rejected++;
}

// Job error: the job's own reply buffer (free while a job step runs), then the job ends.
void jobError(uint8_t err, const char *detail) {
  replyError(s_main, s_jobId, s_job == Job::kSessions ? cmdp::kOpSessions
                              : s_job == Job::kFiles  ? cmdp::kOpFiles
                              : s_job == Job::kRead   ? cmdp::kOpRead
                                                      : cmdp::kOpCrc,
             err, "", detail);
  endJob();
}

bool ringPaused(uint32_t used) {
  if (!s_paused && used > kPauseHighBytes) {
    s_paused = true;
    s_pauses++;
    if (s_job == Job::kRead) {
      s_st.pauses++;
      s_pauseSince = clk::nowUs();
    }
  } else if (s_paused && used < kPauseLowBytes) {
    s_paused = false;
    if (s_job == Job::kRead && s_pauseSince) s_st.pauseUs += static_cast<uint32_t>(clk::nowUs() - s_pauseSince);
    s_pauseSince = 0;
  }
  return s_paused;
}

// Job time per loop pass (firmware 0.4.1). A read may run up to its budget (default 3 ms, at most 10 ms) while
// the ring buffer holds less than kRingCalmBytes; as soon as it holds more, every job is back to the 0.4.0
// slice of 1.5 ms (or the budget, if smaller); past a quarter full the job pauses (ringPaused). The limit is
// worked out again before every step, so it shrinks within one step (one data line) of the ring filling.
uint64_t sliceLimitUs(uint32_t used) {
  const uint64_t budget = s_job == Job::kRead ? s_budgetUs : kSliceUs;
  if (used <= kRingCalmBytes) return budget;
  return budget < kSliceUs ? budget : kSliceUs;
}

// ---------------------------------------------------------------------------
// sessions: every S#####_xxxxxxxx folder in /ODL, with its SEG####.odl count and bytes (16 per reply).

void startSessions(uint32_t id, uint32_t start) {
  const char *current = sdw::currentSessionName();
  char cur[24];
  if (current[0]) snprintf(cur, sizeof(cur), "\"%s\"", current);
  else snprintf(cur, sizeof(cur), "null");
  s_main.len = put(s_main, put(s_main, 0, kReplyHead, static_cast<unsigned long>(id), "sessions", "ok"), kSessionsHead,
                   cur, static_cast<unsigned long>(start));
  s_job = Job::kSessions;
  s_jobId = id;
  s_index = 0;
  s_listed = 0;
  s_start = start;
  if (!s_dir.open(&sdw::volume(), "/ODL", O_RDONLY) || !s_dir.isDir()) {
    if (s_dir.isOpen()) s_dir.close();   // no /ODL yet: an empty list
  }
}

void finishList(const char *tailFmt) {
  int len = put(s_main, s_main.len, tailFmt, static_cast<unsigned long>(s_index),
                s_index > s_start + s_listed ? "true" : "false");
  endJob();
  queue(s_main, len);
  s_ok++;
}

void stepSessions() {
  if (!s_dir.isOpen()) {
    finishList(kSessionsTail);
    return;
  }
  for (uint32_t k = 0; k < kDirEntriesPerStep; ++k) {
    FsFile e;
    if (!e.openNext(&s_dir, O_RDONLY)) {
      finishList(kSessionsTail);
      return;
    }
    char name[24];
    const size_t n = e.getName(name, sizeof(name));
    if (e.isDir() && cmdp::validSession(name, static_cast<uint32_t>(n))) {
      if (s_index >= s_start && s_listed < kSessionsPerPage) {
        uint32_t files = 0;
        uint64_t bytes = 0;
        FsFile f;
        while (f.openNext(&e, O_RDONLY)) {
          char fn[24];
          const size_t m = f.getName(fn, sizeof(fn));
          if (!f.isDir() && cmdp::validSegment(fn, static_cast<uint32_t>(m))) {
            files++;
            bytes += f.fileSize();
          }
          f.close();
        }
        const bool current = strcmp(name, sdw::currentSessionName()) == 0;
        int len = s_listed ? put(s_main, s_main.len, "%s", ",") : s_main.len;
        s_main.len = put(s_main, len, kSessionEntry, name, static_cast<unsigned long>(files),
                         static_cast<unsigned long long>(bytes), current ? "true" : "false");
        s_listed++;
      }
      s_index++;
    }
    e.close();
  }
}

// ---------------------------------------------------------------------------
// files: the SEG####.odl files of one session with their sizes (48 per reply).

void startFiles(uint32_t id, const char *session, uint32_t start) {
  char path[80];
  snprintf(path, sizeof(path), "/ODL/%s", session);
  if (!s_dir.open(&sdw::volume(), path, O_RDONLY) || !s_dir.isDir()) {
    if (s_dir.isOpen()) s_dir.close();
    replyError(s_quick, id, cmdp::kOpFiles, cmdp::kErrNotFound, "", nullptr);
    return;
  }
  const bool current = strcmp(session, sdw::currentSessionName()) == 0;
  s_main.len = put(s_main, put(s_main, 0, kReplyHead, static_cast<unsigned long>(id), "files", "ok"), kFilesHead,
                   session, current ? "true" : "false", static_cast<unsigned long>(start));
  s_job = Job::kFiles;
  s_jobId = id;
  s_index = 0;
  s_listed = 0;
  s_start = start;
}

void stepFiles() {
  for (uint32_t k = 0; k < kDirEntriesPerStep; ++k) {
    FsFile f;
    if (!f.openNext(&s_dir, O_RDONLY)) {
      finishList(kFilesTail);
      return;
    }
    char name[24];
    const size_t n = f.getName(name, sizeof(name));
    if (!f.isDir() && cmdp::validSegment(name, static_cast<uint32_t>(n))) {
      if (s_index >= s_start && s_listed < kFilesPerPage) {
        int len = s_listed ? put(s_main, s_main.len, "%s", ",") : s_main.len;
        s_main.len = put(s_main, len, kFileEntry, name, static_cast<unsigned long long>(f.fileSize()));
        s_listed++;
      }
      s_index++;
    }
    f.close();
  }
}

// ---------------------------------------------------------------------------
// read and crc: one session file, read only. The session being written is refused.

bool openSessionFile(uint32_t id, uint8_t op, const char *session, const char *file) {
  if (strcmp(session, sdw::currentSessionName()) == 0) {
    replyError(s_quick, id, op, cmdp::kErrCurrentSession, "", nullptr);
    return false;
  }
  char path[80];
  snprintf(path, sizeof(path), "/ODL/%s/%s", session, file);
  if (!s_file.open(&sdw::volume(), path, O_RDONLY) || s_file.isDir()) {
    if (s_file.isOpen()) s_file.close();
    replyError(s_quick, id, op, cmdp::kErrNotFound, "", nullptr);
    return false;
  }
  memcpy(s_session, session, sizeof(s_session));
  memcpy(s_fileName, file, sizeof(s_fileName));
  s_size = s_file.fileSize();
  return true;
}

void startRead(const cmdp::Request &r) {
  if (!openSessionFile(r.id, cmdp::kOpRead, r.session, r.file)) return;
  if (r.offset > s_size) {
    s_file.close();
    replyError(s_quick, r.id, cmdp::kOpRead, cmdp::kErrBadArg, "offset", "offset is past the end of the file");
    return;
  }
  if (!s_file.seekSet(r.offset)) {
    s_file.close();
    replyError(s_quick, r.id, cmdp::kOpRead, cmdp::kErrReadFailed, "", nullptr);
    return;
  }
  char name[80];
  snprintf(name, sizeof(name), "%s/%s", r.session, r.file);
  if (strcmp(name, s_runName) != 0) {   // a new file: its whole-file CRC can only be built from offset 0
    memcpy(s_runName, name, sizeof(s_runName));
    s_runOffset = 0;
    s_runCrc = 0;
  }
  s_pos = r.offset;
  s_left = s_size - r.offset < r.length ? s_size - r.offset : r.length;
  s_burst = 0;
  s_chunk = r.chunk ? r.chunk : cmdp::kChunk;          // the parser held both inside their limits
  s_budgetUs = r.budget ? r.budget : cmdp::kBudgetUs;
  s_st = ReadStats{};
  s_st.start = clk::nowUs();
  s_pauseSince = 0;
  s_job = Job::kRead;
  s_jobId = r.id;
}

void stepRead() {
  if (s_left == 0) {
    const bool eof = s_pos == s_size;
    char fileCrc[16];
    if (eof && s_runOffset == s_size) snprintf(fileCrc, sizeof(fileCrc), "\"%08lx\"", static_cast<unsigned long>(s_runCrc));
    else snprintf(fileCrc, sizeof(fileCrc), "null");
    int len = put(s_main, 0, kReplyHead, static_cast<unsigned long>(s_jobId), "read", "done");
    len = put(s_main, len, kDoneTail, static_cast<unsigned long long>(s_pos), static_cast<unsigned long long>(s_burst),
              static_cast<unsigned long long>(s_size), eof ? "true" : "false", fileCrc);
    const ReadStats &t = s_st;
    len = put(s_main, len, kDoneStats, static_cast<unsigned long>(clk::nowUs() - t.start),
              static_cast<unsigned long>(t.lines), static_cast<unsigned long>(s_chunk),
              static_cast<unsigned long>(s_budgetUs), static_cast<unsigned long>(t.sdUs),
              static_cast<unsigned long>(t.sdMaxUs), static_cast<unsigned long>(t.encUs),
              static_cast<unsigned long>(t.usbWaitUs), static_cast<unsigned long>(t.usbWaits),
              static_cast<unsigned long>(t.pauseUs), static_cast<unsigned long>(t.pauses),
              static_cast<unsigned long>(t.passes), static_cast<unsigned long>(t.budgetEnds),
              static_cast<unsigned long>(t.ringMax));
    endJob();
    queue(s_main, len);
    s_ok++;
    return;
  }
  const uint32_t n = s_left < s_chunk ? static_cast<uint32_t>(s_left) : s_chunk;
  const uint64_t t0 = clk::nowUs();
  // A whole-sector read at a sector boundary goes straight into s_data as one multi-sector read; SdFat's
  // FIFO-mode SDIO keeps the card's multiple-block read open from one call to the next (SdioTeensy.cpp).
  if (s_file.read(s_data, n) != static_cast<int>(n)) {
    jobError(cmdp::kErrReadFailed, nullptr);
    return;
  }
  const uint64_t t1 = clk::nowUs();
  const uint32_t sd = static_cast<uint32_t>(t1 - t0);
  s_st.sdUs += sd;
  if (sd > s_st.sdMaxUs) s_st.sdMaxUs = sd;
  const uint32_t crc = cmdp::crc32Update(0, s_data, n);
  if (s_pos == s_runOffset) {
    s_runCrc = cmdp::crc32Update(s_runCrc, s_data, n);
    s_runOffset += n;
  }
  int len = put(s_main, 0, kReplyHead, static_cast<unsigned long>(s_jobId), "read", "data");
  len = put(s_main, len, kDataHead, static_cast<unsigned long long>(s_pos), static_cast<unsigned long>(n),
            static_cast<unsigned long>(crc));
  if (len < 0 || static_cast<uint32_t>(len) + 4 * ((n + 2) / 3) + 16 > s_main.cap) {   // cannot happen (<= 4 kB)
    jobError(cmdp::kErrReadFailed, "the data line did not fit the reply buffer");
    return;
  }
  len += static_cast<int>(cmdp::base64Encode(s_data, n, s_main.buf + len));
  len = put(s_main, len, "%s", kDataTail);
  s_st.encUs += static_cast<uint32_t>(clk::nowUs() - t1);
  s_st.lines++;
  queue(s_main, len);
  s_pos += n;
  s_left -= n;
  s_burst += n;
  s_bytes += n;
}

void startCrc(const cmdp::Request &r) {
  if (!openSessionFile(r.id, cmdp::kOpCrc, r.session, r.file)) return;
  s_pos = 0;
  s_crc = 0;
  s_job = Job::kCrc;
  s_jobId = r.id;
}

void stepCrc() {
  if (s_pos >= s_size) {
    int len = put(s_main, 0, kReplyHead, static_cast<unsigned long>(s_jobId), "crc", "ok");
    len = put(s_main, len, kCrcTail, s_session, s_fileName, static_cast<unsigned long long>(s_size),
              static_cast<unsigned long>(s_crc));
    endJob();
    queue(s_main, len);
    s_ok++;
    return;
  }
  const uint32_t n = s_size - s_pos < kCrcStep ? static_cast<uint32_t>(s_size - s_pos) : kCrcStep;
  if (s_file.read(s_data, n) != static_cast<int>(n)) {
    jobError(cmdp::kErrReadFailed, nullptr);
    return;
  }
  s_crc = cmdp::crc32Update(s_crc, s_data, n);
  s_pos += n;
}

// ---------------------------------------------------------------------------
// put_config: check the uploaded DAQCONFIG.TXT with the logger's own parser; write it only if that parser
// would use it. The old file is never overwritten in place:
//   1. write /DAQCONFIG.TMP (this firmware's own temporary file, replaced on every upload), sync, read back;
//   2. move the old /DAQCONFIG.TXT to /CFGHIST/DAQCONFIG_####.TXT (kept, never deleted);
//   3. rename /DAQCONFIG.TMP to /DAQCONFIG.TXT.
// A power cut in step 1 leaves the old file untouched; between 2 and 3 there is briefly no DAQCONFIG.TXT
// (the next boot uses the built-in layout and says "no DAQCONFIG.TXT"), the old file is in /CFGHIST and the
// new one complete in /DAQCONFIG.TMP. A half-written DAQCONFIG.TXT cannot happen.

uint32_t nextHistoryNumber() {
  FsFile dir;
  uint32_t highest = 0;
  if (!dir.open(&sdw::volume(), kHistoryDir, O_RDONLY)) return 1;
  FsFile e;
  while (e.openNext(&dir, O_RDONLY)) {
    char name[32];
    const size_t n = e.getName(name, sizeof(name));
    // DAQCONFIG_####.TXT
    if (n == 18 && memcmp(name, "DAQCONFIG_", 10) == 0 && memcmp(name + 14, ".TXT", 4) == 0) {
      uint32_t v = 0;
      bool digits = true;
      for (int i = 10; i < 14; ++i) {
        digits = digits && name[i] >= '0' && name[i] <= '9';
        v = v * 10 + static_cast<uint32_t>(name[i] - '0');
      }
      if (digits && v > highest) highest = v;
    }
    e.close();
  }
  dir.close();
  return highest + 1;
}

// Returns nullptr when the new file is in place, else the step that failed. oldName gets the /CFGHIST name
// once the old file has been moved there.
const char *writeConfig(uint32_t size, char *oldName, size_t oldCap) {
  SdFs &v = sdw::volume();
  FsFile f;
  if (!f.open(&v, kTempPath, O_RDWR | O_CREAT | O_TRUNC)) return "creating /DAQCONFIG.TMP";
  const bool written = f.write(s_cfg, size) == size && f.sync();
  f.close();
  if (!written) return "writing /DAQCONFIG.TMP";
  if (!f.open(&v, kTempPath, O_RDONLY)) return "reopening /DAQCONFIG.TMP";
  const bool same = f.fileSize() == size && f.read(s_data, size) == static_cast<int>(size) && memcmp(s_data, s_cfg, size) == 0;
  f.close();
  if (!same) return "reading /DAQCONFIG.TMP back (it differs from the upload)";
  if (v.exists(kConfigPath)) {
    if (!v.exists(kHistoryDir) && !v.mkdir(kHistoryDir)) return "creating /CFGHIST for the old file";
    const uint32_t next = nextHistoryNumber();
    if (next > kHistoryMax) return "keeping the old file: /CFGHIST already holds 9999 old files";
    snprintf(oldName, oldCap, "%s/DAQCONFIG_%04lu.TXT", kHistoryDir, static_cast<unsigned long>(next));
    if (!v.rename(kConfigPath, oldName)) {
      oldName[0] = 0;
      return "moving the old /DAQCONFIG.TXT to /CFGHIST (it is unchanged)";
    }
  }
  if (!v.rename(kTempPath, kConfigPath)) return "renaming /DAQCONFIG.TMP to /DAQCONFIG.TXT";
  return nullptr;
}

void putConfig(const cmdp::Request &r) {
  const bool selftestOk = dcfg::g_selftest.failed == 0;
  dcfg::evaluate(dcfg::kPresent, reinterpret_cast<const char *>(s_cfg), r.size, dcfg::thisBuild(), selftestOk, s_verdict);
  const bool accept = s_verdict.problemCount == 0 && selftestOk;
  char oldName[40] = {0};
  bool written = false;
  if (accept) {
    const char *failed = writeConfig(r.size, oldName, sizeof(oldName));
    if (failed) {
      char detail[200];
      snprintf(detail, sizeof(detail), "writing DAQCONFIG.TXT failed while %s%s%s", failed,
               oldName[0] ? "; the old file is now " : "", oldName);
      replyError(s_main, r.id, cmdp::kOpPutConfig, cmdp::kErrWriteFailed, "", detail);
      return;
    }
    written = true;
  }
  const dcfg::Result &c = s_verdict;
  int len = put(s_main, 0, kReplyHead, static_cast<unsigned long>(r.id), "put_config", accept ? "ok" : "refused");
  len = put(s_main, len, kConfigHead, written ? "true" : "false", static_cast<unsigned long>(r.size),
            written && c.fromFile ? "true" : "false", c.fromFile ? "file" : "default");
  len = putString(s_main, len, c.fromFile ? "" : dcfg::reasonText(c.reason));
  len = put(s_main, len, kConfigProblems, static_cast<unsigned>(c.problemCount));
  for (uint8_t i = 0; i < c.problemStored; ++i) {
    char line[dcfg::kProblemTextMax + 16];
    if (c.problems[i].line) snprintf(line, sizeof(line), "line %u: %s", static_cast<unsigned>(c.problems[i].line), c.problems[i].text);
    else snprintf(line, sizeof(line), "%s", c.problems[i].text);
    if (i) len = put(s_main, len, "%s", ",");
    len = putString(s_main, len, line);
  }
  char old[48];
  if (oldName[0]) snprintf(old, sizeof(old), "\"%s\"", oldName);
  else snprintf(old, sizeof(old), "null");
  len = put(s_main, len, kConfigTail, c.loadTenths[0] / 10U, c.loadTenths[0] % 10U, c.loadTenths[1] / 10U,
            c.loadTenths[1] % 10U, c.loadTenths[2] / 10U, c.loadTenths[2] % 10U, old);
  queue(s_main, len);
  if (accept) s_ok++;
  else s_rejected++;
}

// ---------------------------------------------------------------------------

void handleLine(const char *line, uint32_t len) {
  const uint8_t err = cmdp::parse(line, len, s_req, s_cfg);
  const cmdp::Request &r = s_req;
#if ORBITAL_MOTOR
  // Not a card op: try the motor ops (cmd_proto.h parseMotor). Motor requests are never "busy": they run at
  // once, whatever job is running, and answer in their own buffer.
  if (err == cmdp::kErrUnknownOp) {
    const uint8_t merr = cmdp::parseMotor(line, len, s_mreq);
    if (merr != cmdp::kErrUnknownOp) {
      if (merr != cmdp::kErrNone) {
        queue(s_motor, motor::replyError(s_mreq.id, s_mreq.op < cmdp::kMOpCount ? cmdp::kMotorOpNames[s_mreq.op] : "?",
                                         cmdp::kErrorNames[merr], cmdp::kErrorText[merr], s_mreq.badArg, s_motor.buf,
                                         s_motor.cap));
        s_rejected++;
      } else if (!s_enabled) {
        queue(s_motor, motor::replyError(s_mreq.id, cmdp::kMotorOpNames[s_mreq.op], cmdp::kErrorNames[cmdp::kErrDisabled],
                                         cmdp::kErrorText[cmdp::kErrDisabled], "", s_motor.buf, s_motor.cap));
        s_rejected++;
      } else {
        queue(s_motor, motor::handle(s_mreq, s_motor.buf, s_motor.cap));
        s_ok++;
      }
      return;
    }
  }
#endif
  if (err != cmdp::kErrNone) {
    replyError(s_quick, r.id, r.op, err, r.badArg, nullptr);
    return;
  }
  if (!s_enabled) {
    replyError(s_quick, r.id, r.op, cmdp::kErrDisabled, "", nullptr);
    return;
  }
  if (r.op == cmdp::kOpCancel) {
    const uint32_t was = s_jobId;
    if (s_job != Job::kNone) {
      endJob();
      if (s_main.pending) s_main.pending = false;   // the cancelled job's unsent line is dropped too
    }
    int out = put(s_quick, 0, kReplyHead, static_cast<unsigned long>(r.id), "cancel", "ok");
    out = put(s_quick, out, kCancelTail, static_cast<unsigned long>(was));
    queue(s_quick, out);
    s_ok++;
    return;
  }
#if ORBITAL_MOTOR
  if (s_job != Job::kNone || s_main.pending) {   // motor build: input is also read while s_main waits
#else
  if (s_job != Job::kNone) {
#endif
    replyError(s_quick, r.id, r.op, cmdp::kErrBusy, "", nullptr);
    return;
  }
  if (!sdw::cardOk()) {
    replyError(s_quick, r.id, r.op, cmdp::kErrNoCard, "", nullptr);
    return;
  }
  s_jobGen = sdw::mountGeneration();
  switch (r.op) {
    case cmdp::kOpSessions: startSessions(r.id, r.start); break;
    case cmdp::kOpFiles: startFiles(r.id, r.session, r.start); break;
    case cmdp::kOpRead: startRead(r); break;
    case cmdp::kOpCrc: startCrc(r); break;
    default: putConfig(r); break;   // kOpPutConfig
  }
}

// Host bytes are read here and nowhere else in the firmware: at most kRxPerPass bytes per pass, stopping
// after one complete line so its reply goes out before the next request is looked at. A line longer than
// cmdp::kMaxLine is dropped up to its newline and answered too_long. Empty lines are ignored (a PC may send
// one to clear a half-sent request).
void readInput() {
  for (uint32_t i = 0; i < kRxPerPass && Serial.available() > 0; ++i) {
    const int c = Serial.read();
    if (c < 0) return;
    if (c == '\n') {
      const bool discarded = s_rxDiscard;
      const uint32_t n = s_rxLen;
      s_rxDiscard = false;
      s_rxLen = 0;
      if (discarded) {
        replyError(s_quick, 0, cmdp::kOpCount, cmdp::kErrTooLong, "", nullptr);
        return;
      }
      if (n == 0 || (n == 1 && s_rx[0] == '\r')) continue;
      handleLine(s_rx, n);
      return;
    }
    if (s_rxDiscard) continue;
    if (s_rxLen >= cmdp::kMaxLine + 1) {   // room for the longest request and one '\r'
      s_rxDiscard = true;
      continue;
    }
    s_rx[s_rxLen++] = static_cast<char>(c);
  }
}

}  // namespace

void begin() {
  s_self = cmdp::selfTest();
  s_enabled = s_self.failed == 0;
  s_started = true;
}

void service() {
  if (!s_started) return;
  // A reply nobody reads for kStallUs is dropped together with its job (the PC went away mid-command).
  const uint64_t t0 = clk::nowUs();
#if ORBITAL_MOTOR
  Out *const outs[3] = {&s_motor, &s_quick, &s_main};
#else
  Out *const outs[2] = {&s_quick, &s_main};
#endif
  for (Out *o : outs) {
    if (o->pending && !tryFlush(*o) && t0 - o->since > kStallUs) {
      o->pending = false;
      if (o == &s_main && s_job != Job::kNone) {
        endJob();
        s_aborted++;
      }
    }
  }
#if ORBITAL_MOTOR
  // Motor build: requests are read whenever the motor and quick replies are out, even while a job's line
  // waits in s_main, so a STOP is acted on mid-download (a card request meanwhile is answered busy).
  if (!s_motor.pending && !s_quick.pending) readInput();
  if (s_quick.pending || s_main.pending) return;
  if (s_job != Job::kNone && s_jobGen != sdw::mountGeneration()) {
    jobError(cmdp::kErrReadFailed, "the logger restarted the microSD card during the command");
    return;
  }
#else
  if (s_quick.pending || s_main.pending) return;   // one reply at a time; requests wait in the USB buffer
  if (s_job != Job::kNone && s_jobGen != sdw::mountGeneration()) {
    jobError(cmdp::kErrReadFailed, "the logger restarted the microSD card during the command");
    return;
  }
  readInput();
#endif
  bool stepped = false;
  while (s_job != Job::kNone && !s_main.pending && !s_quick.pending) {
    const uint32_t used = ring::used();
    if (ringPaused(used)) break;
    if (clk::nowUs() - t0 >= sliceLimitUs(used)) {
      if (s_job == Job::kRead && stepped) s_st.budgetEnds++;
      break;
    }
    if (s_job == Job::kRead) {
      if (!stepped) s_st.passes++;
      if (used > s_st.ringMax) s_st.ringMax = used;
    }
    stepped = true;
    switch (s_job) {
      case Job::kSessions: stepSessions(); break;
      case Job::kFiles: stepFiles(); break;
      case Job::kRead: stepRead(); break;
      case Job::kCrc: stepCrc(); break;
      default: break;
    }
  }
}

bool enabled() { return s_enabled; }
const cmdp::SelfTestResult &selftest() { return s_self; }
uint32_t okCount() { return s_ok; }
uint32_t rejectedCount() { return s_rejected; }
uint64_t bytesSent() { return s_bytes; }
uint32_t pauses() { return s_pauses; }
uint32_t aborted() { return s_aborted; }

}  // namespace cmd

#if ORBITAL_MOTOR
// The motor package (motor.h, motor_core.h) is compiled here, in the motor build only. It is not a .cpp file of its
// own so that the default build links exactly the same objects and stays bit-identical (motor_impl.h).
#include "motor_core_impl.h"
#include "motor_impl.h"
#endif
