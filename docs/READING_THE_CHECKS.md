# Reading the checks yourself

How to run every check we use and how to judge the result without help. Commands run in PowerShell from the project folder:

```powershell
cd C:\dev\microgravity-drilling-daq   # your clone folder
```

General rules:
- Every bring-up check prints PASS, WARN, FAIL or INFO per line and a `RESULT:` line at the end. FAIL and WARN lines come with `Probably:` (the likely cause) and `Next:` (what to try). Read those first. The setup doctor (section 0) is shorter: PASS, FAIL or INFO, a `fix:` line under each FAIL, and a `DOCTOR:` line at the end.
- Only one program can hold the Teensy's USB port. Close the Orbital DAQ app before running `listen` from PowerShell (the Checks tab inside the app reuses the app's connection instead).
- Every check saves a JSON result outside the repository: a session check (`stage-a` to `stage-e` with `--session`) in a `bringup` folder inside that session folder; `ports`, `listen`, the push test and the flash record in `C:\Users\<you>\OrbitalDAQ-bringup\`; `--out` overrides both. The path is printed after `Saved:`. Share that file when asking for help.
- A check can be wrong too. If the numbers look healthy but the verdict says FAIL (or the reverse), say so; that is how the 2026-11-22 USB rate bug in the check was found.

## 0. Is this computer set up? `Setup.cmd` and the doctor

On a new PC, follow the README [quick start](../README.md#quick-start-windows) (Python 3.13, Git, clone into a folder of 56 characters or fewer, then `Setup.cmd`; see the `folder path` line below for why the path matters). `Setup.cmd` creates `.venv`, installs `requirements-lock.txt`, asks whether to set up the firmware tools (about 100 MB download, about 1 GB on disk; say yes if you may compile or flash the Teensy) and ends by running the doctor. Running `Setup.cmd` again changes nothing; it is safe to run whenever something looks wrong. Options from a command prompt: `Setup.cmd --no-firmware`, `--firmware`, `--recreate-venv` (rebuild a broken `.venv`), `--yes` (no questions).

Run the doctor on its own at any time:

```powershell
.venv\Scripts\python.exe -m tools.doctor
```

If `.venv` is missing or broken, any Python can run it (it needs only the standard library): `py -3 -m tools.doctor`. Add `--json` for a machine-readable copy. It installs and changes nothing, lists serial ports without opening them, and loads the window backend without opening a window.

Output from a fresh clone on 2026-11-27 (deliberately cloned into a very deep temporary folder, so it shows a FAIL; the `fix:` line is updated to the doctor's current wording; long paths shortened to `<clone>`, the user name to `<you>`, 14 identical `pkg` lines left out):

```
PASS  python                         Python 3.13.9 (C:\Users\<you>\AppData\Local\Programs\Python\Python313)
PASS  .venv                          Python 3.13.9 (<clone>\.venv\Scripts\python.exe)
PASS  pkg altgraph                   0.17.5
PASS  pkg pyserial                   3.5
PASS  window                         pywebview 6 backend loads (pythonnet + Edge WebView2); no window opened
PASS  arduino-cli                    1.5.1 (hash matches the pin; project-local config)
PASS  teensy core                    1.62.0 with the arm-none-eabi compiler (15.2.1)
FAIL  folder path                    122 characters (<clone>), over the 56 the Teensy compiler can handle: compiling fails with "No such file or directory" for its own headers
      fix: use a shorter folder (56 characters or fewer, for example C:\dev\microgravity-drilling-daq): either clone the project again there and run Setup.cmd, or move this folder there, delete .tools\arduino\arduino-cli.yaml in it and run Setup.cmd --recreate-venv --firmware (a .venv cannot be moved). Not compiling or flashing on this PC? Deleting .tools\arduino here makes this line INFO
PASS  data folder                    <clone>\..\data (environment) is writable
INFO  videos                         0 of 4 background videos (not in Git, too large); the Cinema skin shows the still planet picture instead
INFO  teensy usb                     no Teensy plugged in; fine for setup, needed only for hardware work (ports: COM3)
DOCTOR: FAIL (1 failed)
```

The same clone without the firmware tools gives `INFO folder path ... fine for the app, but firmware cannot be compiled from here` and `DOCTOR: PASS (25 checks)`; on the main PC (54-character folder) every line is PASS except `teensy usb` (INFO while the board is unplugged).

How to read it:
- Each line is `PASS`, `FAIL` or `INFO`, the check name, then what was found. Under every FAIL is one `fix:` line: do that, then run the doctor (or `Setup.cmd`) again. INFO never fails the run: it is an optional part that is not set up, or something that only matters for hardware work.
- The last line is `DOCTOR: PASS (n checks)` (exit code 0) or `DOCTOR: FAIL (k failed)` (exit code 1). n counts every line, INFO included.

| Line | What it checks | When it fails |
|---|---|---|
| python | The Python 3.13 the `.venv` was built on (from `.venv\pyvenv.cfg`), or, without a `.venv`, the one `Setup.cmd` would use (`py -3.13`, then `python`) | Python 3.13 missing or uninstalled after the `.venv` was made: install it from python.org; another version: `Setup.cmd --recreate-venv` |
| .venv | `.venv\Scripts\python.exe` runs and is Python 3.13 | Missing: run `Setup.cmd`. Broken or wrong version: `Setup.cmd --recreate-venv` (deletes and rebuilds only that folder) |
| pkg NAME (one per package) | Each of the 16 packages in `requirements-lock.txt` is installed at exactly that version | Run `Setup.cmd`; it installs only what differs. `pkg extras` (INFO) lists packages installed but not in the lock; they do no harm |
| window | pywebview loads its Windows backend and picks Microsoft Edge WebView2 (the desktop window of `Launch DAQ.cmd`) | Backend does not load: `Setup.cmd`. WebView2 missing (rare on Windows 11): install the WebView2 Runtime from Microsoft; until then the app opens in an Edge window |
| arduino-cli | `.tools\arduino\cli\arduino-cli.exe` has the pinned SHA-256, reports 1.5.1 and has the project-local config (Mac: see below the table) | INFO when the firmware tools are not set up. FAIL: run `Setup.cmd --firmware` (it never silently replaces a different executable or config; move those away first, as the fix line says) |
| teensy core | Teensy core 1.62.0 and its arm-none-eabi compiler are installed in `.tools\arduino\data` | Run `Setup.cmd --firmware` |
| folder path | The project folder path is 56 characters or fewer. The Teensy compiler cannot open its own header files past Windows' 260-character path limit, and it reaches them through a 203-character tail below the project folder | INFO when the firmware tools are not set up (the app works from any folder). FAIL when they are. Fresh clone: clone again into a folder of 56 characters or fewer and run `Setup.cmd` there. Moving this folder instead: after the move delete `.tools\arduino\arduino-cli.yaml` (it holds the old absolute paths) and run `Setup.cmd --recreate-venv --firmware`, because a `.venv` cannot be moved. If this PC will not compile or flash, deleting the `.tools\arduino` folder turns the line back to INFO |
| data folder | The folder the app saves runs to (`DAQ_DATA_DIR`, else Settings > Change data folder, else `C:\Users\<you>\OrbitalDAQ\runs`) accepts a file (one empty temporary file is created and deleted); a folder that does not exist yet passes if it can be created on the first run | Pick another folder in the app's Settings, or set `DAQ_DATA_DIR` in `.env` |
| videos | The four orbital background videos in `web\assets\videos` (too large for Git, so a clone does not have them) | Never fails: without them the Cinema skin shows the still planet picture |
| teensy usb | Lists serial ports through pyserial and looks for the logger's USB ID 16C0:0483; never opens a port | Never fails: PASS with the COM name when the logger is plugged in, INFO otherwise (section 1 explains each case) |

On a Mac, setup is `./Setup.command` (or a double-click) and the doctor is `.venv/bin/python -m tools.doctor` (without a `.venv`: `python3 -m tools.doctor`). The lines differ in four places: `python` looks for python.org's 3.13 first (`/Library/Frameworks/Python.framework/Versions/3.13/bin/python3`, then `python3.13`, Homebrew's paths, then `python3`); the `pkg` lines are the 12 packages of `requirements-lock-macos.txt`; `window` loads pywebview's Cocoa backend (WKWebView) without opening a window; and `folder path` is always INFO (the length limit is a Windows one). The Teensy shows as `/dev/cu.usbmodem<digits>`.

Firmware tools on a Mac (since 2026-12-01; set up with `./Setup.command --firmware`): `arduino-cli` and `teensy core` work as on Windows. Without the tools both lines are INFO (`not set up (optional, ...; add with Setup.command --firmware)`). With them they are PASS or FAIL: `arduino-cli` checks `.tools/arduino/cli/arduino-cli` against its copy inside the pinned `arduino-cli_1.5.1_macOS_ARM64.tar.gz` (Intel Mac: `..._macOS_64bit.tar.gz`), which must stay in `.tools/arduino`, and runs `arduino-cli version`; a FAIL saying `cannot verify` means that archive is missing or changed, and `Setup.command --firmware` fetches it again. `teensy core` also names the CPU types of the Teensy loader tools, read with `/usr/bin/file` (for example `loader tools: arm64 + x86_64 (native on this Mac)`); it is FAIL only on an Apple-silicon Mac whose loader tools are Intel-only while Rosetta 2 is missing (fix: `softwareupdate --install-rosetta`, your call). To look yourself: `file .tools/arduino/data/packages/teensy/tools/teensy-tools/1.62.0/teensy_post_compile`. Seen on a real Mac (Apple silicon) on 2026-12-02: `DOCTOR: PASS` with `arduino-cli` and `teensy core` both PASS and the loader tools `arm64 + x86_64`.

**When the firmware-tools step of setup fails** (either system), setup prints one `Firmware tools: FAIL: <what failed>` line with a `fix:` line under it, then a summary `Setup: FAIL: firmware tools not set up (read the FAIL line and its fix: above); ...`, and the window ends with "Setup finished with problems". The doctor that runs after it can still say PASS (without the firmware tools its two firmware lines are INFO): the app works, only compiling and flashing do not. Example from a Mac whose python.org Python has no certificates of its own: the download stops with `CERTIFICATE_VERIFY_FAILED`; setup retries once with the certificates macOS ships (`/etc/ssl/cert.pem`, the archive is still refused unless its SHA-256 matches the pin), and if that fails too the `fix:` line says to run "Install Certificates.command" (Applications > Python 3.13) or `SSL_CERT_FILE=/etc/ssl/cert.pem ./Setup.command --firmware`.

Output on a Mac with the logger plugged in, 2026-12-01, before the firmware tools came to the Mac (so the two firmware lines read differently now; home folder shortened to `~`, 9 `pkg` lines left out):

```
PASS  python                         Python 3.13.9 (/Library/Frameworks/Python.framework/Versions/3.13/bin)
PASS  .venv                          Python 3.13.9 (~/dev/microgravity-drilling-daq/.venv/bin/python)
PASS  pkg pyobjc-framework-WebKit    13.1
PASS  pkg pyserial                   3.5
PASS  pkg pywebview                  6.2.1
PASS  window                         pywebview 6 Cocoa backend loads (pyobjc + WebKit WKWebView); no window opened
INFO  arduino-cli                    Windows only for now: compile and flash the Teensy on a Windows PC; everything else works here
INFO  teensy core                    Windows only for now: compile and flash the Teensy on a Windows PC; everything else works here
INFO  folder path                    42 characters; the length limit only matters for compiling firmware on Windows
PASS  data folder                    ~/OrbitalDAQ/runs (default) will be created on the first run (in ~)
INFO  videos                         0 of 4 background videos (not in Git, too large); the Cinema skin shows the still planet picture instead
PASS  teensy usb                     Teensy logger on /dev/cu.usbmodem216050901 (USB 16C0:0483); port not opened
DOCTOR: PASS (21 checks)
```

## 1. Find the board: `ports`

```powershell
.venv\Scripts\python.exe -m tools.bringup ports
```

Lists serial ports; never opens one.
- PASS looks like `PASS  Teensy found  COM4 (USB 16C0:0483)`. Note the COM name for the next commands.
- `16C0:0483` is the Teensy's USB ID. Other ports (for example COM3, "not a Teensy") are other devices; ignore them.
- FAIL with no Teensy: charge-only cable, board unpowered, or a brand-new Teensy still running its blink program (normal before the first flash).

## 2. Flash: `flash_teensy_logger.py`

```powershell
.venv\Scripts\python.exe tools\flash_teensy_logger.py --variant default --i-have-the-board
```

- Without `--i-have-the-board` it only prints the plan (safe to run anytime).
- `SHA-256: ... (matches docs/firmware-logger-build.json)` means the file is the one the build recorded.
- Answer `yes` (USB is the only power source; sensors powered from the Teensy's 3.3V pin are fine) and `no` (no motor driver).
- Done when it prints `FLASH: PASS (uploader exit 0)`. If the Teensy Loader window waits, press the white button on the Teensy once.
- Variants: `synth` (made-up data, no sensors), `stall_synth` (stall test), `default` (real sensors), `drill_spi` (after soldering). See docs/DESIGN_CHOICES.md. The motor builds (`motor`, `motor_nolimits`, `motor_estop`) are not listed by `--variant` on purpose; they are flashed with `--hex <file> --hex-sha256 <hash>`, and then the plan shows `SHA-256: ... (matches --hex-sha256)` ([LAB_WALKTHROUGH.md](LAB_WALKTHROUGH.md#flash-the-motor-build)).

## 3. Live check: `listen`

```powershell
.venv\Scripts\python.exe -m tools.bringup listen --port COM4 --seconds 20
```

Reads the USB stream for 20 seconds, read-only. Line by line:

| Line | What it means | Healthy |
|---|---|---|
| Hello | The firmware introduced itself | Right version (for example `orbital-daq-logger/0.4.1`, the current firmware); provenance `LIVE` for real sensors, `SYNTHETIC` for the synth build |
| Golden self-test | The log encoder checked itself against a known answer at boot | `golden_ok true` |
| SD card | The microSD card is being written | `sd_ok true, logging to session S000NN` |
| Line CRC | Every USB line carries a checksum | `0 CRC rejects` |
| USB rate | Sample lines per second on USB | About 50, `0 sequence gaps`. 0.0 means no sensor is producing samples (see Devices) |
| Health maxima | Peaks reported by the Teensy | ring well under 262,144 B; SD max write a few to about 30 ms is normal |
| Logger loss | Samples lost before reaching the SD card | `drops 0, sd_errors 0`. Anything else is serious |
| I2C errors | Bus errors | INFO "none during this listen" is fine (often the start-up scan). WARN means errors while listening: reseat cables |
| USB drops | Lines the Teensy could not send on USB | INFO "none during this listen" is fine (they happened while nothing had the port open). The SD card is unaffected either way |
| Status polling / Missed samples | Polling health per sensor | `0 suspected missed`. Empty polls are normal (the Teensy asks about 2.3x per sample) |
| Devices | Each sensor's status | `REAL` = measured, `SYNTHETIC` = made up, `ABSENT` = not connected or not found |
| Sensor config | Where the layout came from | "DAQCONFIG.TXT ... in use" or "built-in defaults used" with the reason |
| Sensor map (one line per role) | Each role's bus, address and status | FOUND for what you wired; ABSENT notes say where the part was found instead |
| I2C scan | Every device that answered on each bus | Matches what you plugged in, for example `wire0 0x6A ISM330DHCX` |
| Commands | Firmware 0.4.0 and later: the PC commands the Teensy accepts | INFO `orbital-cmd/2 supported: sessions, files, read, crc, put_config, cancel (request parser self-test 94 of 94)` on 0.4.1 (0.4.0 shows `orbital-cmd/1` and `82 of 82`). A FAIL means its parser failed the boot self-test and it refuses every command (logging is fine; reflash). Older firmware: INFO "accepts no PC commands" |
| Command counters | Firmware 0.4.0: requests answered ok, rejected, file bytes sent, pauses, dropped | Pauses and dropped stay 0 or small; rejected counts every refused request (you can make one on purpose to see it) |
| IMU clock trim | Firmware 0.4.0: each IMU's INTERNAL_FREQ_FINE as read at boot | For the delivered IMU, `INTERNAL_FREQ_FINE +45 (0x2D, clock +6.75%)`. `unknown` for an IMU that is not plugged in, in the SYNTH build, or when the register did not answer (that IMU still logs) |

Red flags: Logger loss not zero; SD card false; USB rate 0 while a sensor is wired; a part in the I2C scan but ABSENT in the sensor map (that was the 0.3.0 bug).

## 4. Is the IMU reading real? (in the app)

Open the app, Connect to the Teensy, then look at the Frame IMU accel X, Y, Z values (Connect tab channel table or Live tab). The values are uncalibrated, so expect small offsets.
- Lying flat, chip up: Z near +1.0 g, X and Y near 0. Total (square root of X squared plus Y squared plus Z squared) near 1.0 g.
- On an edge: the axis pointing up reads about +1 g.
- Still: gyro values under about 1 degree per second.
- Example from 2026-11-22: flat gave x 0.112, y -0.007, z 1.007 g, total 1.013 g (PASS; the 0.11 g is a small tilt or offset that calibration removes).

**The IMU / rig attitude panel (Live tab).** It draws each IMU as the Adafruit board, with X, Y and Z as printed on it (X along the long edge away from the left STEMMA QT port, Y toward the 5-pin SCX/SDX/CS/DO/GND row, Z out of the chip). The angles are an estimate from the raw accel and gyro (docs/DESIGN_CHOICES.md, "IMU orientation"), not a measurement.
- Board flat, chip up, still: roll and pitch within about 1 degree of 0 (more if the bench is not level or the accel has an offset). Tip it on an edge: roll or pitch goes to about 90 and comes back when you lay it down.
- Yaw: starts at 0 (or wherever Zero yaw set it) and should stay within about a degree a minute at rest once the board has been still for a few seconds (that is when the gyro offset is learned). Yaw that keeps creeping several degrees a minute at rest means the board is not still (fan, vibration) or the offset is outside the 3 deg/s limit.
- A missing IMU says ABSENT and is not drawn; STALE means samples stopped (last pose shown dimmed).
- The caption shows "Host delay N ms": line arrival at the PC to drawn on screen, median. A few to about 20 ms is normal; hundreds of ms means the window is in the background.
- By hand, without the page: `curl http://127.0.0.1:8767/api/connections/orientation` (8767 is the default port, `DAQ_PORT` changes it) prints the same estimate as JSON: `roll`, `pitch`, `yaw` in degrees, `offset_learned`, `gyro_offset_dps`, `state`.

## 5. SD card log check: `stage-a`

After a long log: download the session over USB (section 8) or unplug USB, put the card in the PC and copy the newest `ODL\S000NN_xxxxxxxx` folder into `C:\Users\<you>\OrbitalDAQ\sessions\`, then:

```powershell
.venv\Scripts\python.exe -m tools.bringup stage-a --session C:\Users\<you>\OrbitalDAQ\sessions\S000NN_xxxxxxxx
```

| Line | Healthy |
|---|---|
| Session origin, Build | Written by the logger firmware, the build you flashed |
| Golden vector | Passed |
| Log integrity | CRC and block sequence clean |
| Session end | "no clean close" is expected when you stop by unplugging |
| Zero loss | No counter gaps, health drops 0 |
| Rates | Within 0.5% of the configured rates |
| SD timing | Max SD write tens of ms at most; ring high-water small |
| Duration | At least the required minutes |

Example from 2026-11-22 (SYNTH build): 43.7 min, 7,725,035 records, zero loss, all rates within 0.5%: PASS.

## 5b. IMU session check: `stage-b` (frame IMU) and `stage-d` (drill IMU)

```powershell
.venv\Scripts\python.exe -m tools.bringup stage-b --session C:\Users\<you>\OrbitalDAQ\sessions\S000NN_xxxxxxxx --out C:\Users\<you>\OrbitalDAQ-bringup
```

(`--out` keeps the JSON result out of the session folder; without it the result goes into `<session>\bringup\`.) The rate line is the one that needs explaining:

```
PASS  frame IMU rate  444.75 Hz measured vs 444.81 Hz expected (-0.01%); nominal 416 Hz, INTERNAL_FREQ_FINE +45 (0x2D) = +6.75% chip clock, +6.91% vs nominal
```

- **measured**: samples per second on the SD card, timed by the Teensy's crystal clock.
- **INTERNAL_FREQ_FINE**: the chip's own factory-measured clock error, read at boot and stored in the SD header. Each step is 0.15%; +45 means this chip's oscillator runs about 6.75% fast. Shown in decimal and hex (the header holds the hex byte; above 0x7F it is negative).
- **expected**: what this chip should deliver, ST's formula (DS13012 Table 139): 6667 x (1 + 0.0015 x trim) / ODR_Coeff, with ODR_Coeff 16 at 416 Hz, 32 at 208 Hz, 8 at 833 Hz. This is why 416 Hz "nominal" becomes 444.81 Hz expected.
- **verdict**: PASS within 0.5% of expected, WARN between 0.5% and 2%, FAIL beyond 2% (missed samples or a bus problem, not the chip's clock).
- **vs nominal**: the plain difference from the configured rate, for reference only.
- A header without INTERNAL_FREQ_FINE says `INTERNAL_FREQ_FINE not in the header`: within 2% of nominal is judged as before, 2% to 10% is a WARN (the chip may just run that far off), beyond 10% a FAIL.

Example from 2026-11-22: S00006 and S00007 (416 Hz) and S00008 (208 Hz) all measured within 0.01% of the trimmed rate: PASS. Before this check used the trim, the same sessions failed at +6.9% against nominal.

## 6. Sensor config file: `daqconfig`

```powershell
.venv\Scripts\python.exe -m tools.daqconfig generate microgravity --out F:\DAQCONFIG.TXT
.venv\Scripts\python.exe -m tools.daqconfig check F:\DAQCONFIG.TXT
```

`generate` writes a commented file for the card root (or use Save SD config file in the app). `check` runs the same rules the Teensy uses and prints every problem with its line number, the layout the logger would use, and the estimated bus load (must stay under 70%). After copying the file to the card and powering the Teensy, `listen` shows "Sensor config ... in use" or the reasons it was refused. Format reference: docs/SENSOR_CONFIG.md.

## 7. Software tests

```powershell
.venv\Scripts\python.exe -m unittest discover -s tests
.venv\Scripts\python.exe tools\rehearse.py
```

Healthy: `Ran N tests ... OK` and `REHEARSAL: PASS (17/17 steps passed)` (step 16 downloads a SYNTHETIC session from a pretend 0.4.1 Teensy, with damaged lines on the way, and runs stage-d on the copy; step 17 runs the motor package on the simulated rig: a full sequence with homing, then STOP mid-feed, a limit trip, a force-limit stop and a PC-loss stop). These run on the PC only; they cannot prove anything about the board (the 0.3.0 boot-order bug passed all 270 tests and showed up only on the Teensy).

## 8. Card commands by hand (firmware 0.4.0 and later): `daqlink`

The Teensy can list, send and receive files on its microSD card over USB while it keeps logging (docs/USB_PROTOCOL.md, "PC commands"). Close the app's USB connection first (or use the Connect tab's "Card on the Teensy" section, which does the same through the app).

```powershell
.venv\Scripts\python.exe -m tools.daqlink info --port COM4
.venv\Scripts\python.exe -m tools.daqlink sessions --port COM4
.venv\Scripts\python.exe -m tools.daqlink download S00008_56a45d72 --port COM4
.venv\Scripts\python.exe -m tools.daqlink compare C:\Users\<you>\OrbitalDAQ\sessions\S00008_56a45d72 C:\Users\<you>\OrbitalDAQ\card-copy\S00008_56a45d72
.venv\Scripts\python.exe -m tools.daqlink put-config --port COM4 --project microgravity
```

What to look for:
- `info`: `commands: orbital-cmd/2 enabled` (firmware 0.4.1; `orbital-cmd/1` is 0.4.0), `request parser self-test: 94 of 94 passed` (82 of 82 on 0.4.0), `download tuning knobs: --chunk 512 to 4096 ...` (0.4.0: `none`), and each IMU's `INTERNAL_FREQ_FINE` (or `unknown`). `DISABLED` means the parser failed its self-test: reflash.
- `sessions`: one line per `S#####_xxxxxxxx` folder with files and MB; the newest is marked `being written now (cannot be downloaded)`. Power-cycle the Teensy to close it.
- `download`: progress once a second, then `saved <folder> ...; every chunk CRC-32 and every file CRC-32 matched the Teensy`, `throughput: N MB/s`, `logger during the download: ring drops +0`, and how many 50 Hz lines arrived meanwhile with `sequence gaps +0`. Healthy: drops +0 (anything else means logging lost data, which must not happen; report it), throughput a few MB/s. The copy lands in `C:\Users\<you>\OrbitalDAQ\sessions\` (next to the app's `runs` folder; also the Checks tab's default sessions folder) with a `download.json` that records each file's size and CRC-32. If it stops (cable pulled, Ctrl+C), run the same command again: it continues from the `.part` file and re-checks everything.
- `download` on firmware 0.4.1 also prints the tuning used and the Teensy's own timing (next part).
- `compare`: `IDENTICAL` per file and `RESULT: PASS`. `SAME DATA ... only zero bytes after that` is also fine (an exFAT card can report a shorter size for a segment the logger never closed than Windows copies). `DIFFERENT at byte N` is a real mismatch.
- `put-config`: first the PC's own check (`PC check says used`), then the Teensy's verdict: `Teensy: OK, written True, used at the next power-up True` and `the previous file was kept on the card as /CFGHIST/DAQCONFIG_0001.TXT`. `REFUSED, written False` lists the problems (same messages as `daqconfig check`) and leaves the card's file as it was. Nothing changes until the next power-up; then `listen` says `DAQCONFIG.TXT from the microSD card is in use`.
- The downloaded folder works with every stage check, for example `.venv\Scripts\python.exe -m tools.bringup stage-d --session C:\Users\<you>\OrbitalDAQ\sessions\S000NN_xxxxxxxx --out C:\Users\<you>\OrbitalDAQ-bringup`.

### Reading the Teensy's download timing (firmware 0.4.1)

Tuning knobs, all optional (leave them out for the defaults): `--chunk` (file bytes per data line, 512 to 4096 in steps of 512, default 2048), `--budget` (Teensy microseconds of download work per loop pass while its ring buffer is nearly empty, 500 to 10000, default 3000), `--burst` (bytes per read request, default 1048576). A value outside the limits is refused on the PC before anything is sent, and the Teensy refuses it again (`bad_arg`). On 0.4.0 firmware the knobs are refused with `has no tuning knobs`.

```powershell
.venv\Scripts\python.exe -m tools.daqlink download S00008_56a45d72 --port COM4 --out C:\Users\<you>\OrbitalDAQ-tune\a
.venv\Scripts\python.exe -m tools.daqlink download S00008_56a45d72 --port COM4 --out C:\Users\<you>\OrbitalDAQ-tune\b --chunk 2560 --budget 5000
```

Use a new `--out` folder for each run: a download skips files it already verified in its folder.

After `throughput:` the output has these lines (numbers are an example, not a measurement):

```
tuning: orbital-cmd/2, burst 1048576 B, chunk default, budget default (Teensy used chunk 2048 B, budget 3000 us)
Teensy timing over 64 read requests: busy 11.20 s, 6.00 MB/s while busy
  SD reads 3.40 s (30%, longest 4.10 ms); encode and copy 1.70 s (15%); waiting for USB room 5.60 s (50%, 20100 of 32768 lines waited)
  ring pauses 0.00 s (0); rest of the loop 0.50 s (4%); 6.2 lines per loop pass (5300 passes, 900 ended by the budget); ring max 640 B of 262144
  PC side: 11.6 s in all, 0.40 s (3%) outside Teensy read requests (request round trips, file checks, CRC requests)
```

How to read it (the shares add up to about 100 % of `busy`):
- `MB/s while busy` close to `throughput`: the PC adds little; a big `PC side ... outside Teensy read requests` share means request round trips or the PC's own checks cost time (a bigger `--burst` helps the first). Healthy is about 3%. If it climbs back toward 40% at about 6 MB/s, the PC reader is waiting out its 50 ms port timeout after every request again (the bug fixed on 2026-11-22 in `tools/daqlink/link.py`).
- Measured reference (2026-11-22, firmware 0.4.1, defaults): `throughput` about 10.9 MB/s, `MB/s while busy` about 11.2, SD reads and encode about 50% each, waiting for USB room under 1%, ring max under 500 B. A run well below that with the same card points to something new.
- `waiting for USB room` is the largest share: the PC and its USB stack are the limit, not the Teensy. A larger `--chunk` carries more per USB round trip; `--chunk 2560` is the largest that still lets a line go while the previous one is in flight.
- `SD reads` is the largest share: the card is the limit; `longest` above about 10 ms means card housekeeping pauses (normal now and then, the ring absorbs them).
- `encode and copy` is the largest share: the Teensy's CRC and base64 work is the limit (then a binary data frame would be the next step, docs/USB_PROTOCOL.md "Throughput").
- `rest of the loop` large: the SD writer and the 50 Hz lines took the time, or passes ended by the budget often (`ended by the budget` close to `passes`): try a larger `--budget`.
- `lines per loop pass`: about 1 means each pass stopped at USB backpressure after one line.
- Safety, every run: `ring pauses` should be 0 (`(0)`), `ring max` small (hundreds of bytes; the pause threshold is 65536), and the `logger during the download: ring drops +0` line must say +0, with `sequence gaps +0` for the 50 Hz lines. Any drop is a failure to report, whatever the speed.

0.4.0 reference, measured on the board: 1.68 to 1.70 MB/s, ring high water 281 to 828 B, drops +0.
