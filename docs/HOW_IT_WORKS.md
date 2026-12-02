# How it works

This is the design write-up for the Orbital DAQ: what the system is, what each firmware build does, and why I built it the way I did, with the costs as well as the benefits. Read it after the [README](../README.md). The detailed row-by-row comparison with usual practice is in [DESIGN_CHOICES.md](DESIGN_CHOICES.md); this document covers the decisions that shape everything else.

I built the Orbital DAQ as a general data-acquisition system, and the microgravity drilling rig is its first user. Where a part is general in principle but tied to the drilling rig in practice, I say so below.

Status is as of 2026-11-27. The status table at the top of the README is the current list of what has run on the real Teensy 4.1 and what has not.

## The system on one page

| Part | Runs on | Job | Code |
|---|---|---|---|
| Logger firmware | Teensy 4.1 | Reads the sensors, timestamps every sample, writes the log, sends the live stream, answers card commands | `firmware/orbital_daq_logger/` |
| microSD card | the Teensy's built-in slot | The master record: one session folder per power-up, `ODL\S#####_xxxxxxxx\SEG####.odl` | written by `sd_writer.cpp` |
| USB link | USB serial | A 50 Hz live view (`orbital-daq/2`) and a short list of card commands (`orbital-cmd/2`) | `usb_link.cpp`, `cmd_link.cpp` |
| PC server | the laptop, `127.0.0.1:8767` | Reads and checks the USB stream, records host runs, serves the app | `portable_server.py`, `serial_acquisition.py`, `daq_protocol.py` |
| Desktop app | the laptop | Connect, Checks, Live and Review tabs in one window | `tools/app/`, `web/` |
| Offline tools | the laptop | Download sessions, check logs, run stage checks, calibrate, write the sensor layout file | `tools/daqlink`, `tools/daqlog`, `tools/bringup`, `tools/daqcal`, `tools/daqconfig` |

The data-flow diagram in the README ([How it works](../README.md#how-it-works)) shows how these connect. The diagram below shows what happens inside the logger, which the README does not cover.

```mermaid
flowchart LR
    tick["Poll timer<br/>100 us tick"] --> isr["Bus interrupt<br/>status read, then data read"]
    isr -->|"stamped with the 64-bit clock"| ring["256 kB ring buffer<br/>RAM2"]
    synth["Generator<br/>synth builds only"] -.-> ring
    ring --> writer["Packer and SD writer<br/>512-byte blocks with CRC-32<br/>10-minute segments, sync every 1 s"]
    isr -->|"latest value per sensor"| usb["USB link<br/>one line every 20 ms, CRC-32"]
    pc["PC requests<br/>allowlist only"] --> cmd["Command channel<br/>last in each loop pass"]
    cmd -->|"read-only file reads"| writer
    cmd --> usb
```

The main loop runs three things in a fixed order on every pass: the SD writer, then the USB telemetry, then the command channel in a short time slice (`orbital_daq_logger.ino`, `loop()`). Sampling does not depend on the loop at all: it runs in interrupts, so a slow SD write delays the writer, not the sensors.

### The path of one sample

Taking the axial load cell as the example (this part of the chain is designed and tested in software, but has not run on hardware yet):

1. The NAU7802 ADC finishes a conversion. It runs at 320 samples per second.
2. Every 1,400 us the poll timer marks the ADC's status read as due. The Wire1 bus interrupt reads one status byte; if it says new data is ready, the firmware reads the 64-bit microsecond clock and then reads the 3 data bytes.
3. The sample becomes a 12-byte record (type `0x03`: counter, time offset, raw 24-bit count, status) and goes into the 256 kB ring buffer.
4. The main loop packs records into 512-byte blocks, each with a sequence number and a CRC-32, and writes them to the current segment file. The file is synced once a second.
5. Separately, the latest raw value goes into the next 50 Hz USB line, and the app shows it, labelled as uncalibrated.
6. After the run, the session comes off the card over USB (`tools.daqlink download`, or the Connect tab) or with a card reader. `tools.daqlog.logcheck` checks every block CRC, the block sequence and the per-sensor counters.
7. `tools.daqcal.loadcell` fits counts to newtons from a dead-weight table, and `tools.daqcal.apply` writes a calibrated CSV with a `force_n` column.

## Core and project

I built this as a general DAQ, and the drilling rig is its first user; `projects/bench.json` is the second example. In practice the split is not as clean as that sentence suggests, so here is where the line actually falls today.

| Part | General | Specific to the drilling rig |
|---|---|---|
| Logger architecture | The 64-bit clock, the interrupt-driven I2C engine, the ring buffer, the packer and SD writer, the USB link and the command channel know nothing about drilling | |
| Sensor layer of the firmware | | Five fixed roles (`frame_imu`, `drill_imu`, `axial_adc`, `torque_adc`, `power`) plus the RPM input, and drivers for three parts only (ISM330DHCX, NAU7802, ACS37800). A new sensor means a new driver, role, record type and Python twin |
| ODL1 log format | The block layer: 512-byte blocks, header, sequence, CRC-32, segment files, a JSON header describing every source; the event, health and drop records | Record types `0x01` to `0x06` are named after the rig's roles |
| `orbital-daq/2` stream | Self-describing: the hello lists up to 64 channels with unit, rate and provenance. The host accepts channel ids it has never seen and plots them automatically | Channel ids the host knows are checked against `projects/microgravity.json` |
| Card commands | List sessions, list files, read, CRC, send config, cancel | |
| Server and app | Load any `projects/*.json`: channels, plots and a simulator | `bench.json` runs on its simulator only (four invented channels, no device channels), so it proves the host side can be reused, not the firmware. No real hardware has fed a project other than `microgravity` |
| Bring-up checks | The result framework (`tools/bringup/report.py`): PASS, WARN, FAIL, INFO or SKIP per line, `Probably:` and `Next:` under every FAIL and WARN, a saved JSON result | Stages A to E, their sensors and their thresholds |
| Calibration | Least-squares fits with standard errors, the calibration file format with provenance, and the rule that tools refuse rather than guess | The channel names, the torque lever arm, and the inertial correction of the axial cell with the frame IMU |
| Sensor layout file | `DAQCONFIG.TXT` at power-up, a bus-load check, and a Python twin of the parser | The roles it can assign |
| Setup and checks of the PC | `Setup.cmd`, the pinned lock file, the doctor | |

So the host side and the logger's plumbing are reusable today. The firmware's sensor layer is not: a different rig with different sensors needs new drivers and roles before it can log anything.

## Firmware builds

The flash tool accepts four variants of the logger (`tools/flash_teensy_logger.py --variant`); the compile tool (`tools/compile_teensy_logger.py`) also builds the three motor variants, which are flashed only with `--hex`. Each is the same source compiled with different flags (`config.h`).

| Build | What it does | When to flash it | What it proves or is for | Run on the real board? |
|---|---|---|---|---|
| `default` | Real sensors read by status polling, no soldering needed; drill IMU on Wire1 at 833 Hz; provenance LIVE | Stages B to E, and normal bench work | The real sensor chain: auto-detect, polling, timing, bus load | Yes. Firmware 0.4.1 since 2026-11-22: `listen` PASS, and stage-d PASS on session S00013 with one ISM330DHCX on Wire1. Earlier versions from 0.2.0 on also ran |
| `synth` | Every source generated inside the Teensy (SYNTHETIC), through the same ring, packer and SD path; drill IMU described at 1,666 Hz | Stage A: bare Teensy and SD card, nothing wired | The clock, the ring buffer, the SD writer and the USB link, without any sensor | Yes, as firmware 0.1.0 on 2026-11-22: 43.7 minutes, 7,725,035 records, zero loss. The current 0.4.1 synth build is not recorded as run on the board |
| `stall_synth` | `synth`, plus the SD writer stops for 250 ms every 10 s on purpose | The Stage A stall test | That the ring buffer absorbs SD pauses without losing records | No |
| `drill_spi` | Drill IMU on SPI at 1,666 Hz, still polled (every 200 us); everything else as `default` | Only after the drill IMU board is soldered | The flight drill-IMU rate | No (needs soldering) |
| `motor`, `motor_nolimits`, `motor_estop` | `default` plus the motor package (feed stepper and drill, firmware 0.5.0-motor): with both limit switches, without them, or with both plus the E-stop sense input on pin 27 | Motor stages M1 to M4, each with a team go-ahead ([LAB_WALKTHROUGH.md](LAB_WALKTHROUGH.md#walkthrough-3-motors-simulation-then-stages-m0-to-m4)) | Feed jog, homing, the drilling sequence and every stop path | No: tested on the PC against a simulated rig only |
| `teensy_usb_link_probe` | An early separate sketch: sends MCU uptime and loop interval at 20 Hz in the old `orbital-daq/1` format; no sensors, no SD card | Not for bench work; the logger replaced it | Historical: the first USB link test | No flash recorded. Compiled on 2026-11-08; `tools/compile_teensy_probe.py` still builds it |

To see which build is on the board, run `listen` and read its `Hello` line: it shows the firmware version (for example `orbital-daq-logger/0.4.1`) and the provenance, `LIVE` for `default` and `drill_spi`, `SYNTHETIC` for `synth` and `stall_synth`. Within each pair, the drill IMU's `source_rate_hz` in the hello (833 or 1,666) tells `default` from `drill_spi`, and the `firmware.build` field of the SD log header lists the exact flags, which is the only place `stall_synth` shows.

`tools\flash_teensy_logger.py --variant <name>` on its own only prints the flash plan. With `--i-have-the-board` it checks the HEX file's SHA-256 against the build record, asks two safety questions (USB is the only power; no motor driver connected) and runs the Teensy core's own uploader.

## The big decisions

### 1. The microSD card is the master record; USB is only a live view

**What I chose.** The Teensy logs every sample to its own microSD card from power-up to power-off. The USB stream is a 50 Hz display copy. If the PC disconnects or crashes, logging carries on.

**The usual way.** Stream samples to the PC and save them there, or print the same lines to both.

**Pros.** The record does not depend on the laptop, the USB cable or the PC software. The card holds every sample at full rate (frame IMU 416 Hz, drill IMU 833 Hz, ADCs 320 SPS), while USB only has to carry 50 lines a second. Logging does not need a PC to be connected.

**Cons.** Full-rate data is only visible after a download. The session being written cannot be downloaded until the next power-up. A power cut loses up to about the last second, because the file is synced once a second. One Teensy and one card is a single point of failure; there is no second logger.

**Why.** It is a judgement call: the laptop and its cable are the parts I trust least during a test, and a sample that exists only on the PC is lost with them. Moving the record onto the Teensy removes that risk at the cost of a download step.

**Where.** `sd_writer.cpp`, `ring.cpp`, `packer.cpp`; [LOG_FORMAT.md](LOG_FORMAT.md).

### 2. Raw counts on the card, physical units on the PC

**What I chose.** The Teensy logs raw sensor counts and never applies a calibration. Conversion to N, N m, g and deg/s happens on the PC, from calibration files, at analysis time.

**The usual way.** Convert to units on the microcontroller and log engineering values.

**Pros.** A raw log stays valid forever: a better calibration later means re-running `tools.daqcal.apply`, not repeating the test. Every calibration file records the session it was fitted on, the load table and the fit statistics. The firmware stays simpler.

**Cons.** Nothing is in physical units until it is processed. The live view shows raw counts, or values on the nominal datasheet scale labelled as uncalibrated. The calibration files have to be kept with the data.

**Why.** Calibration happens after the logger is built and will change as the fixture changes; raw data can always be reprocessed, converted data cannot be un-converted.

**Where.** `tools/daqcal/`; [CALIBRATION.md](CALIBRATION.md).

### 3. A binary block log with a CRC instead of CSV

**What I chose.** My own format, ODL1: 512-byte blocks with a magic number, session id, block sequence number, base time and CRC-32; records with a 7-byte header and a fixed payload; 64 MB preallocated segment files, a new one every 10 minutes; a JSON header that records every source, its settings and the build flags.

**The usual way.** CSV text written with `file.print()`.

**Pros.** Compact: about 55 kB/s with every sensor at its nominal rate and the drill IMU at 1,666 Hz. A block is exactly one SD sector. Sequence numbers, per-sensor counters and CRCs let `logcheck` prove that nothing was lost or corrupted, instead of hoping. The encoder checks itself against a known answer at every boot (`golden_ok` in the hello).

**Cons.** The files are not human-readable and need my decoder (`tools/daqlog`; `logcheck --csv-dir` exports CSV). Any change to the format has to be made on both sides, in C and in Python.

**Why.** CSV is large and slow to write, and it cannot show a missing or damaged line. On the real board, the synth build logged for 43.7 minutes (7,725,035 records) with zero loss and a ring buffer peak of 6,600 bytes out of 262,144.

**Where.** `log_format.h`, `packer.cpp`, `sd_writer.cpp`, `tools/daqlog/`; [LOG_FORMAT.md](LOG_FORMAT.md).

### 4. My own interrupt-driven I2C engine and register-level drivers

**What I chose.** An interrupt-driven state machine for each of the three LPI2C buses, and sensor drivers written from the datasheets (ST DS13012 Rev 7 for the ISM330DHCX, Nuvoton Rev 1.7 for the NAU7802). Arduino `Wire` is still used once at boot for pin and clock setup.

**The usual way.** Arduino `Wire` with the Adafruit and SparkFun libraries.

**Pros.** The three buses run at the same time and keep running while the main loop is blocked in an SD write. Timeouts, bus recovery (up to nine SCL clocks and a STOP) and per-bus error counters are under my control.

**Cons.** More code to verify against datasheets (`i2c_engine.cpp` is 422 lines, `drivers.cpp` 699), harder to debug, and no community fixes. The NAU7802 and ACS37800 drivers have not run on hardware yet.

**Why.** In Teensy core 1.62.0, `Wire` waits for each transfer to finish, times out with a clock that stops inside interrupts, and calls `yield()`; a stuck bus would hang an interrupt. Vendor libraries all call `Wire`. Waiting during transfers at these sample rates would mean missed samples during SD pauses.

**Where.** `i2c_engine.cpp`, `i2c_engine.h` (the header explains the design), `drivers.cpp`.

### 5. Status polling on a fixed tick instead of data-ready interrupts

**What I chose.** A 100 us timer tick marks each sensor's status register as due: every 1,000 us for the frame IMU, 500 us for the drill IMU on I2C, 1,400 us for each ADC, which is 2.2 to 2.4 times each sensor's output rate. The bus interrupt reads one status byte, and reads the data only when the sensor reports a new sample.

**The usual way.** A data-ready pin on each sensor wired to an interrupt, or reading every sensor on a timer at its nominal rate.

**Pros.** No soldering: the data-ready pins on the delivered boards are bare holes, so data-ready interrupts were not an option yet. The poll periods are chosen so each sample is read exactly once, even though the sensor's clock differs from the Teensy's (the delivered IMU runs 6.75% fast by its own trim register). A gap longer than 1.5 sample periods is counted as a missed sample, and the health line reports empty polls and missed samples per sensor.

**Cons.** About twice the bus traffic: Wire1, shared by the drill IMU and the axial ADC, is estimated at about 60% busy. Every timestamp is late by up to about one poll period (at most about 0.75 ms for the drill IMU on I2C, 1.4 ms for the frame IMU, 1.9 ms for the axial ADC); the delay is documented, not corrected. Two IMUs at 833 Hz on one bus would exceed 100%, so the logger refuses that layout and falls back to its built-in one.

**Why.** Getting real sensor data without soldering came first. Reading on a plain timer at the nominal rate double-reads or skips samples as the two clocks drift apart; polling the status about twice per period does not. On the board, the drill IMU on Wire1 measured 889.50 Hz against 889.63 Hz predicted from its trim, with no counter gaps over 153,356 blocks (session S00013).

**Where.** `config.h` (poll constants), `drivers.cpp`, `sources.cpp`; [LOG_FORMAT.md, status polling](LOG_FORMAT.md#status-polling-firmware-020-2026-11-22).

### 6. One 64-bit microsecond hardware clock for every timestamp

**What I chose.** The GPT1 hardware counter, prescaled to 1 MHz and extended to 64 bits. Every record on the card and every USB line is stamped from it, at the moment the status read finds new data.

**The usual way.** `millis()` or `micros()` at the time a line is sent, or the PC's receive time.

**Pros.** All sensors share one time base, so load-cell and IMU samples line up, which the inertial correction of the axial cell depends on. The counter runs in hardware with no interrupt load, does not depend on the CPU clock or SysTick, and at 64 bits never wraps in practice. PC receive times wobble by milliseconds; this does not.

**Cons.** Timestamps mark when the poll found the sample, not when the sensor converted it (decision 5). The sensors' own filter delays (the NAU7802's sinc filter, the IMU's digital filter) are not corrected and still have to be measured with a sharp tap seen by both.

**Why.** Every later analysis step that combines two sensors needs them on one clock; it is much cheaper to get right in the firmware than to repair afterwards.

**Where.** `clock64.cpp`, `clock64.h`.

### 7. A text line protocol with a CRC, and a short command allowlist

**What I chose.** `orbital-daq/2`: each line is compact JSON followed by `*` and a CRC-32 of the JSON. A sample line every 20 ms, a health line every second, a hello every 5 s. Since firmware 0.4.0 the PC may also send requests, but only from a short allowlist: `sessions`, `files`, `read`, `crc`, `put_config`, `cancel`. No command can stop or pause logging, flash firmware, delete a file or drive an output. The firmware tests its own request parser against 94 shared vectors at boot and switches the command channel off if any fails.

**The usual way.** `Serial.print` of CSV lines, free-form single-letter commands with no checksum, or a binary protocol such as MAVLink FTP.

**Pros.** Every line is readable in a serial monitor, and a corrupted line is rejected instead of plotted. Sessions come off the card while the logger keeps logging: measured on the board with firmware 0.4.1, a 67 MB session file (67,108,864 bytes) downloaded at 10.9 MB/s with the command-line tool and was byte-identical to the card copy (9.4 MB/s through the app). The rig's behaviour cannot be changed from the laptop.

**Cons.** Each 50 Hz line carries only the latest single sample of each sensor, with no averaging, so the live view aliases anything above 25 Hz. Downloads send base64 inside JSON, 1.39 times the raw bytes. Only one program can hold the COM port. Motor commands, when they come, will need rules of their own.

**Why.** I took the useful ideas from MAVLink FTP (request id, offsets, bursts, a whole-file CRC) without adding a second, binary protocol: the line CRC already covers integrity, and both directions stay readable.

**Where.** `usb_link.cpp`, `usb_protocol.h`, `cmd_proto.cpp`, `cmd_link.cpp`; `daq_protocol.py`, `serial_acquisition.py`, `tools/daqlink/`; [USB_PROTOCOL.md](USB_PROTOCOL.md).

### 8. A standard-library Python server inside a pywebview window

**What I chose.** Python's built-in `http.server`, listening only on `127.0.0.1:8767`, serving the pages in `web/`, shown in a pywebview 6.2.1 window (Microsoft Edge WebView2) with Edge app mode as a fallback. An optional single-file `OrbitalDAQ.exe` (about 16 MB) is built with PyInstaller.

**The usual way.** Flask or FastAPI with a browser tab, or an Electron or Qt desktop app.

**Pros.** The server's only runtime package is pyserial. Nothing needs the internet. One app covers checks, live view and review, and it shows the integrity counters of my own protocol. The live IMU view uses Server-Sent Events, which need no library on either side.

**Cons.** Fewer conveniences than a framework, and more UI code for me to maintain. The server has no login, so it must never be exposed beyond the local machine. The pinned package set is Windows and Python 3.13 only.

**Why.** It keeps the core installable with almost nothing, and pywebview put a native window around the existing web interface without rewriting it.

**Where.** `portable_server.py`, `tools/app/orbital_daq_app.py`, `web/`.

### 9. A pinned, project-local toolchain, `Setup.cmd` and the doctor

**What I chose.** arduino-cli 1.5.1 and Teensy core 1.62.0, installed inside the project folder (`.tools/`) and hash-checked. `Setup.cmd` builds `.venv` from `requirements-lock.txt`, 16 packages each pinned with a SHA-256 hash, then runs the doctor, which prints one PASS, FAIL or INFO line per check with a `fix:` line under each FAIL. Every firmware build records its HEX hashes in `docs/firmware-logger-build.json`, and the flash tool only uploads a HEX whose SHA-256 matches that record (otherwise it rebuilds first).

**The usual way.** The Arduino IDE with whatever versions are newest, and `pip install -r requirements.txt`.

**Pros.** A teammate builds the same firmware that was tested on the board: a rebuild from the pinned toolchain gave a HEX bit-identical to the recorded one. A tampered or changed package is refused. "It does not work on my laptop" becomes a named line with a fix.

**Cons.** Upgrading is a deliberate edit and rebuild. The firmware tools are about a 100 MB download and 1 GB on disk. The Teensy compiler cannot handle long Windows paths, so the project folder must be 56 characters or shorter.

**Why.** A newer core can change timing, USB behaviour or warnings, so the firmware a teammate builds should be the firmware the board was tested with. A teammate should only have to install Python and Git.

**Where.** `Setup.cmd`, `tools/setup_workspace.py`, `tools/setup_firmware_tools.py`, `tools/doctor.py`, `tools/compile_teensy_logger.py`, `tools/flash_teensy_logger.py`.

## Measured figures, and what they were measured on

The main figures above, and what each was measured on. Other numbers in this document are design values (rates, sizes, limits) taken from the code.

| Figure | Measured on |
|---|---|
| 43.7 min, 7,725,035 records, zero loss, ring peak 6,600 B | Real Teensy 4.1, `synth` build (firmware 0.1.0), SanDisk 32 GB card, 2026-11-22. SYNTHETIC data, no sensors |
| Drill IMU 889.50 Hz measured vs 889.63 Hz predicted, no counter gaps, 153,356 blocks | Real Teensy, `default` build 0.4.1, one ISM330DHCX on Wire1, session S00013, 2026-11-22 |
| Session download 10.9 MB/s, byte-identical | Real Teensy, firmware 0.4.1, a 67,108,864-byte file of session S00008, `tools.daqlink download` |
| Session download 9.4 MB/s | Real Teensy, firmware 0.4.1, session S00013 (78.5 MB) through the app's own server |
| Yaw drift 23.5 deg/min uncorrected, about 0.02 deg/min with the learned offset | Recorded data from the real board (S00013, 16.5 min at rest), replayed through the filter on the PC |
| About 55 kB/s of log data | Arithmetic from the record sizes at nominal rates, drill IMU at 1,666 Hz; the virtual logger measured 53.4 kB/s |
| Wire1 about 60% busy | Estimate from the bus-load model (59.8% nominal, 64.1% with conservative figures), not measured |

## Known limits and what I would change next

What is not proven yet:

- The NAU7802 load-cell ADCs and the load cells have not run on hardware. Load-cell and IMU calibration are tested on SYNTHETIC data only.
- Only one ISM330DHCX board has been tested (on Wire, then moved to Wire1). The second board, and both IMUs at once, are untested.
- The ACS37800 power sensor and the RPM/Hall input are untested.
- The soldered configuration (`drill_spi`, drill IMU at 1,666 Hz) has not run.
- The Stage A power-cut and stall tests have not run.
- Motor control and the drilling sequence exist only as a separate build (`ORBITAL_MOTOR=1`, 2026-12-01), tested on the PC against a simulated rig; it has never been flashed or wired, and there is no hardware E-stop yet. The default build drives no motor, step, direction or enable pin and is bit-identical to 0.4.1. See [USB_PROTOCOL.md, motor package](USB_PROTOCOL.md#motor-package-motor-builds-only-firmware-050-motor-provisional-not-run-on-hardware) and the motor rows of [DESIGN_CHOICES.md](DESIGN_CHOICES.md).

Known limits of what is built:

- The 50 Hz live line carries only the latest single sample of each sensor, so fast motion aliases. The live orientation view integrates fast turns in 20 ms steps.
- The orientation view is a display-only Mahony estimate on the PC. Roll and pitch come from gravity; yaw has no magnetometer, so it is relative and drifts. On recorded data from the real board (16.5 minutes at rest), yaw drifted 23.5 deg/min without the learned gyro offset and about 0.02 deg/min with it. It has not been checked with the board moving.
- Timestamps are late by up to one poll period, and the relative filter delay between the ADCs and the IMUs is not measured.
- The session being written cannot be downloaded until the next power-up.
- On the board, the first microSD start at boot has sometimes failed and the retry worked; the cause is not known. The hello reports the number of attempts.
- The firmware's sensor layer is fixed to the drilling rig's five roles and three parts.
- The `DAQCONFIG.TXT` parser and the command parser exist twice, in C and in Python. Shared test vectors keep them equal, but behaviour outside the vectors is checked only by reading the code.

What I would change next, in order:

1. Stage C: the NAU7802 boards on the bench, first without load cells, then with them, followed by a dead-weight calibration on real data.
2. A firmware change so each 50 Hz line carries a short summary of the samples since the last line (window means, or a delta angle for the IMUs) instead of the single latest sample.
3. The Stage A stall and power-cut tests, to measure the loss on a power cut instead of estimating it.
4. Soldering the drill IMU and moving to `drill_spi` at 1,666 Hz.

## Where to read more

| Document | For |
|---|---|
| [DESIGN_CHOICES.md](DESIGN_CHOICES.md) | the full table: usual practice, what this project does, why, and the cost, for every part |
| [USB_PROTOCOL.md](USB_PROTOCOL.md) | the live stream and the card commands, field by field |
| [LOG_FORMAT.md](LOG_FORMAT.md) | the ODL1 log format, the polling timestamp rule and `logcheck` |
| [SENSOR_CONFIG.md](SENSOR_CONFIG.md) | `DAQCONFIG.TXT`, the boot-time bus scan and the bus-load check |
| [BENCH_GUIDE.md](BENCH_GUIDE.md) | the practical bench manual |
| [HARDWARE_BRINGUP.md](HARDWARE_BRINGUP.md) | the stage-by-stage bring-up runbook |
