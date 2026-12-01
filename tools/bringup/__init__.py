"""Bring-up kit for the Teensy 4.1 orbital DAQ logger (work package W5).

One command per stage, each printing PASS or FAIL with a plain-English reason and the next step,
and saving a small JSON result outside the repository. Run from the repo folder:

  .venv\\Scripts\\python.exe -m tools.bringup ports
  .venv\\Scripts\\python.exe -m tools.bringup listen --port COM5 --seconds 20
  .venv\\Scripts\\python.exe -m tools.bringup stage-a --session D:\\copied\\S00001_ab12cd34
  .venv\\Scripts\\python.exe -m tools.bringup stage-b --session ... [--port COM5]
  ... stage-c, stage-d, stage-e

On a Mac: .venv/bin/python instead of .venv\\Scripts\\python.exe, and the port is /dev/cu.usbmodem...
(`ports` prints it) instead of COM5.

Modules: report (results), decode (registers and hints), stages (session checks A to E), live
(ports and read-only listening), bench_session (SYNTHETIC firmware-shaped sessions for rehearsal
and tests), webapi (the dashboard's /bringup page service: the same checks from buttons). The runbook is
docs/HARDWARE_BRINGUP.md; wiring is docs/WIRING_BENCH.md.
Nothing here flashes, uploads or writes to the Teensy.
"""
