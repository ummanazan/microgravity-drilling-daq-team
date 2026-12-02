# Microgravity drilling DAQ

I built this data-acquisition system for a drilling experiment in reduced gravity. A Teensy 4.1 logger records IMUs, load cells and a power sensor to its microSD card; a Python server and desktop app (Orbital DAQ) handle live viewing and review; command-line tools cover bench checks and calibration. I wrote it as a general DAQ, and the drilling rig is its first user. This README is for the team members who wire, check and calibrate the bench kit. It is not flight-qualified hardware, and it has not yet been validated for a full drilling test. Why it is built this way: [docs/HOW_IT_WORKS.md](docs/HOW_IT_WORKS.md).

Team: Azan, Ake and Sophia. One bench kit, one person on it at a time.

## Status

What has run on the real Teensy 4.1, and what has only run in software (SYNTHETIC data, tests and the rehearsal) so far. Status as of 2026-12-02.

| Proven on the real board | Not yet proven |
|---|---|
| Logger firmware 0.4.1: 64-bit microsecond clock, binary microSD logging, USB live stream at 50 Hz with a CRC on every line. Zero-loss microSD logging shown with the SYNTH build (made-up data, no sensors): 43.7 min, 7,725,035 records, 2026-11-22 | Load-cell calibration on real data (the dead-weight tools are tested on SYNTHETIC data only) |
| One ISM330DHCX board on Wire (frame IMU position), no solder: stage-b PASS on sessions S00006 to S00008, measured rate within 0.01% of the rate the chip's own clock trim predicts | The second ISM330DHCX board (never tested), and both IMU boards at the same time |
| The same ISM330DHCX board moved to Wire1 (drill IMU position) with the real-sensor default build: stage-d PASS on session S00013 (2026-11-22): 153,356 blocks clean, no counter gaps, 889.50 Hz measured vs 889.63 Hz predicted by the chip's trim (+45, the same chip as on Wire) | IMU calibration on real data |
| Both NAU7802 load-cell ADCs with the two A-ST01 50 kg load cells: stage-c PASS on session S00026 (2026-12-02, on a Mac): rates within 0.4% of 320 Hz, no loss, noise about 0.04 N RMS, both cells respond to a push | ACS37800 power sensor and the RPM/Hall input |
| Sensor auto-detect at power-up and the `DAQCONFIG.TXT` sensor layout file on the card | The live IMU orientation view with the board moving (built and checked on recorded data only) |
| PC card commands: list sessions, download a session (about 11 MB/s, byte-identical to the card), send `DAQCONFIG.TXT` | Soldered parts: data-ready pins, drill IMU on SPI at 1,666 Hz |
| Compiling and flashing from Windows, and from a Mac (first flash on a real Mac 2026-12-02, `FLASH: PASS`) | The motor package (feed stepper and drill): built and run in simulation only, never on hardware. The hardware E-stop is not built |
| The desktop app and the PASS/FAIL bring-up checks | A full test run with every sensor and calibrated plots |

Bring-up on the board so far: stage A (bare Teensy and SD card) passed, one ISM330DHCX board passed the stage B check on Wire and, moved to Wire1, the stage D check, and stage C (both load cells) passed on 2026-12-02. The second IMU board and both IMUs together are untested, and stage E has not run on the board. The stages are described in [docs/HARDWARE_BRINGUP.md](docs/HARDWARE_BRINGUP.md); the step-by-step bench procedures are in [docs/LAB_WALKTHROUGH.md](docs/LAB_WALKTHROUGH.md).

## Lab walkthroughs

[docs/LAB_WALKTHROUGH.md](docs/LAB_WALKTHROUGH.md) holds numbered, Windows-and-Mac procedures for the bench, each with the wiring, the app clicks, the commands, what PASS looks like and what to write down:

1. [Stage C, both load cells](docs/LAB_WALKTHROUGH.md#walkthrough-1-stage-c-both-load-cells), exactly as it passed on 2026-12-02, with that night's numbers as the reference.
2. [Dead-weight calibration of both cells](docs/LAB_WALKTHROUGH.md#walkthrough-2-dead-weight-calibration-of-both-cells), with a check against a known mass.
3. [Motors](docs/LAB_WALKTHROUGH.md#walkthrough-3-motors-simulation-then-stages-m0-to-m4): simulation first, then stages M0 (power, E-stop, creep check) to M4 (drill in free air).

## Quick start (Windows)

1. Install **Python 3.13, 64-bit** from <https://www.python.org/downloads/> (the Windows installer; the default options are fine and include the `py` launcher).
2. Install **Git for Windows** from <https://git-scm.com/download/win> (default options are fine).
3. Clone the repository into a **short folder path, 56 characters or fewer**. The team copy is public on GitHub: `https://github.com/ummanazan/microgravity-drilling-daq-team.git`; write access comes from the team.

   ```powershell
   git clone <repository URL> C:\dev\microgravity-drilling-daq
   ```

   The Teensy compiler cannot handle long Windows paths; `Setup.cmd` and the doctor check this. The app itself works from any folder. To move the folder later, see the `folder path` row in [docs/READING_THE_CHECKS.md](docs/READING_THE_CHECKS.md#0-is-this-computer-set-up-setupcmd-and-the-doctor): a `.venv` cannot be moved, so moving means `Setup.cmd --recreate-venv` afterwards.
4. Double-click **`Setup.cmd`** in that folder. It creates `.venv`, installs the pinned and hash-checked packages from `requirements-lock.txt`, and asks whether to set up the firmware tools (about 100 MB download and 1 GB on disk; answer yes if you will compile or flash the Teensy). Everything stays inside the project folder. Running it again changes nothing.
5. Read the doctor result that `Setup.cmd` prints at the end. The last line should be `DOCTOR: PASS (n checks)`. INFO lines are fine (for example `teensy usb` while no board is plugged in). Each FAIL line has a `fix:` line under it. Details: [docs/READING_THE_CHECKS.md](docs/READING_THE_CHECKS.md), section 0.
6. Open the app: double-click **`Launch DAQ.cmd`**. A window titled "Orbital DAQ" opens with four tabs: Connect, Checks, Live and Review. Closing the window stops everything.
7. Try it without hardware: in the Connect tab choose **Virtual rig (simulation)** and press **Connect virtual rig**, then open the Live tab. The Review tab already holds one recorded run named "Example run (SYNTHETIC)". Everything simulated is labelled SYNTHETIC.

A single-file `OrbitalDAQ.exe` is optional. The `dist\` folder is not in Git, so build it yourself (PyInstaller is already in `.venv`; the result is `dist\app\OrbitalDAQ.exe`, about 16 MB):

```powershell
.venv\Scripts\python.exe tools\app\build_exe.py
```

Then work through [docs/BENCH_GUIDE.md](docs/BENCH_GUIDE.md) before touching the kit.

## On a Mac

Everything also runs on macOS, on Apple silicon or Intel: the host software (sensor checks, live view, review, session downloads and the calibration tools) and compiling and flashing the Teensy, with the macOS builds of the same pinned firmware toolchain (arduino-cli 1.5.1, Teensy core 1.62.0) and the same two safety questions before a flash. Verified on a real Mac (Apple silicon) on 2026-12-02: setup with the firmware tools, the first compile and flash (`FLASH: PASS`), and Stage C on both load cells.

1. Install **Python 3.13** from <https://www.python.org/downloads/> (the macOS 64-bit universal2 installer; the default options are fine). Setup looks for exactly this one, at `/Library/Frameworks/Python.framework/Versions/3.13/bin/python3`, before any `python3.13` on the PATH, so an older `python3` from Apple, Homebrew or conda does not get in the way.
2. Clone the repository anywhere (`git` comes with the Xcode Command Line Tools; macOS offers to install them the first time you type `git`). The folder length limit is a Windows compiler limit and does not apply here.

   ```sh
   git clone <repository URL> ~/dev/microgravity-drilling-daq
   ```

3. Double-click **`Setup.command`** in that folder (or run `./Setup.command` in Terminal from the folder). It creates `.venv`, installs the pinned, hash-checked packages from `requirements-lock-macos.txt` (pyserial and the desktop window, pywebview with its Cocoa/WebKit bridge), asks whether to set up the firmware tools (as `Setup.cmd` does: about 100 MB download and 1 GB in `.tools/arduino`; answer yes if this Mac will compile or flash the Teensy), and ends with the doctor. The last line should be `DOCTOR: PASS (n checks)`; `folder path` is INFO on a Mac, and `arduino-cli` and `teensy core` are PASS with the firmware tools or INFO without them. Running it again changes nothing.
4. Open the app: double-click **`Launch DAQ.command`**. A Terminal window opens with the app's log, then the "Orbital DAQ" window with the same four tabs. Closing the app window stops everything. If the native window cannot start, the app opens in the default browser instead.

If macOS refuses to open a `.command` file ("cannot be opened because it is from an unidentified developer"), the folder was downloaded through a browser rather than cloned, and macOS marked it as quarantined. Either right-click the file, choose **Open** and confirm once, or clear the mark for the whole folder in Terminal: `xattr -dr com.apple.quarantine <project folder>` (it removes only that download mark). A clone made with `git` is not marked.

On a Mac the commands below use `.venv/bin/python` instead of `.venv\Scripts\python.exe`, forward slashes in paths, and the Teensy's port is `/dev/cu.usbmodem...` instead of `COM4` (`ports` prints the exact name; each USB serial device also appears as `/dev/tty.usbmodem...`, which the tools ignore). For example: `.venv/bin/python -m tools.bringup listen --port /dev/cu.usbmodem123456701 --seconds 20`.

### Compiling and flashing on a Mac

In Terminal, from the project folder:

```sh
./Setup.command --firmware                                         # or: .venv/bin/python tools/setup_firmware_tools.py
.venv/bin/python tools/compile_teensy_logger.py --variant default --skip-wextra
.venv/bin/python tools/flash_teensy_logger.py --variant default    # prints the plan only
.venv/bin/python tools/flash_teensy_logger.py --variant default --i-have-the-board
```

The first flash on a real Mac (2026-12-02) was `.venv/bin/python tools/flash_teensy_logger.py --variant default --rebuild --i-have-the-board`, answers `yes` then `no`, and it ended `FLASH: PASS`; the Teensy Loader app opens and programs the board. A HEX built on the Mac has a different SHA-256 from the one built on Windows, so compare hashes only with the computer that built the file.

If `./Setup.command --firmware` stops with `SSL: CERTIFICATE_VERIFY_FAILED` (python.org's Python has no certificates of its own until its "Install Certificates.command" runs), setup retries once with the certificates macOS ships in `/etc/ssl/cert.pem`; the archive is still refused unless its SHA-256 matches the pin. If it still fails it prints a `Firmware tools: FAIL:` line with the fix. What worked on 2026-12-02: `SSL_CERT_FILE=/etc/ssl/cert.pem ./Setup.command --firmware`.

Setup downloads the macOS arduino-cli archive (ARM64 on Apple silicon, 64bit on Intel) from the official GitHub release and refuses it unless its SHA-256 matches the pin, then lets arduino-cli install Teensy core 1.62.0 from PJRC's index, which checks every archive's checksum. It reports which CPU types the Teensy loader tools contain; on Apple silicon, tools built only for Intel run through Rosetta 2 (setup and the doctor say if Rosetta is missing). The flash script asks the same two questions as on Windows (USB cable the only power source: `yes`; any motor driver connected: `no`) and then runs the Teensy core's own uploader, which opens the Teensy Loader app. A HEX built elsewhere can be flashed with `--hex <file> [--hex-sha256 <hash>]` instead of `--variant`.

## How it works

```mermaid
flowchart TD
    sensors["Sensors on three I2C buses<br/>2 IMUs, 2 load-cell ADCs, power meter"] --> teensy["Teensy 4.1<br/>logger firmware"]
    hall["Hall sensor input<br/>pin 2, optional"] --> teensy
    teensy -->|"binary log, always on from power-up"| sd["microSD card<br/>primary record"]
    teensy -->|"USB: orbital-daq/2 lines at 50 Hz, CRC-32 on each"| server["PC server<br/>portable_server.py"]
    server --> app["Desktop app<br/>Connect, Checks, Live, Review"]
    server -->|"host recording"| runs["Runs folder on the PC"]
    runs --> app
    teensy -->|"session download over USB<br/>tools.daqlink or Connect tab"| session["Session folder on the PC"]
    sd -.->|"card reader, fallback"| session
    session --> checks["Stage checks<br/>tools.bringup, also the Checks tab"]
    session --> logcheck["Log check and CSV export<br/>tools.daqlog.logcheck"]
    session --> cal["Calibration<br/>tools.daqcal"]
    cal --> out["Calibrated CSV<br/>N, N m, g, deg/s"]
```

- The microSD card is the record of truth. The Teensy logs raw sensor counts from power-up to power-off in a block format with a CRC on every 512-byte block and syncs the file once a second, so a power cut loses at most about the last second ([docs/LOG_FORMAT.md](docs/LOG_FORMAT.md)).
- The USB stream is a live view only. It sends the latest raw sample of each sensor 50 times a second as one line of JSON with a CRC-32; the PC rejects any line whose CRC does not match ([docs/USB_PROTOCOL.md](docs/USB_PROTOCOL.md)). If the PC disconnects, logging continues.
- The PC never sends flash or delete commands over USB, and no command stops or pauses logging. The logger accepts a short allowlist: list sessions, download a session, send `DAQCONFIG.TXT` (applied at the next power-up). Only the motor builds also accept the motor commands of the Drill tab ([Motor package](#motor-package)).
- Calibration is never applied on the Teensy. Conversion from counts to physical units happens on the PC from calibration files, so a better calibration later only means re-running the tool ([docs/CALIBRATION.md](docs/CALIBRATION.md)).

## Firmware builds

The logger firmware comes in seven builds of the same source. Flash the first four with `.venv\Scripts\python.exe tools\flash_teensy_logger.py --variant <build>` (on its own it only prints the plan). The full table, with what each build proves and whether it has run on the board, is in [docs/HOW_IT_WORKS.md](docs/HOW_IT_WORKS.md#firmware-builds).

| Build | Purpose | When to use it |
|---|---|---|
| `default` | real sensors by status polling, no soldering; drill IMU on Wire1 at 833 Hz | stages B to E and normal bench work |
| `synth` | generated SYNTHETIC data through the real logging path, no sensors | stage A: bare Teensy and SD card |
| `stall_synth` | `synth` plus a deliberate 250 ms SD pause every 10 s | the stage A stall test |
| `drill_spi` | drill IMU on SPI at 1,666 Hz | only after the drill IMU board is soldered |
| `motor` | `default` plus the motor package (feed stepper and drill), both limit switches wired | motor stages M1 to M4, with the team go-ahead for each |
| `motor_nolimits` | the motor package without limit switches (soft limits only, no homing) | a first feed jog before the switches are mounted |
| `motor_estop` | `motor` plus the hardware E-stop sense input on pin 27 | once the E-stop is built and wired |

The flash tool does not list the three motor builds on purpose: compile one with `tools\compile_teensy_logger.py --variant <build>` and flash its HEX with `--hex <file> --hex-sha256 <hash>`, as [the motor walkthrough](docs/LAB_WALKTHROUGH.md#flash-the-motor-build) shows. None of them has run on hardware yet.

`listen` shows which build is running: its `Hello` line gives the firmware version (`0.5.0-motor` for the motor builds) and `provenance LIVE` (real sensors) or `SYNTHETIC`.

## Motor package

The motor builds let the Teensy drive the vertical feed (a CL57T closed-loop stepper driver on an SFU1605 ball screw) and the drill (a BLD-510B brushless driver) from the app's **Drill** tab, while it keeps logging every sensor. The run sequence (home, approach, feed, dwell, retract) runs on the Teensy; the app sends checked parameters, and the Teensy refuses anything above the ceilings compiled into `firmware/orbital_daq_logger/motor_config.h`.

- **Simulation first.** Start the app with a simulated rig and learn the controls before any hardware: `$env:ORBITAL_SIM_MOTOR = '1'; .venv\Scripts\python.exe tools\app\orbital_daq_app.py` (Mac: `ORBITAL_SIM_MOTOR=1 .venv/bin/python tools/app/orbital_daq_app.py`), then Connect tab, port `SIM-MOTOR`. Everything there is SYNTHETIC.
- **STOP** is the red bar on every tab (click, Space or Esc). It latches STOPPED with the drill off and the feed driver still holding, because the vertical carriage would slide down if the feed driver lost power. Losing the PC (every app window closed, a pulled cable) stops the motors within about 4 s at most.
- **Not proven:** the motor firmware has never run on hardware, and the hardware E-stop is not built. Until it is, the hardware stop is the bench supply's output switch, with a hand on it.
- **Each hardware stage (M0 to M4) needs a team go-ahead before it starts.** The order, wiring and checks are in [docs/LAB_WALKTHROUGH.md, walkthrough 3](docs/LAB_WALKTHROUGH.md#walkthrough-3-motors-simulation-then-stages-m0-to-m4); pins and unverified values in [docs/WIRING_BENCH.md](docs/WIRING_BENCH.md#motor-package-wiring-provisional-motor-build-only).

## Everyday tasks

All commands run in PowerShell from the project folder. `COM4` and the session names are examples; `ports` prints the real COM name. On a Mac, see [On a Mac](#on-a-mac) for the equivalent spelling (Terminal, `.venv/bin/python`, `/dev/cu.usbmodem...`), including the flash command.

| Task | Command | Details |
|---|---|---|
| Check this computer | `.venv\Scripts\python.exe -m tools.doctor` | [READING_THE_CHECKS](docs/READING_THE_CHECKS.md#0-is-this-computer-set-up-setupcmd-and-the-doctor) |
| Run the software tests | `.venv\Scripts\python.exe -m unittest discover -s tests` | about 3 minutes |
| Rehearse the whole pipeline on SYNTHETIC data | `.venv\Scripts\python.exe tools\rehearse.py` | ends `REHEARSAL: PASS (17/17 steps passed)` |
| Find the Teensy (never opens a port) | `.venv\Scripts\python.exe -m tools.bringup ports` | [BENCH_GUIDE](docs/BENCH_GUIDE.md#running-a-check) |
| Check the live stream for 20 s | `.venv\Scripts\python.exe -m tools.bringup listen --port COM4 --seconds 20` | [READING_THE_CHECKS](docs/READING_THE_CHECKS.md#3-live-check-listen) |
| List sessions on the card | `.venv\Scripts\python.exe -m tools.daqlink sessions --port COM4` | [BENCH_GUIDE](docs/BENCH_GUIDE.md#recording-and-downloading-a-session) |
| Download a session over USB | `.venv\Scripts\python.exe -m tools.daqlink download S00008_56a45d72 --port COM4` | [BENCH_GUIDE](docs/BENCH_GUIDE.md#recording-and-downloading-a-session) |
| Run a stage check on a session | `.venv\Scripts\python.exe -m tools.bringup stage-b --session <session folder>` | [HARDWARE_BRINGUP](docs/HARDWARE_BRINGUP.md) |
| Check a log and export CSV | `.venv\Scripts\python.exe -m tools.daqlog.logcheck <session folder> --csv-dir <folder>` | [LOG_FORMAT](docs/LOG_FORMAT.md) |
| Write a sensor layout file for the card | `.venv\Scripts\python.exe -m tools.daqconfig generate microgravity --out F:\DAQCONFIG.TXT` | [SENSOR_CONFIG](docs/SENSOR_CONFIG.md) |
| Calibrate a load cell | `.venv\Scripts\python.exe -m tools.daqcal.loadcell <table.csv> --channel axial_adc --session <session folder> --out axial.json` | [BENCH_GUIDE](docs/BENCH_GUIDE.md#wiring-and-calibrating-a-load-cell) |
| Apply calibrations to a session | `.venv\Scripts\python.exe -m tools.daqcal.apply <session folder> --cal axial.json --out <folder>` | [CALIBRATION](docs/CALIBRATION.md) |
| Show the flash plan (flashes nothing) | `.venv\Scripts\python.exe tools\flash_teensy_logger.py --variant default` | [HARDWARE_BRINGUP](docs/HARDWARE_BRINGUP.md#approval-scope-for-flashing) |
| Try the motor controls on a simulated rig | `$env:ORBITAL_SIM_MOTOR = '1'; .venv\Scripts\python.exe tools\app\orbital_daq_app.py` | [LAB_WALKTHROUGH](docs/LAB_WALKTHROUGH.md#step-0-try-everything-in-simulation-first) |

Close the app's USB connection before running `listen` or `tools.daqlink` from PowerShell: only one program can hold the Teensy's port. The app's Checks tab and its "Card on the Teensy" section reuse the app's own connection instead.

## Where files go

| What | Default location |
|---|---|
| Host recordings from the app | `C:\Users\<you>\OrbitalDAQ\runs` (Settings in the app shows and changes it) |
| Sessions (USB downloads, card-reader copies, and the Checks tab's default sessions folder) | `C:\Users\<you>\OrbitalDAQ\sessions`, beside `runs` (it follows the data folder if you change it) |
| Bring-up check results (JSON) | session checks: a `bringup` folder inside the session folder; `ports`, `listen`, the push test and flash records: `C:\Users\<you>\OrbitalDAQ-bringup`; `--out` overrides both |
| Calibration tables and files | `C:\Users\<you>\OrbitalDAQ-cal`, named with date and channel (team convention; nothing enforces it) |
| App log and window settings | `%LOCALAPPDATA%\OrbitalDAQ` |

On a Mac the same folders sit in your home folder (`~/OrbitalDAQ/runs`, `~/OrbitalDAQ/sessions`, `~/OrbitalDAQ-bringup`, `~/OrbitalDAQ-cal`), and the app's window settings and saved data-folder choice are in `~/Library/Application Support/OrbitalDAQ`.

None of these are inside the repository, so test data never ends up in Git; never commit sessions, results or calibration files. `.env.example` lists optional settings such as `DAQ_DATA_DIR` and `DAQ_PORT` (default 8767).

## Folder map

| Path | Contents |
|---|---|
| `Setup.cmd`, `Launch DAQ.cmd` | one-time setup, and the app launcher (Windows) |
| `Setup.command`, `Launch DAQ.command` | the same two on a Mac |
| `requirements-lock.txt`, `requirements-lock-macos.txt`, `requirements.txt` | pinned packages with hashes for Windows and for macOS (used by setup); the server's own minimum (pyserial) |
| `portable_server.py` | local HTTP server for the app, loopback only (port 8767) |
| `serial_acquisition.py`, `daq_protocol.py`, `controller_registry.py` | USB reader, stream validation, and the choice between USB device and virtual rig |
| `portable_daq.py`, `media_store.py` | run storage, replay, CSV import and export; video clips attached to runs |
| `virtual_controller.py`, `imu_orientation.py`, `daq_settings.py` | virtual rig, IMU attitude estimate for the Live view, settings |
| `firmware/orbital_daq_logger/` | the Teensy 4.1 logger (Arduino sketch; pins in `pins.h`) |
| `firmware/teensy_usb_link_probe/` | an earlier USB link test sketch |
| `tools/bringup/` | stage checks A to E, `ports` and `listen` |
| `tools/daqlink/` | card commands over USB: info, sessions, download, put-config, compare |
| `tools/daqlog/` | log reader, `logcheck`, and the virtual logger that writes SYNTHETIC sessions |
| `tools/daqcal/` | load-cell and IMU calibration, inertial correction, apply |
| `tools/daqconfig/` | `DAQCONFIG.TXT` checker and generator (same rules as the firmware) |
| `tools/app/` | desktop window entry point and the exe build |
| `tools/*.py` | setup, doctor, rehearsal, firmware compile and flash, packaging |
| `web/` | the app's pages (HTML, CSS, JavaScript; no internet needed) |
| `projects/` | experiment definitions: `microgravity.json`, `bench.json` |
| `hardware/` | bench wiring profile, calibration templates, example telemetry |
| `tests/` | unit tests (`test_*.py`) and browser check scripts |
| `docs/` | the documents listed below |

## Documentation

| Document | Read it for |
|---|---|
| [docs/HOW_IT_WORKS.md](docs/HOW_IT_WORKS.md) | read this first: what the system is, what each firmware build does, and why it is built this way |
| [docs/BENCH_GUIDE.md](docs/BENCH_GUIDE.md) | the practical bench manual: kit, plugging in, checks, downloads, load-cell calibration, what to do on FAIL |
| [docs/LAB_WALKTHROUGH.md](docs/LAB_WALKTHROUGH.md) | numbered bench procedures for Windows and Mac: Stage C load cells, dead-weight calibration, motors M0 to M4 |
| [docs/HARDWARE_BRINGUP.md](docs/HARDWARE_BRINGUP.md) | the step-by-step runbook for bring-up stages A to E |
| [docs/WIRING_BENCH.md](docs/WIRING_BENCH.md) | pin tables, bus layout and the bus-load budget |
| [docs/READING_THE_CHECKS.md](docs/READING_THE_CHECKS.md) | every check line explained, with healthy values |
| [docs/CALIBRATION.md](docs/CALIBRATION.md) | calibration procedures, file formats, thresholds and commands |
| [docs/SENSOR_CONFIG.md](docs/SENSOR_CONFIG.md) | the `DAQCONFIG.TXT` format and every message it can produce |
| [docs/LOG_FORMAT.md](docs/LOG_FORMAT.md) | the microSD log format (ODL1) and `logcheck` |
| [docs/USB_PROTOCOL.md](docs/USB_PROTOCOL.md) | the USB live stream (orbital-daq/2) and the card commands |
| [docs/DESIGN_CHOICES.md](docs/DESIGN_CHOICES.md) | usual practice compared with what this project does, and why |
| [docs/DAQ_FROM_FIRST_PRINCIPLES.md](docs/DAQ_FROM_FIRST_PRINCIPLES.md) | background on each sensor and on data acquisition in general |
| [CONTRIBUTING.md](CONTRIBUTING.md) | team rules: the kit, flashing, checks to run before pushing, commits, bench results and reporting a FAIL |
| [docs/firmware-logger-build.json](docs/firmware-logger-build.json) | the build record (hashes) of the firmware files the flash script uses |

## Glossary

| Term | Meaning |
|---|---|
| Teensy 4.1 | the microcontroller board that runs the logger; 3.3 V I/O, not 5 V tolerant |
| I2C | a two-wire bus (SDA data, SCL clock) shared by several sensors, each with its own address |
| STEMMA QT / Qwiic | the 4-wire plug-in cable system on the sensor boards: 3.3 V, GND, SDA, SCL; no soldering |
| Wire, Wire1, Wire2 | the Teensy's three I2C buses (pins 18/19, 17/16, 25/24); `DAQCONFIG.TXT` calls them `wire0`, `wire1`, `wire2` |
| ISM330DHCX | the 6-axis IMU (accelerometer and gyroscope) on the Adafruit 4502 board; one "frame" IMU, one "drill" IMU |
| NAU7802 | the 24-bit load-cell ADC on the Adafruit 4538 board; one for the axial cell, one for the torque cell |
| ACS37800 | the voltage, current and power sensor on the SparkFun Qwiic power meter |
| Session | one power-up of the logger: a folder `ODL\S#####_xxxxxxxx` on the card holding `SEG####.odl` files |
| ODL1 | the binary microSD log format |
| SYNTHETIC | generated data, never a measurement; labelled in every file and screen. REAL or LIVE means measured. ABSENT means a sensor was not found |
| SYNTH build, default build | firmware variants: SYNTH makes up data without sensors (stage A); default reads the real sensors |
| orbital-daq/2 | the USB live stream: one JSON line per sample time at 50 Hz, each with a CRC |
| orbital-cmd | the small set of PC card commands the logger accepts (firmware 0.4.0 and later) |
| CRC-32 | a checksum; a line or block whose CRC does not match is rejected, never converted |
| Doctor | `python -m tools.doctor`: checks that this computer is set up; changes nothing |
| Stage A to E | bring-up steps: A Teensy and SD card, B frame IMU, C load cells, D drill IMU, E power sensor and Hall/RPM input |
| `DAQCONFIG.TXT` | optional text file at the card root that says which sensor is on which bus; read at power-up |
| Host recording, run | a recording made by the app on the PC from the live stream; separate from the card's session |
| Rehearsal | `tools\rehearse.py`: the full pipeline on SYNTHETIC data, no hardware |

## Safety rules

1. Unplug USB before touching any wire. The Teensy is powered only by USB on the bench.
2. 3.3 V only: power sensor boards from a Teensy 3.3V pin, never from VIN or 5V. Teensy 4.1 pins are not 5 V tolerant.
3. Flash firmware only on USB power with no motor driver connected (team rule, 2026-11-15). Flashing a motor build and each motor stage (M0 to M4) need a team go-ahead first; until the hardware E-stop is built, keep a hand on the bench supply's output switch whenever it is on.
4. Nothing on the ACS37800 high-current terminals, and no mains or high-energy circuits.
5. One stage at a time, and one person on the kit at a time.
6. Keep the server local: it listens only on 127.0.0.1 and has no login, so never expose it to a network.

More, with reasons, in [docs/BENCH_GUIDE.md](docs/BENCH_GUIDE.md#what-can-damage-parts-or-data).
