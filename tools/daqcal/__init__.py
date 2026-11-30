"""Host-side calibration and correction tools for ODL1 logs (W4). Standard library only.

The Teensy logs raw counts; nothing here runs on the Teensy (team rule, 2026-11-15: calibration is applied on the host, never on the Teensy).
Modules (each a CLI: python -m tools.daqcal.<name>, see docs/CALIBRATION.md):
  loadcell   dead-weight fit of the axial or torque load cell (linear or quadratic) with hold-out
  imu6       six-position accelerometer bias and scale, gyro bias
  inertial   drilling_force = cell force - supported mass * frame IMU axial acceleration
  apply      convert an ODL1 session to calibrated per-source CSV
  validate   check calibration and fixture-geometry files
Library modules: fit (least squares), calfile (file format), session (ODL1 extraction).
"""
TOOL_VERSION = 'w4-1'
