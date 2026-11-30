// pins.h: PROVISIONAL pin map for the Teensy 4.1 orbital DAQ logger (no-solder polling build).
//
// PROVISIONAL: not physically verified. Every sensor connects with a STEMMA QT / Qwiic cable
// (3.3 V, GND, SDA, SCL only), so no interrupt or data-ready pin is wired: the firmware polls each
// sensor's status register instead (config.h, drivers.cpp). 3.3 V only: Teensy 4.1 pins are not
// 5 V tolerant. hardware/teensy41_bench_profile.json mirrors this table; keep both in step.
//
// I2C pins checked against the Teensy core 1.62.0 (libraries/Wire/WireIMXRT.cpp, i2c1/i2c3/i2c4
// hardware tables): Wire = LPI2C1 on 18/19, Wire1 = LPI2C3 on 17/16, Wire2 = LPI2C4 on 25/24.
//
// | Function                 | Pin(s)      | Direction            | Devices (7-bit address)                       |
// |--------------------------|-------------|----------------------|-----------------------------------------------|
// | Wire SDA / SCL           | 18 / 19     | I2C (LPI2C1) 400 kHz | frame IMU ISM330DHCX 0x6A, ACS37800 0x60      |
// | Wire1 SDA / SCL          | 17 / 16     | I2C (LPI2C3) 400 kHz | drill IMU ISM330DHCX 0x6A, axial NAU7802 0x2A |
// | Wire2 SDA / SCL          | 25 / 24     | I2C (LPI2C4) 400 kHz | torque NAU7802 0x2A                           |
// | SPI0 MOSI / MISO / SCK   | 11 / 12 / 13| SPI (LPSPI4), mode 3 | ORBITAL_DRILL_IMU_SPI only (after soldering)  |
// | Drill IMU CS             | 10          | output (SPI build)   | idle high; untouched in the I2C build         |
// | RPM driver pulse         | 22          | input, pull-up only  | FlexPWM4_0_A capture (FreqMeasureMulti)       |
// | Hall sensor              | 2           | input, pull-up       | falling edge, 1 ms lockout                    |
// | MARK button              | 3           | input, pull-up       | to GND when pressed, 20 ms debounce           |
// | STOP button              | 4           | input, pull-up       | to GND; 2 s hold = clean close                |
// | Camera sync LED          | 5           | output               | coded pattern every 10 s, every edge logged   |
// | Status LED               | 6           | output               | heartbeat, SD fault, golden fail, closed      |
//
// Why two IMUs on different buses: the Adafruit ISM330DHCX board (product 4502) answers at 0x6A and
// changing that needs solder, so the two IMUs cannot share one bus yet.
//
// TODO (after soldering at the Makerspace, team rule of 2026-11-22): move the drill IMU to
// SPI (pins 10 to 13 above) and build with ORBITAL_DRILL_IMU_SPI=1 for 1666 Hz. That build still
// polls, so the INT1 pad does not need a wire. docs/WIRING_BENCH.md lists the SPI wiring.
//
// Not used and not touched: SDIO pins 42..47 (built-in microSD), Serial1 0/1, PSRAM pads.
// There are NO motor, step, direction or enable outputs; the only outputs are the two LEDs and,
// in the SPI build only, the drill IMU chip select.
#pragma once

#include <stdint.h>

namespace pins {

constexpr uint8_t kWireSda = 18;
constexpr uint8_t kWireScl = 19;
constexpr uint8_t kWire1Sda = 17;
constexpr uint8_t kWire1Scl = 16;
constexpr uint8_t kWire2Sda = 25;
constexpr uint8_t kWire2Scl = 24;

constexpr uint8_t kSpiMosi = 11;
constexpr uint8_t kSpiMiso = 12;
constexpr uint8_t kSpiSck = 13;
constexpr uint8_t kDrillCs = 10;

constexpr uint8_t kRpm = 22;          // FreqMeasureMulti table: FlexPWM4_0_A, IRQ_FLEXPWM4_0
constexpr uint8_t kHall = 2;
constexpr uint8_t kMarkButton = 3;
constexpr uint8_t kStopButton = 4;
constexpr uint8_t kSyncLed = 5;
constexpr uint8_t kStatusLed = 6;

// I2C addresses (7-bit). ISM330DHCX DS13012 section 5.1.1.1 and Table 10: 110101x, SDO/SA0 low gives
// 0x6A (Adafruit 4502 default), SDO/SA0 high gives 0x6B. Each IMU is probed at both, 0x6A first.
constexpr uint8_t kImuAddrDefault = 0x6A;
constexpr uint8_t kImuAddrAlt = 0x6B;
constexpr uint8_t kImuAddrs[2] = {kImuAddrDefault, kImuAddrAlt};   // probe order
constexpr uint8_t kNau7802Addr = 0x2A;      // fixed
constexpr uint8_t kAcsAddrFirst = 0x60;     // ACS37800 address range; SparkFun board default 0x60
constexpr uint8_t kAcsAddrLast = 0x6F;

}  // namespace pins
