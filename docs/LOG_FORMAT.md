# ODL1 microSD log format (format version 1)

Status: format specification, 2026-11-15. This file is authoritative. Two mirrors must agree with it and are checked by `tests/test_daqlog.py`:

- `tools/daqlog/codec.py`: Python reference codec (standard library only).
- `firmware/orbital_daq_logger/log_format.h`: C++ constants, packed structs, golden vector for the logger firmware.

Change all three together and bump `format_version` for any incompatible change.

## 1. Purpose and principles

The Teensy 4.1 microSD card is the primary record (team decision, 2026-11-15). The logger samples every sensor, stamps each sample with one 64-bit microsecond MCU clock (since 2026-11-22, for the polled sensors, at the completion of the status read that found the sample: section 4, "Status polling"; capture edge for RPM), pushes a record into a RAM ring, and the main loop packs records into 512-byte blocks and writes them to the card. Raw counts only: no calibration is ever applied on the Teensy. The USB stream to the laptop is a decimated copy and is not covered here.

Design goals, in priority order: every block self-validating (CRC, session, sequence); stale data on a reused card can never be mistaken for current data; loss is always visible (per-source counters, drop notices, block sequence); fixed record sizes so the firmware writer is trivial and the decoder fast; enough header metadata that a file alone can be converted to physical units later.

## 2. Conventions

- Little-endian, packed, no padding anywhere.
- Clock: one 64-bit microsecond counter since MCU boot (`clock_hz` 1,000,000). All times in the file are on this clock.
- CRC: CRC-32 IEEE 802.3 as in zlib (`zlib.crc32`) and FastCRC (`FastCRC32::crc32`): polynomial 0x04C11DB7 reflected, init 0xFFFFFFFF, final XOR 0xFFFFFFFF. Check value `crc32("123456789") = 0xCBF43926`.
- Provenance per source: `REAL` (read from hardware), `SYNTHETIC` (generated, for example the `ORBITAL_SYNTH=1` build or the host virtual logger), `ABSENT` (not fitted or not detected; no records expected). Any SYNTHETIC source sets the SYNTHETIC flag on every block of the session.

## 3. Block (512 bytes)

| Offset | Size | Field | Type | Meaning |
|---|---|---|---|---|
| 0 | 4 | magic | char[4] | ASCII `ODL1` |
| 4 | 2 | version | u16 | format version, 1 |
| 6 | 2 | flags | u16 | see flags table |
| 8 | 16 | session_id | u8[16] | random per boot (hardware TRNG), same in every block of the session |
| 24 | 4 | block_seq | u32 | continuous across all segment files of the session, starts at 0 |
| 28 | 2 | bytes_used | u16 | payload bytes used (0..468) |
| 30 | 2 | record_count | u16 | records in the payload (0 for HEADER blocks) |
| 32 | 8 | base_time_us | u64 | data block: absolute time of its first record; HEADER block: segment open time; empty block: time of writing |
| 40 | 468 | payload | | records (data block) or JSON text (HEADER block), then zero fill |
| 508 | 4 | crc32 | u32 | CRC-32 over bytes 0..507 |

The header is 40 bytes (the brief allowed up to 48). Every field the brief required fits in 40 bytes with `base_time_us` naturally 8-byte aligned at offset 32, leaving 468 payload bytes (91.4% efficiency). A segment index per block was considered and rejected: positional sequence checking (section 9) already detects misplaced blocks.

### Flags (u16)

| Bit | Name | Meaning |
|---|---|---|
| 0x0001 | HEADER | payload is UTF-8 segment header JSON; record_count is 0 |
| 0x0002 | CONTINUATION | with HEADER: the JSON continues from the previous block |
| 0x0004 | SEGMENT_END | last block of a segment closed normally (rollover or final close) |
| 0x0008 | FINAL | last block of the session, clean close; always together with SEGMENT_END |
| 0x0010 | SYNTHETIC | at least one source in this session is SYNTHETIC; set on every block |
| others | reserved | must be 0; logcheck reports UNKNOWN_FLAGS |

SEGMENT_END and SYNTHETIC are additions to the brief: SEGMENT_END lets the decoder tell a normally closed segment from one cut by power loss without reading the next file, and SYNTHETIC labels even a header-less fragment of a synthetic file.

## 4. Records

Records never span blocks. Each record is a 7-byte header followed by a fixed payload determined by its type.

| Offset | Size | Field | Type | Meaning |
|---|---|---|---|---|
| 0 | 1 | type | u8 | record type; 0x00 is never valid, so zero padding cannot parse as a record |
| 1 | 2 | counter | u16 | per-source counter, wraps at 65536 |
| 3 | 4 | dt_us | i32 | record time minus block base_time_us (signed) |

`dt_us` is signed because records from different sources may be pushed slightly out of time order (an I2C read finishes after a later SPI sample). Within one single-producer source, time strictly increases.

### Record types

| Type | Name | Payload | Payload bytes | Record bytes | Nominal rate | Bytes/s |
|---|---|---|---|---|---|---|
| 0x01 | frame_imu | i16 ax, ay, az, gx, gy, gz (raw ISM330DHCX) | 12 | 19 | 416 Hz | 7,904 |
| 0x02 | drill_imu | i16 ax, ay, az, gx, gy, gz (raw ISM330DHCX) | 12 | 19 | 833 Hz on I2C (default build), 1666 Hz on SPI and in the SYNTH build | 15,827 or 31,654 |
| 0x03 | axial_adc | i32 count (sign-extended 24-bit), u8 status | 5 | 12 | 320 SPS | 3,840 |
| 0x04 | torque_adc | i32 count (sign-extended 24-bit), u8 status | 5 | 12 | 320 SPS | 3,840 |
| 0x05 | power | u32 reg20, u32 reg21 (raw ACS37800 words) | 8 | 15 | 50 Hz | 750 |
| 0x06 | rpm | u32 period_ticks (tick rate in header) | 4 | 11 | 10 to 200 Hz, event | up to 2,200 |
| 0x07 | event | u8 code, u32 arg | 5 | 12 | sporadic | small |
| 0x08 | health | u32 ring_high_water, u32 total_drops, u16 i2c_err_wire, u16 i2c_err_wire1, u16 i2c_err_wire2, u32 sd_max_write_us, i16 mcu_temp_cdeg, u32 sd_sync_count | 24 | 31 | 1 Hz | 31 |
| 0x09 | drop | u8 source_type, u32 lost | 5 | 12 | on loss | small |

The proposed payloads were kept as briefed; no real problem was found. Notes:

- IMU: register output copied as six int16 in the order ax ay az gx gy gz. The ISM330DHCX burst order is gyro first (OUTX_L_G 0x22 then OUTX_L_A 0x28, DS13012 section 9.28 onward); the firmware swaps the two triplets when copying. Sensitivity comes from the header (`accel_mg_per_lsb`, `gyro_mdps_per_lsb`). Files written before 2026-11-22 name the LSM6DSO; the record layout is identical.
- ADC: NAU7802 24-bit two's complement, sign-extended to int32. Status bits: 0x01 CR (PU_CTRL.CR was set: with status polling the data read starts only after a status read saw CR = 1, so the bit is always set), 0x02 I2C_RETRY (retry or bus recovery needed), 0x04 LATE (the data read began more than half a conversion period after the sample's timestamp, i.e. the bus was busy that long; with data-ready wires it meant after DRDY), 0x08 FIRST (first conversion after power-up or reconfiguration).
- Power: ACS37800 register 0x20 (vrms in bits 15..0, irms in bits 31..16) and 0x21 (pactive in bits 15..0, signed, pimag in bits 31..16), logged untouched. Scale factors to volts, amps and watts depend on the board's divider and current range, so the firmware declares them in the header (`sources.power.scale`); the host may override them with a calibration file.
- RPM: one record per pulse edge after the first, with the period since the previous edge in timer ticks. `sources.rpm.tick_hz` and `pulses_per_rev` are declared. No record means no pulse.
- Health: `ring_high_water` is the maximum ring occupancy in bytes since boot; `total_drops` cumulative records dropped since boot (all sources); I2C error counters are cumulative and saturate at 65535; `sd_max_write_us` is the longest single SD write since the previous health record; `mcu_temp_cdeg` is the i.MX RT1062 die temperature in centi-degrees Celsius; `sd_sync_count` is cumulative.
- Drop: emitted by the writer as soon as ring space allows after a source lost records; `lost` is the count since that source's previous notice.

### Event codes

| Code | Name | Argument |
|---|---|---|
| 1 | BOOT | reset cause register (SRC_SRSR) |
| 2 | MARK | cumulative MARK button press count |
| 3 | STOP | cumulative STOP button press count |
| 4 | HALL_EDGE | cumulative Hall edge count (one per spindle revolution) |
| 5 | SYNC_LED | sync code word index; time is the LED pin write |
| 6 | SD_ERROR | SdFat error code (low 8 bits) or (error data shifted left 8) |
| 7 | CLOSE | close reason: 1 STOP long press, 2 low supply voltage, 3 other |

| 8 | MOTOR_STATE | motor builds only: state, or (reason shifted left 8), or (end reason shifted left 16), or (homed shifted left 24) |
| 9 | MOTOR_POS | motor builds only: position in steps, int32 two's complement, down positive |
| 10 | MOTOR_RATE | motor builds only: commanded rate, int32 milli-steps per second, down positive |
| 11 | MOTOR_CMD | motor builds only: motor op, or (result shifted left 8), or (1 shifted left 16 when accepted); result 255 = unknown parameter name |
| 12 | MOTOR_PARAM | motor builds only: parameter index shifted left 24, or the value (low 24 bits) |

CLOSE is an addition: it records why the session ended cleanly, immediately before the FINAL block.

#### Motor events (motor builds only, PROVISIONAL)

The logger built with `ORBITAL_MOTOR=1` (docs/USB_PROTOCOL.md, "Motor package") logs the motors as ordinary EVENT records on the same microsecond clock, so the format version stays 1 and every existing decoder reads these logs (older tools print the codes as `CODE_8` to `CODE_12`). The default build never writes them.

- MOTOR_STATE at every state change (boot, arm, every sequence phase, every stop or fault, reset, disarm). The tables the argument indexes are in `motor_core.h` and `tools/daqlink/motor_proto.py`: states IDLE 0, ARMED 1, JOG 2, HOMING 3, APPROACH 4, DRILL 5, DWELL 6, RETRACT 7, DONE 8, STOPPED 9, FAULT 10; reasons none 0, stop_cmd 1, pc_lost 2, limit_top 3, limit_bottom 4, driver_alarm 5, force 6, force_sensor 7, soft_limit 8, estop 9, run_time 10, homing_failed 11, depth_reached 12, time_limit 13.
- MOTOR_POS and MOTOR_RATE every 20 ms while either changed (so at 50 Hz while moving, nothing while still). Depth in um = steps x 5000 / 1600 with the PROVISIONAL 1600 pulses per rev and 5 mm lead (the segment header's `firmware.build` flags say which build wrote the log).
- MOTOR_CMD for every motor request the Teensy acted on or refused (ops: motor_status 0, motor_hb 1, motor_arm 2, motor_disarm 3, motor_stop 4, motor_reset 5, motor_jog 6, motor_drill 7, motor_set 8, motor_start 9; results: ok 0, not_allowed 1, over_ceiling 2, bad_value 3, inputs 4, no_heartbeat 5, not_ready 6). Heartbeats are logged too (5 per second, 60 bytes per second).
- MOTOR_PARAM for every accepted run parameter (indexes: home 0, start_um 1, depth_um 2, approach_ums 3, feed_ums 4, retract_ums 5, dwell_ms 6, time_ms 7, force_limit 8, drill 9, drill_dir 10, spinup_ms 11).

Data rate: about 1.3 kB/s more while moving, about 0.1 kB/s at rest.

### Counter semantics

Each record type has its own u16 counter. For sampled sources (IMUs, ADCs, power, health) the counter is assigned when the sample is found (status polling: at the completion of the status read that reported new data; power: at its 50 Hz trigger), before the data read and the ring push, and it advances even when the sample is then lost to a failed read or a full ring, so a counter gap equals the number of lost samples. EVENT has several producers (button ISRs, Hall ISR, main loop) sharing one counter assigned at ring push, so event counters follow push order and event times may be slightly out of order. RPM, DROP and HEALTH have one producer each.

### Status polling (firmware 0.2.0, 2026-11-22)

The delivered breakouts have their data-ready pins (ISM330DHCX INT1/INT2, NAU7802 DRDY) as bare holes and nothing can be soldered yet, so the firmware polls each sensor's status register about twice per sample period (team decision, 2026-11-22). The record layout and format version are unchanged.

How it works: a 10 kHz timer (100 us tick) marks each sensor's status read as due every `poll_period_us` (frame IMU 1000 us, drill IMU 500 us on I2C or 200 us on SPI, each NAU7802 1400 us: about 2.2 to 2.4 times the output rate, 3.0 on SPI). The bus interrupt reads one status byte (ISM330DHCX STATUS_REG 0x1E bit XLDA; NAU7802 PU_CTRL 0x00 bit CR). Only when it reports new data does the firmware read the 64-bit clock, assign the counter and then read the data (12 bytes from OUTX_L_G, or 3 bytes from ADCO_B2). The ACS37800 keeps its 50 Hz timed read and RPM its capture interrupt.

Timestamp rule: the record time is the 64-bit clock at the completion of the status read that found new data. The sensor finished the sample at some moment after the previous status read sampled the register and before this one did, so the logged time is always late, never early:

- minimum delay: about 0.03 ms (the rest of the status transaction after its data byte, plus interrupt entry);
- maximum delay: one poll period, plus the time the poll waited for the bus, plus one 97.5 us status read. Bus waits are at most one other transaction: about 0.34 ms on Wire (an ACS37800 read), 0.15 ms for the drill IMU on Wire1 (a NAU7802 read), 0.45 ms for the axial ADC on Wire1 (a drill IMU status plus data read), about 0 on Wire2.
- so the bound is about 1.4 ms for the frame IMU (period 2.4 ms), 0.75 ms for the drill IMU on I2C (period 1.2 ms), 0.21 ms for the drill IMU on SPI, 1.9 ms for the axial ADC and 1.5 ms for the torque ADC (period 3.1 ms). The delay is spread roughly evenly over one poll period (mean about half a poll period plus 0.1 ms), it does not accumulate, and each source's times still strictly increase. Analysis that needs sub-millisecond phase between sources should allow for it; the error is not corrected in the file.

Suspected missed samples: if a poll comes too late (bus busy or failing) the sensor overwrites a sample before it is read. The firmware treats a gap between accepted samples longer than 1.5 nominal periods as missed samples and advances the counter by the rounded number of missing periods (the rule proposed in section 14 question 2), so logcheck reports COUNTER_GAP for them. The poll periods are chosen so that a healthy sequence of samples is at most 1.4 periods apart and a missed sample at least 1.6 periods apart, for a sensor oscillator up to 5% off nominal (tests/test_firmware_contract.py); polling at exactly 2.0x would put both cases on the 1.5-period line. The running totals of suspected missed samples and of status polls that found no new data are sent on the USB health line (`samples_missed`, `polls_empty`; docs/USB_PROTOCOL.md); they are not stored in the health record, whose layout is fixed, because the counter gaps already carry the missed samples into the file.

Header additions (optional keys, readers ignore them): top-level `sampling` (`method`, `poll_tick_us`, `timestamp`) and per polled source `poll_period_us` and `sampling` (text). The per-source `drdy` and `int_pin` keys and the `pins` entries for the data-ready pins are no longer written. The IMU `config_readback` holds CTRL1_XL, CTRL2_G, CTRL3_C and INTERNAL_FREQ_FINE (0x63: the chip's own ODR error, read only, two's complement, 0.15% per LSB, DS13012 Rev 7 section 9.52 and Table 139). The firmware only records it (a read-only register has nothing to compare against); the host uses it: `tools/bringup` stage-b and stage-d judge the measured IMU rate against `(6667 + 0.0015 x INTERNAL_FREQ_FINE x 6667) / ODR_Coeff` (ODR_Coeff 32, 16, 8, 4 at 208, 416, 833, 1666 Hz) instead of the nominal rate (docs/HARDWARE_BRINGUP.md, Stage B). The delivered frame IMU holds 0x2D (+45, +6.75%). Timestamps are not corrected with it: they come from the Teensy clock. Firmware 0.4.0: when the INTERNAL_FREQ_FINE read does not answer, the key is left out of `config_readback` and the IMU is still set up and logged (0.2.0 to 0.3.1 ended it SETUP_FAILED); the rate check then uses its no-trim rule.

### Sensor configuration (firmware 0.3.0, 2026-11-22)

Since firmware 0.3.0 the buses, addresses and rates come from DAQCONFIG.TXT on the card, or from the built-in defaults when the file is missing, wrong or would overload a bus (docs/SENSOR_CONFIG.md). The record layout, block format, CRC and format version are unchanged; only header text is added, so every reader keeps working and old sessions decode as before.

Header additions (optional keys, readers ignore them):

- Top-level `config` (sorted keys): `bus_load_pct` (wire0, wire1, wire2 estimate for the layout in use), `bus_map` (per role: `address`, `bus` as in the file, `note`, `rate_hz`, `status`; `status` may be `SETUP_FAILED` since firmware 0.3.1, a part the scan found that stopped answering during setup, with the register in `note`), `card` (firmware 0.3.1: `attempts`, `sd_error`, `sd_error_data`, how the microSD card started at boot, as in the hello), `detected` (every device the boot-time scan found, up to 24, each `address`, `bus`, `id` (the WHO_AM_I or REVISION_ID byte read, or null), `part`; a bus whose scan stopped is listed with address null), `detected_total`, `file_bytes`, `file_text` (the file as read, up to 2048 bytes, bytes outside printable ASCII shown as `?`; null without a file), `file_truncated`, `problem_count`, `problems` (up to 8, `line N: ...`), `reason` (only with the defaults), `reason_code` (`NONE`, `NO_CARD`, `NO_FILE`, `READ_ERROR`, `INVALID`, `OVERLOAD`, `SELFTEST_FAILED`, `SYNTH_NO_FILE`, `SYNTH_CHECKED`), `selftest` (`checks`, `failed`, `first_failed` when one failed), `source` (`file` or `default`). So the log always says how the logger was configured.
- Each sensor source (frame_imu, drill_imu, axial_adc, torque_adc, power): `match` (where the role was looked for and what the scan found there). `bus`, `address`, `rate_hz` and `poll_period_us` are those in use. A role switched off with `none` has `status` `DISABLED`, `provenance` `ABSENT`, `bus` `none` and `rate_hz` null; a role not found has `address` null.

The header grows by about 1 to 9 kB (most of it the file text and the scan list), still a handful of HEADER blocks per segment; the firmware's header buffer is 16 kB.

## 5. Segment header (HEADER blocks)

Each segment file begins with one or more HEADER blocks holding compact UTF-8 JSON (sorted keys). If the text exceeds 468 bytes it continues in HEADER|CONTINUATION blocks; the decoder concatenates `bytes_used` bytes of each. HEADER blocks take block sequence numbers like any other block. Every segment repeats the full header, so each file is self-describing.

Required keys:

| Key | Meaning |
|---|---|
| format | "ODL1" |
| format_version | 1 |
| provenance | "REAL", "SYNTHETIC" or "MIXED" summary of the sources |
| firmware | object: name, version, build (flags such as ORBITAL_SYNTH=1), optional git |
| session_id | 32 lowercase hex characters, equal to the block session_id |
| session_number | integer in the folder name |
| segment_index | integer in the file name |
| segment_seconds | 600 |
| first_block_seq | block_seq of this file's first block |
| segment_open_us | MCU time the segment opened (same as the first block base_time_us) |
| clock_hz | 1000000 |
| ring_bytes | RAM ring size in bytes |
| sources | object keyed by source name (frame_imu, drill_imu, axial_adc, torque_adc, power, rpm, event, health, drop) |

Each `sources` entry carries `type`, `provenance` (REAL, SYNTHETIC, ABSENT), `rate_hz` (configured rate, null for event-driven sources and for a sensor switched off in DAQCONFIG.TXT), and as applicable: `part`, `bus`, `address`, ranges (`accel_range_g`, `gyro_range_dps`, `gain`), unit conversion (`accel_mg_per_lsb`, `gyro_mdps_per_lsb`, `counts_full_scale`, `scale` for power, `tick_hz` and `pulses_per_rev` for rpm), `identity` (bytes as read: ISM330DHCX WHO_AM_I 0x6B, NAU7802 REVISION_ID; empty if the part has none) and `config_readback` (configuration registers read back after setup, as hex strings). Synthetic files add a `generator` object (tool, version, seed, faults, label) and set `readback_note` explaining that readback values are synthetic.

Shortened example (from the virtual logger):

```json
{"clock_hz":1000000,"first_block_seq":0,"format":"ODL1","format_version":1,
 "firmware":{"build":"SYNTHETIC host generator","name":"virtual_logger","version":"w4-1"},
 "generator":{"faults":[],"label":"SYNTHETIC data, not a measurement","profile":"flight","seed":1,
   "synthetic_truth":{"...":"..."},"tool":"tools/daqlog/virtual_logger.py","version":"w4-1"},
 "provenance":"SYNTHETIC","ring_bytes":262144,"segment_index":0,"segment_open_us":2150000,"segment_seconds":600,
 "session_id":"456e4475a0f548f3e570e171dc84cc98","session_number":1,
 "sources":{"frame_imu":{"accel_mg_per_lsb":0.122,"accel_range_g":4,"address":"0x6A","bus":"Wire",
   "config_readback":{"CTRL1_XL":"0x68","CTRL2_G":"0x64","CTRL3_C":"0x44"},"gyro_mdps_per_lsb":17.5,
   "gyro_range_dps":500,"identity":{"WHO_AM_I":"0x6C"},"part":"LSM6DSO","provenance":"SYNTHETIC","rate_hz":416.0,"type":1},
   "rpm":{"provenance":"SYNTHETIC","pulses_per_rev":6,"rate_hz":null,"tick_hz":150000000,"type":6}, "...": "..."}}
```

## 6. Files and folders

```
/ODL/S<session_number:05d>_<first 8 hex of session_id>/SEG<segment_index:04d>.odl
e.g. /ODL/S00042_3fa29c1b/SEG0000.odl, SEG0001.odl, ...
```

- One folder per boot. `session_number` is one more than the highest `S#####` folder found on the card at boot (no EEPROM state needed); the session id suffix makes names unique even if numbering repeats.
- One segment file per 600 s of MCU time, measured from the session's first segment open. The writer rolls over at the first block boundary after the deadline: it flushes the current partial block with SEGMENT_END, truncates and closes the file, and opens the next one starting with HEADER blocks.
- Files are preallocated contiguously (SdFat `preAllocate`) for a full segment at the maximum data rate plus margin (about 40 MB), so their unused tail may hold whatever was on the card before. On every normal close (rollover or final) the firmware truncates the file to the bytes written. After a power cut the last file keeps its preallocated length; its tail is handled by the decoder rules.
- The session ends cleanly only when the firmware writes a FINAL block (with SEGMENT_END), after a CLOSE event; the logger firmware does this only on a 2 s STOP long press. Any other end (power cut, brown-out, crash) leaves NO_CLEAN_CLOSE. Power removal is the normal end of a flight, so logcheck reports NO_CLEAN_CLOSE as a WARN with the truncation point (exit 0), and as a FAIL only with `--strict`.

## 7. Writer rules (firmware and virtual logger)

1. A data block's `base_time_us` is the absolute time of its first record; each record stores `dt_us = t - base`.
2. A record that does not fit in the remaining payload, or whose `dt_us` would overflow int32, closes the current block first. Records never span blocks.
3. Full blocks are written as soon as they fill. Only the last block of a segment may be partial (or empty, carrying only flags); it has SEGMENT_END, and FINAL on clean close.
4. Records are packed in ring push order. The writer does not sort.
5. Unused payload bytes are zero; `bytes_used` and `record_count` describe the payload exactly.
6. The file system is synced once per second (team decision, 2026-11-15); a sync does not force a partial block out, so at most one partial block plus the unsynced ring content is lost on power cut.
7. Drops: when a sample cannot be pushed, its counter still advances and a per-source lost tally grows; the writer emits a DROP record for that source as soon as ring space allows and adds the count to the health `total_drops`.

## 8. Data rate and capacity

Record bytes at nominal rates (RPM at its 200 Hz maximum): about 50.3 kB/s; with the 512/468 block overhead about 55.0 kB/s, 107 blocks/s. The brief's 45 kB/s estimate was low mainly because the drill IMU alone is 31.7 kB/s. Measured on the virtual logger (generator version `w4-1`, 30-minute flight-profile file, RPM about 20 Hz during drilling only): 1043 blocks per 10 s, 53.4 kB/s. Sizes: about 33 MB per 10-minute segment, about 400 MB per 2 hours. The 256 kB ring holds about 4.8 s of traffic at 55 kB/s.

## 9. Decoder rules

For each segment file:

1. Block 0 must have a valid CRC, magic `ODL1`, version 1 and the HEADER flag; it defines the segment's `session_id` and `first_seq`. Otherwise the segment is unreadable.
2. A block at file index `i` is accepted only if its CRC is valid, magic and version match, its `session_id` equals block 0's, and `block_seq == first_seq + i` (positional continuity).
3. The data end (truncation point) is the end of the last accepted block. Everything after it is the trailing region and is never decoded: unwritten preallocation (all 0x00 or 0xFF), stale blocks from earlier sessions, out-of-sequence blocks, torn writes.
4. Invalid blocks between accepted blocks are mid-file losses: each is reported (CRC failure, foreign session, wrong sequence, unwritten) and decoding resumes at the next accepted block.

Refinement of the brief ("stop at the first break"): the first break is still reported, but because acceptance is positional, a block can only be accepted at the exact file position the writer would have used for that sequence number in this session, so resuming after an isolated bad block cannot admit stale data. Stopping at the first break would discard up to ten minutes of valid data after a single failed SD write. A power cut produces no accepted blocks after the break, so the truncation point is unchanged.

Across segments: segments are processed in index order; a segment whose header session id does not match the folder's session (folder name prefix, else the first readable segment) is excluded; `first_seq` of each segment must equal the previous segment's last accepted `block_seq + 1`; the session is cleanly closed only if the last segment's last accepted block has FINAL.

## 10. logcheck findings

`logcheck` exits 0 when there is no FAIL finding, 1 when there is at least one FAIL (or a WARN with `--strict`), 2 on usage or I/O errors. `--strict` also raises NO_CLEAN_CLOSE itself to FAIL severity in the report.

| Code | Severity | Condition |
|---|---|---|
| NO_SEGMENTS | FAIL | no SEG files |
| SEGMENT_UNREADABLE | FAIL | block 0 invalid, not HEADER, bad version, or header JSON invalid |
| SESSION_MISMATCH | FAIL | segment (or a mid-file block, or the folder name) from another session |
| SEGMENT_MISSING | FAIL | segment index missing from 0..max |
| SEGMENT_GAP | FAIL | block_seq does not continue from the previous segment |
| SEGMENT_NOT_CLOSED | FAIL | a non-last segment lacks SEGMENT_END |
| TRUNCATED_FILE | FAIL | file length is not a multiple of 512 |
| HEADER_MISMATCH | FAIL | header JSON disagrees with block header or file name |
| PROVENANCE_MISMATCH | FAIL | SYNTHETIC block flag disagrees with per-source provenance |
| BLOCK_SEQ_GAP | FAIL | mid-file lost blocks (with reasons) |
| CRC_FAIL | FAIL | mid-file CRC failures |
| BLOCK_STRUCTURE | FAIL | invalid record type, record crossing bytes_used, record_count mismatch, HEADER block after data |
| STALE_TRAILING_BLOCKS | FAIL, WARN | stale blocks after the data end; WARN only in the last segment of a session without clean close (expected after a power cut), FAIL otherwise (the firmware should have truncated) |
| UNTRUNCATED_TAIL | WARN | unwritten preallocated blocks after a closed segment |
| NO_CLEAN_CLOSE | WARN (FAIL with `--strict`) | no FINAL block; reports the truncation point (segment, byte offset, last block_seq, last base time). WARN by default because power loss is the normal flight ending (the firmware closes cleanly only on a 2 s STOP long press) |
| COUNTER_GAP | FAIL | per-source counter step other than +1 (mod 65536); reports missing count and times |
| TIME_NONMONOTONIC | FAIL | single-producer source time not strictly increasing (not applied to EVENT) |
| RATE_MISMATCH | FAIL | measured rate differs from configured by more than the tolerance (default 0.5%) |
| CLIPPING | FAIL | IMU value at -32768 or 32767; ADC count with absolute value at least 8,388,607 |
| STUCK_VALUES | FAIL | 50 or more identical consecutive samples (ADC count; IMU all six axes) |
| SOURCE_SILENT | FAIL | source declared REAL or SYNTHETIC with a rate but no records |
| UNEXPECTED_SOURCE | FAIL | records from a source declared ABSENT |
| UNDECLARED_SOURCE | FAIL | records from a source missing in the header |
| DROP_NOTICE | FAIL | any DROP record (per-source totals) |
| HEALTH_DROPS | FAIL | health total_drops above zero |
| SD_ERROR | FAIL | SD_ERROR event |
| I2C_ERRORS | WARN | any I2C error counter above zero |
| RING_HIGH_WATER | WARN | ring high-water above 75% of ring_bytes |
| SD_LATENCY | WARN | SD max write latency above 25% of the ring time computed from the header rates |
| HEADER_CHANGED | WARN | source configuration differs between segments |
| UNKNOWN_FLAGS, NONZERO_PADDING | WARN | reserved flag bits set; nonzero bytes after bytes_used |

Thresholds and their reasons:

- Rate. The measured rate is the counter span (records plus missing records) divided by the time span, so it measures the sensor's output data rate independent of losses; losses are reported separately as COUNTER_GAP. The check needs at least 10 records over at least 1 s. The 0.5% limit comes from the brief. The ISM330DHCX and NAU7802 run from internal oscillators. Bench data has shown the delivered frame IMU running about 6.9% above its nominal rate, as its own factory trim register predicts (docs/HARDWARE_BRINGUP.md, "IMU rate and the chip's clock trim"); the bring-up stage checks allow for that trim, but this plain rate check does not, so use `--rate-tolerance` for such a part rather than changing the format.
- Stuck, 50 samples. A live 24-bit NAU7802 at gain 128 shows several counts of noise, so two consecutive equal readings are already uncommon and 50 in a row (156 ms at 320 SPS) is effectively impossible unless the read path is frozen (stale register, I2C returning a cached buffer, converter halted). For the IMU all six axes must repeat together, which a live LSM6DSO cannot do because its noise floor is several LSB at these ranges; 50 samples is 120 ms at 416 Hz and 30 ms at 1666 Hz. Saturated ADC runs are reported as CLIPPING, not STUCK. The noise claims are to be confirmed on the bench; the threshold is `STUCK_RUN` in the codec and `kStuckRun` in the header.
- Ring and SD warnings are early warnings; data loss itself is FAIL through counters, drop notices and health.
- RPM is event-driven (`rate_hz` null): there is no configured-rate check and no RATE_MISMATCH. When the header declares `tick_hz` and `pulses_per_rev`, the report adds `sources.rpm.derived_rpm` with min, mean and max spindle speed, `rpm = 60 * tick_hz / (pulses_per_rev * period_ticks)`, over all periods; a period of 0 or longer than 0.5 s (it spans a stop or spin-up) is excluded and counted in `periods_excluded`. The human summary prints a `Spindle` line. No RPM records means the spindle never turned.

## 11. Exports

- `--csv-dir DIR`: one CSV per source with columns `provenance, t_s, session_t_s, counter, <payload fields>` (events add the event name). `t_s` is MCU seconds since boot, `session_t_s` seconds since segment 0 opened. Values are raw counts. `export_info.json` records the session, per-source provenance and column meanings.
- `--export-run DIR --start S --duration D [--project microgravity]`: writes a `portable_daq` run folder (`run.json`, `raw.jsonl`, `events.jsonl`, `samples.csv`) that `portable_daq.RunStore(DIR)` loads for dashboard replay. Limits follow `portable_daq` (duration 0.1 to 120 s). Frames are on a grid at the highest channel rate from the project config (each channel's `rate_hz`, falling back to the project's `sample_rate_hz`); each value is the mean over the trailing window of its channel period. Channels: `apparent_g` (frame IMU magnitude, nominal sensitivity), `vibration` (AC RMS of the drill IMU magnitude), `voltage`, `current`, `power` (declared ACS37800 scales), `rpm` (declared tick rate and pulses per revolution; 0 after 0.5 s without a pulse), and two added raw channels `axial_counts`, `torque_counts` (unit counts, uncalibrated). Axial force, torque, depth and orientation are not exported because they need calibration or sensor fusion (calibrated force, torque, acceleration and inertially corrected drilling force come from `tools/daqcal/apply.py`, docs/CALIBRATION.md). Each channel's `kind` starts with its provenance; run provenance is SYNTHETIC if any contributing source is SYNTHETIC, else RECORDED (the run store's word for REAL). MARK events become `annotation` events; drop notices become `packet_gap` events.

## 12. Golden vector

One fixed data block for the firmware boot self-test: the firmware encodes the records below with its own encoder into a zeroed 512-byte buffer, compares all 512 bytes with `kGoldenBlock`, and checks FastCRC32 over bytes 0..507 equals `kGoldenCrc`. A mismatch means the encoder, struct packing or CRC configuration is wrong and the firmware must not log.

Block header: magic `ODL1`, version 1, flags 0x0010 (SYNTHETIC), session_id 00 01 02 ... 0f, block_seq 7, bytes_used 143, record_count 9, base_time_us 1234567890, CRC-32 0x56FC4EF8 (stored f8 4e fc 56).

<!-- golden-table-begin -->
| # | Offset | Type | Name | Counter | dt_us | Values | Fields |
|---|---|---|---|---|---|---|---|
| 1 | 40 | 0x01 | frame_imu | 100 | 0 | 120, -340, 8197, -5, 12, 3 | ax ay az gx gy gz |
| 2 | 59 | 0x02 | drill_imu | 65535 | 150 | -2049, 1024, 32767, -32768, 0, 7 | ax ay az gx gy gz |
| 3 | 78 | 0x03 | axial_adc | 4000 | -42 | 123456, 0x01 | count status |
| 4 | 90 | 0x04 | torque_adc | 4001 | 600 | -654321, 0x03 | count status |
| 5 | 102 | 0x05 | power | 9 | 1000 | 0x0FA05DC0, 0x00C812C0 | reg20 reg21 |
| 6 | 117 | 0x06 | rpm | 77 | 1234 | 8571428 | period_ticks |
| 7 | 128 | 0x07 | event | 3 | 2000 | 2, 1 | code (MARK) arg |
| 8 | 140 | 0x08 | health | 60 | 2500 | 16384, 0, 0, 1, 2, 12345, 4321, 60 | ring_high_water total_drops i2c_err_wire i2c_err_wire1 i2c_err_wire2 sd_max_write_us mcu_temp_cdeg sd_sync_count |
| 9 | 171 | 0x09 | drop | 0 | 3000 | 2, 5 | source_type (drill_imu) lost |
<!-- golden-table-end -->

Interpretations: the power words decode to vrms 24000, irms 4000, pactive 4800, pimag 200 raw; record 2 exercises counter 65535 and both IMU limits; record 3 exercises a negative `dt_us`.

Full block, 32 bytes per line:

<!-- golden-hex-begin -->
```
4f444c3101001000000102030405060708090a0b0c0d0e0f070000008f000900
d202964900000000016400000000007800acfe0520fbff0c00030002ffff9600
0000fff70004ff7f00800000070003a00fd6ffffff40e201000104a10f580200
000f04f6ff03050900e8030000c05da00fc012c800064d00d204000024ca8200
070300d00700000201000000083c00c409000000400000000000000000010002
0039300000e1103c000000090000b80b00000205000000000000000000000000
0000000000000000000000000000000000000000000000000000000000000000
0000000000000000000000000000000000000000000000000000000000000000
0000000000000000000000000000000000000000000000000000000000000000
0000000000000000000000000000000000000000000000000000000000000000
0000000000000000000000000000000000000000000000000000000000000000
0000000000000000000000000000000000000000000000000000000000000000
0000000000000000000000000000000000000000000000000000000000000000
0000000000000000000000000000000000000000000000000000000000000000
0000000000000000000000000000000000000000000000000000000000000000
00000000000000000000000000000000000000000000000000000000f84efc56
```
<!-- golden-hex-end -->

## 13. Tools

Run from the project root with the project venv (Python 3.11.5, standard library only):

```
.venv/Scripts/python.exe -m tools.daqlog.virtual_logger OUT_PARENT --duration 1800 [--seed 1] [--segment-seconds 600] [--session-number 1] [--fault drop|drop_notice|crc|truncate|stale|clip|stale_tail|no_close ...] [--profile flight|deadweight|six_position] [--write-plan DIR]
.venv/Scripts/python.exe -m tools.daqlog.logcheck PATH [--json] [--strict] [--rate-tolerance 0.005] [--csv-dir DIR] [--export-run DIR --start S --duration D]
.venv/Scripts/python.exe -m unittest tests.test_daqlog -v
```

Both CLIs also run as scripts (`.venv/Scripts/python.exe tools/daqlog/logcheck.py PATH`). The virtual logger is deterministic: the same seed, duration, segment length, faults, profile and session number give byte-identical files. Every file it writes is SYNTHETIC (block flag, header provenance, generator label).

Virtual logger profiles (generator version `w4-1`): `flight` (default; parabolas with drilling in micro-g from session time 29 s for 16 s of every 80 s, spindle about 210 RPM free running and 200 RPM at the 25 N plateau, so RPM records arrive at about 20 Hz while drilling and never while stopped; the axial cell also carries a 0.35 kg sled seen along frame IMU +z), `deadweight` (93 s of static load steps on both load cells, two up-down cycles) and `six_position` (29 s, both IMUs static in each axis-up and axis-down orientation). `--duration` is required only for `flight`. `--write-plan DIR` writes the calibration plan CSV files (the injected loads or orientations with their session-time windows) that `tools/daqcal` reads. The SYNTHETIC sensor errors (load-cell offset, scale, torque nonlinearity, axial hysteresis in the deadweight profile, per-axis IMU bias and scale, gyro bias) are declared in the header (`sources.*.synthetic_model`, `generator.synthetic_truth`) so tests can compare recovered calibrations with the injected truth. See docs/CALIBRATION.md.

Fault flags and the finding each must produce: `drop` (25 drill IMU records skipped) COUNTER_GAP; `drop_notice` (12 frame IMU records dropped with a DROP record and health drops) DROP_NOTICE; `crc` (one byte flipped mid segment 0) CRC_FAIL; `truncate` (last file cut to a non-multiple of 512) TRUNCATED_FILE; `stale` (axial ADC frozen 1.25 s) STUCK_VALUES; `clip` (drill IMU az at 32767 for about 8 samples) CLIPPING; `stale_tail` (24 blocks of an older session appended after the FINAL block) STALE_TRAILING_BLOCKS; `no_close` (no FINAL, 32 unwritten preallocated blocks) NO_CLEAN_CLOSE as a WARN (exit 0; exit 1 with `--strict`). Every other fault exits 1.

## 14. Open questions for the firmware

1. Clean close trigger. Settled for now: the firmware closes cleanly on a 2 s STOP long press, and power removal (the normal flight ending) leaves NO_CLEAN_CLOSE, which logcheck reports as a WARN unless `--strict`. A supply-voltage detect with hold-up capacitance remains a possible later addition.
2. Missed samples. Implemented: when the time since the previous accepted sample exceeds 1.5 periods, the counter advances by the rounded number of missed periods (section 4, "Status polling"); with polling the same rule covers samples overwritten before a poll read them.
3. Drill IMU acquisition. Since 2026-11-22 every IMU is status-polled (no data-ready wires): 833 Hz on Wire1 now, 1666 Hz on SPI after soldering (still polled). The FIFO was not used; per-sample times follow the timestamp rule in section 4.
4. Out-of-order bound. Cross-source reordering is bounded by the longest delay between a sample's timestamp and its ring push (with polling: a data read waiting for the bus, under 1 ms). Records must never be reordered within one source; keep one producer per sampled source.
5. Ring sizing and placement. 256 kB holds about 4.8 s at 55 kB/s, far above typical SD write stalls (tens to a few hundred ms). It fits in RAM2 (DMAMEM). A byte ring of variable-length records keeps the ISR cost to one memcpy; the main loop packs blocks.
6. RPM timer. Confirm the FreqMeasureMulti tick rate on Teensy 4.1 and declare it in `sources.rpm.tick_hz` (the virtual logger uses a 150 MHz placeholder) and the driver's pulses per revolution.
7. ACS37800 scales. Declare `vrms_v_per_lsb`, `irms_a_per_lsb`, `pactive_w_per_lsb`, `pimag_var_per_lsb` for the board as fitted; record its EEPROM configuration words in `config_readback`.
8. Session numbering. Scanning the card for the highest `S#####` at boot is stateless but slower on a full card; an EEPROM counter is the alternative.
9. SD error recovery. After an SD error the firmware should log SD_ERROR and try to continue in a new segment with the block sequence continuing, so the decoder sees one SEGMENT_NOT_CLOSED or BLOCK_SEQ_GAP rather than silence.
10. Rate tolerance on real parts (section 10): measure ODR on the bench before treating RATE_MISMATCH as a hardware fault.
