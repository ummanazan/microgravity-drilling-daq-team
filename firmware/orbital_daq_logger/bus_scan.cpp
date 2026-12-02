// bus_scan.cpp: boot-time I2C scan (bus_scan.h).
#include <Arduino.h>
#include <string.h>

#include "bus_scan.h"
#include "i2c_engine.h"

namespace scan {

Result g_found;

namespace {
constexpr uint8_t kImuWhoAmIReg = 0x0F;     // ISM330DHCX DS13012 9.11 WHO_AM_I
constexpr uint8_t kNauRevisionReg = 0x1F;   // NAU7802 11.15.3 REVISION_ID (low four bits)
constexpr uint8_t kNauPuCtrl = 0x00;        // NAU7802 11.1 PU_CTRL
constexpr uint8_t kPuRr = 0x01, kPuPud = 0x02, kPuPua = 0x04, kPuPur = 0x08;
}  // namespace

bool readNauRevision(uint8_t bus, uint8_t addr, uint8_t &rev) {
  rev = 0;
  i2c::writeReg(bus, addr, kNauPuCtrl, kPuRr);
  delay(1);
  i2c::writeReg(bus, addr, kNauPuCtrl, kPuPud);
  uint8_t pu = 0;
  for (int i = 0; i < 100; ++i) {
    delay(1);
    if (i2c::readRegs(bus, addr, kNauPuCtrl, &pu, 1) && (pu & kPuPur)) break;
  }
  bool ok = i2c::readRegs(bus, addr, kNauRevisionReg, &rev, 1);
  if (ok && (rev & 0x0F) == 0x0F) return true;
  i2c::writeReg(bus, addr, kNauPuCtrl, kPuPud | kPuPua);
  delay(600);
  return i2c::readRegs(bus, addr, kNauRevisionReg, &rev, 1);
}

void run(Result &out) {
  memset(&out, 0, sizeof(out));
  out.ran = true;
  for (uint8_t bus = 0; bus < i2c::kBusCount; ++bus) {
    uint8_t faults = 0;
    for (uint8_t addr = 0x08; addr <= 0x77; ++addr) {
      // A plain "no acknowledge" is not a bus error; a timeout or a stuck line is.
      const uint16_t errorsBefore = i2c::errors(bus);
      const bool ack = i2c::probe(bus, addr);
      if (i2c::errors(bus) != errorsBefore) {
        if (++faults >= kMaxBusFaults) {
          out.stopped[bus] = true;
          break;
        }
        continue;
      }
      if (!ack) continue;
      uint8_t id = 0;
      bool idOk = false;
      if (addr == 0x6A || addr == 0x6B) idOk = i2c::readRegs(bus, addr, kImuWhoAmIReg, &id, 1);
      if (addr == 0x2A) idOk = readNauRevision(bus, addr, id);
      out.total++;
      if (out.count < kMaxEntries) {
        dcfg::ScanEntry &e = out.entries[out.count++];
        e.bus = bus;
        e.address = addr;
        e.kind = dcfg::classify(addr, idOk, id);
        e.id = idOk ? id : 0;
      }
    }
  }
}

}  // namespace scan
