# Contributing

Team rules for working on this repository and on the bench kit. If you use AI coding tools, point them at this file and the README; they follow the same rules.

## The kit

- One person on the kit at a time. Whoever has it is the only person who wires, flashes or handles the microSD card. Handover notes are in [docs/BENCH_GUIDE.md](docs/BENCH_GUIDE.md#one-person-on-the-kit-at-a-time).
- Flash firmware only on USB power with no motor driver connected (team rule, 2026-11-15).
- Motor, step, direction and enable outputs need a separate team approval before any code drives them or anything is wired to them.
- The rest of the safety rules are in the README (Safety rules) and in [docs/BENCH_GUIDE.md](docs/BENCH_GUIDE.md#what-can-damage-parts-or-data).

## Before you push

Run these from the project folder in PowerShell, and push only when all three pass:

```
.venv\Scripts\python.exe -m tools.doctor
.venv\Scripts\python.exe -m unittest discover -s tests
.venv\Scripts\python.exe tools\rehearse.py
```

- The doctor's last line should read `DOCTOR: PASS (n checks)`. INFO lines are fine (for example `teensy usb` with no board plugged in).
- The tests end with `OK` (skips are fine; failures and errors are not).
- The rehearsal ends with `REHEARSAL: PASS (16/16 ...)`. It uses SYNTHETIC data only and never touches the board.

If you changed the firmware, also compile it (compile only, nothing is uploaded): `.venv\Scripts\python.exe tools\compile_teensy_logger.py`.

## Commits

- Small commits, one change each, with a message that says what changed and why (for example `daqcal: reject load tables with fewer than 5 points`).
- Work on `main` for small fixes, or on a short-lived branch for anything bigger; merge it back soon.
- Never commit sessions, recordings, bring-up results, calibration tables or files, `.env`, or anything from `%USERPROFILE%\OrbitalDAQ*` (runs, sessions, bring-up results, calibration). They live outside the repository on purpose; see "Where files go" in the README.

## Bench results

- Every check saves a JSON result outside the repository and prints its path on the `Saved:` line ([docs/BENCH_GUIDE.md](docs/BENCH_GUIDE.md#running-a-check)). That file is the record of the run: keep it.
- Write down each bench session in the team's shared notes: date, who, stage, firmware build, `RESULT:` line and the path of the saved JSON result. Calibration files follow the naming in [docs/CALIBRATION.md](docs/CALIBRATION.md).

## Reporting a FAIL

1. Do not improvise wiring changes. If the same stage fails twice after following its `Next:` line, stop.
2. Report it (an issue on this repository or the team chat) with: what you ran (the exact command), the `RESULT:` and `NEXT STEP:` lines, the firmware build on the board, and the saved JSON result attached.
3. [docs/READING_THE_CHECKS.md](docs/READING_THE_CHECKS.md) explains every check line, and [docs/BENCH_GUIDE.md](docs/BENCH_GUIDE.md#what-to-do-on-fail) lists the common failures.
