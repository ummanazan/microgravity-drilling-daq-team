"""DAQCONFIG.TXT: the microSD sensor configuration file, Python twin of the firmware (standard library only).

The Teensy logger reads DAQCONFIG.TXT from the root of its microSD card once at power-up
(team rule 2026-11-22, "B+C": scan the buses by part ID, then apply the card file). This package is the same parser, validator, built-in
defaults, rate list, poll-period rule, bus-load estimate and sensor matching as
firmware/orbital_daq_logger/daqconfig.cpp, written so the two can be compared line by line, plus
generate(project), which writes a commented DAQCONFIG.TXT from a project file's device_config block.

How the two stay the same (there is no PC C++ compiler here):
  1. Shared tables: every constant table and every message template below is written exactly as in
     daqconfig.h / daqconfig.cpp (same printf-style text). tests/test_daqconfig.py extracts the C
     tables and asserts they are equal to these.
  2. Shared test vectors: tools/daqconfig/vectors.json holds config files, scan results and the
     expected answers. The Python tests run them through this module. tools/daqconfig/firmware_vectors.py
     turns the same file into firmware/orbital_daq_logger/daqconfig_vectors.h, and the firmware runs
     every vector through its own C code at every boot (like the log format's golden vector) and
     reports the result in the USB hello and the SD header (config.selftest). A test checks that the
     header is up to date with vectors.json.

Format reference with every message: docs/SENSOR_CONFIG.md. Command line:
  python -m tools.daqconfig check FILE [--build default|drill_spi|synth]
  python -m tools.daqconfig generate PROJECT_ID [--out FILE]
  python -m tools.daqconfig load PROJECT_ID          (bus-load estimate of the project's layout)
"""
from .model import *  # noqa: F401,F403  (the public names are listed in model.__all__)
from .model import __all__  # noqa: F401
