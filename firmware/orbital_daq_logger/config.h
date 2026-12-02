// config.h: build variants, rates, register values, poll periods, priorities and sizes for the
// orbital DAQ logger.
//
// Build variants (pass with -D through build.flags.defs; tools/compile_teensy_logger.py does this):
//   default                    real sensors read by STATUS POLLING over I2C (no data-ready wires),
//                              drill IMU on Wire1 at 833 Hz, LIVE provenance
//   ORBITAL_SYNTH=1            every source generated in interrupt context, SYNTHETIC provenance,
//                              same ring, packer and SD path as the real build (unchanged since the
//                              real Teensy passed Stage A with it on 2026-11-22: drill 1666 Hz)
//   ORBITAL_STALL_TEST=1       SD writer stalls 250 ms every 10 s (combinable with ORBITAL_SYNTH)
//   ORBITAL_DRILL_IMU_SPI=1    drill IMU on SPI at 1666 Hz, still polled (needs the board soldered
//                              at the Makerspace; see pins.h)
//
// The old data-ready interrupt path (INT1 / DRDY wires) was removed on 2026-11-22: the delivered
// breakouts have those pins as bare holes and nothing can be soldered yet. It is in Git history.
//
// No motor, step, direction or enable outputs exist in the default build (ORBITAL_MOTOR=0); the motor build
// adds them (motor_config.h). Since 0.4.0 bytes from the host
// are read only by cmd_link.cpp, as requests from a short allowlist (cmd_proto.h; orbital-cmd/2 since 0.4.1).
#pragma once

#include <stdint.h>

#ifndef ORBITAL_SYNTH
#define ORBITAL_SYNTH 0
#endif
#ifndef ORBITAL_STALL_TEST
#define ORBITAL_STALL_TEST 0
#endif
#ifndef ORBITAL_DRILL_IMU_SPI
#define ORBITAL_DRILL_IMU_SPI 0
#endif
// ORBITAL_MOTOR=1: the motor package (feed stepper, drill driver, limits; motor_config.h, motor.h). The default
// build leaves it 0 and compiles no motor code at all.
#ifndef ORBITAL_MOTOR
#define ORBITAL_MOTOR 0
#endif

#define ORBITAL_STR2(x) #x
#define ORBITAL_STR(x) ORBITAL_STR2(x)

namespace cfg {

// ---------------------------------------------------------------------------
// Identity
constexpr const char *kFirmwareName = "orbital-daq-logger";
#if ORBITAL_MOTOR
constexpr const char *kFirmwareVersion = "0.5.0-motor";   // the motor build; the default build stays 0.4.1
#else
constexpr const char *kFirmwareVersion = "0.4.1";
#endif
constexpr const char *kDeviceId = "TEENSY41-ORBITAL-LOGGER";
constexpr const char *kBuildFlags = "ORBITAL_SYNTH=" ORBITAL_STR(ORBITAL_SYNTH)
                                    " ORBITAL_STALL_TEST=" ORBITAL_STR(ORBITAL_STALL_TEST)
                                    " ORBITAL_DRILL_IMU_SPI=" ORBITAL_STR(ORBITAL_DRILL_IMU_SPI)
#if ORBITAL_MOTOR
                                    " ORBITAL_MOTOR=" ORBITAL_STR(ORBITAL_MOTOR)
#ifdef ORBITAL_MOTOR_LIMITS
                                    " ORBITAL_MOTOR_LIMITS=" ORBITAL_STR(ORBITAL_MOTOR_LIMITS)
#endif
#ifdef ORBITAL_MOTOR_ESTOP
                                    " ORBITAL_MOTOR_ESTOP=" ORBITAL_STR(ORBITAL_MOTOR_ESTOP)
#endif
#endif
                                    ;
constexpr bool kSynthetic = ORBITAL_SYNTH != 0;
constexpr bool kStallTest = ORBITAL_STALL_TEST != 0;
constexpr bool kDrillOnSpi = ORBITAL_DRILL_IMU_SPI != 0;
// The SYNTH build keeps describing the drill IMU as the SPI flight configuration (1666 Hz), exactly
// as when it passed Stage A, so only the default real-sensor build runs the drill IMU at 833 Hz.
constexpr bool kDrillSpiConfig = kDrillOnSpi || kSynthetic;

// ---------------------------------------------------------------------------
// Sampling rates: the BUILT-IN DEFAULTS. Since 2026-11-22 the microSD file DAQCONFIG.TXT may choose
// other buses, addresses and rates at power-up (daqconfig.h, docs/SENSOR_CONFIG.md); without a valid
// file the logger uses exactly these values, firmware 0.2.0's fixed layout. The register values and
// poll periods below are the ones for these default rates; drivers.cpp computes them for other rates
// with dcfg::imuOdrCode, dcfg::nauCrsCode and dcfg::pollTicks (static_asserts there tie them together).
constexpr uint32_t kFrameHz = 416;
constexpr uint32_t kDrillHz = kDrillSpiConfig ? 1666 : 833;
constexpr uint32_t kAdcHz = 320;
constexpr uint32_t kPowerHz = 50;
constexpr uint32_t kHealthHz = 1;
constexpr uint32_t periodNs(uint32_t hz) { return (1000000000UL + hz / 2) / hz; }
constexpr const char *kFrameRateJson = "416.0";
constexpr const char *kDrillRateJson = kDrillSpiConfig ? "1666.0" : "833.0";
constexpr const char *kAdcRateJson = "320.0";
constexpr const char *kPowerRateJson = "50.0";

// ---------------------------------------------------------------------------
// ISM330DHCX register values. Source: ST datasheet DS13012 Rev 7 (November 2020), section 9
// (register description). Burst order is gyro (OUTX_L_G 0x22) then accel (OUTX_L_A 0x28).
constexpr const char *kImuPart = "ISM330DHCX";
constexpr uint8_t kImuWhoAmI = 0x6B;            // 9.11 WHO_AM_I (0Fh), Table 40: fixed at 6Bh
// 9.14 CTRL3_C (12h), Tables 47/48: BDU (bit 6) = 1, IF_INC (bit 2) = 1, everything else 0
// (H_LACTIVE 0, PP_OD 0, SIM 0 = 4-wire SPI, SW_RESET 0, BOOT 0).
constexpr uint8_t kImuCtrl3C = 0x44;
// 9.12 CTRL1_XL (10h), Tables 41 to 43: ODR_XL[3:0] in bits 7..4, FS[1:0]_XL in bits 3..2
// (00 = 2 g, 01 = 16 g, 10 = 4 g, 11 = 8 g), LPF2_XL_EN bit 1 = 0. ODR codes (high performance):
// 0110 = 416 Hz, 0111 = 833 Hz, 1000 = 1.66 kHz.
// 9.13 CTRL2_G (11h), Tables 44 to 46: ODR_G[3:0] in bits 7..4 (same codes), FS[1:0]_G in bits 3..2
// (01 = 500 dps), FS_125 bit 1 = 0, FS_4000 bit 0 = 0.
constexpr uint8_t kFrameCtrl1Xl = 0x68;         // 0110 10 0 0: 416 Hz, +-4 g
constexpr uint8_t kFrameCtrl2G = 0x64;          // 0110 01 0 0: 416 Hz, +-500 dps
constexpr uint8_t kDrillCtrl1Xl = kDrillSpiConfig ? 0x84 : 0x74;   // 1.66 kHz or 833 Hz, +-16 g (01)
constexpr uint8_t kDrillCtrl2G = kDrillSpiConfig ? 0x84 : 0x74;    // 1.66 kHz or 833 Hz, +-500 dps
// The full-scale bits alone (bits 3..2), fixed per role whatever rate DAQCONFIG.TXT picks.
constexpr uint8_t kFrameAccelFsBits = 0x08;     // FS_XL 10 = +-4 g
constexpr uint8_t kDrillAccelFsBits = 0x04;     // FS_XL 01 = +-16 g
constexpr uint8_t kGyroFsBits = 0x04;           // FS_G 01 = +-500 dps
// 9.26 STATUS_REG (1Eh), Tables 74/75: XLDA bit 0 (accel new data), GDA bit 1, TDA bit 2.
constexpr uint8_t kImuStatusXlda = 0x01;
// Nominal sensitivities, section 4.1 Table 2 (LA_So, G_So), as JSON number text for the header.
constexpr const char *kFrameAccelMgPerLsb = "0.122";   // FS +-4 g
constexpr const char *kDrillAccelMgPerLsb = "0.488";   // FS +-16 g
constexpr const char *kGyroMdpsPerLsb = "17.5";        // FS +-500 dps (Table 2 prints 17.50)
constexpr uint32_t kImuTurnOnMs = 40;                  // Table 3 Ton = 35 ms, plus margin

// NAU7802 register values. Source: Nuvoton NAU7802 datasheet Rev 1.7, section 11 (register map).
constexpr const char *kAdcPart = "NAU7802";
constexpr uint8_t kAdcCtrl1 = 0x2F;             // 11.2 CTRL1: VLDO 101 = 3.0 V (bits 5..3), GAINS 111 = x128
constexpr uint8_t kAdcCtrl2 = 0x70;             // 11.3 CTRL2: CRS 111 = 320 SPS (bits 6..4), CALMOD 00
                                                // (other rates: CRS 000 10, 001 20, 010 40, 011 80 SPS)
constexpr uint8_t kAdcPuCtrl = 0x96;            // 11.1 PU_CTRL: AVDDS, CS, PUA, PUD
constexpr uint8_t kAdcPuCtrlMask = 0xD7;        // ignore the read-only status bits PUR (0x08) and CR (0x20)
constexpr uint8_t kAdcPuCtrlCr = 0x20;          // 11.1 PU_CTRL bit 5 CR "Cycle ready": 1 = ADC data ready
constexpr uint8_t kAdcRegAdc = 0x30;            // register 0x15: CLK_CHP off (power-on sequence)

// ---------------------------------------------------------------------------
// Status polling (no data-ready wires). A periodic timer marks each sensor's status register as
// "due"; the bus interrupt reads the 1-byte status and, only when it reports new data, stamps the
// time and reads the data. Poll periods are whole timer ticks, chosen a little faster than 2x the
// output rate (about 2.2x to 2.4x) so that a sample that arrived just after one poll is still
// caught by the next one before the sensor overwrites it, and so that the 1.5-period missed-sample
// rule in sources.cpp has a clear margin on both sides (docs/LOG_FORMAT.md, "Status polling").
constexpr uint32_t kPollTickUs = 100;           // poll timer tick, 10 kHz
constexpr uint32_t kFramePollTicks = 10;        // 1000 us = 1000 Hz, 2.4 x 416.7 Hz
constexpr uint32_t kDrillPollTicks = kDrillSpiConfig ? 2 : 5;   // SPI 200 us (3.0 x 1666), I2C 500 us (2.4 x 833)
constexpr uint32_t kAdcPollTicks = 14;          // 1400 us = 714 Hz, 2.23 x 320 SPS

// ---------------------------------------------------------------------------
// Buses
constexpr uint32_t kI2cHz = 400000;
constexpr uint32_t kSpiHz = 4000000;            // ORBITAL_DRILL_IMU_SPI only: 4 MHz, mode 3
constexpr uint32_t kI2cTimeoutUs = 2000;        // a 12-byte read takes about 0.35 ms at 400 kHz
constexpr uint32_t kI2cRecoveryBackoffUs = 10000;

// ---------------------------------------------------------------------------
// Interrupt priorities (Cortex-M7, 16 levels, lower number preempts higher)
constexpr uint8_t kPrioEdge = 16;               // GPIO edges (buttons, Hall): timestamp capture only
constexpr uint8_t kPrioRpm = 16;                // FlexPWM capture (FreqMeasureMulti) + stamp
constexpr uint8_t kPrioDrillReader = 32;        // ORBITAL_DRILL_IMU_SPI: SPI poll (software interrupt)
constexpr uint8_t kPrioI2c = 48;                // three LPI2C state machines
constexpr uint8_t kPrioTimer = 64;              // PIT: housekeeping 1 kHz, poll timer, synthetic generator
// Core defaults left alone: SysTick 32, SDHC 96, USB 128, main loop thread mode.

// ---------------------------------------------------------------------------
// Logging
constexpr uint32_t kRingBytes = 262144;         // 256 kB byte ring in DMAMEM (RAM2)
constexpr uint64_t kSegmentPreallocBytes = 64ULL * 1024ULL * 1024ULL;
constexpr uint64_t kSegmentUs = 600ULL * 1000000ULL;
constexpr uint32_t kSyncIntervalUs = 1000000;
constexpr uint32_t kStageBlocks = 16;           // blocks held for one file.write
constexpr uint32_t kWriteBatchBlocks = 8;       // write as soon as this many blocks are complete
constexpr uint32_t kSdRetryUs = 1000000;
// Boot mount (sdw::mountCard, first in setup(), before DAQCONFIG.TXT is read): a card that starts on the
// first attempt costs nothing extra; without a card the boot waits at most 2 x 20 ms more, and the writer
// keeps retrying every kSdRetryUs as before. The 0.3.0 boot gave up after one SdFat start, read the
// file before the writer's own start and reported "no readable microSD card" on a working card.
constexpr uint8_t kSdMountTries = 3;
constexpr uint32_t kSdMountRetryMs = 20;
constexpr uint32_t kDrainEntriesPerPass = 2000;
constexpr uint32_t kStallPeriodUs = 10000000;   // ORBITAL_STALL_TEST
constexpr uint32_t kStallUs = 250000;

// ---------------------------------------------------------------------------
// Inputs and timers
constexpr uint32_t kHousekeepingUs = 1000;      // 1 kHz PIT
constexpr uint32_t kPowerDivider = 1000 / kPowerHz;
constexpr uint32_t kHealthDivider = 1000 / kHealthHz;
constexpr uint32_t kButtonDebounceUs = 20000;
constexpr uint32_t kStopLongPressUs = 2000000;
constexpr uint32_t kHallLockoutUs = 1000;       // supports up to 60,000 rev/min
constexpr uint32_t kRpmMaxSpanUs = 28000000;    // 32-bit capture at 150 MHz spans 28.6 s
constexpr uint32_t kSynthTickUs = 100;

// Camera sync LED code: every 10 s a 300 ms start pulse, 100 ms gap, then 16 bits MSB first in
// 100 ms cells (LED on = 1). Word = (session_number & 0xFF) << 8 | (word_index & 0xFF).
constexpr uint32_t kSyncPeriodMs = 10000;
constexpr uint32_t kSyncStartMs = 300;
constexpr uint32_t kSyncGapMs = 100;
constexpr uint32_t kSyncBitMs = 100;
constexpr uint32_t kSyncBits = 16;

// ---------------------------------------------------------------------------
// USB orbital-daq/2
constexpr uint32_t kUsbSampleUs = 20000;        // 50 Hz
constexpr uint32_t kUsbHelloUs = 5000000;
constexpr uint32_t kUsbHealthUs = 1000000;
constexpr uint32_t kUsbRateHz = 50;

}  // namespace cfg
