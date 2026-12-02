# Bench guide

The practical manual for working on the DAQ bench kit: what is in the kit, how to plug it in, how to run and read a check, how to get a session off the card, and how to wire and calibrate a load cell. It links to the deeper documents instead of repeating them.

Status (2026-12-02): the Teensy, the microSD logging, the USB link and one ISM330DHCX board have worked on the real board (that board passed stage B on Wire and, moved, stage D on Wire1), and both load-cell ADCs with both load cells passed stage C (session S00026, on a Mac). The second IMU board, both IMUs together, the power sensor, the motor package and every calibration on real data have not been run yet, so treat those sections as a procedure to try, not a record of results. The README has the full [status table](../README.md#status).

For a numbered, step-by-step version to follow at the bench (Windows and Mac), use [LAB_WALKTHROUGH.md](LAB_WALKTHROUGH.md): Stage C as it passed, the dead-weight calibration, and the motor stages M0 to M4.

## Before you start

- The computer is set up: `Setup.cmd` has run and the doctor ends with `DOCTOR: PASS` ([README quick start](../README.md#quick-start-windows)).
- On a Mac: `Setup.command` instead ([README, On a Mac](../README.md#on-a-mac)). Every check, the live view, session downloads and calibration work the same there; write `.venv/bin/python` for `.venv\Scripts\python.exe`, forward slashes in paths, `~/OrbitalDAQ/...` for `C:\Users\<you>\OrbitalDAQ\...`, and the port as `/dev/cu.usbmodem...` (from `ports`) instead of `COM4`. Flashing works there too (since 2026-12-01), with the same two safety questions; the firmware tools are set up once with `./Setup.command --firmware`. The Mac commands, in Terminal from the project folder:

```sh
./Setup.command --firmware                                              # once: arduino-cli and Teensy core in .tools/arduino
.venv/bin/python tools/compile_teensy_logger.py --variant default --skip-wextra    # optional: the flash script rebuilds when needed
.venv/bin/python tools/flash_teensy_logger.py --variant default                    # the plan only, flashes nothing
.venv/bin/python tools/flash_teensy_logger.py --variant default --i-have-the-board # USB power only, no motor driver
```

  A HEX built on another computer is flashed with `--hex <file> --hex-sha256 <the SHA-256 printed where it was built>` in place of `--variant default`.
- You have tried the app on SYNTHETIC data (Connect tab, Virtual rig) and run the rehearsal once:

```powershell
.venv\Scripts\python.exe tools\rehearse.py
```

It ends with `REHEARSAL: PASS (17/17 steps passed)`. To practise reading stage results on SYNTHETIC files, see "Practice on rehearsal data" in [HARDWARE_BRINGUP.md](HARDWARE_BRINGUP.md#before-the-first-bench-session).

- Sessions live in one folder: `C:\Users\<you>\OrbitalDAQ\sessions`, beside the app's `runs` folder. USB downloads go there, the Checks tab looks there by default, and card-reader copies should go there too. The first download creates it; the examples in this guide use it. If you only use a card reader, create it yourself:

```powershell
New-Item -ItemType Directory -Force "$env:USERPROFILE\OrbitalDAQ\sessions"
```

## The kit

The parts below are the ones the wiring documents were written for. The source of truth for wiring is [WIRING_BENCH.md](WIRING_BENCH.md). [hardware/teensy41_bench_profile.json](../hardware/teensy41_bench_profile.json) is the bus plan the app shows; it still marks itself not ready for final wiring (`"ready_for_wiring": false`, status `PROVISIONAL_NOT_PHYSICALLY_VERIFIED`). Part numbers on the boards should be checked when you first open the kit.

| Part | Qty | Role | Connects to |
|---|---|---|---|
| Teensy 4.1 | 1 | runs the logger firmware, powered by USB | laptop over micro-USB |
| microSD card, FAT32 or exFAT | 1 | the primary record (the stage A pass used a SanDisk 32 GB card) | the Teensy's built-in slot |
| Adafruit ISM330DHCX 6-DoF IMU (product 4502) | 2 | frame IMU and drill IMU | frame IMU on Wire, drill IMU on Wire1 |
| Adafruit NAU7802 24-bit ADC (product 4538) | 2 | axial and torque load-cell ADCs | axial on Wire1, torque on Wire2 |
| SparkFun Qwiic power meter, ACS37800 (product 17873) | 1 | voltage, current and power (stage E) | Wire, daisy-chained from the frame IMU |
| STEMMA QT / Qwiic cables, pin ends on the Teensy side | several | 3.3 V, GND, SDA and SCL to each board | Teensy pins, or board to board |
| S-type load cells | 2 | axial force and reaction torque | screw terminals on the NAU7802 boards |
| Hall sensor and a magnet | optional | spindle revolution input test (stage E) | Teensy pin 2 |
| USB data cable and a microSD card reader | 1 each | link to the laptop; card fallback | laptop |

The load cells have two open questions; see [Open before wiring](#open-before-wiring) before you connect one.

Not part of the bench kit: the motor, the motor driver and its power supply. Nothing in this guide connects them.

## Plugging in

### USB

- Use a USB cable that carries data. Charge-only cables are common and look identical; if `ports` finds no Teensy, try another cable first.
- Plug straight into the laptop, not through a hub (a hub is one of the causes the `listen` check gives for CRC rejects).
- USB is the only power source on the bench. Unplugging USB is a normal power cut: the session closes without a clean close, which the checks expect.

### Which cable goes where

| Bus | Teensy pins | Boards on it | 7-bit addresses |
|---|---|---|---|
| Wire | SDA 18, SCL 19 | frame IMU, then the ACS37800 power meter | 0x6A, 0x60 |
| Wire1 | SDA 17, SCL 16 | axial NAU7802, then the drill IMU | 0x2A, 0x6A |
| Wire2 | SDA 25, SCL 24 | torque NAU7802 | 0x2A |

Both IMUs answer at 0x6A and both NAU7802 at 0x2A, which is why each pair is split across buses. Full pin tables, including the 3.3V and GND rows, are in [WIRING_BENCH.md](WIRING_BENCH.md#what-is-wired-with-what).

Where the pins are on the board: this repository has no pin-position drawing of its own. Use the PJRC Teensy 4.1 pinout card (on PJRC's Teensy 4.1 page, <https://www.pjrc.com/store/teensy41.html>) to find the 3.3V and GND pins and pins 16 to 19, 24 and 25. The only position note in the repository is that pins 24 and 25 are further along the board edge than pin 12 ([WIRING_BENCH.md](WIRING_BENCH.md#stage-c-two-load-cell-adcs-adafruit-nau7802-product-4538-on-wire1-and-wire2)). Find each pin by its printed number on the card, not by counting.

Cable colours follow the Qwiic and STEMMA QT convention: black GND, red 3.3 V, blue SDA, yellow SCL. This has not been checked on the delivered cables, so compare each cable with the labels printed on the board end before trusting the colours.

### 3.3 V, never VIN or 5V

Power every sensor board from a Teensy **3.3V** pin. Never connect the Teensy's VIN or 5V pin to a sensor or to any Teensy I/O pin: Teensy 4.1 pins are not 5 V tolerant (PJRC Teensy 4.1 page).

### Check before you power up

- [ ] USB is unplugged while you wire.
- [ ] Each red wire goes to a 3.3V pin, each black wire to GND.
- [ ] Each cable lands on the pin numbers in the table above, checked against the PJRC pin card, not by counting pins.
- [ ] The two IMUs are labelled "frame" and "drill" (tape), and each is on its own bus.
- [ ] Nothing is connected to INT1, INT2, DRDY, the ACS37800 high-current terminals, pin 22 or any motor driver.
- [ ] The microSD card is pushed fully into the Teensy slot, contacts facing the board.

The full checklist is at the end of [WIRING_BENCH.md](WIRING_BENCH.md#before-flashing-the-real-sensor-build-physical-checklist).

## Running a check

All commands run in PowerShell from the project folder. Every check prints one line per item and saves a JSON result outside the repository: a session check saves it in a `bringup` folder inside that session folder; `ports`, `listen` and the push test save it in `C:\Users\<you>\OrbitalDAQ-bringup`; `--out` puts it anywhere else outside the repository. The full meaning of every line is in [READING_THE_CHECKS.md](READING_THE_CHECKS.md).

### 1. Is the computer ready?

```powershell
.venv\Scripts\python.exe -m tools.doctor
```

Healthy: `DOCTOR: PASS (n checks)`. With the board plugged in, the `teensy usb` line turns from INFO to PASS and shows the COM name.

### 2. Is the board there? (never opens a port)

```powershell
.venv\Scripts\python.exe -m tools.bringup ports
```

Healthy: `PASS  Teensy found  COM4 (USB 16C0:0483)`. Note the COM name. `16C0:0483` is the Teensy's USB ID; other ports belong to other devices. On a Mac the line reads `PASS  Teensy found  /dev/cu.usbmodem<digits> (USB 16C0:0483)`, and ports such as `/dev/cu.Bluetooth-Incoming-Port` are built into the Mac.

### 3. Is the live stream healthy?

Close the app first (or its USB connection): only one program can hold the port.

```powershell
.venv\Scripts\python.exe -m tools.bringup listen --port COM4 --seconds 20
.venv\Scripts\python.exe -m tools.bringup listen --port COM4 --seconds 20 --expect frame_imu
```

`--expect` names the devices that must be present (`frame_imu`, `drill_imu`, `axial_adc`, `torque_adc`, comma-separated). Look first at Logger loss (must be `drops 0, sd_errors 0`), SD card (`sd_ok true`), USB rate (about 50 lines/s) and the Devices and Sensor map lines.

### 4. Does a recorded session pass its stage?

Each bring-up stage has a session check that reads a session copied off the card:

```powershell
.venv\Scripts\python.exe -m tools.bringup stage-b --session C:\Users\<you>\OrbitalDAQ\sessions\S00006_xxxxxxxx
```

The stages are `stage-a` (Teensy and card, SYNTH build), `stage-b` (frame IMU), `stage-c` (load cells), `stage-d` (drill IMU) and `stage-e` (power sensor and Hall input). What to wire and record for each one is in [HARDWARE_BRINGUP.md](HARDWARE_BRINGUP.md).

### The same checks in the app

The app's **Checks** tab runs the same checks with buttons: List ports, the listen check, the stage C push test and the session checks, with each stage's last result. It uses the connection you opened in the Connect tab, so there is no need to close the app. Its sessions folder defaults to `C:\Users\<you>\OrbitalDAQ\sessions`, where downloads land; pick another folder only if your sessions are elsewhere (the tab then remembers it). Flashing is never done from the app.

## Reading results

Every check line starts with one of:

| Word | Meaning |
|---|---|
| PASS | the item is healthy |
| WARN | worth a look; the stage can still pass |
| FAIL | the stage fails on this item |
| INFO | for your information; never fails anything |
| SKIP | not checked in this run |

Under every FAIL and WARN line are two more lines:

- `Probably:` the most likely cause.
- `Next:` what to try.

The output ends with `RESULT: PASS` or `RESULT: FAIL (k failed, w warnings)`, a `NEXT STEP:` line, and `Saved:` with the path of the JSON result. Keep that file; it is what to share when asking for help.

Two rules:

- If a stage fails twice in a row after following `Next:`, stop and share the saved JSON result. Do not improvise wiring changes.
- A check can be wrong too. If the numbers look healthy but the verdict says FAIL, or the reverse, say so. A rate bug in the checks themselves was found this way on 2026-11-22.

## Recording and downloading a session

### How sessions work

- The logger records from power-up to power-off. There is no record button on the Teensy.
- Every power-up creates a new session folder on the card: `ODL\S00001_xxxxxxxx`, `S00002_...` and so on. The `listen` output shows the current one (`logging to session S000NN`).
- The session being written cannot be downloaded. Unplug USB to end it, plug back in (this starts the next session), then download the previous one.

A typical recording: plug in, wait the hands-off time the stage asks for, do the test, unplug, plug back in, download.

### Download in the app

1. Connect tab: choose **USB device**, press **Refresh ports**, select the Teensy port (Refresh selects it by itself unless you picked another port in the list earlier).
2. Tick the confirmation box and press **Connect and listen** (the box is explained below).
3. In **Card on the Teensy**, the sessions are listed by themselves once the logger is connected (press **List sessions** to refresh the list). Press **Download** on the session's row. The newest session is marked "being written now"; the one you recorded before the replug is the row just below it, marked "closed".

Logging continues during the download. The copy goes to `C:\Users\<you>\OrbitalDAQ\sessions` (next to the app's runs folder), the folder the Checks tab reads by default.

The confirmation box reads: "I identified this port and isolated motion hardware. I understand serial control lines can change on open, even with DTR/RTS deasserted." Ticking it confirms two things. First, the selected port is the Teensy (USB ID 16C0:0483, as `ports` shows) and not some other serial device. Second, nothing that moves (motor, driver) is connected. The reason: the app keeps the serial DTR and RTS control lines off, but Windows or the USB driver can still toggle them briefly when a port opens. On some devices those lines reset the board or drive an output (general serial-port behaviour). The app opens no port until the box is ticked.

### Download from PowerShell

Close the app's USB connection first.

```powershell
.venv\Scripts\python.exe -m tools.daqlink sessions --port COM4
.venv\Scripts\python.exe -m tools.daqlink download S00008_56a45d72 --port COM4
```

`sessions` lists every folder and marks the one `being written now (cannot be downloaded)`. `download` checks a CRC-32 on every chunk and every file, and ends with `logger during the download: ring drops +0`; anything other than +0 means logging lost data and must be reported. The copy goes to `C:\Users\<you>\OrbitalDAQ\sessions` (`--out <folder>` picks another). If a download stops, run the same command again: it continues and re-checks everything. Line by line: [READING_THE_CHECKS.md](READING_THE_CHECKS.md#8-card-commands-by-hand-firmware-040-and-later-daqlink).

### Card reader (fallback)

1. Unplug USB. Take the microSD card out of the Teensy only while it is unpowered.
2. Put the card in the reader, open its `ODL` folder and copy the whole `S#####_xxxxxxxx` folder to `C:\Users\<you>\OrbitalDAQ\sessions`.
3. Put the card back in the Teensy.

To confirm two copies of a session are the same (for example a USB download and a card-reader copy kept in a separate folder such as `C:\Users\<you>\OrbitalDAQ\card-copy`):

```powershell
.venv\Scripts\python.exe -m tools.daqlink compare C:\Users\<you>\OrbitalDAQ\sessions\S00008_56a45d72 C:\Users\<you>\OrbitalDAQ\card-copy\S00008_56a45d72
```

Healthy: `IDENTICAL` per file and `RESULT: PASS`.

### Host recordings are not sessions

The app's **Start host recording** saves the 50 Hz live view on the PC (`C:\Users\<you>\OrbitalDAQ\runs`). It is useful for a quick look, but it holds only the latest value of each channel 50 times a second. The card session holds every sample at full rate (for example 320 samples/s per load cell) and is the one to check and calibrate from.

## Wiring and calibrating a load cell

This is bring-up stage C followed by a dead-weight calibration. Stage C passed on the real board on 2026-12-02 (session S00026); the calibration has not been run on real cells yet. The numbered bench version of both, with the 2026-12-02 numbers as the reference, is [LAB_WALKTHROUGH.md, walkthroughs 1 and 2](LAB_WALKTHROUGH.md#walkthrough-1-stage-c-both-load-cells). Stage C wiring detail: [WIRING_BENCH.md, stage C](WIRING_BENCH.md#stage-c-two-load-cell-adcs-adafruit-nau7802-product-4538-on-wire1-and-wire2). Calibration detail: [CALIBRATION.md, section 2](CALIBRATION.md#2-load-cells-dead-weight-calibration-toolsdaqcalloadcellpy).

### Open before wiring

> **The cell (from its label, 2026-12-01).** An S-type "A-ST01", 50 kg, 2.0 mV/V plus or minus 0.2%, input resistance 380 plus or minus 10 ohm, output resistance 350 plus or minus 5 ohm, excitation 5 to 18 V DC, safe overload 150% of full scale; wires: excitation + red, excitation - black, signal + green, signal - white (from its label, photographed 2026-12-01). Whether the second cell is the same model is not confirmed. Its 50 kg capacity is 490 N for `--capacity-n`; never load it past 150% of that.
>
> **Excitation.** The NAU7802 board excites the bridge at 3.0 V, below the cell's stated 5 V minimum. That only lowers the signal: 2.0 mV/V x 3.0 V = 6 mV at full scale, inside the NAU7802 input range at gain 128 (plus or minus 0.5 x 3.0 V / 128 = 11.7 mV, calculated from the datasheet formula). Before wiring, check the bridge with a meter, cell disconnected: E+ to E- (red to black) about 380 ohm, A+ to A- (green to white) about 350 ohm. A reading far from these values means a broken or swapped wire, which is the most likely cause of a FAIL later.

### Which firmware must be on the board

Stage C and every calibration need the real-sensor **default** build. The SYNTH build makes up data, and a stage check on a SYNTH session fails with "the session is SYNTHETIC". To see what is on the board, run `listen` (`.venv\Scripts\python.exe -m tools.daqlink info --port COM4` shows the version too, but not the provenance):

- the Hello line shows the firmware version (`orbital-daq-logger/0.4.1` is the current one) and the provenance: `LIVE` means the default build reading real sensors, `SYNTHETIC` means the SYNTH build;
- the Devices lines show `REAL` for each sensor that is measured.

If the board runs the SYNTH build, flash the default build first ([HARDWARE_BRINGUP.md, stage B step 2](HARDWARE_BRINGUP.md#stage-b-frame-imu-on-wire-default-build-from-here-on)), on USB power with no motor driver connected.

### Step 1: the ADC boards without load cells

1. Unplug USB. Plug the axial NAU7802 into Wire1 (pins 17/16) and the torque NAU7802 into Wire2 (pins 25/24), red to 3.3V, black to GND. If the drill IMU is also on Wire1, it plugs into the axial ADC board's second STEMMA QT connector, so the chain runs Teensy, axial ADC, drill IMU, as in [WIRING_BENCH.md](WIRING_BENCH.md#stage-d-drill-imu-second-adafruit-ism330dhcx-on-wire1-no-solder). Nothing on DRDY, nothing on the board's AV pin.
2. Plug in and run:

```powershell
.venv\Scripts\python.exe -m tools.bringup listen --port COM4 --seconds 20 --expect axial_adc,torque_adc
```

What counts here: both ADCs FOUND on the right bus in the Sensor map, about 320 samples/s each, no missed samples.

3. Optional: record about 30 s with nothing touching the boards, unplug, plug back in, download the session and run the session check without the push test:

```powershell
.venv\Scripts\python.exe -m tools.bringup stage-c --session C:\Users\<you>\OrbitalDAQ\sessions\S000NN_xxxxxxxx --no-push
```

Identity, gain 128, 320 SPS, LDO 3.0 V, rate and loss should PASS. With nothing connected to the inputs they float, so the offset and noise lines are expected to FAIL in this step and only in this step.

### Step 2: wire the load cells

First resolve [Open before wiring](#open-before-wiring). Each cell's four bridge wires go into the screw terminal on its NAU7802 board:

| Terminal | Bridge wire |
|---|---|
| E+ | excitation + |
| E- | excitation - |
| A+ | signal + |
| A- | signal - |
| B+, B- | not used, leave empty |

The board excites the bridge at 3.0 V from the NAU7802's internal regulator, which the firmware sets. A cell that reads backwards (counts fall when pushed) is fine: the calibration takes the sign.

### Step 3: stage C checks

Close the app, then the guided push test (it prints "Hands OFF", then "PUSH NOW" for each cell; push the named cell firmly by hand):

```powershell
.venv\Scripts\python.exe -m tools.bringup stage-c --port COM4
```

PASS: each cell's counts change by at least 20 times the resting noise and at least 1000 counts. The app's Checks tab has the same push test with a countdown.

Then record a session (hands off 10 s, push the axial cell 3 s, release, wait 3 s, push the torque cell 3 s, release, wait 10 s, unplug), plug back in, download it and run:

```powershell
.venv\Scripts\python.exe -m tools.bringup stage-c --session C:\Users\<you>\OrbitalDAQ\sessions\S000NN_xxxxxxxx --capacity-n 490
```

`--capacity-n` is the cell's rated capacity in newtons, used only for a noise estimate in N (490 N is 50 kg times 9.81 m/s^2; use the capacity on your cell's label). PASS needs: identity found, gain 128, 320 SPS and LDO 3.0 V read back, rate within 2%, no loss, offset not near the end of the range, and a push response on each cell.

### Step 4: set up the dead weights

General guidance, not a tested procedure: the team has not designed a calibration fixture yet, so the setup below is ordinary dead-weight practice, not a description of existing hardware.

- **Known masses.** Weigh each mass (and any hanger or hook that adds load) on a calibrated scale and write down the measured value, not the value stamped on it. Those measured values go into the load table.
- **Load range.** Go from zero up to the highest load the test itself needs, and never beyond the cell's rated capacity ([Open before wiring](#open-before-wiring)).
- **Mounting.** Mount the cell the way it is used in the experiment, so the load passes through it along the same axis. Load that bypasses the cell through another support is not measured.
- **Torque cell.** Hang the masses on a lever arm whose length you measure, from the rotation axis to the line of the hanging mass, with the arm perpendicular to the axis. The measured length is the `--lever-arm-m` value.

### Step 5: dead-weight calibration

The tool fits `force = c0 + c1 * counts` (optionally a quadratic) to known loads. Everything below runs on the PC; nothing is sent to the Teensy. The board must run the default build (see [Which firmware must be on the board](#which-firmware-must-be-on-the-board)).

**Procedure** (from [CALIBRATION.md](CALIBRATION.md#procedure)):

1. Mount the cell as it is used, with nothing on its live side, so the zero is the unloaded cell.
2. Plug in (logging starts) and leave it untouched for about 10 s.
3. Apply five or more loads from zero to the top of your range (loading, `up`), then remove them in reverse order (unloading, `down`). Hold each load still for a few seconds.
4. Repeat, so that there are **at least 2 complete cycles in total (up and down)**. Number them 1 and 2 in the `cycle` column: the tool counts distinct cycle numbers and warns when there is only one.
5. Unplug, plug back in, and download the session.

Write the loads down in order as you go; the session only records counts.

**Find the hold windows.** Export the session to CSV and look at the load-cell counts against time:

```powershell
.venv\Scripts\python.exe -m tools.daqlog.logcheck C:\Users\<you>\OrbitalDAQ\sessions\S000NN_xxxxxxxx --csv-dir C:\Users\<you>\OrbitalDAQ-cal\S000NN_csv
```

Open `axial_adc.csv` (or `torque_adc.csv`) in a spreadsheet and plot `count` against `session_t_s`. Each load shows as a flat step. For each step pick a start and end time inside the settled part.

**Write the load table.** Copy [hardware/calibration/load_table.TEMPLATE.csv](../hardware/calibration/load_table.TEMPLATE.csv) to `C:\Users\<you>\OrbitalDAQ-cal\` and add one row per hold. A complete example follows: 6 loads, up and down, 2 cycles, one hold-out row. **It is the SYNTHETIC rehearsal plan written by the virtual logger, not a measurement.**

```
load,unit,direction,cycle,t_start_s,t_end_s,holdout,note
0,N,up,1,4.5,6.5,0,
2,N,up,1,8.5,10.5,0,
5,N,up,1,12.5,14.5,0,
10,N,up,1,16.5,18.5,0,
20,N,up,1,20.5,22.5,0,
30,N,up,1,24.5,26.5,0,
20,N,down,1,28.5,30.5,0,
10,N,down,1,32.5,34.5,0,
5,N,down,1,36.5,38.5,0,
2,N,down,1,40.5,42.5,0,
0,N,down,1,44.5,46.5,0,
0,N,up,2,48.5,50.5,0,
2,N,up,2,52.5,54.5,0,
5,N,up,2,56.5,58.5,1,
10,N,up,2,60.5,62.5,0,
20,N,up,2,64.5,66.5,0,
30,N,up,2,68.5,70.5,0,
20,N,down,2,72.5,74.5,0,
10,N,down,2,76.5,78.5,0,
5,N,down,2,80.5,82.5,0,
2,N,down,2,84.5,86.5,0,
0,N,down,2,88.5,90.5,0,
```

`unit` is `N` or `kg` (kg is converted with 9.80665 m/s^2 unless you pass `--g0`). Mark one mid-range row `holdout=1` (row 14 above), or let the tool choose one; that row is left out of the fit and used to test it. Every column is described in [CALIBRATION.md](CALIBRATION.md#load-table-csv).

**Run the fit:**

```powershell
.venv\Scripts\python.exe -m tools.daqcal.loadcell C:\Users\<you>\OrbitalDAQ-cal\2026-12-01_axial_adc_table.csv --channel axial_adc --session C:\Users\<you>\OrbitalDAQ\sessions\S000NN_xxxxxxxx --out C:\Users\<you>\OrbitalDAQ-cal\2026-12-01_axial_adc.json
```

For the torque cell use `--channel torque_adc` and give the measured lever arm in metres, for example `--lever-arm-m 0.1`, when the loads are masses or forces.

**What good looks like.** This is the tool's output on the SYNTHETIC session behind the table above (not a real cell):

```
Points: 21 fitted, 1 held out (table); RMS residual 0.01751 N, max 0.03216 N
  PASS protocol_levels: 6 distinct loads (procedure asks for 5 or more)
  PASS protocol_unloading: unloading points present
  PASS protocol_repeats: 2 cycle(s) (procedure asks for repeats)
  PASS residual: max |fit - applied| over 21 fitted points = 0.0321631 N (limit 0.5 N)
  PASS holdout: row 14 (5 N, table) predicted 4.98887: error -0.01113 N = 0.223% of the applied (limit 1%)
  INFO hysteresis: max |unloading - loading| = 0.0446373 N (0.1488% of span)
  INFO repeatability: max spread over cycles at one load and direction = 0.000243166 N
RESULT: PASS
```

| Check | Passes when |
|---|---|
| residual | every fitted point is within 0.5 N (axial) or 0.02 N m (torque) of the applied load |
| holdout | the held-out point is predicted within 1% |
| protocol_levels, protocol_unloading, protocol_repeats | at least 5 distinct loads, unloading rows present, at least 2 distinct cycle numbers (otherwise WARN) |
| window_samples | every window holds at least 10 samples |
| hysteresis, repeatability | INFO only, unless you give a limit |

The file is written either way, with status PASS or FAIL; the exit code is 0 for PASS, 1 for FAIL and 2 for an error. Whether these default limits are achievable with the real cells and weights is not known yet ([CALIBRATION.md, section 9](CALIBRATION.md#9-what-only-real-hardware-can-settle)).

**Check and use the calibration:**

```powershell
.venv\Scripts\python.exe -m tools.daqcal.validate C:\Users\<you>\OrbitalDAQ-cal\2026-12-01_axial_adc.json
.venv\Scripts\python.exe -m tools.daqcal.apply C:\Users\<you>\OrbitalDAQ\sessions\S000NN_xxxxxxxx --cal C:\Users\<you>\OrbitalDAQ-cal\2026-12-01_axial_adc.json --out C:\Users\<you>\OrbitalDAQ-cal\S000NN_applied
```

`apply` writes `axial_adc_calibrated.csv` with a `force_n` column for every sample. It refuses a FAIL calibration, a template, or a session with a different gain.

**Where calibration files go.** Until the team agrees otherwise: keep load tables and calibration files outside the repository in `C:\Users\<you>\OrbitalDAQ-cal\`, named with the date and channel (for example `2026-12-01_axial_adc_table.csv` and `2026-12-01_axial_adc.json`; the dates above are examples), and never commit them to Git. Nothing in the code enforces this. Never write them into `hardware/calibration/`, which holds templates only.

## IMU calibration

The IMUs use a six-position calibration: hold the IMU still with each axis pointing straight up, then straight down, a few seconds each, and fit bias and scale per axis. Procedure, window table, checks and the `tools.daqcal.imu6` command are in [CALIBRATION.md, section 3](CALIBRATION.md#3-imu-six-position-calibration-toolsdaqcalimu6py); the window template is [hardware/calibration/imu_windows.TEMPLATE.csv](../hardware/calibration/imu_windows.TEMPLATE.csv). Run `stage-b` (or `stage-d`) on a still recording first; calibrating a sensor that fails its stage check is wasted effort.

## What to do on FAIL

The most common failures, with the cause and next step the checks themselves print:

| Check line | Probably | Next |
|---|---|---|
| `ports`: Teensy found FAIL, no 16C0:0483 | charge-only cable, board unpowered, or a new Teensy that has no logger yet | try a cable known to carry data; watch the Teensy LED; a brand-new Teensy needs the logger flashed first |
| `ports`: Teensy present with another USB type | it runs other firmware | flash the logger ([HARDWARE_BRINGUP.md](HARDWARE_BRINGUP.md#stage-a-bare-teensy-plus-sd-card-synth-build)) |
| `listen`: Open port FAIL | wrong port name, or another program (the app, a serial monitor) holds it | close other serial programs, run `ports`, retry |
| `listen`: Hello FAIL | wrong port, logger not flashed, or board still rebooting | wait 5 s after plugging in and listen again |
| `listen`: SD card FAIL, `sd_ok false` | no card, card not FAT32 or exFAT, or not pushed in fully | unplug USB, push the card fully in (contacts facing the board), replug |
| `listen`: Logger loss FAIL | the SD card could not keep up or failed | try a name-brand A1/A2 card, reformat, retry |
| `listen`: Line CRC | noisy USB, a hub, or a damaged cable | plug straight into the laptop, try another data cable |
| A sensor ABSENT, or "in the hello but no values arrived" | cable not pushed in, wrong bus, or a loose wire | unplug USB, reseat the STEMMA QT cable, check the bus pins; the I2C scan line shows where the part was found |
| Missed samples or I2C errors WARN | loose cable or a marginal bus | reseat the cables on the bus that counts errors |
| Sensor stage says SYNTHETIC | the SYNTH build is flashed | flash `--variant default` |
| `stage-c`: offset near the end of the range | a bridge wire is off, or two wires are swapped | check the four wires into E+, E-, A+, A- against the cell's datasheet |
| `stage-c`: noise FAIL or WARN | a loose bridge wire, or cables near the charger | tighten the screw terminals, keep the cell cable away from the charger and USB cable |
| `stage-c`: push response FAIL | no push recorded, or the pushed cell goes to the other ADC | record again (10 s hands off, then a firm 3 s push); check which board the cell is wired to |
| `stage-b`/`stage-d`: 1 g at rest or gyro at rest FAIL | the rig moved | keep the bench still for the first 10 s and record again |
| Session origin FAIL | a rehearsal or laptop session was given, not a copy off the card | use the folder downloaded from the card |

## Motor package (not yet run on hardware)

Status 2026-12-02: the motor builds of the logger (`ORBITAL_MOTOR=1`: `motor`, `motor_nolimits`, `motor_estop`), the Drill tab and a simulated rig exist and pass their tests on the PC. Nothing has been flashed or wired, and the hardware E-stop is not built. Each hardware stage (M0 power and E-stop, M1 inputs only, M2 feed jog, M3 homing and limits, M4 drill) needs its own go-ahead. The flash tool does not list the motor builds on purpose; they are compiled and flashed with `--hex`. The step-by-step procedure for all of it, simulation first, is [LAB_WALKTHROUGH.md, walkthrough 3](LAB_WALKTHROUGH.md#walkthrough-3-motors-simulation-then-stages-m0-to-m4).

- Try it on the PC: start the app with `ORBITAL_SIM_MOTOR=1` (or `.venv\Scripts\python.exe portable_server.py --sim-motor`), Connect tab, USB device, port `SIM-MOTOR`, tick the confirmation, Connect. The Drill tab and the red STOP bar appear. Everything there is SYNTHETIC.
- STOP: the red bar under the top bar, on every tab, or Space or Esc (in a number field only Esc). No confirmation. It latches STOPPED with the drill off and the feed driver still enabled, so the vertical carriage holds. Reset after stop clears it.
- Drill tab: Arm (allows motion; the CL57T's ENA is not wired, so the driver holds whenever it has power), Jog up or down (at most 10 mm and 2 mm/s per jog), Drill on or off (speed from the driver's knob), run parameters (sent one by one; the Teensy refuses anything above its ceilings and says which), Start run.
- Closing every app window stops the run within about 4 s (the Teensy sees the PC as lost); there is no hardware E-stop yet, so keep a hand on the lab supply's output switch.
- Wiring and every unverified value: [WIRING_BENCH.md, motor package](WIRING_BENCH.md#motor-package-wiring-provisional-motor-build-only). Protocol: [USB_PROTOCOL.md, motor package](USB_PROTOCOL.md#motor-package-motor-builds-only-firmware-050-motor-provisional-not-run-on-hardware).

## What can damage parts or data

| Risk | What happens | Source |
|---|---|---|
| 5 V on a sensor board or a Teensy pin | Teensy 4.1 pins are not 5 V tolerant; the pin or the board can be damaged | PJRC Teensy 4.1 page; [WIRING_BENCH.md](WIRING_BENCH.md#rules-for-every-stage) |
| A 5 V signal into pin 2 (Hall) or pin 22 (RPM) | same as above; only open-collector or 3.3 V outputs may connect | WIRING_BENCH.md, stage E |
| Changing wires with USB plugged in | a wire brushing the wrong pin while powered can short a supply | team rule (unplug USB first); reason is general practice |
| Flashing with a motor driver connected, or not on USB power | outside the approved flashing scope | team rule, 2026-11-15: USB power only, no motor driver |
| A vertical feed carriage with the feed driver unpowered (24 V off, or Disarm once ENA is wired) | the ball screw is not self-locking: the carriage and drill may slide down onto the sample or a hand | team decision 2026-12-01: the feed driver keeps holding on every stop; stage M0 checks it |
| Anything on the ACS37800 high-current terminals, or mains wiring | the board is for low-voltage (SELV, up to 60 V DC) use and the bench kit leaves those terminals empty | WIRING_BENCH.md, stage E; SparkFun product page |
| Taking the microSD card out while the Teensy is powered | can lose or corrupt blocks in the log | the stage A log-integrity check names it as a cause |
| Loading a cell beyond its rated capacity | permanent damage to the cell | general practice; check the cell's label and datasheet |
| Static discharge (ESD) | can damage chips without visible signs | general practice: touch grounded metal first, hold boards by the edges, store them in antistatic bags |

Unplugging USB is not on this list: it is a normal power cut, the log is synced once a second, so at most about the last second is lost.

## One person on the kit at a time

There is one bench kit, and one person works on it at a time (team rule). Whoever has it is the only person who wires, flashes or handles the card. Suggested handover (general practice, not a tested procedure): finish or stop the current stage, unplug USB, put the card back in the Teensy, and leave a note of what is wired and which session numbers were recorded.
