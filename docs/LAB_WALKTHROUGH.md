# Lab walkthroughs

Step-by-step procedures for the bench, written so that one person can follow them alone, on Windows or on a Mac. Each part says what to lay out, the rules, the exact wiring, the exact app clicks and terminal commands, what a PASS looks like, what is expected to FAIL at that point, what to do on a FAIL, and what to write down.

| Walkthrough | Status |
|---|---|
| [1. Stage C: both load cells](#walkthrough-1-stage-c-both-load-cells) | passed on the real board on 2026-12-02 (session S00026, `RESULT: PASS (0 failed, 0 warnings)`) |
| [2. Dead-weight calibration of both cells](#walkthrough-2-dead-weight-calibration-of-both-cells) | never run on real cells; the tools are tested on SYNTHETIC data only |
| [3. Motors: simulation, then stages M0 to M4](#walkthrough-3-motors-simulation-then-stages-m0-to-m4) | motor firmware never run on hardware; the E-stop is not built yet |

The background for each step is in [BENCH_GUIDE.md](BENCH_GUIDE.md), [WIRING_BENCH.md](WIRING_BENCH.md), [CALIBRATION.md](CALIBRATION.md) and [READING_THE_CHECKS.md](READING_THE_CHECKS.md). This file is the order to do things in.

## Before any walkthrough

### Rules for every step

1. **Unplug USB before any wiring change.** The Teensy is powered by USB; a wire brushing the wrong pin while powered can short a supply.
2. **Red to 3.3 V only.** Every sensor board takes power from a Teensy **3V3** pin. Never connect the Teensy's VIN or 5V pin to a sensor or to a Teensy I/O pin: Teensy 4.1 pins are not 5 V tolerant.
3. One step at a time. Do not start the next step until the current one passes.
4. If a step fails twice after following its `Next:` line, stop and report the saved JSON result (`Saved:` line). Do not improvise wiring changes.
5. One person on the kit at a time. Whoever has it is the only person who wires, flashes or handles the microSD card.
6. Write down what each step asks for, in your own notes, as you go.

### Windows or Mac: how to type the commands

Every command below is given twice. Run them from the project folder.

| | Windows | Mac |
|---|---|---|
| Where | PowerShell | Terminal |
| Python | `.venv\Scripts\python.exe` | `.venv/bin/python` |
| Teensy port (from `ports`) | `COM4` (example) | `/dev/cu.usbmodem<digits>` |
| Sessions folder | `C:\Users\<you>\OrbitalDAQ\sessions` | `~/OrbitalDAQ/sessions` |
| Calibration folder | `C:\Users\<you>\OrbitalDAQ-cal` | `~/OrbitalDAQ-cal` |
| Open the app | double-click `Launch DAQ.cmd` | double-click `Launch DAQ.command` |

### The computer is ready

The doctor must end with `DOCTOR: PASS (n checks)`:

```powershell
.venv\Scripts\python.exe -m tools.doctor
```

```sh
.venv/bin/python -m tools.doctor
```

If you will flash the Teensy, the `arduino-cli` and `teensy core` lines must be PASS. If they are INFO, set up the firmware tools once: `Setup.cmd --firmware` (Windows) or `./Setup.command --firmware` (Mac). On a Mac this can stop on a certificate error; see [Mac notes](#mac-notes-learned-on-2026-12-02).

Only one program can hold the Teensy's port. Close the app's USB connection (Connect tab, **Disconnect**) before running a terminal command that opens the port (`listen`, `stage-c --port`, `tools.daqlink`). The app's Checks tab and "Card on the Teensy" use the app's own connection instead.

### Connecting in the app (used in every walkthrough)

1. Open the app. It shows four tabs: Connect, Checks, Live, Review.
2. **Connect** tab: choose **USB device**.
3. Press **Refresh ports**. Under "Detected serial devices" the Teensy is selected by itself (USB ID 16C0:0483).
4. Tick the box "I identified this port and isolated motion hardware...".
5. Press **Connect and listen**. "CONNECTION STATE" turns to `STREAMING` within about 5 s.

---

## Walkthrough 1: Stage C, both load cells

This is exactly how Stage C went on 2026-12-02, when it passed. Use the numbers from that night as the reference for "good".

### Lay out

- Teensy 4.1 with the microSD card pushed in, a USB data cable.
- Two Adafruit NAU7802 boards (product 4538): label one "axial", one "torque" with tape.
- Two STEMMA QT cables with pin ends on the Teensy side.
- The drill IMU (ISM330DHCX labelled "drill") and its STEMMA QT cable, if it stays on Wire1.
- Two S-type load cells "A-ST01", 50 kg, 2.0 mV/V (red E+, black E-, green A+, white A-, from the label).
- A small screwdriver for the terminal blocks, a multimeter, a phone stopwatch.

### Part 0: the right firmware

Stage C needs the real-sensor **default** build, from 2026-12-02 or later (it wakes the NAU7802 before reading its identity; older builds report `WRONG_ID`). If you are not sure what is on the board, flash it. USB power only, nothing else wired:

```powershell
.venv\Scripts\python.exe tools\flash_teensy_logger.py --variant default --i-have-the-board
```

```sh
.venv/bin/python tools/flash_teensy_logger.py --variant default --i-have-the-board
```

Answer `yes` (USB is the only power source), then `no` (no motor driver). PASS: `FLASH: PASS (uploader exit 0). The Teensy reboots into the logger.` If the Teensy Loader window waits, press the white button on the Teensy once.

### Part 1: the ADC boards, no load cells yet

1. Unplug USB.
2. Wire the axial ADC to Wire1 and the torque ADC to Wire2:

   | Board | Teensy pin | Wire colour | Board pin |
   |---|---|---|---|
   | axial NAU7802 | 3V3 | red | VIN |
   | axial NAU7802 | GND | black | GND |
   | axial NAU7802 | 17 (Wire1 SDA) | blue | SDA |
   | axial NAU7802 | 16 (Wire1 SCL) | yellow | SCL |
   | torque NAU7802 | 3V3 | red | VIN |
   | torque NAU7802 | GND | black | GND |
   | torque NAU7802 | 25 (Wire2 SDA) | blue | SDA |
   | torque NAU7802 | 24 (Wire2 SCL) | yellow | SCL |

   Find each pin by its printed number on the PJRC Teensy 4.1 pin card, not by counting. Pins 24 and 25 are further along the board edge than pin 12.
3. The drill IMU chains through the axial board's second STEMMA QT connector (Teensy, axial ADC, drill IMU on one Wire1 chain). Nothing on DRDY, nothing on the boards' AV pin, nothing in the screw terminals yet.
4. Plug in USB and connect in the app ([Connecting in the app](#connecting-in-the-app-used-in-every-walkthrough)).
5. Connect tab, "Sensor map" table. **PASS looks like:**

   | Sensor (role) | Bus and Teensy pins | Address | Rate | Status |
   |---|---|---|---|---|
   | Axial load cell ADC (axial_adc) | wire1 (Wire1, SDA 17 / SCL 16) | 0x2A | 320 Hz | FOUND |
   | Torque load cell ADC (torque_adc) | wire2 (Wire2, SDA 25 / SCL 24) | 0x2A | 320 Hz | FOUND |

6. **Checks** tab: pick **Stage C** in the list on the left. Under "Listen check (data link)" press **Run listen check**. Or, with the app disconnected:

   ```powershell
   .venv\Scripts\python.exe -m tools.bringup listen --port COM4 --seconds 20 --expect axial_adc,torque_adc
   ```

   ```sh
   .venv/bin/python -m tools.bringup listen --port /dev/cu.usbmodem<digits> --seconds 20 --expect axial_adc,torque_adc
   ```

   **PASS looks like** (lines from the check): `PASS  axial load cell ADC live  REAL, values arriving ...`, the same for the torque ADC, `PASS  Missed samples  no suspected missed samples on the polled sensors`, `PASS  Logger loss  drops 0, sd_errors 0`, and `RESULT: PASS`. On 2026-12-02: both ADCs found at 320 Hz, 0 missed samples, I2C errors 0, 0, 0, one USB line dropped (a WARN on the USB view only; the microSD card has every sample), SD max write 43.1 ms.

**Expected at this point.** The inputs are open, so the readings float. If you also run the optional session check with `--no-push`, the `offset` and `noise` lines may FAIL here, and only here. Identity, gain, rate and loss must still PASS.

**If it fails.** `ABSENT`: reseat the STEMMA QT cable, check SDA and SCL are not swapped, check the board's power LED. `WRONG_ID`: old firmware, do Part 0. Found on the wrong bus: the Sensor map and the `I2C scan` line say where it answered; move the cable to the pins in the table.

**Write down:** the session number in the listen output (`logging to session S000NN`), the RESULT line.

### Part 2: check each cell with a multimeter, then wire it

1. Unplug USB. The cell stays disconnected from the board for the meter check.
2. Multimeter on resistance (the 2 kOhm range if it has ranges). Measure on the cell's own wires:

   | Wires | Expected (label) | Measured 2026-12-02 (one cell) |
   |---|---|---|
   | red to black (excitation) | 380 plus or minus 10 ohm | 383 ohm |
   | green to white (signal) | 350 plus or minus 5 ohm | 352 ohm |

   `OL` (open) or a reading near 0 ohm means a broken or shorted wire or a damaged cell: stop and report it. A reading far from these values usually means you are on the wrong pair. Measure both cells (the second one has not been measured yet).
3. Wire each cell into the screw terminal of its NAU7802 board:

   | Terminal | Wire |
   |---|---|
   | E+ | red |
   | E- | black |
   | A+ | green |
   | A- | white |
   | B+, B- | leave empty |

   Tighten the screws and tug each wire gently.

**Write down:** both resistances for both cells.

### Part 3: push test

How to push: an S-type cell measures force along the line through its two threaded holes. Load it end to end: for example stand it on the table on one end and press straight down on the other end (a bolt in the top threaded hole helps). Never push on its side.

1. Plug in USB, connect in the app.
2. **Checks** tab, **Stage C**, "Guided push test (data link)": Cells **Both cells (axial, then torque)**, press **Start push test**. The page checks the stream for 5 s, then counts down "Hands OFF the axial load cell", then "PUSH the axial load cell now and hold". Push firmly and hold until the count ends. Then the same for the torque cell.

   Or with the app disconnected (it prints "Hands OFF" and "PUSH NOW" for each cell):

   ```powershell
   .venv\Scripts\python.exe -m tools.bringup stage-c --port COM4
   ```

   ```sh
   .venv/bin/python -m tools.bringup stage-c --port /dev/cu.usbmodem<digits>
   ```

3. **PASS rule:** each cell's reading changes by at least 1000 counts and at least 20 times its resting noise. Readings that go **down** when pushed are fine: the calibration takes the sign.

   On 2026-12-02: axial change -859019 counts with resting noise 378 (needed 7560), torque -520707 counts with noise 430 (needed 8600). Both PASS.

**If it fails.** No change on one cell: check its four wires and which board it goes to (the pushed cell may be wired to the other ADC). A small change: push harder, straight along the axis.

**Write down:** the change and the noise for each cell.

### Part 4: recorded session and the session check

The logger records from power-up to power-off, so each power-up is one session. You need a fresh session that holds exactly this sequence.

1. Unplug USB (this ends the current session). Have the stopwatch ready.
2. Plug USB in and start the stopwatch at once. A new session starts recording.
3. Do the timed sequence, hands off the bench except for the pushes:

   | Time | Do |
   |---|---|
   | 0 to 10 s | hands off, nothing touches the cells |
   | 10 to 13 s | push the axial cell end to end, firmly |
   | 13 to 16 s | released, hands off |
   | 16 to 19 s | push the torque cell end to end, firmly |
   | 19 to 29 s | released, hands off |
   | after 29 s | unplug USB |

4. Plug USB back in (this starts another session; the one you just recorded is now closed).
5. Connect in the app. In **Card on the Teensy** the sessions are listed by themselves after connecting (if the table still says "No list yet", press **List sessions**). The newest session is marked "being written now"; that is the one you just started by plugging in. Press **Download** on the row just below it, marked "closed". Wait for `Downloaded S000NN_... to ...: ... MB, ...`.
6. **Checks** tab, **Stage C**, "Session check (folder copied off the microSD card)":
   - "Session folder (newest first)": pick the session you just downloaded (press **Refresh session list** if it is not there).
   - "Cells": **Both cells**.
   - "Cell capacity, N (optional)": `490` (50 kg x 9.81 m/s^2).
   - "Cell output, mV/V": `2`.
   - Leave "Skip the push-response check" unticked.
   - Press **Run session check**.

   The same from the terminal (no connection needed, it reads the downloaded folder):

   ```powershell
   .venv\Scripts\python.exe -m tools.bringup stage-c --session C:\Users\<you>\OrbitalDAQ\sessions\S000NN_xxxxxxxx --capacity-n 490
   ```

   ```sh
   .venv/bin/python -m tools.bringup stage-c --session ~/OrbitalDAQ/sessions/S000NN_xxxxxxxx --capacity-n 490
   ```

**Good looks like** (session S00026_c04b7db7, 2026-12-02):

| Item | Axial | Torque |
|---|---|---|
| identity | REVISION_ID 0x0F | REVISION_ID 0x0F |
| config readback | gain 128, 320 SPS, LDO 3.0 V | gain 128, 320 SPS, LDO 3.0 V |
| rate | -0.34% from 320 Hz | -0.02% from 320 Hz |
| loss | no counter gaps, no drop notices | same |
| noise | about 0.043 N RMS for a 490 N cell | about 0.041 N RMS |
| push response | went down when pushed | went down when pushed |
| result | `RESULT: PASS (0 failed, 0 warnings)` | |

The rate passes within 2%; between 0.5% and 2% is a WARN that still passes.

**If it fails.** Push response FAIL: the push was outside the 10 s rest window or too soft; record again. Offset near the end of the range: a bridge wire is loose or two colours are swapped. Noise WARN or FAIL: tighten the terminal screws, keep the cell cables away from the charger and the USB cable. The full FAIL table is in [BENCH_GUIDE.md](BENCH_GUIDE.md#what-to-do-on-fail).

**Write down:** the session name, the RESULT line, the `Saved:` path of the JSON result, the rate and noise of each cell.

---

## Walkthrough 2: dead-weight calibration of both cells

Turns raw counts into newtons (axial) and newton metres (torque). Nothing is sent to the Teensy; everything runs on the computer from a recorded session. Not yet run on the real cells, so the default limits (0.5 N residual axial, 0.02 N m torque, 1% hold-out) may turn out to be too tight or too loose; report what you get. Do Walkthrough 1 first: calibrating a cell that fails Stage C is wasted effort.

### Lay out

- The kit wired and passing as at the end of Walkthrough 1 (default build).
- Known masses, enough for **five or more load steps** from zero to the top of the range you need (for example 0, 2, 5, 10, 15, 20 kg if the test forces reach about 200 N; an example only). The top load is the largest force the drilling test will put on the cell; ask the team lead if that number is not known yet. Never above 50 kg (490 N) on these cells; 150% of that damages them.
- A scale you trust. Weigh **every mass and the hanger or hook** that carries them, and write down the measured mass, not the number stamped on it.
- A rigid mount for the cell and a way to load it end to end: an eye bolt or hook screwed into the threaded hole on the loaded end, or a flat plate on it for stacking masses.
- For the torque cell: a rigid lever arm and a ruler or calipers to measure its length.
- A spreadsheet program, the phone stopwatch, and paper for the load log.

### How to load each cell

- **Axial cell:** mount it the way the experiment loads it, so the force goes through both threaded holes along one line and nothing else carries part of it. If the drill pushes on it in the experiment, load it the same way (compression, masses stacked on a plate on top). If you can only hang masses below it (tension), the result is a tension calibration: say so in `--note` and tell the team lead before using it on compression data.
- **Torque cell:** mount it as in the rig and hang the masses on a lever arm perpendicular to the rotation axis. Measure the arm from the rotation axis to the line of the hanging mass, in metres. That is the `--lever-arm-m` value.
- Start with **nothing on the live side**, so the zero is the unloaded cell (the drilling-force correction needs this).

### Steps (axial cell first, then the same for the torque cell)

1. Mount the cell, nothing on it. Unplug USB, then plug it in and start the stopwatch: a fresh session records from now. Hands off for 10 s.
2. Load up in five or more steps (`up`), then unload in reverse order (`down`). Hold each load still for about 10 s. Lower each mass gently; do not drop it.
3. Repeat the whole up and down once more, so there are **2 complete cycles**. Number them 1 and 2.
4. Write every hold in a load log as you go: load, unit (`kg` or `N`), `up` or `down`, cycle, and the stopwatch time. The session records only counts, so this log is the only record of what was on the cell.
5. Unplug USB, plug it back in, connect in the app and download the session from **Card on the Teensy** (the row marked "closed" below "being written now", as in Walkthrough 1, Part 4).
6. Export the session to CSV:

   ```powershell
   .venv\Scripts\python.exe -m tools.daqlog.logcheck C:\Users\<you>\OrbitalDAQ\sessions\S000NN_xxxxxxxx --csv-dir C:\Users\<you>\OrbitalDAQ-cal\S000NN_csv
   ```

   ```sh
   .venv/bin/python -m tools.daqlog.logcheck ~/OrbitalDAQ/sessions/S000NN_xxxxxxxx --csv-dir ~/OrbitalDAQ-cal/S000NN_csv
   ```

7. Open `axial_adc.csv` (torque: `torque_adc.csv`) in the spreadsheet and plot `count` against `session_t_s`. Each load shows as a flat step. For each step pick a start and end time inside the flat part (skip about the first second after the load changed).
8. Make the load table from the template:

   ```powershell
   New-Item -ItemType Directory -Force "$env:USERPROFILE\OrbitalDAQ-cal"
   Copy-Item hardware\calibration\load_table.TEMPLATE.csv "$env:USERPROFILE\OrbitalDAQ-cal\2026-12-05_axial_adc_table.csv"
   ```

   ```sh
   mkdir -p ~/OrbitalDAQ-cal
   cp hardware/calibration/load_table.TEMPLATE.csv ~/OrbitalDAQ-cal/2026-12-05_axial_adc_table.csv
   ```

   Use today's date in the name. One row per hold, columns `load,unit,direction,cycle,t_start_s,t_end_s,holdout,note`, for example:

   ```
   load,unit,direction,cycle,t_start_s,t_end_s,holdout,note
   0,kg,up,1,4.5,8.5,0,
   2.013,kg,up,1,14.0,18.0,0,measured 2.013 kg with hook
   ```

   The loads are the measured masses (kg is converted with 9.80665 m/s^2). Mark one mid-range row in cycle 2 with `holdout=1`: it is left out of the fit and used to test it. Every column is described in [CALIBRATION.md](CALIBRATION.md#load-table-csv), and [BENCH_GUIDE.md](BENCH_GUIDE.md#step-5-dead-weight-calibration) has a complete 22-row example.
9. Run the fit:

   ```powershell
   .venv\Scripts\python.exe -m tools.daqcal.loadcell C:\Users\<you>\OrbitalDAQ-cal\2026-12-05_axial_adc_table.csv --channel axial_adc --session C:\Users\<you>\OrbitalDAQ\sessions\S000NN_xxxxxxxx --out C:\Users\<you>\OrbitalDAQ-cal\2026-12-05_axial_adc.json --note "compression, masses on a plate"
   ```

   ```sh
   .venv/bin/python -m tools.daqcal.loadcell ~/OrbitalDAQ-cal/2026-12-05_axial_adc_table.csv --channel axial_adc --session ~/OrbitalDAQ/sessions/S000NN_xxxxxxxx --out ~/OrbitalDAQ-cal/2026-12-05_axial_adc.json --note "compression, masses on a plate"
   ```

   Torque: `--channel torque_adc`, the torque table, and `--lever-arm-m 0.150` (your measured arm in metres).

### What the output means

The tool fits `force = c0 + c1 * counts` and prints one line per check, then `RESULT:` and `Wrote <file>`. The file is written either way, with status PASS or FAIL.

| Line | PASS when |
|---|---|
| `Points: n fitted, 1 held out` | the counts of rows used and held out; RMS and max residual in N (or N m) |
| `protocol_levels` | at least 5 distinct loads (else WARN) |
| `protocol_unloading` | unloading (`down`) rows present (else WARN) |
| `protocol_repeats` | at least 2 cycle numbers (else WARN) |
| `residual` | every fitted point within 0.5 N (axial) or 0.02 N m (torque) of the applied load |
| `holdout` | the held-out point predicted within 1% |
| `window_samples` | every window holds at least 10 samples (a window of 1 s at 320 samples/s holds about 320) |
| `hysteresis`, `repeatability` | INFO only |

Exit code 0 is PASS, 1 FAIL, 2 an error in the table or the command. Then check the file:

```powershell
.venv\Scripts\python.exe -m tools.daqcal.validate C:\Users\<you>\OrbitalDAQ-cal\2026-12-05_axial_adc.json
```

```sh
.venv/bin/python -m tools.daqcal.validate ~/OrbitalDAQ-cal/2026-12-05_axial_adc.json
```

**Expected FAILs and fixes.** `window_samples` FAIL: a window is too short or outside the session; widen it inside the flat part. `holdout` FAIL with every other line PASS: one bad window, or the mass of that row written wrong; check the log. `protocol_repeats` WARN: only one cycle numbered; number the second cycle 2. A large `residual` on one row only: a mass swung or touched something during that hold.

### Check the calibration with a known mass

1. Record a new short session: plug in, 10 s with nothing on the cell, then one known mass you did **not** use in the fit (or the held-out one) for about 10 s, then unload, unplug. Download it.
2. Apply the calibration to it:

   ```powershell
   .venv\Scripts\python.exe -m tools.daqcal.apply C:\Users\<you>\OrbitalDAQ\sessions\S000MM_xxxxxxxx --cal C:\Users\<you>\OrbitalDAQ-cal\2026-12-05_axial_adc.json --out C:\Users\<you>\OrbitalDAQ-cal\S000MM_applied
   ```

   ```sh
   .venv/bin/python -m tools.daqcal.apply ~/OrbitalDAQ/sessions/S000MM_xxxxxxxx --cal ~/OrbitalDAQ-cal/2026-12-05_axial_adc.json --out ~/OrbitalDAQ-cal/S000MM_applied
   ```

3. Open `axial_adc_calibrated.csv` in the output folder. Average the `force_n` column over the hold (rows whose `session_t_s` is inside the hold) and over the unloaded part.
4. **Good:** the unloaded average is near 0 N, and the loaded average is within about 1% of mass x 9.80665 (for example 5.000 kg should read 49.03 N, so within about 0.5 N). Torque: `torque_adc_calibrated.csv`, column `torque_nm`, expected mass x 9.80665 x arm length.

`apply` refuses a FAIL calibration, a template, or a session recorded with a different ADC gain.

**Where the files go.** Load tables and calibration files stay outside the repository, in `C:\Users\<you>\OrbitalDAQ-cal\` (Mac: `~/OrbitalDAQ-cal/`), named with the date and channel. Never commit them and never write them into `hardware/calibration/`, which holds templates only.

**Write down:** the masses as weighed, the arm length, the session names, the RESULT line and the RMS residual of each fit, the known-mass check (expected and read).

---

## Walkthrough 3: motors, simulation, then stages M0 to M4

**Status.** The motor build of the logger has never run on hardware. The E-stop is not built. Until stage M0's E-stop is built and tested, **there is no tested hardware E-stop: the stop is the app's STOP plus the bench supply's output switch, with one hand on that switch whenever the supply output is on.**

**Team rule:** every stage below (M0, the flash, M1, M2, M3, M4) needs the team lead's go-ahead before you start it.

### The parts

| Part | What it does | Settings to start with |
|---|---|---|
| Jesverty SPS-3010 bench supply, 0 to 30 V, 0 to 10 A | powers both motor drivers | 24 V; current limit low (see each stage); output switch off until a stage says on |
| CL57T closed-loop stepper driver | drives the vertical feed (NEMA 23 with encoder, SFU1605 ball screw, 5 mm per turn) | signal selector **5V**; 1600 pulses/rev = SW1 on, SW2 off, SW3 on, SW4 on, SW5 to SW8 off; current dial S1 at a code from 0 to 3 (2 A RMS) |
| BLD-510B brushless driver | drives the drill motor, 24 to 48 V, isolated control inputs | R-CS (current) at 5; R-SL (speed) at 1 to 2 |
| SN74AHCT125N | turns the Teensy's 3.3 V signals into 5 V signals for the drivers | VCC from the Teensy VIN pin (USB 5 V) |
| 0.1 uF capacitor | supply decoupling for the buffer | across buffer pins 14 and 7 |
| 2 x 10 kOhm resistors | hold the motors safe while the Teensy boots | STEP input to GND; drill EN input to 3.3 V |
| 2 snap-action limit switches, wired normally closed | top and bottom end of travel | |
| E-stop parts (stage M0) | see [The E-stop](#the-e-stop-parked-design) | |
| multimeter, breadboard, jumper wires, a steel rule or calipers | | |

### What the firmware does (from `motor_config.h`)

| Teensy pin | Use | Level at boot |
|---|---|---|
| 7 | feed STEP, through buffer 1A to 1Y | LOW (no pulse) |
| 8 | feed DIR, through buffer 2A to 2Y (HIGH = down, PROVISIONAL) | LOW |
| 14 | drill EN, through buffer 3A to 3Y (LOW = run, HIGH = off; assumed, measure first in M4) | HIGH (drill off) |
| 20 | top limit, NC switch to GND (open = tripped) | input |
| 21 | bottom limit, NC switch to GND (open = tripped) | input |
| 27 | E-stop sense (only in the `motor_estop` build) | input |
| 26 | CL57T ALM, not wired, ignored | input |

- **Ceilings** compiled into the firmware; no command can raise them, and the Teensy refuses (never clamps) a value above them: 2,000 pulses/s, drilling feed 1 mm/s, moves 5 mm/s, jog 2 mm/s and 10 mm per jog, 150 mm travel from home, run 10 min, dwell 60 s, spin-up 10 s.
- **PC loss:** the app sends a heartbeat every 200 ms while an app window is open. After 1 s without one the Teensy latches **STOPPED** (`pc_lost`): drill off, no more pulses, feed driver still holding. Closing every app window therefore stops a run within about 4 s at most (up to about 3 s for the app to notice the window is gone, then the Teensy's 1 s).
- **Every stop** (STOP, PC loss, a limit, the E-stop input, a soft limit, the run time) latches STOPPED with the drill off and the feed driver still enabled, so the closed-loop motor holds the carriage. Only **Reset after stop** with healthy inputs leaves it.
- The CL57T's ENA is not wired, so the feed driver holds the carriage whenever it has 24 V, from power-up. **Disarm** ends motion but does not release the motor.

### Step 0: try everything in simulation first

No hardware at all. Close the app if it is open, then start it with the simulated motor rig:

```powershell
$env:ORBITAL_SIM_MOTOR = '1'; .venv\Scripts\python.exe tools\app\orbital_daq_app.py
```

```sh
ORBITAL_SIM_MOTOR=1 .venv/bin/python tools/app/orbital_daq_app.py
```

(Or in a browser: `.venv\Scripts\python.exe portable_server.py --sim-motor --open-browser`, Mac `.venv/bin/python portable_server.py --sim-motor --open-browser`.)

1. Connect tab: **USB device**, **Refresh ports**, select **SIM-MOTOR**, tick the box, **Connect and listen**. A **Drill** tab and a red **STOP** bar appear. Everything is labelled SYNTHETIC.
2. Drill tab: press **Arm (feed driver on)**. STATE shows `ARMED`.
3. "Jog": Distance 1 mm, Speed 1 mm/s, press **Jog down**. Position grows by 1.000 mm; "Commanded rate" shows `down` while it moves.
4. Press **Jog down** again and, while it moves, press STOP three ways in turn (re-arm with **Reset after stop** between them): click the red bar, press **Space**, press **Esc**. Each time STATE shows `STOPPED` with reason `stop cmd`, and the position stops changing.
5. Under "Drilling run", press **Start run** with the values shown. Watch STATE go through `HOMING`, `APPROACH`, `DRILL`, `DWELL`, `RETRACT`, `DONE`.
6. Change "Drilling feed rate (mm/s)" to `2` and press **Send parameters**. The Teensy refuses it (`over_ceiling`, feed_ums), because the ceiling is 1 mm/s. Set it back to `0.1`.

**PASS:** each step behaves as described. You now know where every control is. Close the app before the hardware stages.

### Stage M0: power wiring, the E-stop and the creep check

**M0a. Creep check (no power anywhere).** The SFU1605 ball screw is not self-locking, so with the feed driver unpowered the carriage and drill may slide down by themselves.

1. Supply off, USB unplugged.
2. Put a strip of tape on the rail at the carriage's lower edge. Raise the carriage by hand (or by turning the screw) to mid travel if it is not there.
3. Watch it for 2 minutes without touching it.

**PASS:** it does not move. **If it creeps or drops, stop and tell the team lead** (the fixes are a bottom stop, a counterweight or a brake motor; none is chosen yet). Write down the result.

#### The E-stop (parked design)

The parts are being collected; the design is not approved or built yet. One latching mushroom E-stop with **two normally closed contacts** does two jobs:

- **Contact 1 cuts the drill.** It is in series with the coil of a relay with a 24 V coil. The relay's normally open contacts carry the BLD-510B drill driver's +V. Pressing the button drops the relay and the drill loses power.
- **Contact 2 parks the feed.** It connects the SN74AHCT125N output-enable node to GND. Pressing it lets a 10 kOhm pull-up take that node high, the buffer's outputs go high-impedance, and the 10 kOhm pull-down on the STEP input holds STEP low. The feed driver stays powered, so it holds the vertical carriage instead of dropping it.
- **Fail-safe:** a broken wire reads as pressed. Restarting needs the button released plus **Reset after stop** in the app.
- **Not covered:** a full loss of the 24 V supply (the creep check above), a welded relay contact, a driver fault. The supply's output switch stays the backup.

Power path (wire with the supply off and unplugged from the wall where possible):

| From | Through | To |
|---|---|---|
| supply + | inline fuse (10 A, to match the 10 A supply; 15 A maximum), right at the supply | relay common contact |
| relay normally open contact | | BLD-510B V+ |
| supply - | | BLD-510B power GND |
| supply + | (connect in M0c) | CL57T +Vdc |
| supply - | (connect in M0c) | CL57T GND |
| supply + | E-stop contact 1 (normally closed) | relay coil + |
| relay coil - | | supply - |
| 1N4007 diode | across the coil, **band (cathode) toward the +24 V side** | |

If it is a standard automotive relay, terminals 85 and 86 are the coil, 30 the common contact and 87 the normally open contact; check the diagram printed on the relay. Until stage M4, **leave the fuse out** (or the BLD-510B V+ wire off), so the drill driver has no power.

E-stop sense and buffer enable:

| From | To |
|---|---|
| SN74AHCT125N pins 1, 4, 10, 13 (the four OE pins) | tied together: this is the OE node |
| OE node | E-stop contact 2 (normally closed), other side to Teensy GND |
| OE node | 10 kOhm pull-up to the Teensy **3V3** pin (never 5 V: Teensy 4.1 pins are not 5 V tolerant; the AHCT125 reads 3.3 V as high because its inputs are TTL level, high from 2.0 V) |
| OE node | Teensy pin 27 (E-stop sense; read by the `motor_estop` build: internal pull-up, HIGH = pressed or broken wire) |

**Test the E-stop before it controls anything:**

1. Meter on continuity, nothing powered. Button released: contact 1 closed, contact 2 closed. Pressed: both open.
2. Relay: CL57T not connected to the supply yet, fuse out, nothing on the relay output. Supply at 24 V, current limit about 0.5 A (an estimate: a relay coil draws far less). Output on with the button released: the relay clicks on, and the meter reads continuity between the relay's common and normally open contacts (or 24 V at the normally open contact). Press the button: it clicks off and the reading goes away. Output off.
3. OE node (USB only, nothing else powered): released, about 0 V from the OE node to GND; pressed, about 3.3 V.

**M0c. Supply and feed driver set-up.**

1. Supply output off. Connect the CL57T power (the two "connect in M0c" rows of the power table). Set 24 V. Turn the current limit down to about 1 A to start (an estimate: a stepper driver at standstill draws much less than its motor current from a 24 V supply). If the supply shows CC (current limiting) while the motor is only holding, raise it in 0.5 A steps; never above 10 A.
2. CL57T: signal selector on **5V** (a manual snippet says the factory setting is 24V: check it). DIP switches SW1 on, SW2 off, SW3 on, SW4 on, SW5 to SW8 off (1600 pulses per revolution). Current dial S1 at a code from 0 to 3 (2 A RMS).
3. Motor and encoder cables to the CL57T terminals named on its label (A+, A-, B+, B-; encoder EA+, EA-, EB+, EB-, VCC, EGND), following the motor's own label for the colours. If the colours are not clear, stop and ask the team lead; this repository does not record them.
4. No signal wires yet. Hand on the output switch, output on. The CL57T power LED lights, the alarm LED stays off, and the motor holds the carriage. Output off.

**Write down:** creep check result, E-stop test results, the supply current while holding, the DIP and dial settings you set.

### Flash the motor build

The flash tool deliberately does not list the motor builds, so compile one and flash its HEX file. **USB power only, no motor driver wired:** no wire from the Teensy or the buffer to the CL57T or BLD-510B (the flash tool asks).

Pick the build:

| Build | When |
|---|---|
| `motor` | both limit switches are mounted and wired |
| `motor_nolimits` | no limit switches yet (soft limits and the 10 mm jog cap only; homing is refused) |
| `motor_estop` | the E-stop is built and wired to pin 27, and both limit switches are wired (adds the E-stop sense input; without the E-stop wired, pin 27 reads as pressed and every move is refused) |

Windows (example `motor`; put your build's name in all three places):

```powershell
.venv\Scripts\python.exe tools\compile_teensy_logger.py --variant motor --skip-wextra
Get-FileHash -Algorithm SHA256 .tools\arduino\artifacts\orbital_daq_logger-motor\orbital_daq_logger.ino.hex
.venv\Scripts\python.exe tools\flash_teensy_logger.py --hex .tools\arduino\artifacts\orbital_daq_logger-motor\orbital_daq_logger.ino.hex --hex-sha256 <the Hash printed above>
.venv\Scripts\python.exe tools\flash_teensy_logger.py --hex .tools\arduino\artifacts\orbital_daq_logger-motor\orbital_daq_logger.ino.hex --hex-sha256 <the Hash printed above> --i-have-the-board
git restore docs/firmware-logger-build.json
```

Mac:

```sh
.venv/bin/python tools/compile_teensy_logger.py --variant motor --skip-wextra
shasum -a 256 .tools/arduino/artifacts/orbital_daq_logger-motor/orbital_daq_logger.ino.hex
.venv/bin/python tools/flash_teensy_logger.py --hex .tools/arduino/artifacts/orbital_daq_logger-motor/orbital_daq_logger.ino.hex --hex-sha256 <the hash printed above>
.venv/bin/python tools/flash_teensy_logger.py --hex .tools/arduino/artifacts/orbital_daq_logger-motor/orbital_daq_logger.ino.hex --hex-sha256 <the hash printed above> --i-have-the-board
git restore docs/firmware-logger-build.json
```

- The compile prints `motor: rc=0 own warnings=0 other warnings=0` and ends with a `receipt: ... status=compiled own_files_warning_free=True` line.
- The first flash command only prints the plan and `SHA-256: ... (matches --hex-sha256)`. The second asks the two questions: answer `yes`, then `no`. PASS: `FLASH: PASS (uploader exit 0)`.
- `git restore` puts back the build record the compile rewrote (it lists only the build you compiled).
- A HEX built on another computer has a different SHA-256 (the Mac and the PC builds differ); always take the hash on the computer that compiled it.

**Check:** connect in the app. The Connect tab shows firmware `orbital-daq-logger/0.5.0-motor`, a **Drill** tab and the red STOP bar appear, and the Drill tab's "Ceilings and configuration in this firmware" table lists `limits` and `estop` (present or absent) and `pc loss` `stop`. The sensors log exactly as before.

### Stage M1: inputs only, no motor power

Supply output off for the whole stage.

1. Unplug USB. Wire the limit switches: each switch's common to Teensy GND, its NC contact to pin 20 (top) or pin 21 (bottom).
2. If the E-stop is built: OE node to pin 27 as in [The E-stop](#the-e-stop-parked-design). The buffer can sit on the breadboard now (VCC pin 14 to Teensy VIN, GND pin 7 to Teensy GND, 0.1 uF across pins 14 and 7, 10 kOhm from pin 2 (1A) to GND, 10 kOhm from pin 9 (3A) to 3V3; inputs: pin 2 from Teensy pin 7, pin 5 from pin 8, pin 9 from pin 14, pin 12 from pin 15), but its outputs (pins 3, 6, 8, 11) stay unconnected. Without the E-stop, OE pins 1, 4, 10, 13 go to GND.
3. Plug in USB, connect, open the Drill tab.

| Do | Drill tab shows |
|---|---|
| nothing | Limits `top ok, bottom ok`; "Driver alarm, E-stop": `alarm absent, E-stop ok` (`motor_estop`) or `E-stop absent` (other builds) |
| hold the top switch pressed | `top tripped` (no stop: nothing is moving) |
| hold the bottom switch pressed | `bottom tripped` |
| unplug USB, take the top switch's wire off pin 20, plug in and connect | `top tripped` (a broken wire reads as tripped: fail-safe); then unplug USB and put the wire back |
| press the E-stop (`motor_estop`) | `E-stop tripped`, STATE `STOPPED` reason `estop`; **Reset after stop** is refused while pressed; release, then Reset works |

4. Meter check of the buffer (USB only): pin 14 about 5 V; output 1Y (pin 3, STEP) about 0 V; output 3Y (pin 8, drill EN) about 5 V (drill off).

**Expected at this point:** with the `motor` build and no switches mounted, both limits read `tripped`; that is the fail-safe, not a fault. ALM always reads `absent`.

**Write down:** each row of the table as you saw it, the three voltages.

### Stage M2: feed jog only, drill not wired

Fuse out, so the drill driver has no power. One hand on the supply output switch whenever it is on.

1. Supply output off, USB unplugged. Signal wires: buffer 1Y (pin 3) to CL57T PUL+, CL57T PUL- to Teensy GND; buffer 2Y (pin 6) to CL57T DIR+, CL57T DIR- to Teensy GND (common cathode). ENA+ and ENA- stay empty.
2. Plug in USB (the Teensy boots with STEP low), connect in the app, open the Drill tab.
3. Hand on the switch, supply output on. The motor holds.
4. **Arm (feed driver on)**. Jog: Distance 0.1 mm, Speed 0.25 mm/s, **Jog down**. Watch the carriage.
   - **Direction:** it must move down. If it moves up: STOP, supply output off, flip CL57T SW5 (the direction switch), output on, try again. Write down that SW5 is now on (the alternative is changing `kDirDownLevel` in `motor_config.h` and rebuilding).
5. Distance: jog 10 mm down at 1 mm/s and measure the travel with the rule or calipers. It must be 10.0 mm (320 steps per mm). About 5 or 20 mm means the DIP switches are not set to 1600 pulses per revolution.
6. STOP: start a 10 mm jog at 0.25 mm/s and press STOP (bar, Space or Esc). The carriage stops at once and holds; STATE `STOPPED` (`stop cmd`). **Reset after stop** returns to `ARMED`.
7. Limits (`motor` and `motor_estop` builds): jog down slowly and press the bottom switch by hand: `STOPPED` (`limit bottom`). After Reset, **Jog down** is refused ("the bottom limit switch is open") while it is pressed, and **Jog up** works. Same for the top switch with **Jog up**.
8. E-stop (`motor_estop`, if built): press it during a slow jog. The carriage stops at once (the buffer outputs switch off in hardware) and holds; STATE `STOPPED` (`estop`). Release, Reset.
9. PC loss: start a 10 mm jog at 0.25 mm/s (40 s) and close the app window. The carriage stops within about 4 s and holds. Open the app, connect: STATE `STOPPED` (`pc lost`).
10. Supply output off.

**Expected at this point:** with `motor_nolimits`, the limits read `absent` and nothing stops at the switches (step 7 does not apply). Homing is refused in that build.

**If it fails.** No movement: check the 5V selector, the PUL and DIR wires, the CL57T alarm LED, and the buffer OE pins (high-impedance if the OE node is high). Stutter or noise: check the motor phase and encoder wires against the label. Anything unexpected: supply off first.

**Write down:** direction (and SW5), measured distance for a 10 mm jog, each stop test and the reason shown.

### Stage M3: homing and a dry run, no drill

Fuse still out. Both limit switches mounted (`motor` or `motor_estop`). Hand on the supply switch.

1. Supply on, connect, **Arm**.
2. Under "Drilling run": tick **Home to the top switch first**; Start depth `5` mm; Target depth `10` mm; Approach speed `2` mm/s; Drilling feed rate `0.5` mm/s; Retract speed `2` mm/s; Spin-up wait `0` s; Dwell at depth `2` s; Drill time limit `60` s; leave the force limit as shown; **untick Drill on during the run**.
3. **Start run** (it sends the parameters first; each must be accepted). Watch STATE: `HOMING` (up to the top switch, then a 1 mm back-off), `APPROACH`, `DRILL` (feeding at 0.5 mm/s, drill off), `DWELL`, `RETRACT`, `DONE`. Position ends at the start depth.
4. Run it again and press STOP during `DRILL`: `STOPPED`, carriage holds.
5. Ceiling check: set Drilling feed rate to `2` and **Send parameters**: refused `over_ceiling` (feed_ums). Set it back.
6. Supply off.

**Write down:** the states seen, the final position, the time of each phase.

### Stage M4: the drill in free air, no material

Bit removed or well clear of everything, drill clamped, hands away from the chuck. Hand on the supply switch.

1. Supply off, USB unplugged. Fit the fuse. BLD-510B motor phase (MA, MB, MC) and Hall cables per its label; R-CS at 5, R-SL at 1 to 2. **EN not connected yet.**
2. **Measure the EN polarity first** (the logic page of the BLD-510B manual is not verified):
   - Supply on. With EN unconnected, the drill must stay still. **If it turns with EN open, supply off at once, stop, and tell the team lead**: the firmware assumes the opposite and EN must not be wired.
   - Meter from EN to the BLD-510B signal GND: write down the voltage.
   - Supply off. Put a jumper wire from EN to the driver's GND. Supply on: the drill should turn slowly. Supply off, remove the jumper. That confirms EN to GND = run, which the firmware assumes (LOW = run, HIGH = off). If it does not turn, stop and tell the team lead.
3. Wire buffer 3Y (pin 8) to BLD-510B EN and BLD-510B GND to Teensy GND. Plug in USB, connect, supply on. The drill stays off (EN is HIGH at boot).
4. Drill tab: **Arm**, **Drill on, forward**: the drill turns slowly. **Drill off**: it stops. **Drill on, forward**, then STOP: it stops.
5. E-stop (if built): drill on, press the E-stop: the relay drops and the drill coasts to a stop. Release, Reset.
6. Dry run with the drill: the M3 values with **Drill on during the run** ticked and Spin-up wait `1.5` s. Watch the full sequence in free air.
7. Supply off.

**Write down:** the EN voltage and what the jumper did, each test, the supply current with the drill running.

---

## Mac notes, learned on 2026-12-02

- **Certificate error during setup.** On python.org's Python, `./Setup.command --firmware` stopped with `SSL: CERTIFICATE_VERIFY_FAILED` while downloading arduino-cli. What worked: `SSL_CERT_FILE=/etc/ssl/cert.pem ./Setup.command --firmware`. Setup now retries once with `/etc/ssl/cert.pem` by itself (the download is still accepted only if its SHA-256 matches the pin) and, if it still fails, prints a `Firmware tools: FAIL:` line with the fix. The other fix: run "Install Certificates.command" once from Applications > Python 3.13.
- **First compile and flash on a Mac worked:** `.venv/bin/python tools/flash_teensy_logger.py --variant default --rebuild --i-have-the-board`, answers `yes` then `no`, `FLASH: PASS`. The Teensy Loader app opens and programs the board. The Mac HEX has a different SHA-256 from the Windows one (cause not checked).
- The Teensy's port is `/dev/cu.usbmodem<digits>`; `ports` prints it. A USB-C hub worked; plug straight in if `listen` shows CRC rejects.
