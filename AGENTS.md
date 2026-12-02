# Working on this repository

The starting point for an AI coding assistant, or a new contributor, opening this repository. It summarises the team rules and points to the documents that hold them; where this file and those documents disagree, the documents win.

## What this repository is

Logger firmware for a Teensy 4.1 that records IMUs, load cells and a power sensor to its microSD card, plus the host software for Windows and macOS (Orbital DAQ): a local Python server and desktop app for live viewing and review, and command-line tools for bench checks, session downloads and calibration. The microSD card is the master record; the USB stream is a live view only. It is not flight-qualified hardware, and it has not yet been validated for a full drilling test.

## Read first

1. [README.md](README.md): status, quick start, everyday commands, where files go, folder map and safety rules.
2. [CONTRIBUTING.md](CONTRIBUTING.md): team rules, the checks before pushing, commits and reporting a FAIL.
3. [docs/HOW_IT_WORKS.md](docs/HOW_IT_WORKS.md): what the system is, the firmware builds and the big design decisions.
4. [docs/BENCH_GUIDE.md](docs/BENCH_GUIDE.md): the practical bench manual, and [docs/LAB_WALKTHROUGH.md](docs/LAB_WALKTHROUGH.md): numbered bench procedures (Stage C, calibration, motors).
5. [docs/READING_THE_CHECKS.md](docs/READING_THE_CHECKS.md): every check line explained, with healthy values.
6. [docs/CALIBRATION.md](docs/CALIBRATION.md): calibration procedures, file formats and commands.
7. [docs/DESIGN_CHOICES.md](docs/DESIGN_CHOICES.md): usual practice compared with what this project does, and why.

## Setup and the commands that matter

Windows and macOS, Python 3.13 on both. Windows installs `requirements-lock.txt` and runs commands in PowerShell; macOS installs `requirements-lock-macos.txt` and runs them in Terminal (see "On a Mac" below). The firmware compiles and flashes on both (first flash on a real Mac 2026-12-02).

- Clone into a folder path of 56 characters or fewer. The Teensy compiler cannot open its own header files past the Windows 260-character path limit, and it reaches them through a 203-character tail below the project folder. The app itself works from any folder; `Setup.cmd` and the doctor check the length.
- Run `Setup.cmd` once. It creates `.venv`, installs the pinned, hash-checked packages, asks whether to set up the firmware tools (inside the project folder, in `.tools\`) and ends by running the doctor. Running it again changes nothing.

| Task | Command | A pass looks like |
|---|---|---|
| Check this computer (changes nothing) | `.venv\Scripts\python.exe -m tools.doctor` | last line `DOCTOR: PASS (n checks)`; INFO lines are fine |
| Unit tests (about 3 minutes) | `.venv\Scripts\python.exe -m unittest discover -s tests` | ends with `OK`; skips are fine, failures and errors are not |
| Rehearse the pipeline on SYNTHETIC data | `.venv\Scripts\python.exe tools\rehearse.py` | `REHEARSAL: PASS (17/17 steps passed)` |
| Compile the firmware (compile only, nothing is uploaded) | `.venv\Scripts\python.exe tools\compile_teensy_logger.py` | the last line reports `status=compiled` |
| Open the app | double-click `Launch DAQ.cmd` | a window titled "Orbital DAQ" with Connect, Checks, Live and Review tabs |

The app works without hardware: in the Connect tab choose **Virtual rig (simulation)**. Tests and the rehearsal run on the computer only and cannot prove anything about the board.

### On a Mac

- Install Python 3.13 from <https://www.python.org/downloads/> (macOS universal2 installer). Setup uses it by its install path, so an older `python3` from Apple, Homebrew or conda does not matter.
- Clone anywhere (no folder length limit on macOS), then double-click `Setup.command`, or run `./Setup.command` in Terminal from the folder. It creates `.venv`, installs `requirements-lock-macos.txt` with hash checks, asks whether to set up the firmware tools (`./Setup.command --firmware` adds them later), and ends with the doctor. If the firmware download stops with `CERTIFICATE_VERIFY_FAILED`, setup retries once with `/etc/ssl/cert.pem` and otherwise prints a FAIL line with the fix. If macOS refuses to open it because the folder came from a browser download, right-click it and choose Open once, or run `xattr -dr com.apple.quarantine <project folder>`; a `git clone` is not affected.
- Open the app with `Launch DAQ.command` (a Terminal window shows its log; closing the app window stops it).
- The commands in the table become `.venv/bin/python -m tools.doctor`, `.venv/bin/python -m unittest discover -s tests` and `.venv/bin/python tools/rehearse.py`; on a Mac the doctor's folder-path line is INFO, and its `arduino-cli` and `teensy core` lines are PASS with the firmware tools or INFO without them. The Teensy's port is `/dev/cu.usbmodem...` (from `.venv/bin/python -m tools.bringup ports`), not `COM4`.
- Everything works on the Mac: compiling and flashing (`.venv/bin/python tools/flash_teensy_logger.py --variant default --i-have-the-board`), checks, live view, review, session downloads and the calibration tools.

## Rules for an assistant

- Never upload or flash firmware, open the Teensy's serial port or send commands to a connected board unless the person at the kit explicitly asks. One person is on the kit at a time, and whoever has it is the only person who wires, flashes or handles the microSD card. Safe without the board: the doctor, `tools.bringup ports` (never opens a port), `tools\flash_teensy_logger.py --variant <build>` without `--i-have-the-board` (only prints the plan), the compile script, the tests and the rehearsal.
- Flash firmware only on USB power with no motor driver connected (team rule, 2026-11-15). Flashing is never done from the app.
- Motor, step, direction and enable outputs: only the motor builds (`motor`, `motor_nolimits`, `motor_estop`) drive them, and they have never run on hardware. Flashing a motor build and each motor stage (M0 to M4 in [docs/LAB_WALKTHROUGH.md](docs/LAB_WALKTHROUGH.md)) need a team go-ahead first. The hardware E-stop is not built; until it is, the bench supply's output switch, with a hand on it, is the hardware stop.
- Never commit sessions, recordings, bring-up results, calibration tables or files, `.env`, or anything from `%USERPROFILE%\OrbitalDAQ*` (`~/OrbitalDAQ*` on a Mac). They live outside the repository on purpose.
- Logging never depends on the PC: the Teensy logs from power-up to power-off, and if the PC disconnects, logging continues. No command can stop or pause logging.
- The PC may send only the allowlisted card commands: `sessions`, `files`, `read`, `crc`, `put_config` and `cancel`. No command can flash firmware, delete a file or stop logging. Only a logger running a motor build also accepts the motor commands of the Drill tab (checked on the Teensy against compiled-in ceilings); the default build answers them `unknown_op`.
- SYNTHETIC means generated data, never a measurement, and it is labelled in every file and screen. REAL or LIVE means measured. Keep the label on anything simulated.
- Calibration is never applied on the Teensy. The logger records raw sensor counts; conversion to physical units happens on the PC from calibration files.
- Keep the server local: it listens only on 127.0.0.1 and has no login.

## Before you push

Run the three checks in the table above (doctor, unit tests, rehearsal) and push only when all three pass, as [CONTRIBUTING.md](CONTRIBUTING.md#before-you-push) describes. If you changed the firmware, also compile it. Keep commits small, one change each, with a message that says what changed and why.

## Known quirk: the firmware build record

`tools\compile_teensy_logger.py` rewrites `docs/firmware-logger-build.json` on every run. With `--variant <build>` the record then lists only that build, and the flash tool checks a HEX file's SHA-256 against this record. If you compiled without meaning to change the firmware, restore the file before committing:

```powershell
git restore docs/firmware-logger-build.json
```

## Where things live

The folder map in the [README](README.md#folder-map) lists every folder. In short: the logger firmware is in `firmware/orbital_daq_logger/`, the command-line tools in `tools/`, the app's pages in `web/`, the unit tests in `tests/` and the documents in `docs/`. Recordings, sessions, bring-up results and calibration files go outside the repository, under `C:\Users\<you>\` (`~/` on a Mac; see "Where files go" in the README).

## Reporting a FAIL

Follow [CONTRIBUTING.md](CONTRIBUTING.md#reporting-a-fail): do not improvise wiring changes, stop if the same stage fails twice after following its `Next:` line, and report the exact command, the `RESULT:` and `NEXT STEP:` lines, the firmware build on the board and the saved JSON result. [docs/BENCH_GUIDE.md](docs/BENCH_GUIDE.md#what-to-do-on-fail) lists the common failures.
