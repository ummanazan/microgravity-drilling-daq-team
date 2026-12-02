# Bring-up runbook

The step-by-step procedure for bringing the logger up on the bench, one stage at a time: A (bare Teensy and microSD card), B (frame IMU), C (load cells), D (drill IMU) and E (power sensor and Hall input, motor off). For the kit, plugging in and load-cell calibration, start with [BENCH_GUIDE.md](BENCH_GUIDE.md).

Status (2026-12-02): Stage A passed on the real Teensy with the SYNTH build (2026-11-22). One ISM330DHCX board has passed the Stage B check on Wire (sessions S00006 to S00008, 2026-11-22) and, with its wires moved to pins 17/16, the Stage D check on Wire1 with the default build (session S00013, 2026-11-22: 153,356 blocks clean, no counter gaps, 889.50 Hz measured vs 889.63 Hz predicted by the chip's trim of +45, the same chip). The second ISM330DHCX board has not been tested, and neither have both IMUs together. Stage C (both load cells) passed on 2026-12-02 (session S00026, on a Mac). Stage E has only been rehearsed with SYNTHETIC data (`tools/rehearse.py`). Parts: two Adafruit ISM330DHCX, two Adafruit NAU7802 and a SparkFun ACS37800, all on STEMMA QT / Qwiic cables, no soldering. Wiring is in [WIRING_BENCH.md](WIRING_BENCH.md) (PROVISIONAL). Commands use the project `.venv` made by `Setup.cmd`; if it is missing, the system `python` runs the standard-library-only flash script the same way.

The idea: plug in, flash, run one command per stage, read PASS or FAIL. Every FAIL line says what probably went wrong ("Probably:") and what to do ("Next:"). Every command saves a small JSON result, never inside this repo: a session check in a `bringup` folder inside the session folder; `ports`, `listen`, the push test and the flash record in `C:\Users\<you>\OrbitalDAQ-bringup`; `--out` overrides both.

## Approval scope for flashing

Team rule (2026-11-15): flashing the logger firmware onto the Teensy is approved **on USB power with no motor driver connected**. Motor, step, direction and enable outputs remain out of scope until a separate approval. The flash script asks both questions every time and refuses unless you answer `yes` (USB power only) and `no` (no motor driver). Stage E checks only the RPM and Hall input path; running the motor is not part of this kit.

## Before the first bench session

Have ready:
- the laptop with an up-to-date copy of this repository (`git pull`), and its charger;
- a USB cable that carries data (micro-USB for the Teensy 4.1). Charge-only cables are common: if `ports` finds no Teensy after flashing, try another cable first;
- a microSD card, 8 to 32 GB, formatted FAT32 (exFAT also works: the firmware uses SdFat with FAT32 and exFAT support). Note its size and brand with your results. A name-brand A1/A2 card is best (Stage A passed with a SanDisk 32 GB card);
- a microSD card reader for the laptop (from firmware 0.4.0 sessions can be downloaded over USB instead, see rule 5 under "Golden rules on the bench"; the reader stays the fallback);
- the sensors and their STEMMA QT / Qwiic cables (no soldering is needed for Stages A to E), a strip of tape and a pen to label the frame and drill IMU, a magnet (Stage E Hall test).

On the laptop, once, from the repo folder in PowerShell:

```powershell
.venv\Scripts\python.exe -m unittest discover -s tests
.venv\Scripts\python.exe tools\rehearse.py
```

Both must end in OK / `REHEARSAL: PASS`. Practice on rehearsal data: to practise reading results, keep the rehearsal files and run a stage on them:

```powershell
.venv\Scripts\python.exe tools\rehearse.py --keep C:\Users\<you>\OrbitalDAQ-rehearsal
.venv\Scripts\python.exe -m tools.bringup stage-b --session C:\Users\<you>\OrbitalDAQ-rehearsal\stage-b\S00001_<id> --rehearsal
```

`--rehearsal` is only for this practice data; real sessions never need it.

Real sessions go in `C:\Users\<you>\OrbitalDAQ\sessions` (beside the app's `runs` folder). USB downloads land there and the Checks tab looks there by default; put card-reader copies there too.

## The Bring-up page (buttons instead of commands)

The local dashboard has a Bring-up page that runs the same checks as the commands below from buttons. Open it with `dist\app\OrbitalDAQ.exe` or `Launch DAQ.cmd` and choose the **Checks** tab (terminal fallback: `.venv\Scripts\python.exe portable_server.py --open-browser`, then `http://127.0.0.1:8767/bringup`).

- Left side: the sessions folder (default `C:\Users\<you>\OrbitalDAQ\sessions`, the folder session downloads go to; it follows the app's data folder; a folder you pick is remembered; never inside the repo), the data-link state, a Rehearsal switch for SYNTHETIC practice data, and the stepper (Step 0, Stages A to E) with each stage's last verdict.
- Each stage card shows what to wire (with the rows from docs/WIRING_BENCH.md), the firmware variant and its flash command with a Copy button, the steps, and the checks: List ports (Step 0), Listen check, the guided push test (Stage C: countdown, then "PUSH the axial load cell now"), and the session check with the same options as the commands (`--stall`, `--power-cuts N`, `--min-minutes`, cell, capacity, `--expect-hall`).
- The listen check and push test use the connection you opened with Connect data link (Connections page or mission sidebar); the page never opens the port itself, so there is no need to close the viewer first.
- Results show as the usual PASS/WARN/FAIL/INFO/SKIP list with "Probably" and "Next", and are saved where the commands save them (session checks in the session's `bringup` folder; live checks in `C:\Users\<you>\OrbitalDAQ-bringup`). Each card shows its last saved result.
- Flashing is never done from the browser: copy the command into PowerShell, where the flash script asks its two safety questions. The commands below remain the fallback for everything.

## Golden rules on the bench

1. Unplug USB before touching any wire. The Teensy is powered only by USB.
2. 3.3 V only on sensors and Teensy pins. Never 5 V.
3. One stage at a time. Do not wire the next sensor until the current stage says PASS.
4. Every power-up creates a new session folder on the card (`ODL\S00001_xxxxxxxx`, `S00002_...`). The `listen` output shows the current one (`session S00004`). Copy the folder with that number.
5. Getting a session off the card: from firmware 0.4.0, `.venv\Scripts\python.exe -m tools.daqlink download S#####_xxxxxxxx --port COM4` (or the Connect tab's "Card on the Teensy") copies it over USB into `C:\Users\<you>\OrbitalDAQ\sessions` while the Teensy keeps logging; the session being written now needs a power cycle first. Fallback (older firmware, or no USB link): unplug USB, take the microSD card out of the Teensy, put it in the card reader, open the card's `ODL` folder and copy the whole `S#####_xxxxxxxx` folder to `C:\Users\<you>\OrbitalDAQ\sessions`. Put the card back in the Teensy afterwards.
6. If a stage FAILs twice in a row after following "Next:", stop and share the JSON result file; do not improvise wiring changes.

## Step 0: find the board (never opens a port)

```powershell
.venv\Scripts\python.exe -m tools.bringup ports
```

PASS looks like: `PASS  Teensy found  COM4 (USB 16C0:0483)`. A brand new Teensy runs a blink program and may show no port at all; that is fine, go to Stage A's flash step.

## Stage A: bare Teensy plus SD card (SYNTH build)

Nothing is wired. Card in the Teensy slot.

1. See the plan (runs nothing, not even a compile):
   `.venv\Scripts\python.exe tools\flash_teensy_logger.py --variant synth`
   It prints the HEX path, size and SHA-256 and the exact upload command.
2. Flash:
   `.venv\Scripts\python.exe tools\flash_teensy_logger.py --variant synth --i-have-the-board`
   Answer `yes` and `no`. The Teensy Loader window opens and programs the board. If it waits, press the white button on the Teensy once. PASS looks like `FLASH: PASS (uploader exit 0)`.
3. Wait 5 s, then `.venv\Scripts\python.exe -m tools.bringup ports` (note the COM name) and
   `.venv\Scripts\python.exe -m tools.bringup listen --port COM4 --seconds 20`
   PASS looks like: hello from `TEENSY41-ORBITAL-LOGGER orbital-daq-logger/<version>` (0.4.1 is the current version in `firmware/orbital_daq_logger/config.h`), provenance SYNTHETIC (by design for Stage A), golden_ok true, sd_ok true, about 50 lines/s, logger loss 0.
4. 30-minute log: leave it plugged in for at least 30 minutes, then unplug USB (unplugging is a normal power cut; the result shows "no clean close", which is expected). Copy the session (rule 5) and run:
   `.venv\Scripts\python.exe -m tools.bringup stage-a --session C:\Users\<you>\OrbitalDAQ\sessions\S00002_xxxxxxxx`
   PASS needs: written by the Teensy firmware, SYNTH build, golden vector ok, log integrity clean (no block gaps, no CRC failures), zero loss (no counter gaps), every rate within 0.5%, at least 30 minutes.
5. Power cuts (also covers "USB pull"): with the card in, plug in and wait 30 s; then 10 times: unplug, wait 3 s, plug back in, wait 30 s; finally unplug. Copy the card's whole `ODL` folder into a new empty folder outside the sessions folder, for example `C:\Users\<you>\OrbitalDAQ\power-cut-test`, and remove any older sessions so it holds only those 11 sessions. Then:
   `.venv\Scripts\python.exe -m tools.bringup stage-a --session C:\Users\<you>\OrbitalDAQ\power-cut-test --power-cuts 10`
   PASS needs 11 sessions, each clean apart from the expected "no clean close", all sources ending within 1 s of each other, and the 1 s SD sync still running at the cut (so a cut loses at most about the last second). The log cannot show data that never reached the card; this is the strongest check possible without an outside clock.
6. Stall test: flash `--variant stall_synth --i-have-the-board`, log for at least 2 minutes (the firmware blocks its SD writes for 250 ms every 10 s), unplug, copy, then:
   `.venv\Scripts\python.exe -m tools.bringup stage-a --session <that session> --stall --min-minutes 2`
   PASS needs SD write stalls of at least 250 ms with zero loss.

On FAIL: read "Probably:" and "Next:". Typical: sd_ok false (card not pushed in, wrong format), loss (slow card: try a name-brand A1/A2 card).

## How the real-sensor build reads the sensors (Stages B to E)

No data-ready wires are connected (the INT and DRDY pads are bare holes). The default build polls each sensor's status register a little more than twice per sample (frame IMU every 1 ms, drill IMU every 0.5 ms, each load-cell ADC every 1.4 ms) and reads the data only when the status says a new sample is ready; the power sensor is read at 50 Hz. Each sample is time-stamped when the status read that found it completes, which is up to about 1 to 2 ms after the sensor produced it (docs/LOG_FORMAT.md, "Status polling"). The `listen` check prints two new counters per sensor from the health line: empty polls (normal) and suspected missed samples (should stay 0). A missing sensor shows as ABSENT and the others keep logging.

Before the first real-sensor flash, go through the checklist at the end of docs/WIRING_BENCH.md (cable colours and ends, which IMU is which, addresses, 3.3 V only).

## Sensor configuration at power-up (firmware 0.3.0)

From firmware 0.3.0 the logger scans all three I2C buses at power-up and reads `DAQCONFIG.TXT` from the microSD card root to decide which sensor is on which bus (docs/SENSOR_CONFIG.md). Without the file it uses the built-in layout of the stages below, so nothing changes for Stages B to E. The listen check now also prints `Sensor config` (file or built-in layout, and why), `Config self-test` (must not FAIL), one `Sensor map <role>` line per sensor and `I2C scan` (what answered where). The Connect tab shows the same as a "Sensor map" table.

The firmware never writes to a sensor during the scan and the card file is only read at power-up; nothing on the laptop sends anything to the Teensy.

This feature was tested once on the real board with firmware 0.3.1 (2026-11-22); what that first run found and fixed is in [SENSOR_CONFIG.md](SENSOR_CONFIG.md#firmware-031-fixes-first-run-on-the-real-teensy-2026-11-22).

## Stage B: frame IMU on Wire (default build from here on)

1. Unplug USB. Plug the frame IMU (the ISM330DHCX you labelled "frame") into Wire with its STEMMA QT cable (docs/WIRING_BENCH.md, Stage B). Nothing on INT1/INT2.
2. Flash the real-sensor build: `.venv\Scripts\python.exe tools\flash_teensy_logger.py --variant default --i-have-the-board`
3. `.venv\Scripts\python.exe -m tools.bringup listen --port COM4 --seconds 20 --expect frame_imu`
   PASS looks like: provenance LIVE, `frame IMU live: REAL, values arriving`, `Missed samples: no suspected missed samples`. Other devices show ABSENT; that is expected.
4. Recording: keep the bench completely still, plug in, do not touch anything for at least 10 s, leave it 60 s, unplug. Copy the session and run:
   `.venv\Scripts\python.exe -m tools.bringup stage-b --session <session>`
   PASS needs: identity found (ISM330DHCX on Wire at 0x6A, WHO_AM_I 0x6B), config readback 416 Hz, +-4 g, 500 dps, measured rate within 2% of the rate this chip should run at (see "IMU rate and the chip's clock trim" below), no loss (no counter gaps: a suspected missed sample is a counter gap), no stuck or clipped samples, |a| between 0.95 and 1.05 g at rest (nominal scale, before calibration), gyro within 5 dps of zero.

On FAIL "frame IMU ABSENT": check the STEMMA QT cable is pushed fully into the board, its SDA (blue) goes to pin 18 and SCL (yellow) to pin 19, red to 3.3 V, black to GND, and the board's power LED is on. On "WHO_AM_I ... is not 0x6b": the board is not an ISM330DHCX (this firmware supports only that part).

**IMU rate and the chip's clock trim (stage-b and stage-d).** The ISM330DHCX makes its samples from its own internal oscillator, which ST allows to be off from the nominal rate (community answers: typically 1 to 3%, up to about 10%). Each chip stores its factory-measured error in register INTERNAL_FREQ_FINE (63h): read only, 8-bit two's complement, 0.15% per step (ST DS13012 Rev 7, section 9.52, Table 139). The firmware has read it at boot since 0.2.0 and writes it into the IMU's `config_readback` in the SD header. The rate check computes the rate this chip should run at with the datasheet formula `ODR_Actual = (6667 + 0.0015 x INTERNAL_FREQ_FINE x 6667) / ODR_Coeff` (ODR_Coeff 32 at 208 Hz, 16 at 416 Hz, 8 at 833 Hz, 4 at 1666 Hz; table under Table 139) and applies the 2% limit to that, not to the nominal rate. Example, the delivered frame IMU (2026-11-22, sessions S00006 to S00008): INTERNAL_FREQ_FINE +45 (0x2D), expected 444.81 Hz at the 416 Hz setting and 222.41 Hz at 208 Hz; measured 444.75, 444.77 and 222.39 Hz, about -0.01%: PASS. A header without the register (firmware before 0.2.0, or a laptop session): within 2% of nominal is judged as before; between 2% and 10% is a WARN ("trim unknown", the chip may simply run that far off); beyond 10% is a FAIL. The samples themselves are timestamped by the Teensy's crystal clock either way, so the trim changes only what the check expects, not the data.

## Stage C: both load cells (NAU7802 on Wire1 and Wire2)

Passed on the real board on 2026-12-02 (session S00026, `RESULT: PASS (0 failed, 0 warnings)`), after the NAU7802 wake-up fix in the default build. The numbered bench version of this stage, with that night's numbers, is [LAB_WALKTHROUGH.md, walkthrough 1](LAB_WALKTHROUGH.md#walkthrough-1-stage-c-both-load-cells).

1. Unplug USB. Plug the axial ADC into Wire1 and the torque ADC into Wire2 with STEMMA QT cables, and both load cells into their screw terminals (docs/WIRING_BENCH.md, Stage C). The delivered cells are A-ST01 50 kg, 2.0 mV/V (red E+, black E-, green A+, white A-); check each bridge with a meter first (red to black about 380 ohm, green to white about 350 ohm; "Open before wiring" in docs/BENCH_GUIDE.md). Nothing on DRDY.
2. `.venv\Scripts\python.exe -m tools.bringup listen --port COM4 --seconds 20 --expect axial_adc,torque_adc`
3. Live push test (guided): `.venv\Scripts\python.exe -m tools.bringup stage-c --port COM4`
   It listens 10 s, then for each cell prints "Hands OFF" (5 s) and "PUSH NOW" (5 s). Push the named cell firmly by hand. PASS: the counts change by at least 20 times the resting noise (and at least 1000 counts).
4. Recording: plug in; hands off for 10 s; push the axial cell for 3 s and release; wait 3 s; push the torque cell for 3 s and release; wait 10 s; unplug. Copy and run:
   `.venv\Scripts\python.exe -m tools.bringup stage-c --session <session> [--capacity-n <cell capacity in N>]`
   PASS needs: identity found (REVISION_ID low nibble F), gain 128, 320 SPS, LDO 3.0 V read back, rate within 2%, no loss, offset not near the end of the range, noise reported in counts and as an estimate (stated assumptions: nominal 2 mV/V cell, gain 128, 3.0 V excitation; give `--capacity-n` for an estimate in N), and a push response on each cell.

On FAIL "offset near the end of the range": a bridge wire is off or two colours are swapped.

## Stage D: drill IMU on Wire1 (no solder)

1. Unplug USB. Plug the drill IMU (the ISM330DHCX labelled "drill") into Wire1 with a STEMMA QT cable, daisy-chained from the axial ADC board's free connector or wired to pins 17/16 (docs/WIRING_BENCH.md, Stage D). Same build as Stages B and C; no reflash needed.
2. `.venv\Scripts\python.exe -m tools.bringup listen --port COM4 --seconds 20 --expect drill_imu,frame_imu,axial_adc`
   Watch `Missed samples`: Wire1 now carries the drill IMU and the axial ADC (about 60% busy by the budget in docs/WIRING_BENCH.md), so this is where missed samples would show first.
3. Recording: still bench, 60 s, unplug, copy, then:
   `.venv\Scripts\python.exe -m tools.bringup stage-d --session <session>`
   PASS needs: identity found (ISM330DHCX on Wire1 at 0x6A, WHO_AM_I 0x6B), 833 Hz, +-16 g, 500 dps read back, rate within 2% of the chip's trimmed rate (same rule as Stage B), no loss, |a| about 1 g, gyro near zero. Run `stage-c --session <same session> --no-push` too if you want to confirm the axial ADC kept its rate with the drill IMU on the same bus.
4. If the two IMUs misbehave (drill IMU ABSENT, WRONG_ID, or missed samples that reseating does not cure): unplug the drill IMU and carry on with the frame IMU only (agreed fallback, 2026-11-22); the logger reports the drill IMU ABSENT and keeps logging the rest.
5. Later, after soldering at the Makerspace: the drill IMU moves to SPI at 1,666 Hz with `--variant drill_spi` (docs/WIRING_BENCH.md, Stage D, SPI table); `stage-d` reads the bus from the session header and then expects 1666 Hz.

## Stage E: power sensor and RPM/Hall input path (motor OFF)

1. Unplug USB. Add the ACS37800 Qwiic board to the Wire chain (nothing on its high-current terminals). Optional: Hall sensor output to pin 2 (only an open-collector or 3.3 V output).
2. Recording: plug in, wave the magnet past the Hall sensor 5 times, wait 20 s, unplug, copy, then:
   `.venv\Scripts\python.exe -m tools.bringup stage-e --session <session> --expect-hall`
   PASS needs: the power sensor acknowledged with EEPROM readback, 50 Hz, the RPM capture armed, Hall edges seen. No RPM pulses is expected with the motor off.
3. Stop. Running the motor needs a separate team approval.

## After each stage

Keep the saved JSON results (path printed after `Saved:`) with the session and share them with the team, so the result is recorded. A PASS on hardware is the first real evidence for that stage; the rehearsal is not.

## Live viewer (optional, any stage)

`OrbitalDAQ.exe` or `Launch DAQ.cmd` (Connect tab, then Live; terminal fallback `.venv\Scripts\python.exe portable_server.py --open-browser`) shows the live stream in the app window; host recordings are saved in the data folder shown under Settings (default `C:\Users\<you>\OrbitalDAQ\runs`). Close it before running `listen` or a stage with `--port`: only one program can hold the port. (The Bring-up page's listen check and push test do not need this: they reuse the viewer's connection.)

## Tools in this kit

- `tools/bringup` (`python -m tools.bringup ports | listen | stage-a ... stage-e`): checks, never writes to the board.
- `tools/daqlink` (`python -m tools.daqlink info | sessions | files | download | put-config | compare`, firmware 0.4.0): the PC commands of the allowlist; reads session files and sends DAQCONFIG.TXT, never anything else.
- `tools/flash_teensy_logger.py`: the only command that touches the board; plan-only without `--i-have-the-board`.
- `tools/rehearse.py`: the whole pipeline on SYNTHETIC data.
- `tools/daqlog/logcheck.py`, `tools/daqcal/*`: the log checker and calibration tools the stages build on (docs/LOG_FORMAT.md, docs/CALIBRATION.md).

## Primary references

- PJRC Teensy 4.1 (3.3 V I/O, not 5 V tolerant): https://www.pjrc.com/store/teensy41.html
- PJRC Wire pins: https://www.pjrc.com/teensy/td_libs_Wire.html
- PJRC USB serial: https://www.pjrc.com/teensy/td_serial.html
- Teensy core 1.62.0 upload recipe: `.tools/arduino/data/packages/teensy/hardware/avr/1.62.0/platform.txt` (`tools.teensyloader.upload.pattern`), USB IDs in `cores/teensy4/usb_desc.h` (USB_SERIAL = 16C0:0483)
- Adafruit ISM330DHCX guide: https://learn.adafruit.com/lsm6dsox-and-ism330dhc-6-dof-imu
- Adafruit NAU7802 pinouts: https://learn.adafruit.com/adafruit-nau7802-24-bit-adc-stemma-qt-qwiic/pinouts
- ST ISM330DHCX datasheet DS13012 Rev 7: https://www.st.com/resource/en/datasheet/ism330dhcx.pdf
- Nuvoton NAU7802 datasheet Rev 1.7 (PU_CTRL CR bit, ADCO registers)
- Allegro ACS37800 datasheet: https://www.allegromicro.com/-/media/files/datasheets/acs37800-datasheet.ashx
