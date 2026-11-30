// SPDX-License-Identifier: GPL-3.0-or-later
// Passive board-timing probe only. No sensor claims or actuator commands.
#pragma once

constexpr char kManifestPrefix[] = R"json({"type":"hello","protocol":"orbital-daq/1","device_id":"TEENSY41-LINK-PROBE-NOT-ASSIGNED","boot_id":")json";
constexpr char kManifestSuffix[] = R"json(","firmware":"orbital-link-probe/0.1","provenance":"LIVE","channels":[{"id":"board_uptime_ms","name":"MCU uptime","unit":"ms","rate_hz":20,"calibration_id":"MCU-TIMER-UNCALIBRATED"},{"id":"loop_interval_us","name":"Telemetry emission interval","unit":"us","rate_hz":20,"calibration_id":"MCU-TIMER-UNCALIBRATED"}]})json";
constexpr char kSampleFormat[] = R"json({"type":"sample","boot_id":"%s","sequence":%llu,"timestamp_us":%llu,"values":{"board_uptime_ms":%llu,"loop_interval_us":%lu}})json";
