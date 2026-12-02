# USB protocol orbital-daq/2

Status: specification for the Teensy 4.1 logger (firmware side) and the laptop live viewer (host side). Written 2026-11-15; logger firmware 0.4.1 implements it. Host parser: `daq_protocol.py`; host reader: `serial_acquisition.py`; SYNTHETIC reference generator: `tools/orbital_v2_stream.py`.

The Teensy microSD log (docs/LOG_FORMAT.md) is the primary record. USB carries the live view from the device, and the device must never wait for the host. Up to firmware 0.3.1 the host never sent bytes to the device. Logger firmware 0.4.0 accepts a short allowlist of PC commands (team rule, 2026-11-22: no command may stop or pause logging, flash firmware or delete files): list the sessions on the card, download a session, upload DAQCONFIG.TXT. They are described in "PC commands" at the end (logger firmware 0.4.1 reports `orbital-cmd/2`; 0.4.0 reported `orbital-cmd/1`); nothing else is accepted, and the live view itself still sends nothing.

## Line framing

Every line is:

```
<compact JSON object>*<crc>\n
```

- `<compact JSON object>`: one JSON object, UTF-8, no newline inside, no spaces required (the host accepts any valid JSON, the firmware should emit compact JSON).
- `*`: one ASCII asterisk, immediately after the closing `}`.
- `<crc>`: exactly 8 lowercase hex digits of CRC-32 over the JSON bytes only (everything before the `*`). The polynomial and parameters are the standard zlib / IEEE 802.3 CRC-32 (reflected 0xEDB88320, init 0xFFFFFFFF, final XOR 0xFFFFFFFF), the same function as Python `zlib.crc32` and Teensy `FastCRC32::crc32`.
- `\n`: line feed. A preceding `\r` is tolerated and stripped.

Example (the CRC is real for this exact text):

```
{"type":"event","boot_id":"0000000000000000000000005e000001","timestamp_us":1000000,"code":2,"arg":1}*59655990
```

`tests/test_live_view.py` checks this vector.

Use `python -c "import zlib;print(format(zlib.crc32(b'<json>'),'08x'))"` to compute a vector, or `daq_protocol.encode_v2(packet)`.

### Host acceptance rules

| Input | Host action |
|---|---|
| CRC suffix present and matching | JSON parsed and validated |
| CRC suffix present, wrong value, or uppercase hex | rejected, `crc_rejects` incremented |
| No CRC suffix while an orbital-daq/2 hello is active, or a v2 hello without CRC | rejected, `crc_rejects` incremented |
| No CRC suffix, line is an `orbital-daq/1` hello or an orbital-daq/1 session is active | accepted as orbital-daq/1 (legacy probe firmware) |
| Bytes that are not valid UTF-8 | rejected, `undecodable_lines` incremented; never converted with replacement characters |
| Line longer than `max_frame_bytes` (16384) | rejected, `invalid_frames` and `oversize_lines` incremented; resynchronises at the next newline |
| Valid framing but JSON or schema invalid | rejected, `invalid_frames` incremented |

Rejected lines are kept as diagnostics (`source-wire.jsonl` with a `rejected` field, hex for undecodable bytes) and are never turned into samples.

## Messages

All integers are JSON integers. `timestamp_us` is the device's single 64-bit microsecond clock. `boot_id` is the 32 lowercase hex digit SD session id from the log header; it changes at every boot.

### hello (at boot, then every 5 s)

```json
{"type":"hello","protocol":"orbital-daq/2","device_id":"TEENSY41-ORBITAL-LOGGER",
 "boot_id":"<32 lowercase hex = SD session id>","firmware":"orbital-daq-logger/<version>",
 "log_format":1,"session":"S00001","sd_ok":true,"golden_ok":true,"provenance":"LIVE",
 "channels":[{"id":"frame_ax","name":"Frame IMU accel X","unit":"counts","rate_hz":50,
              "source_rate_hz":416,"provenance":"REAL","calibration_id":"UNCALIBRATED",
              "scale":0.000122,"scaled_unit":"g"}, ...]}
```

| Field | Rule |
|---|---|
| `protocol` | exactly `orbital-daq/2` |
| `device_id`, `firmware` | non-empty printable strings, at most 128 characters |
| `boot_id` | 32 lowercase hex digits |
| `log_format` | integer, the docs/LOG_FORMAT.md version (1) |
| `session` | `S` plus 5 digits |
| `sd_ok`, `golden_ok` | booleans. `false` makes the host show a red banner on the connections and mission pages |
| `provenance` | `LIVE` or `SYNTHETIC` (`SYNTHETIC` for the `ORBITAL_SYNTH=1` build) |
| `channels` | 1 to 64 descriptors, unique ids |
| channel `unit` | `counts`, `raw` or `ticks` for this firmware (see table below). A channel id the host knows must use the unit in `projects/microgravity.json` `device_channels` |
| channel `rate_hz` | the USB rate (50) |
| channel `source_rate_hz` | the true sampling rate on the Teensy (number, may be 0 when unknown). Since logger firmware 0.3.0 this is the rate in use: from DAQCONFIG.TXT when the card holds a valid one, else the built-in default (frame IMU 416, drill IMU 833 in the default build on Wire1 and 1666 in the SYNTH and `drill_spi` builds, ADCs 320, power 50); 0 for a sensor switched off with `none`, and for RPM (event driven). `projects/microgravity.json` lists the default build's rates |
| channel `provenance` | `REAL`, `SYNTHETIC` or `ABSENT`. A `SYNTHETIC` device must not declare `REAL` channels. `ABSENT` channels are omitted from samples |
| channel `calibration_id` | `UNCALIBRATED` (calibration is never applied on the Teensy) |
| channel `scale`, `scaled_unit` | nominal datasheet scale and its unit, or both `null`. Never a calibration |

#### Sensor configuration (optional, logger firmware 0.3.0)

After `channels` the hello carries how the logger chose its sensor layout at power-up (docs/SENSOR_CONFIG.md). The host accepts hellos without these three fields (older firmware); when present, `daq_protocol.sensor_config` checks their shape and the definition keeps them as `sensor_config`.

```json
"config":{"source":"default","reason":"DAQCONFIG.TXT has problems (listed), built-in defaults used",
          "problems":["line 5: 640 Hz is not allowed for NAU7802 (allowed: 10, 20, 40, 80, 320)"],
          "problem_count":1,"bus_load_pct":[27.6,64.1,12.5],"selftest":{"checks":70,"failed":0},"detected_total":4,
          "card":{"attempts":1,"sd_error":"0x00","sd_error_data":"0x00000000"}},
"bus_map":{"frame_imu":{"bus":"wire0","address":"0x6A","rate_hz":416,"status":"FOUND","note":"frame IMU found on wire0 at 0x6A"},
           "drill_imu":{"bus":"wire1","address":null,"rate_hz":833,"status":"ABSENT",
                        "note":"drill IMU expected on wire1 at 0x6A or 0x6B; ISM330DHCX found on wire0 0x6A, wire2 0x6A"}, ...},
"detected":[{"bus":"wire0","address":"0x6A","part":"ISM330DHCX"},{"bus":"wire2","address":"0x6A","part":"ISM330DHCX"}, ...]
```

| Field | Rule |
|---|---|
| `config.source` | `file` (DAQCONFIG.TXT in use) or `default` (built-in layout) |
| `config.reason` | only with `default`: why (docs/SENSOR_CONFIG.md lists every text) |
| `config.problems` | up to 3 problems, `line N: ...` (no prefix for whole-file problems); the SD header lists up to 8 |
| `config.problem_count` | all problems found (0 to 255) |
| `config.bus_load_pct` | estimated busy share of wire0, wire1, wire2 for the layout in use (conservative model, docs/WIRING_BENCH.md) |
| `config.selftest` | the config parser's boot self-test against the shared vectors: `checks` run, `failed` (must be 0; a failure means the defaults are used) |
| `config.detected_total` | devices that answered the scan (the list below may be shorter) |
| `config.card` | firmware 0.3.1 and later (optional for the host): how the microSD card started at boot, `attempts` (SdFat start attempts, 1 to 3), `sd_error` (`"0x17"` style, SdFat `sdErrorCode()` of the last failed attempt or config read, `"0x00"` if none) and `sd_error_data` (`"0x0000001F"` style, SdFat `sdErrorData()`). Fixed for the boot; later card trouble shows in `sd_ok` and the health line |
| `bus_map` | one entry per role `frame_imu`, `drill_imu`, `axial_adc`, `torque_adc`, `power`: `bus` (`wire0`, `wire1`, `wire2`, `spi`, `none`), `address` (`"0x6A"` style or null), `rate_hz` (0 when switched off), `status` (`FOUND`, `ABSENT`, `WRONG_ID`, `CONFIG_MISMATCH`, `SETUP_FAILED`, `DISABLED`, `SYNTHETIC`), `note` (plain words: where it was found, or where it was expected and where that part type was found instead; for a part found by the scan whose setup then failed, the register that failed, docs/SENSOR_CONFIG.md) |
| `detected` | up to 6 lines from the boot-time I2C scan: `bus`, `address`, `part` (`ISM330DHCX`, `LSM6DSO-family IMU, unsupported`, `NAU7802`, `assumed ACS37800 (no ID register)`, `unknown device`); a bus whose scan stopped after repeated bus errors comes first, with address null. Empty in the SYNTH build (no scan). The SD header lists everything |

#### IMU clock trims and PC commands (optional, logger firmware 0.4.0)

After `detected` the hello carries:

```json
"imu_freq_fine":{"frame_imu":null,"drill_imu":45},
"commands":{"protocol":"orbital-cmd/2","enabled":true,"selftest":{"checks":94,"failed":0}}
```

| Field | Rule |
|---|---|
| `imu_freq_fine` | each ISM330DHCX's INTERNAL_FREQ_FINE (0x63) as read at boot, a signed integer -128 to 127 (0.15 % of clock per step, DS13012 section 9.52), or null: the IMU is not FOUND, the register did not answer (firmware 0.4.0 still logs that IMU), or the SYNTH build. The SD header has the same byte in the IMU's `config_readback` (left out when it did not answer). `tools.bringup listen` prints it as INFO `IMU clock trim` |
| `commands.protocol` | `orbital-cmd/2` (firmware 0.4.1) or `orbital-cmd/1` (0.4.0); the version fixes the allowlist, the limits and the read knobs below, so they are not repeated in the hello. The PC sends a /1 logger only /1 requests |
| `commands.enabled` | false when the request parser failed its boot self-test: the Teensy then answers every request with `disabled` for the whole boot (logging is not affected) |
| `commands.selftest` | the request parser's boot self-test against the shared vectors (tools/daqlink/vectors.json): `checks` run, `failed` (must be 0) |

`daq_protocol.manifest_v2` keeps them as `commands` and `imu_freq_fine` (None for older firmware).

The worst-case hello with all these fields is about 6.08 kB, inside the 6144-byte line buffer (len + 11 checked) and the Teensy USB stack's 3 x 2048-byte transmit buffers (tests/test_daqconfig.py computes it from the literals; that limit is why the commands block names only the protocol version). These fields never change during a boot.

A hello that differs from the active one only in `sd_ok`, `golden_ok` or `session` updates the device status without ending the recording. Any other change with the same `boot_id` ends the host recording (new manifest). A new `boot_id` is a device reset (see below).

Channel ids and units:

| id | unit | scale |
|---|---|---|
| `frame_ax` `frame_ay` `frame_az` | counts | to `g` |
| `frame_gx` `frame_gy` `frame_gz` | counts | to `dps` |
| `drill_ax` `drill_ay` `drill_az` | counts | to `g` |
| `drill_gx` `drill_gy` `drill_gz` | counts | to `dps` |
| `axial_counts` `torque_counts` | counts | null |
| `power_reg20` `power_reg21` | raw | null |
| `rpm_period_ticks` | ticks | null |

### sample (50 Hz)

```json
{"type":"sample","boot_id":"<boot_id>","sequence":1234,"timestamp_us":24681000,
 "values":{"frame_ax":12,"frame_ay":-40,"frame_az":8190,"axial_counts":-1234567, ...}}
```

- `sequence`: unsigned 64-bit, advances by one for every sample line the firmware generates, including lines it dropped because the USB buffer was full. A host-side gap therefore counts both USB drops and transport loss.
- `timestamp_us`: the newest underlying reading in this line. Must not go backwards within a boot (equal values are accepted; backwards means a clock reset and ends the host run).
- `values`: latest raw value per channel, JSON numbers. `ABSENT` channels are omitted; no other channel may appear.
- The host displays `value * scale` in `scaled_unit` when `scale` is given, raw counts otherwise, and always labels which. Scaled values are nominal and uncalibrated.

### health (1 Hz)

```json
{"type":"health","boot_id":"<boot_id>","timestamp_us":24700000,"ring_high_water":4096,"drops":0,
 "i2c_errors":[0,0,0],"sd_ok":true,"sd_max_write_us":850,"usb_dropped_lines":0,"block_seq":18234,"segment":0,
 "sd_errors":0,"polls_empty":[14200,28100,9050,9061],"samples_missed":[0,0,0,0]}
```

The fields up to `segment` are required. `i2c_errors` lists the Wire, Wire1, Wire2 error counters. `usb_dropped_lines` is cumulative for the boot. `segment` is -1 while no SD segment is open. The host shows every field on the connections page and a compact set on the mission page, stores each health line in `health.jsonl` during a recording, and raises the red banner when `sd_ok` is false.

Optional fields (the host accepts lines without them, so older firmware keeps working):

| Field | Meaning |
|---|---|
| `sd_errors` | cumulative SD write or sync failures |
| `polls_empty` | logger firmware 0.2.0: cumulative status polls that found no new data, four numbers in the order frame_imu, drill_imu, axial_adc, torque_adc. Normal: about 1.2 to 2 per sample, because each sensor is polled about 2.2 to 2.4 times per sample period |
| `samples_missed` | logger firmware 0.2.0: cumulative suspected missed samples, same order: gaps between accepted samples longer than 1.5 sample periods. Zero on a healthy bus; the same loss appears as COUNTER_GAP in the SD log (docs/LOG_FORMAT.md, "Status polling") |

| `cmd_ok`, `cmd_rejected`, `cmd_bytes`, `cmd_pauses`, `cmd_aborted` | logger firmware 0.4.0 and later, cumulative: requests answered ok (a finished sessions, files, read, crc or put_config job, or a cancel); requests rejected (any error reply, and a put_config the parser refused); file bytes sent in data replies; times a job paused because the ring buffer passed a quarter full; jobs dropped because the PC stopped reading replies for 5 s |

`daq_protocol.health_v2` validates both lists (four non-negative integers) when present; `tools.bringup listen` reports them and warns when `samples_missed` is above zero for a sensor that is present. Both stay zero in the SYNTH build, which generates its samples on a fixed grid.

### event

```json
{"type":"event","boot_id":"<boot_id>","timestamp_us":24700123,"code":2,"arg":1}
```

`code` is the integer `EventCode` from `firmware/orbital_daq_logger/log_format.h`: 1 BOOT, 2 MARK, 3 STOP, 4 HALL_EDGE, 5 SYNC_LED, 6 SD_ERROR, 7 CLOSE, and in motor builds only 8 MOTOR_STATE (see "Motor package"; codes 9 to 12 go to the SD log only). The host also accepts the upper-case name as a string. `arg` is an unsigned integer whose meaning is in docs/LOG_FORMAT.md. MARK, STOP, CLOSE, BOOT and SD_ERROR appear in the run timeline; SD_ERROR is shown as a fault.

## Device reset

A message whose `boot_id` differs from the active hello means the device reset. The host finalizes the current host run as `interrupted` (writer flushed and fsynced), waits for the new hello, and when the previous session was orbital-daq/2 and recording, starts a new host run automatically with `previous_run_id` linking the two. orbital-daq/1 keeps its original rule: the run ends and recording needs an explicit restart. A stale stream (no samples) never restarts recording.

## Host recording and display

- Every accepted sample goes to `raw.jsonl` and every received line (accepted or rejected) to `source-wire.jsonl` through one background writer per run (bounded queue, open handles, flush every 0.5 s, fsync on finalize). A full queue is counted as `overflow`, shown as a red banner and stored in `run.json` `storage`; it is never silent.
- Serial runs are capped at 24 h of source time (`Settings.max_capture_s`); the browser holds a rolling `live_window_s` (300 s) window and fetches only frames after its last sequence (`/api/run/<id>?after=<sequence>&at=latest`). CSV export streams every frame from `raw.jsonl`.
- Counters shown on both pages: sequence gaps, CRC rejects, undecodable lines, other rejected lines, device `usb_dropped_lines`, device resets, plus the health fields. Each channel shows its declared rate and the host-measured rate over the last 5 s.
- IMU orientation (display only, `imu_orientation.py`): each line carries only the latest single reading of each IMU (the newest of about 16 at 833 Hz, not an average), and `timestamp_us` is the newest reading of any channel. The host feeds those 50 Hz readings, at the nominal `scale`, to a Mahony filter per IMU and pushes the estimate to the Live tab (`GET /api/connections/orientation/stream`, Server-Sent Events; `GET /api/connections/orientation` once; `POST /api/connections/orientation` `{"action":"zero"}` sets yaw 0). Review recomputes it from `raw.jsonl` (`GET /api/run/<id>/orientation?at=<s>`). Nothing is added to the stream, `raw.jsonl` or any other run file.

## PC commands (orbital-cmd/2, logger firmware 0.4.1; orbital-cmd/1 in 0.4.0)

A team rule (2026-11-22) allows PC commands from a short allowlist and forbids any command that stops or pauses logging, flashes firmware or deletes files; the first allowlist (approved the same day) is: list the sessions on the microSD card, download a session, upload DAQCONFIG.TXT (applies at the next power-up). Everything else is refused on the Teensy: there is no command that stops or pauses logging, flashes, deletes a file, or drives a motor, step, direction or enable output (the firmware has no code for any of these). Firmware: `cmd_proto.cpp` (parser), `cmd_link.cpp` (jobs and replies). PC: `tools/daqlink` (`proto.py` is the Python twin of the parser; `python -m tools.daqlink` is the command line; the Connect tab's "Card on the Teensy" uses the same client on the app's own connection).

### Requests (PC to Teensy)

One line, framed exactly like the device's lines: compact JSON, `*`, 8 lowercase hex digits of CRC-32 over the JSON, `\n`. The JSON is a strict subset so the C parser stays small:

- one flat object, no spaces anywhere, at most 10 key/value pairs (8 in orbital-cmd/1), no repeated key;
- keys: 1 to 16 characters of `a` to `z` and `_`;
- values: a string of `A-Z a-z 0-9 _ . + / = -` (no escapes, at most 2800 characters), or an unsigned decimal integer without leading zeros that fits 32 bits;
- the whole line at most 3072 bytes (without the newline); a trailing `\r` is ignored; empty lines are ignored.

Every request has `"type":"cmd"`, an `"id"` from 1 to 4294967295 (echoed in every reply) and an `"op"`:

| op | arguments | what the Teensy does |
|---|---|---|
| `sessions` | `start` (optional, 0 to 99999) | lists `/ODL/S#####_xxxxxxxx` folders with their `SEG####.odl` count and bytes, 16 per reply, and names the session being written now |
| `files` | `session`, `start` (optional) | lists that session's `SEG####.odl` files with sizes, 48 per reply |
| `read` | `session`, `file`, `offset`, `length` (1 to 1048576; 262144 in orbital-cmd/1), optional `chunk` and `budget` (orbital-cmd/2, below) | sends that byte range as data lines of `chunk` bytes (default 2048), then a `done` line. Refused for the session being written now |
| `crc` | `session`, `file` | reads the whole file in small slices and replies with its CRC-32. Refused for the session being written now |
| `put_config` | `size` (1 to 2048, the DAQCONFIG.TXT parser's limit), `crc` (8 lowercase hex of the file's CRC-32), `data` (standard base64 with `=` padding, exactly 4 x ceil(size / 3) characters) | checks the file with the logger's own DAQCONFIG.TXT parser and writes it only if that parser would use it (below) |
| `cancel` | none | stops a running sessions, files, read or crc job |

`session` must be `S` + 5 digits + `_` + 8 lowercase hex, `file` must be `SEG` + 4 digits + `.odl`: paths, other names and other folders cannot be named at all. Example:

```
{"type":"cmd","id":4,"op":"read","session":"S00008_56a45d72","file":"SEG0000.odl","offset":0,"length":65536}*<crc>
```

Read tuning knobs (orbital-cmd/2, firmware 0.4.1). They are arguments of `read`, not new commands: they change how fast the Teensy sends the bytes asked for, never what it sends or what logging does. Outside the limits the request is refused `bad_arg` (naming the knob) and nothing is done.

| knob | limits (firmware, `cmd_proto.h`) | default | what it does |
|---|---|---|---|
| `chunk` | 512 to 4096 bytes, a multiple of 512 (whole microSD sectors) | 2048 | file bytes per data line. Up to 2560 a framed line stays at or under 4096 bytes and can be written while the previous one is still on its way to the PC (below); 3072 and up need every USB buffer empty first, but carry more per round trip |
| `budget` | 500 to 10000 microseconds | 3000 | how long the read may work per loop pass while the ring buffer holds under 16 kB; above that every job is back to the 0.4.0 slice of 1500 us, and above 64 kB it pauses, whatever the budget |

```
{"type":"cmd","id":5,"op":"read","session":"S00008_56a45d72","file":"SEG0000.odl","offset":0,"length":1048576,"chunk":2560,"budget":5000}*<crc>
```

Order of checks (the same in C and Python; the shared vectors pin it): length (`too_long`), CRC suffix (`no_crc`, `bad_crc`), JSON shape (`malformed`), type/id/op (`malformed`), op name (`unknown_op`), arguments (`bad_arg`, naming the argument), and for put_config the decoded bytes against `crc` (`bad_data`). A request that fails any check is answered with an error reply, counted in `cmd_rejected`, and nothing is done.

### Replies (Teensy to PC)

Ordinary orbital-daq/2 lines of type `reply` (same CRC framing), always starting `{"type":"reply","id":...,"op":...,"status":...`:

| status | meaning and fields |
|---|---|
| `ok` | a finished command. sessions: `current` (name or null), `start`, `sessions` [{`name`, `files`, `bytes`, `current`}], `total`, `more`. files: `session`, `current`, `start`, `files` [{`name`, `bytes`}], `total`, `more`. crc: `session`, `file`, `size`, `crc`. cancel: `cancelled` (the id of the job stopped, 0 if none). put_config: below |
| `data` | one chunk of a read: `offset`, `len` (up to `chunk`), `crc` (CRC-32 of these bytes), `data` (base64) |
| `done` | the end of a read burst: `offset` (where the next read would start), `len` (bytes sent), `size` (file size), `eof`, `file_crc` (CRC-32 of the whole file when it has been read from offset 0 to the end without a gap, possibly over several read requests in this boot; else null), and in orbital-cmd/2 `stats` (below) |
| `refused` | put_config only: the file has problems; nothing was written and the old file is untouched |
| `error` | `error` (code), `detail` (plain words), `arg` (for `bad_arg`). A line the Teensy could not read at all (bad CRC, too long, not JSON) is answered with id 0 |

Error codes: `no_crc`, `bad_crc`, `too_long`, `malformed`, `unknown_op`, `bad_arg`, `bad_data`, `busy` (another job is running; only cancel is accepted), `disabled` (parser self-test failed this boot), `no_card`, `not_found`, `current_session`, `read_failed` (the card refused a read, or the logger restarted the card during the job), `write_failed` (put_config; the detail names the step), `stalled`.

`stats` of a `done` line (orbital-cmd/2), all non-negative integers for this one read request, measured with the Teensy's 64-bit microsecond clock:

| field | meaning |
|---|---|
| `us` | from accepting the request to building the done line |
| `lines` | data lines built |
| `chunk`, `budget_us` | the knob values used (the defaults when the request left them out) |
| `sd_us`, `sd_max_us` | time in microSD reads, and the longest single read |
| `enc_us` | CRC-32s, JSON, base64, and framing plus copying each line into the USB buffers |
| `usb_wait_us`, `usb_waits` | time built data lines waited for USB room (or for a waiting 50 Hz line to go first), and how many lines had to wait at all |
| `pause_us`, `pauses` | time and count of pauses because the ring buffer passed a quarter full |
| `passes`, `budget_ends` | loop passes that ran at least one step of this read, and how many of them stopped at the time limit rather than at USB backpressure |
| `ring_max` | the fullest the ring buffer was before any step of this read (bytes of 262144) |

`us` minus (`sd_us` + `enc_us` + `usb_wait_us` + `pause_us`) is the rest of the loop: the SD writer, the 50 Hz lines, and time between passes. How to read them: docs/READING_THE_CHECKS.md section 8.

put_config reply: `written`, `bytes`, `used_at_next_boot` (true only when written and the parser would use it), `source` (`file` or `default`: what the next boot would use), `reason` (why not, empty when used), `problem_count`, `problems` (up to 8, `line N: ...`, the same texts as `daqconfig check` and the hello), `bus_load_pct`, `old_file` (where the previous DAQCONFIG.TXT was kept, or null), `applies` (`at the next power-up`).

### put_config: how the file is replaced

1. The upload is checked with the logger's own parser (`dcfg::evaluate`, the same code that reads the file at power-up). Any problem, an estimated bus load over 70 %, or a failed parser self-test: `refused`, nothing written. Decision: a file the logger would ignore is never written, because writing it would only replace a working file with one that makes the next boot fall back to the built-in layout. Testing a deliberately bad file still works by copying it with a card reader.
2. The bytes go to `/DAQCONFIG.TMP` (the firmware's own temporary file, replaced on every upload), are synced, read back and compared.
3. The old `/DAQCONFIG.TXT`, if any, is moved to `/CFGHIST/DAQCONFIG_####.TXT` (numbered, never deleted).
4. `/DAQCONFIG.TMP` is renamed to `/DAQCONFIG.TXT`.

A power cut in step 2 leaves the old file untouched. Between steps 3 and 4 (one rename each, milliseconds) there is briefly no DAQCONFIG.TXT: the next boot would use the built-in layout and say "no DAQCONFIG.TXT", with the old file in /CFGHIST and the new one complete in /DAQCONFIG.TMP. A half-written DAQCONFIG.TXT cannot happen. The new file is used at the next power-up; the running boot keeps its layout.

### Logging always wins

- `loop()` runs the SD writer, then the USB telemetry, then the command channel on every pass.
- The command channel reads at most 512 request bytes per pass and runs job steps for a limited time per pass: a read may use its `budget` (default 3 ms, at most 10 ms) while the ring buffer holds under 16 kB, and falls back to about 1.5 ms (the 0.4.0 slice) as soon as it holds more; other jobs always use 1.5 ms. The limit is checked before every step. A step is one data line, 4 kB of a CRC pass, or up to 16 directory entries.
- A step starts only while the ring buffer between the sampler and the SD writer is under a quarter full (64 kB, about 1 s of data); past that the job pauses until the ring is back under an eighth (`cmd_pauses`).
- A reply is written only when the USB buffers can take all of it; a reply that does not fit waits (it is never dropped). Since 0.4.1 a 50 Hz sample, health or event line that finds no room is not dropped at once: it waits, replies hold back meanwhile, and it goes next (at most 10 ms; a hello at most 250 ms, as in 0.4.0); only then is it dropped and counted in `usb_dropped_lines` as before. Up to 0.4.0 a reply needed room for itself plus 2048 bytes instead (below).
- The 50 Hz lines keep their rate during a download. What changes in 0.4.1: a line can leave up to the read's budget (default 3 ms, at most 10 ms) plus one USB buffer's transfer time later than without a download; it still carries its own timestamp and sequence number, so the host sees no gap.
- A job whose replies the PC stops reading for 5 s is dropped (`cmd_aborted`).
- One job at a time; a new request while a job runs is answered `busy` (except cancel).

### Throughput

Measured with 0.4.0 on the board (2026-11-22, drill IMU at 833 Hz logging throughout): 1.68 to 1.70 MB/s of file data, flat over 67, 90 and 181 MB, with ring high water 281 to 828 B of 262,144, no drops and no pauses. The cap was the 0.4.0 reply rule, not the card or the processor:

- The Teensy core sends USB serial data from 4 buffers of 2048 bytes; `Serial.availableForWrite()` counts only the free ones other than the buffer being filled, so it is 0, 2048, 4096 or 6144.
- A 2048-byte data line is about 2.86 kB framed. 0.4.0 wrote a reply only with room for it plus 2048 bytes, about 4.9 kB, which only 6144 satisfies: every buffer had to be back from the PC before the next line could go. One line per USB round trip (stop and wait), and at most one line per loop pass.
- 2048 B / 1.70 MB/s = 1.20 ms per line. The Teensy's own work per line (a 4-sector microSD read, three CRC-32 passes, base64) is estimated at 0.15 to 0.3 ms and overlapped the previous line's transfer, so about 1 ms per line was the round trip through the PC's USB stack. Contributors on the PC side are likely (Windows usbser, and pyserial opening the port with a 4096-byte driver queue, so little more than one line could be ahead of the reader) but not measured.
- Not the cap: the 1.5 ms slice (a pass only ever got one line), base64 and JSON (well under 0.1 ms of CPU per line), single versus multi-block reads (a 2 kB read is one 4-sector read, and SdFat's FIFO-mode SDIO keeps the card's multiple-block read open between calls), the 128 kB burst (64 lines at 1.2 ms against a request round trip of a few ms: under 5 %), the PC's decoding (110 MB/s measured; the whole PC chain does about 44 MB/s against the fake logger, `test_host_throughput_against_the_fake_logger`).

0.4.1 changes (docs/DESIGN_CHOICES.md has the reasoning):
1. A reply needs room only for itself. A line of up to 4096 bytes framed (chunk up to 2560) is written as soon as two buffers are free, i.e. while the previous line is still in flight, and the Teensy reads and encodes the next line meanwhile. The 50 Hz lines are protected by the wait-instead-of-drop rule above instead of the 2048-byte reserve.
2. Adaptive slice: a read may work up to its budget (default 3 ms) per pass while the ring is nearly empty, so several lines go per pass.
3. 1 MB per read request (was 128 kB from the PC, 256 kB allowed), and the PC cancels the rest of a burst as soon as one line is lost instead of waiting for it.
4. The PC asks the Windows driver for a 1 MB receive queue (host only).
5. Per-request timing in `done` and the knobs, so the board can be tuned after one flash.

Expected with the defaults: about 4 to 8 MB/s (a 67 MB segment in roughly 8 to 17 s, a 420 MB session in roughly 1 to 2 minutes), limited by the Teensy's own work per line if the 1 ms was latency that pipelining hides. If the PC side is a bandwidth limit near 2.4 MB/s of line bytes instead, the gain is small and the stats show it as `usb_wait_us` close to `us`. Not measured yet; [READING_THE_CHECKS.md](READING_THE_CHECKS.md#reading-the-teensys-download-timing-firmware-041) shows how to measure it on the board.

Measured on the board 2026-11-22 (67.1 MB session S00008, every copy byte-identical to the card-reader copy, ring drops 0 in every run): 6.08 MB/s at the defaults, with 37% of the time spent on the PC between requests. Cause: the PC reader asked for a fixed 4 kB with a 50 ms timeout, so each request's short final `done` line waited out the timeout. After the PC fix (`read(in_waiting or 1)`, no firmware change): 10.9 MB/s at the defaults, PC idle 3%; best knob setting `--chunk 4096 --budget 10000` 11.4 MB/s (5% more, not adopted: it would need a flash and longer slices). The limit is now the Teensy itself: about half SD reads (22 MB/s on their own) and half encode and copy, one after the other. Overlapping the two (read the next sectors while the current line is encoded) or a binary frame is the next step if more speed is ever needed. A 420 MB session takes about 40 s.

Base64 inside JSON lines stays (not a binary frame): a binary frame would carry about 27 % fewer bytes, but every host reader (the app, `tools.bringup listen`, the fixtures, the raw preview) splits the stream on newlines and checks a CRC per line; binary data would need its own framing and resynchronisation in all of them. If the stats ever show the Teensy's encode time or the wire as the limit, that is the next step. Each 2048-byte data line is about 2.86 kB on the wire (1.39 x).

### PC side

`tools/daqlink/client.py` sends one request at a time, ignores replies with another id, and checks each data line (offset, length, CRC-32); when a line is lost it cancels the rest of that burst. `download.py` picks the requests from the hello's protocol (orbital-cmd/2: 1 MB bursts and the knobs if given; orbital-cmd/1: exactly the 0.4.0 requests, 128 kB bursts, no knobs; a knob for a /1 logger is refused on the PC before anything is sent), writes `SEG####.odl.part`, re-requests from the last good chunk when a line is lost (asking for smaller bursts if a burst makes no progress), sums the `done` stats into `download.json` (`teensy`, with `tuning`), checks the whole-file CRC-32 against the Teensy's (`file_crc`, or a `crc` request after a resumed download), and only then renames the file; `download.json` in the session folder records sizes and CRCs. Downloads go to the `sessions` folder next to the data folder (default `C:\Users\<name>\OrbitalDAQ\sessions`). In the app, `serial_acquisition.py` hands reply lines to the card client and keeps them out of the preview, the recordings and the bring-up taps; `send_command_line()` refuses anything that is not a valid request line, and any device whose hello does not advertise enabled commands.

## Motor package (motor builds only, firmware 0.5.0-motor; PROVISIONAL, not run on hardware)

The logger built with `ORBITAL_MOTOR=1` (`tools/compile_teensy_logger.py --variant motor`, `motor_nolimits`, or `motor_estop` once the hardware E-stop is wired) also drives the feed stepper and the drill driver (team decision 2026-12-01, setup A: one Teensy, one clock). Everything above stays the same in that build: the same lines, the same card commands, the same rules (no command stops or pauses logging, flashes or deletes a file). The default build (firmware 0.4.1) has no motor code at all; its HEX is bit-identical to the one before the motor package, and it answers every motor op `unknown_op`. Firmware: `motor_core.h` (state machine, `motor_core_impl.h`), `motor.h` (pins, step tick, telemetry, `motor_impl.h`), `motor_config.h` (pins, PROVISIONAL hardware settings and the hard ceilings). PC: `tools/daqlink/motor_proto.py` (Python twin of the parser and tables), `motor_sim.py` (Python twin of the state machine plus a SYNTHETIC rig), `motor_api.py` (the app's service).

### Requests

Same framing and JSON subset as the card commands. The Teensy tries its motor parser only for a line its card parser answered `unknown_op`, so card requests are checked exactly as before. Motor requests are never answered `busy`: they run at once, also during a download, and answer from their own buffer. Every valid motor request also counts as a heartbeat.

| op | arguments | what the Teensy does |
|---|---|---|
| `motor_status` | none | `ok` with `config` (build, pins, pulses per rev, lead, limits/alarm/estop present or absent, `ena` wired or not wired, PC-loss policy, heartbeat timeout), `ceilings` and the current `params` |
| `motor_hb` | none | heartbeat; the app sends one every 200 ms |
| `motor_arm` | none | IDLE to ARMED: motion allowed, ENA output set to enable, axial tare taken. Needs a fresh heartbeat, E-stop and driver alarm healthy. With ENA not wired (the 2026-12-01 setup) the CL57T is enabled and holding whenever powered, armed or not |
| `motor_disarm` | none | back to IDLE, drill off, ENA output set to disable (only releases the motor if ENA is wired; then the vertical carriage may slide). Never during motion; never clears a latched stop |
| `motor_stop` | none | always accepted: latches STOPPED (`stop_cmd`), drill off, no more pulses, feed driver stays enabled |
| `motor_reset` | none | STOPPED or FAULT to ARMED (or IDLE if disarmed), only with the E-stop and driver alarm healthy and a fresh heartbeat. An open limit switch is allowed, so the carriage can be jogged off it |
| `motor_jog` | `dir` (`up` or `down`), `um` (distance), `ums` (speed) | a capped move, only when ARMED (or DONE) and nothing moves; refused toward an open limit switch, down while the axial force is over its limit, or outside the soft travel range |
| `motor_drill` | `on` (0 or 1), optional `dir` (`fwd` or `rev`) | drill enable output on or off (speed from the driver's knob). On needs ARMED (or DONE); refused during a sequence (use STOP) |
| `motor_set` | `name`, `value` | one run parameter (table below), refused during a sequence |
| `motor_start` | none | the drilling sequence with the current parameters |

Example: `{"type":"cmd","id":8,"op":"motor_jog","dir":"down","um":1000,"ums":500}*<crc>`

Run parameters (integers; each is checked against its hard ceiling and refused above it, never clamped):

| name | unit | allowed | power-up value |
|---|---|---|---|
| `home` | 0 or 1 | home to the top switch first (needs the limit switches) | 1 (0 in `motor_nolimits`) |
| `start_um` | um below the run origin | 0 to 150000 | 0 |
| `depth_um` | um below the run origin | 1 to 150000, deeper than `start_um` | 5000 |
| `approach_ums` | um/s | 1 to 5000 | 1000 |
| `feed_ums` | um/s | 1 to 1000 | 100 |
| `retract_ums` | um/s | 1 to 5000 | 2000 |
| `dwell_ms` | ms | 0 to 60000 | 1000 |
| `time_ms` | ms, drill feed time limit | 1 to 600000 | 120000 |
| `force_limit` | raw axial counts from the tare | 1 to 4000000 | 500000 |
| `drill` | 0 or 1 | spindle on during the run | 1 |
| `drill_dir` | 0 or 1 | 1 = reverse | 0 |
| `spinup_ms` | ms | 0 to 10000 | 1500 |

`motor_start` also refuses a run whose planned time (approach, spin-up, feed, dwell, retract, homing not counted) is over the 10 minute ceiling, and starts only with the bottom limit closed (and the top one unless homing).

The sequence: HOMING (if `home`: up at 2 mm/s until the top switch opens, back off 1 mm at 0.5 mm/s until it closes; that point is 0) then APPROACH (to `start_um` at `approach_ums`) then DRILL (drill on, wait `spinup_ms`, feed to `depth_um` at `feed_ums`; after `time_ms` of feeding it goes straight to RETRACT with end reason `time_limit`) then DWELL (`dwell_ms`, drill on) then RETRACT (back to the run origin at `retract_ums`, drill on) then DONE (drill off, feed holding). Without homing the run origin is where the carriage stands at start.

### Replies

Reply lines like the card replies, with the motor op:

```
{"type":"reply","id":8,"op":"motor_jog","status":"ok","state":"JOG","reason":"none"}
{"type":"reply","id":9,"op":"motor_jog","status":"error","error":"over_ceiling","detail":"um is above the jog ceiling","arg":"","state":"ARMED"}
```

Error codes: the parser's (`no_crc`, `bad_crc`, `too_long`, `malformed`, `bad_arg`, `disabled`), and `not_allowed` (wrong state), `over_ceiling` (above a hard ceiling), `bad_value` (below the minimum, not 0 or 1, inconsistent), `inputs` (E-stop, driver alarm, limit switch or force in the way), `no_heartbeat` (no motor request in the last second), `not_ready` (feed driver enabled less than 300 ms ago).

### Motor telemetry (10 Hz)

A reply line with id 0 and op `motor`, so a host older than the motor package hands it to its command sinks, whose clients ignore unknown ops; it is never counted as an invalid frame:

```
{"type":"reply","id":0,"op":"motor","status":"telemetry","t":24681000,"seq":17,"state":"DRILL","reason":"none","last_reason":"stop_cmd","end":"none","homed":true,"pos":3200,"pos_um":10000,"depth_um":10000,"target":3840,"rate":100,"feed_en":true,"drill":true,"drill_rev":false,"in":{"top":"ok","bottom":"ok","alarm":"absent","estop":"absent"},"force":{"check":true,"tare":12000,"delta":2100,"limit":500000},"hb_ms":120,"pc_loss":"stop","run_ms":4100}
```

| field | meaning |
|---|---|
| `t` | the logger's 64-bit microsecond clock (the same clock as every sample) |
| `seq` | telemetry line counter |
| `state`, `reason` | IDLE, ARMED, JOG, HOMING, APPROACH, DRILL, DWELL, RETRACT, DONE, STOPPED, FAULT; why STOPPED or FAULT (`stop_cmd`, `pc_lost`, `limit_top`, `limit_bottom`, `driver_alarm`, `force`, `force_sensor`, `soft_limit`, `estop`, `run_time`, `homing_failed`), else `none` |
| `last_reason`, `end` | the latest stop reason (kept after reset); how the last run ended (`depth_reached`, `time_limit`, or a stop reason) |
| `homed`, `pos`, `pos_um`, `depth_um`, `target` | homed since arm; position in steps and um (down positive; 0 = home, or power-up when not homed); depth below the run origin; target of the current move in steps |
| `rate` | commanded feed rate, um/s, down positive |
| `feed_en`, `drill`, `drill_rev` | the output states |
| `in` | each input `ok`, `tripped` or `absent` (not configured in this build) |
| `force` | `check` (on when the axial ADC had a fresh sample at arm), `tare`, `delta` (latest count minus tare), `limit` |
| `hb_ms`, `pc_loss` | time since the last motor request (-1 before the first); the PC-loss policy |
| `run_ms` | time since the sequence started (0 when not running) |

The motor build also sends a MOTOR_STATE event line (code 8) at every state change; the other motor events go to the SD log only (LOG_FORMAT.md, "Motor events").

### Stops and PC loss

- The step tick (20 kHz, `motor_impl.h`) checks every stop source on every tick: configured E-stop input, driver alarm (when configured), PC loss, limit switch in the direction of motion (or any limit during a run), soft travel range, axial force over the run's limit while moving down or drilling (and axial sample older than 250 ms), run time over 10 minutes. Each latches STOPPED (STOP, PC loss) or FAULT (the rest) with drill off and no pulses, while the feed driver stays enabled so the vertical carriage holds.
- PC loss: no motor request for 1 s (`kHeartbeatTimeoutMs`). The app's server sends `motor_hb` every 200 ms, but only while a window of the app with the STOP button is open (its page heartbeat every 500 ms, 3 s window). Policy `stop` (the only one allowed without a hardware E-stop input): any state except IDLE latches STOPPED `pc_lost`. Policy `continue` (the team's stated preference) is accepted by the firmware only when an E-stop sense input is configured (a compile-time check).
- Logging never stops for anything motor-related, and a motor stop never touches the logger.

## orbital-daq/1 (legacy)

Unchanged: newline-delimited JSON without a CRC, hello with `protocol":"orbital-daq/1"`, `sample`, and `heartbeat` messages. Accepted only while an orbital-daq/1 hello is active.
