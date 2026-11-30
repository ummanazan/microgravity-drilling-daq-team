"""Orbital DAQ microSD log format (ODL1) reference tools.

Modules:
  codec           block and record layout, CRC, header JSON, golden vector
  reader          segment and session scanning with stale-block rejection
  logcheck        integrity and quality checker, CSV and run exports (CLI)
  virtual_logger  byte-exact SYNTHETIC session writer with fault injection (CLI)

The authoritative specification is docs/LOG_FORMAT.md.
"""
