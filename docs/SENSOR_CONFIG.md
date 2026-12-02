# Sensor configuration: DAQCONFIG.TXT and the boot-time I2C scan

Status: logger firmware 0.3.0, written 2026-11-22 (team decision of that day: the firmware scans the buses at power-up and a text file on the card assigns roles, buses and rates); 0.3.1 (same day) fixes the two faults 0.3.0 showed on the real Teensy (see "Firmware 0.3.1 fixes" below). Bus scan and DAQCONFIG.TXT have since worked on the real Teensy (firmware 0.4.1).

The logger decides at power-up which sensor sits on which bus, at which address and at which rate. Two parts work together:

- **B, auto-detect:** the firmware scans all three I2C buses and identifies the parts that answer.
- **C, card file:** a plain-text file `DAQCONFIG.TXT` at the root of the microSD card assigns the roles (frame IMU, drill IMU, axial ADC, torque ADC, power sensor) to buses, addresses and rates.

If the file is missing, has any mistake, or would keep a bus more than about 70% busy, the logger uses its **built-in defaults** (the layout of firmware 0.2.0), keeps logging, and says why in the USB hello (Connect tab) and in the SD log header. A bad file can never stop the logger.

Code: `firmware/orbital_daq_logger/daqconfig.cpp` (parser, checks, defaults, matching), `bus_scan.cpp` (scan), `drivers.cpp` (setup), `orbital_daq_logger.ino` `configureSensors()` (order). Python twin: `tools/daqconfig/` (same rules, plus `generate()` for the app).

## What happens at power-up

1. **Start the card.** `sdw::mountCard()` starts the microSD card and mounts its volume, up to 3 attempts 20 ms apart, with the same SdFat object the SD writer then uses (a card that starts at once costs no time; without a card the boot waits at most 40 ms more, and the writer keeps retrying every second as before). The attempts and the SdFat error of the last failed one are reported as `card` in the hello and the SD header.
2. **Self-test.** The config parser runs the shared test vectors (`tools/daqconfig/vectors.json`, compiled into the firmware as `daqconfig_vectors.h`) through its own C code. If any check fails, the file is ignored and the defaults are used (reason `the config parser failed its boot self-test`).
3. **Read the file.** `/DAQCONFIG.TXT` is read from the card root through that mount, at most 2049 bytes. A card that did not start is NO_CARD; a mounted card without the file is NO_FILE; a card without a readable volume, or an open or read that fails with a card error, is READ_ERROR.
4. **Validate.** Parse and check (rules below). Clean file: use it. Anything else: built-in defaults, with the reason and every problem kept.
5. **Scan.** For each bus (wire0, wire1, wire2) and each 7-bit address 0x08 to 0x77 the firmware sends START, the address with the write bit, and STOP, and notes whether a device acknowledged. That is the usual "I2C scanner" check (Arduino `i2c_scanner`, Linux `i2cdetect`). An address that does not acknowledge also ends with a STOP and a free bus (since 0.3.1; see "Firmware 0.3.1 fixes"). Nothing is written to any device. Where a part has an identity register, one byte is read (table below). A bus with a stuck line stops after 3 bus errors, so a broken bus delays boot by only tens of milliseconds. The SYNTH build does not scan.
6. **Match.** Each role of the layout in use is looked up in the scan. Found: the part is set up and read back as before (FOUND; or SETUP_FAILED if it stops answering, WRONG_ID if its identity byte changed, CONFIG_MISMATCH if it does not keep the settings, each with the register in the note). Not found: ABSENT, with a note that names where that part type was found instead. Switched off: DISABLED. No automatic guessing: an identical part on another bus is never taken over.
7. **Start.** Sampling starts for the parts that were found; the others produce no records and everything else keeps logging.

### What the scan can identify

| Address | Read | Result |
|---|---|---|
| 0x6A, 0x6B | WHO_AM_I (register 0x0F) | 0x6B: `ISM330DHCX` (ST DS13012 Table 40). 0x6C: `LSM6DSO-family IMU, unsupported`. Anything else or no answer: `unknown device` |
| 0x2A | REVISION_ID (register 0x1F), read after a register reset and digital power-up (PU_CTRL), and once more after analog power-up if needed: the chip does not report its revision while asleep (found on the bench 2026-12-01) | low four bits 1111: `NAU7802`, else `unknown device` |
| 0x60 to 0x6F (not 0x6A/0x6B) | nothing | `assumed ACS37800 (no ID register)` |
| any other | nothing | `unknown device` |

NAU7802 finding: the Nuvoton datasheet (Rev 1.5 draft, section 11.15.3 "REG0x1F: Read Only") gives bits 3:0 as "Chip Revision ID" = 1111 and bits 7:4 as reserved (manufacturer test). Adafruit's NAU7802 library checks the same low nibble. It is a silicon revision code, not a unique part ID: a different chip at 0x2A would pass it about 1 time in 16, so the scan's NAU7802 identification is a reasonable check, not proof. The Rev 1.7 copy of the datasheet on SparkFun's site is an encrypted PDF that could not be read here; the register map is assumed unchanged.

ACS37800 finding: the part has no identity register (SparkFun's ACS37800 library header defines only EEPROM, shadow and volatile registers 0x0B to 0x30 and the 0x2F customer access code; the Allegro datasheet itself was not read). Anything answering in 0x60 to 0x6F, other than an IMU at 0x6A/0x6B, is reported as "assumed ACS37800"; after matching, the firmware also requires a successful read of register 0x20 before it reports FOUND.

## File format

```
# comments start with '#', blank lines are ignored, upper or lower case is fine
version = 1
role = bus[, address][, rate_hz]
```

- `version = 1` is required.
- One line for each of the five roles, all required: `frame_imu`, `drill_imu`, `axial_adc`, `torque_adc`, `power`.
- `bus`: `wire0` (Teensy Wire, SDA 18 / SCL 19), `wire1` (Wire1, SDA 17 / SCL 16), `wire2` (Wire2, SDA 25 / SCL 24), `none` (switch the sensor off), or `spi` (drill IMU only, and only in the `drill_spi` build after soldering).
- `address` (optional): hex with `0x`, one or two digits. Left out: the part's usual addresses (IMU 0x6A then 0x6B; NAU7802 0x2A; ACS37800 the first that answers in 0x60 to 0x6F, skipping the IMU addresses).
- `rate_hz` (optional): a whole number. Left out: frame IMU 416, drill IMU 833 (1666 on spi), ADCs 320, power 50.
- The address, if given, comes before the rate. An address is recognised by its `0x`; a rate is plain digits.
- Limits: at most 2048 bytes and 120 characters per line. Plain ASCII outside comments.

Allowed values:

| Part (roles) | Addresses | Rates |
|---|---|---|
| ISM330DHCX (frame_imu, drill_imu) | 0x6A, 0x6B | 104, 208, 416, 833 Hz on I2C; 1666 Hz only on spi (on I2C the IMU alone would keep the bus about 100% busy) |
| NAU7802 (axial_adc, torque_adc) | 0x2A (fixed in the chip) | 10, 20, 40, 80, 320 SPS (CTRL2 CRS codes) |
| ACS37800 (power) | 0x60 to 0x6F | 50 Hz (read on a fixed timer) |

Ranges are fixed per role and not in the file: frame IMU +-4 g, drill IMU +-16 g, both 500 dps; ADC gain 128, LDO 3.0 V.

Two roles on one bus must not be able to answer at the same address. An address left out counts as all of the part's usual addresses, so two IMUs on one bus need explicit, different addresses (0x6A and 0x6B, which means a solder bridge on one Adafruit board).

### Examples

The built-in layout, written out (this is what the app's Save SD config file writes for the microgravity project, without the comment block):

```
version = 1
frame_imu = wire0, 416
drill_imu = wire1, 833
axial_adc = wire1, 320
torque_adc = wire2, 320
power = wire0, 50
```

Frame IMU only (the agreed fallback if the two IMUs misbehave, 2026-11-22), slow load cells:

```
version = 1
frame_imu = wire0
drill_imu = none
axial_adc = wire1, 80
torque_adc = wire2, 80
power = wire0
```

After soldering, with the `drill_spi` build:

```
version = 1
frame_imu = wire0
drill_imu = spi        # 1666 Hz
axial_adc = wire1
torque_adc = wire2
power = wire0
```

## Bus-load check

The estimate is the per-transaction model of docs/WIRING_BENCH.md ("Bus-load budget"), with the conservative figures: one register read of n data bytes takes (30 + 9n) bit-times at 2.6 us plus 5 us. Each polled sensor costs its status polls (1 byte per poll period) and its data reads (12 bytes per IMU sample at the chip's real rate 6667 Hz / divider, 3 bytes per ADC sample); the ACS37800 costs two 4-byte reads per sample. A layout with any bus over 70% is refused. For the built-in layout: wire0 27.6%, wire1 64.1%, wire2 12.5% (nominal 25.8 / 59.8 / 11.5). Two IMUs at 833 Hz on one bus would be about 103% (105% with the power sensor on that bus too) and are refused. `python -m tools.daqconfig load <project>` prints the estimate for a project.

## Poll periods for every rate

Rule (team decision, 2026-11-22): the poll period is the largest whole number of 100 us ticks that still polls at least 2.2 times per sample period, `ticks = period_ns / (2200 * 100)`. Then a healthy gap between detected samples is at most 1.4 periods and a missed sample at least 1.6 periods, for a sensor oscillator up to 5% off, so the 1.5-period missed-sample rule never fires on a healthy bus (tests/test_daqconfig.py checks every allowed rate).

| Rate | Poll period | Polls per sample |
|---|---|---|
| 104 Hz | 4.3 ms | 2.24 |
| 208 Hz | 2.1 ms | 2.29 |
| 416 Hz | 1.0 ms | 2.40 |
| 833 Hz | 0.5 ms | 2.40 |
| 1666 Hz (spi) | 0.2 ms | 3.00 |
| 10 SPS | 45.4 ms | 2.20 |
| 20 SPS | 22.7 ms | 2.20 |
| 40 SPS | 11.3 ms | 2.21 |
| 80 SPS | 5.6 ms | 2.23 |
| 320 SPS | 1.4 ms | 2.23 |

## Every message

A file with any of these problems is not used. Each problem is reported with its line number ("line 7: ...", none for whole-file problems), at most 8 with their text in the SD header and 3 in the USB hello; `problem_count` always has the total. In the templates, `%s` is a word and `%u` a number; a quoted wrong word is cut to 16 characters.

| Code | Message template | Example |
|---|---|---|
| FILE_TOO_BIG | `file is larger than %u bytes` | file is larger than 2048 bytes |
| LINE_TOO_LONG | `line is longer than %u characters` | line is longer than 120 characters |
| BAD_CHAR | `unexpected character (use plain ASCII text)` | unexpected character (use plain ASCII text) |
| NO_EQUALS | `expected key = value` | expected key = value |
| NO_KEY | `missing key before =` | missing key before = |
| NO_VALUE | `missing value after =` | missing value after = |
| UNKNOWN_KEY | `unknown key '%s'` | unknown key 'fram_imu' |
| BAD_VERSION | `version must be 1` | version must be 1 |
| DUPLICATE | `%s given twice (first on line %u)` | drill_imu given twice (first on line 6) |
| TOO_MANY_ITEMS | `too many items (use bus, address, rate)` | too many items (use bus, address, rate) |
| EMPTY_ITEM | `empty item in the value` | empty item in the value |
| BAD_BUS | `unknown bus '%s' (use wire0, wire1, wire2 or none)` | unknown bus 'wire3' (use wire0, wire1, wire2 or none) |
| NONE_EXTRA | `none takes no address or rate` | none takes no address or rate |
| SPI_ROLE | `only drill_imu can use spi` | only drill_imu can use spi |
| SPI_BUILD | `spi needs the drill_spi build` | spi needs the drill_spi build |
| BAD_ITEM | `cannot read '%s' (an address is hex like 0x6A, a rate is a number)` | cannot read '0x123' (an address is hex like 0x6A, a rate is a number) |
| SPI_ADDRESS | `spi takes no address` | spi takes no address |
| TWO_ADDRESSES | `two addresses given` | two addresses given |
| ADDRESS_AFTER_RATE | `the address must come before the rate` | the address must come before the rate |
| BAD_ADDRESS | `%s address must be %s` | ISM330DHCX address must be 0x6A or 0x6B |
| TWO_RATES | `two rates given` | two rates given |
| BAD_RATE | `%u Hz is not allowed for %s (allowed: %s)` | 500 Hz is not allowed for ISM330DHCX (allowed: 104, 208, 416, 833, or 1666 on spi) |
| RATE_NEEDS_SPI | `1666 Hz needs spi (I2C is too slow for it)` | 1666 Hz needs spi (I2C is too slow for it) |
| MISSING_VERSION | `version = 1 is missing` | version = 1 is missing |
| MISSING_ROLE | `%s is missing (write %s = none to switch it off)` | frame_imu is missing (write frame_imu = none to switch it off) |
| CLASH | `%s clashes with %s on %s at 0x%02X` | drill_imu clashes with frame_imu on wire0 at 0x6A |
| BUS_LOAD | `%s would be %u.%u%% busy (limit 70%%)` | wire0 would be 105.0% busy (limit 70%) |

One problem at most is reported per line (the rest of that line is skipped). The bus-load check runs only on a file with no other problem.

Why the built-in defaults were used (`config.reason` in the hello, `reason` and `reason_code` in the SD header):

| reason_code | Text |
|---|---|
| NO_CARD | no readable microSD card, built-in defaults used |
| NO_FILE | no DAQCONFIG.TXT on the card, built-in defaults used |
| READ_ERROR | DAQCONFIG.TXT could not be read, built-in defaults used |
| INVALID | DAQCONFIG.TXT has problems (listed), built-in defaults used |
| OVERLOAD | DAQCONFIG.TXT refused: a bus would be over 70% busy, built-in defaults used |
| SELFTEST_FAILED | the config parser failed its boot self-test, built-in defaults used |
| SYNTH_NO_FILE | SYNTH build: data is generated with the built-in layout |
| SYNTH_CHECKED | SYNTH build: DAQCONFIG.TXT was checked but not applied; data is generated with the built-in layout |

Notes per role after matching (`bus_map.<role>.note`, and `match` in each SD header source):

| Status | Note template | Example |
|---|---|---|
| FOUND | `%s found on %s at 0x%02X` | frame IMU found on wire0 at 0x6A |
| ABSENT | `%s expected on %s at %s; %s found on %s` | drill IMU expected on wire1 at 0x6A or 0x6B; ISM330DHCX found on wire0 0x6A, wire2 0x6A |
| ABSENT | `%s expected on %s at %s; no %s found on any bus` | axial ADC expected on wire1 at 0x2A; no NAU7802 found on any bus |
| WRONG_ID | `%s expected on %s at %s; found %s at 0x%02X instead` | frame IMU expected on wire0 at 0x6A or 0x6B; found LSM6DSO-family IMU, unsupported at 0x6A instead |
| DISABLED | `%s switched off (none)` | drill IMU switched off (none) |
| (spi) | `%s on spi (CS pin 10)` | drill IMU on spi (CS pin 10); FOUND or ABSENT then comes from the SPI WHO_AM_I read |

At most 4 "found on" places are listed.

A part the scan found that then fails its setup (firmware 0.3.1) gets one of these statuses, and the reason is appended to its FOUND note with the register that failed (the note is cut at 127 characters). It is never ABSENT with a "found" note.

| Status | Note template | Example |
|---|---|---|
| SETUP_FAILED | `%s; setup failed: no answer reading %s (0x%02X)` | frame IMU found on wire0 at 0x6A; setup failed: no answer reading WHO_AM_I (0x0F) |
| WRONG_ID | `%s; setup failed: %s (0x%02X) read 0x%02X, expected 0x%02X` | torque ADC found on wire2 at 0x2A; setup failed: REVISION_ID[3:0] (0x1F) read 0x0C, expected 0x0F |
| CONFIG_MISMATCH | `%s; setup failed: %s (0x%02X) read back 0x%02X, expected 0x%02X` | drill IMU found on wire1 at 0x6B; setup failed: CTRL1_XL (0x10) read back 0x00, expected 0x74 |

The setup's own `note` (for example the NAU7802 calibration result) stays in the SD header.

## Where it is reported

- USB hello: `config` (with `card` since 0.3.1), `bus_map`, `detected` (docs/USB_PROTOCOL.md, "Sensor configuration"). Each channel's `source_rate_hz` is the rate in use.
- SD header: top-level `config` object with the same information, every problem (up to 8), the full scan list, and the file text itself (up to 2048 bytes); each source gets `match` (docs/LOG_FORMAT.md, "Sensor configuration").
- App: Connect tab, "Sensor map" table, with the scan list and the problems in plain words.
- Bring-up listen check: `Sensor config` (source, reason, problems), `microSD start` (SdFat attempts and error, 0.3.1), `Config self-test`, one `Sensor map <role>` line per role, `I2C scan`.

## Making the file

- In the desktop app: Connect tab, pick the experiment, **Save SD config file**, save it as `DAQCONFIG.TXT`, copy it to the root of the microSD card, power-cycle the Teensy. The button is only in the desktop window (it needs the native Save dialog).
- From a terminal: `.venv\Scripts\python.exe -m tools.daqconfig generate microgravity --out DAQCONFIG.TXT`.
- By hand: any text editor. Check it first with `.venv\Scripts\python.exe -m tools.daqconfig check F:\DAQCONFIG.TXT [--build drill_spi]`, which applies exactly the firmware's rules (same code paths in the Python twin) and prints the layout the logger would use.

The app generates the file from the project file's `device_config` block:

```json
"device_config": {
  "version": 1,
  "roles": {
    "frame_imu": {"bus": "wire0", "address": null, "rate_hz": 416},
    "drill_imu": {"bus": "wire1", "address": null, "rate_hz": 833},
    "axial_adc": {"bus": "wire1", "address": null, "rate_hz": 320},
    "torque_adc": {"bus": "wire2", "address": null, "rate_hz": 320},
    "power": {"bus": "wire0", "address": null, "rate_hz": 50}
  }
}
```

`bus` is one of the file's bus words; `address` is null (usual address) or text like `"0x6B"`; `rate_hz` is a number or null (default rate; ignored for `none`). All five roles are required. `generate()` parses its own output before returning it and refuses a layout the logger would refuse. `projects/microgravity.json` holds today's built-in layout; `projects/bench.json` (a simulator-only demo with no Teensy sensors) has no `device_config`, so the app refuses to write a file for it.

## How the firmware and Python stay the same

There is no PC C++ compiler here, so the C parser cannot be run on the laptop. Parity is checked three ways:

1. **Same tables and messages.** `tests/test_daqconfig.py` (TableParityTests) extracts every name table, message template, reason text, allowed rate and address, default layout, limit, ODR/CRS code, the poll-period formula and the bus-load constants from `daqconfig.cpp` / `daqconfig.h` and asserts they equal `tools/daqconfig/model.py`.
2. **Same vectors on both sides.** `tools/daqconfig/vectors.json` holds 27 config files (good and bad, every problem code, every reason except a failed self-test), 13 matching cases, 13 identification cases, 3 bus-load layouts, 10 poll periods and 4 setup-failure notes, with the expected results including the exact message texts. The Python tests run them through the twin. `daqconfig_vectors.h` is generated from the same file (`python -m tools.daqconfig vectors-header`; a test fails when it is stale) and the firmware runs all 70 checks through its C code at every boot, like the log format's golden vector. The result is in the hello and the SD header as `selftest: {checks, failed}`; on the real board, `failed` must be 0. A failed self-test makes the firmware ignore the file.
3. **Same structure.** Each C function says which Python function it mirrors, and both are written step by step in the same order.

What is not covered until the board runs it: the C code's behaviour on inputs that are not in the vectors. Add a vector whenever a new case matters.

## Firmware 0.3.1 fixes (first run on the real Teensy, 2026-11-22)

Firmware 0.3.0 on the bench (frame ISM330DHCX on Wire, microSD card without DAQCONFIG.TXT) showed two faults; firmware 0.2.0 on the same wiring had sampled the frame IMU at 50 lines/s.

1. **"no readable microSD card" on a working card.** 0.3.0 read DAQCONFIG.TXT in `configureSensors()`, before the SD writer's own start in `sdw::begin()`, with a single SdFat start of its own, and took one failed attempt as "no card"; the writer then started the same card and logged to it. The SdFat error of that first attempt was not recorded, so why it failed is not known (a first SDIO start after a reset that fails while a later one works is the likely pattern; 0.2.0's writer retried every second, which would have hidden it). Since 0.3.1 the card is started once, first in `setup()`, with up to 3 attempts, and the file is read through that mount; "file not found" is told apart from a card error, and the attempts and the last SdFat error are reported (`card`), so the next board run shows whether a retry was needed.
2. **"ABSENT: frame IMU found on wire0 at 0x6A".** The matching was right (the shared vectors already covered it and the boot self-test passed, 65 of 65). The setup's first transfer, the WHO_AM_I read, failed, and the driver reported that as ABSENT under the FOUND note. Most likely cause (from the source and the error counters; not yet confirmed on the board): after a NACK the I2C engine flushed the LPI2C FIFOs, which also drops the queued STOP, and assumed the master would send a STOP by itself. The scan ends each bus with a NACK at 0x77, so the master kept Wire held; about 15 ms later (Wire's pin-low timeout, MCFGR3 PINLOW) the next transfer failed with a pin-low timeout: exactly 1 Wire error, as seen. 0.2.0 set the frame IMU up before its only NACKs (the ACS37800 search), and its 2 Wire errors fit the same fault, recovered by the runtime supervisor. Since 0.3.1 every NACK and pin-low timeout ends with an explicit STOP and a wait for a free bus (as Teensy's Wire and NXP's fsl_lpi2c do), and a part that fails its setup after a FOUND match is SETUP_FAILED (or WRONG_ID / CONFIG_MISMATCH) with the register in the note.

## Prior art

| Project | How sensors and settings are chosen | What we took |
|---|---|---|
| ArduPilot | probes its I2C and SPI buses for known sensors at boot, then uses stored parameters for orientation, rates and which sensor is primary | probe at boot and identify by register, then apply a stored configuration |
| Klipper | one plain-text `printer.cfg` with sections and `key: value` lines and comments, read at start; errors are reported with the line | a plain text file with comments, checked at boot, errors with line numbers |
| Marlin | compile-time `Configuration.h`: change a setting, rebuild, reflash | what firmware 0.2.0 did (pins.h and config.h); still the built-in default |

Our version is simpler than either: five fixed roles, no sections, no includes, and any mistake means the whole file is ignored rather than partly applied.
