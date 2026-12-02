# Calibration and correction

Status: specification and tools written 2026-11-15; tested on SYNTHETIC data only, not yet on a real calibration session. Code: `tools/daqcal/` (standard library only). Tests: `tests/test_daqcal.py`. Templates: `hardware/calibration/`.

## 1. Principles

- The Teensy logs raw counts to microSD (ODL1, docs/LOG_FORMAT.md). Calibration is never applied on the Teensy (team decision, 2026-11-15). Every conversion to physical units happens on the host, at analysis time, from a calibration file plus, for drilling force, a fixture-geometry file.
- A raw log stays valid forever: a better calibration later means re-running `apply`, not re-flying.
- Tools refuse rather than guess. A channel without a calibration file is not converted; a TEMPLATE file is never applied; drilling force is not produced while any required geometry value is null; a SYNTHETIC calibration is not applied to REAL data without an explicit option.
- Every calibration records where it came from: the session id and segments of the log it was fitted on, the applied-load table, the tool version and the fit statistics. SYNTHETIC sessions produce calibrations with provenance SYNTHETIC and ids starting `SYNTHETIC-`.

Time basis: all windows are session seconds, the time since the first readable segment of the session opened. This is the `session_t_s` column of `logcheck --csv-dir`, so windows can be read straight off an exported CSV or a plot of it.

## 2. Load cells: dead-weight calibration (`tools/daqcal/loadcell.py`)

The delivered cell is an S-type "A-ST01", 50 kg, 2.0 mV/V plus or minus 0.2%, input resistance 380 plus or minus 10 ohm, output resistance 350 plus or minus 5 ohm, excitation 5 to 18 V DC, safe overload 150% of full scale; wires: excitation + red, excitation - black, signal + green, signal - white (from its label, photographed 2026-12-01). Whether the second cell is the same model is not confirmed. The NAU7802 board excites the bridge at 3.0 V, below the cell's stated 5 V minimum. That only lowers the signal: 2.0 mV/V x 3.0 V = 6 mV at full scale, inside the NAU7802 input range at gain 128 (plus or minus 0.5 x 3.0 V / 128 = 11.7 mV, calculated from the datasheet formula). Before wiring, check the bridge with a meter, cell disconnected: E+ to E- (red to black) about 380 ohm, A+ to A- (green to white) about 350 ohm. The calibration below does not depend on the excitation: it fits counts to newtons as wired.

### Procedure

1. Mount the cell as in use, but with nothing on its live side, so the zero is the unloaded cell (`axial_calibration_zero: "unloaded"` in the geometry file; the inertial correction needs this).
2. Log continuously on the Teensy (recording is always on from boot).
3. Apply five or more loads from zero to the top of the working range (loading, `up`), then remove them in reverse (`down`). Hold each load still for a few seconds. Record at least 2 complete cycles in total (up and down), numbered 1 and 2 in the `cycle` column.
4. Torque: hang masses on a lever arm of measured length (or apply a known torque directly).
5. Write the load table: one row per hold, with a window inside the settled part of the hold. Mark one mid-range row `holdout=1`, or let the tool choose one.

### Load table (CSV)

Lines starting with `#` are comments. Columns (case-insensitive; order free):

| Column | Required | Meaning |
|---|---|---|
| load | yes | applied load as recorded by the operator |
| unit | yes, or `--load-unit` | `N` or `kg` (axial); `N m`, or `N` or `kg` with a lever arm (torque) |
| direction | recommended | `up` (loading) or `down` (unloading); needed for hysteresis |
| cycle | recommended | repeat number, default 1; needed for repeatability |
| t_start_s, t_end_s | one of the two forms | session-time window; the tool takes the mean and sample standard deviation of the raw counts in it from the session given with `--session` |
| mean_counts, std_counts, n | one of the two forms | the counts summary, when it was measured some other way |
| holdout | no | `1` to leave the row out of the fit and predict it |
| note | no | free text |

Masses are converted with `g0` (`--g0`, else the geometry file's `g0_m_s2`, else 9.80665 m/s^2). Torque from a mass or force uses `--lever-arm-m` or the geometry file's `lever_arm_m`; if neither is given the tool refuses. Window samples flagged ADC status FIRST are excluded; a window with fewer than 10 samples fails; counter gaps inside a window and coverage below 90% of the configured rate are warned.

Template: `hardware/calibration/load_table.TEMPLATE.csv`.

### Model and statistics

`value = c0 + c1 * counts` (default) or `value = c0 + c1 * counts + c2 * counts^2` (`--degree 2`), value in N (axial) or N m (torque), counts the raw sign-extended 24-bit NAU7802 reading. Least squares on counts centred and scaled to [-1, 1], solved by a thin QR (modified Gram-Schmidt); coefficients are stored for raw counts with their standard errors.

| Statistic | Definition |
|---|---|
| residual | fit minus applied, over the fitted rows; RMS and max absolute |
| hold-out | rows marked `holdout` (or, if none, one automatic row: the level nearest mid-range, loading, last cycle) are excluded from the fit and predicted; relative error is against the applied load, or against the span for a load under 5% of the span |
| leave-one-out | each fitted row predicted by a fit without it (information) |
| hysteresis | per load: mean calibrated output while unloading minus while loading; max absolute and percent of span |
| repeatability | per load and direction: range of the calibrated output over cycles; max |

### Checks and thresholds

| Check | Result | Default |
|---|---|---|
| residual | FAIL if max absolute residual exceeds the limit | 0.5 N axial, 0.02 N m torque (`--residual-limit`) |
| holdout | FAIL if any hold-out row is off by more than the limit, or if there is no hold-out row | 1% (`--holdout-limit`) |
| hysteresis, repeatability | INFO, or PASS/FAIL when a limit is given | none (`--hysteresis-limit`, `--repeatability-limit`) |
| protocol_levels, protocol_unloading, protocol_repeats | WARN if fewer than 5 loads, no unloading rows, or a single cycle | |
| window_samples | FAIL if a window holds fewer than 10 samples | |
| window_gaps, window_coverage | WARN | |

The file is written either way, with `status` PASS or FAIL; exit status 0 for PASS, 1 for FAIL, 2 for errors. `apply` refuses a FAIL file unless `--allow-failed`.

## 3. IMU: six-position calibration (`tools/daqcal/imu6.py`)

### Procedure

Hold the IMU (on its mount or in a square jig) still with each axis pointing straight up, then straight down: six orientations, a few seconds each. Note a still window for each. The orientation name is the axis pointing up (`+z` means z up; at rest that axis reads +1 g, the reaction to gravity).

Window table (CSV): `orientation,t_start_s,t_end_s`, or `orientation,ax,ay,az,gx,gy,gz[,n]` with mean counts. Template: `hardware/calibration/imu_windows.TEMPLATE.csv`.

### Model

For axis i with mean counts u (axis up) and d (axis down):

```
bias_counts[i]  = (u + d) / 2
counts_per_g[i] = (u - d) / 2
a_g[i]          = (counts[i] - bias_counts[i]) / counts_per_g[i]
scale_error[i]  = counts_per_g[i] / nominal_counts_per_g - 1
gyro_bias[i]    = mean of gyro counts over all six static windows (weighted by samples)
w_dps[i]        = (counts[i] - gyro_bias[i]) * gyro_dps_per_lsb   (nominal datasheet scale)
```

The nominal scale comes from the header's configured range and the ISM330DHCX datasheet DS13012 Table 2 (accel 0.061, 0.122, 0.244, 0.488 mg/LSB at 2, 4, 8, 16 g; gyro 4.375 to 70 mdps/LSB at 125 to 2000 dps); a header `accel_mg_per_lsb` or `gyro_mdps_per_lsb` that disagrees with its range is an error. Before fitting, each window is checked with the nominal scale: the named axis must read at least 0.7 g with the named sign and the others under 0.5 g, otherwise the labels are wrong and the tool stops.

### Checks

| Check | Result | Default |
|---|---|---|
| residual_1g | FAIL if the calibrated magnitude in any window differs from 1 g by more than the limit. On-axis error is zero by construction, so this measures cross-axis sensitivity and misalignment that the per-axis model does not remove | 0.01 g (`--residual-limit`) |
| scale_x, scale_y, scale_z | FAIL if a scale error exceeds the limit (a wrong range or a broken part) | 5% (`--scale-limit`) |
| gyro_bias_spread | FAIL if the gyro mean differs between static windows by more than the limit (the IMU moved, or the bias drifts) | 0.5 deg/s (`--gyro-spread-limit`) |
| static | WARN if an accel window standard deviation exceeds 0.05 g | |
| window_samples | FAIL under 20 samples | |

## 4. Inertial correction (`tools/daqcal/inertial.py`)

The axial cell carries the moving sled (motor, chuck, bit, live half of the cell). Any acceleration of the frame, gravity included, makes that mass push on the cell. The drilling force is what remains:

```
drilling_force_n = cell_force_n - supported_mass_kg * a_axial
a_axial          = frame_imu_sign * a_frame[frame_imu_axis] (g, six-position calibrated) * g0_m_s2
```

- Gravity is included on purpose: at rest in 1 g the cell carries the sled weight and the frame IMU reads 1 g, so the drilling force reads zero. In a 1.8 g pull-up the cell reads 1.8 times the weight and the term removes it; in micro-g both are near zero.
- Therefore the axial calibration must be zeroed with the cell unloaded. If it was tared with the sled on, the weight would be removed twice; the geometry field `axial_calibration_zero` must say `"unloaded"`.
- `frame_imu_sign` is chosen so that, at rest in 1 g with the spindle off, drilling force reads about zero.
- Alignment: frame IMU samples (416 Hz) are linearly interpolated to each load-cell sample time (320 SPS) on the shared MCU clock. A cell sample outside the IMU span, or between two IMU samples more than 3 IMU periods apart (`--max-gap-s`), gets no drilling force (empty cell) and is counted as unaligned. `--imu-time-offset-s` is added to IMU timestamps before alignment, to compensate a measured difference in filter delay.
- Requires: an axial_adc calibration, a frame_imu six-position calibration and a fixture-geometry file with status MEASURED and non-null `supported_mass_kg`, `frame_imu_axis`, `frame_imu_sign`, `axial_calibration_zero`. Otherwise the tool refuses before writing anything and names every null value.

Output CSV columns: `provenance, t_s, session_t_s, counter, axial_counts, cell_force_n, frame_accel_axis_g, inertial_term_n, drilling_force_n, axial_calibration_id, frame_imu_calibration_id, geometry_id`.

## 5. File formats

### Calibration file (`schema: "orbital-daq-calibration"`, `schema_version: 1`)

One channel per JSON file. Real calibrations are written by the tools; `hardware/calibration/` holds only TEMPLATE files. Until the team agrees otherwise, keep real ones (and their load tables) outside the repository in `C:\Users\<you>\OrbitalDAQ-cal\`, named with the date and channel, for example `2026-12-01_axial_adc.json`, and never commit them to Git; nothing in the code enforces this. Never overwrite a template.

| Key | Type | Meaning |
|---|---|---|
| schema | string | `"orbital-daq-calibration"` |
| schema_version | integer | 1 |
| status | string | `PASS`, `FAIL` (checks failed; refused by apply unless `--allow-failed`) or `TEMPLATE` (null values; never applied) |
| template_note | string | TEMPLATE files only; must contain the word TEMPLATE |
| id | string | unique; `<channel>-<UTC stamp>`, prefixed `SYNTHETIC-` for synthetic sources, `TEMPLATE-` for templates |
| date | string | ISO 8601 UTC creation time (null in templates) |
| channel | string | `axial_adc`, `torque_adc`, `frame_imu`, `drill_imu` |
| provenance | string | `REAL`, `SYNTHETIC` (from the session's per-source provenance) or `UNSPECIFIED` (table without a session) |
| model | object | load cells: `type "polynomial"`, `degree` 1 or 2, `input "raw_counts"`, `output_unit`, `coefficients [c0, c1, (c2)]`, `coefficient_stderr`, `equation`, `valid_counts_range` (counts span of the fitted rows). IMUs: `type "six_position"`, `accel_bias_counts {x,y,z}`, `accel_counts_per_g {x,y,z}`, `accel_nominal_counts_per_g`, `accel_scale_error {x,y,z}`, `gyro_bias_counts {x,y,z}`, `gyro_dps_per_lsb`, `gyro_scale`, `equation`, `accel_range_g`, `gyro_range_dps` |
| units | object | load cells `{"input": "counts", "output": "N" or "N m"}`; IMUs `{"input": "counts", "accel": "g", "gyro": "deg/s"}` |
| sensor_config | object or null | configuration the calibration is valid for, from the session header: ADC `part, bus, address, gain, rate_hz`; IMU `part, bus, address, rate_hz, accel_range_g, gyro_range_dps, accel_mg_per_lsb, gyro_mdps_per_lsb`. `apply` refuses a session whose gain or ranges differ |
| applied_loads | list | load cells: per row `index, load, unit, applied (channel unit), direction, cycle, holdout, used_in_fit, mean_counts, std_counts, n, t_start_s, t_end_s, segments, predicted, error, note`. IMUs: per window `index, orientation, t_start_s, t_end_s, n, mean_counts, std_counts, segments, calibrated_g, magnitude_minus_1g` |
| load_conversion | object | load cells: `g0_m_s2`, `lever_arm_m` used to convert the table |
| source | object | `table`, `session_id`, `session_number`, `session_path`, `segments` (segment files the windows came from), `session_provenance`, `source_provenance`, `firmware`, `generator` (synthetic only), `time_basis` |
| operator_note | string | free text (`--note`) |
| tool | object | `name`, `version` (the tools' version string, currently `w4-1`) |
| fit_statistics | object | everything in section 2 or 3 (null in templates) |
| checks | list | `{name, result, value, limit, detail}` per check |

`python -m tools.daqcal.validate FILE...` checks these rules. Templates: `axial_adc.TEMPLATE.json`, `torque_adc.TEMPLATE.json`, `frame_imu.TEMPLATE.json`, `drill_imu.TEMPLATE.json`.

### Fixture geometry (`schema: "orbital-daq-fixture-geometry"`, `schema_version: 1`)

| Key | Type | Meaning |
|---|---|---|
| status | string | `TEMPLATE` or `MEASURED`; drilling force needs `MEASURED` |
| id, date, operator_note | string | identification; date ISO 8601 |
| supported_mass_kg | number > 0 or null | mass carried on the live side of the axial cell, weighed |
| frame_imu_axis | `"x"`, `"y"`, `"z"` or null | frame IMU axis parallel to the feed axis |
| frame_imu_sign | 1, -1 or null | sign that makes `sign * a[axis]` load the cell positively |
| axial_calibration_zero | `"unloaded"` or null | confirms the axial calibration zero is the unloaded cell |
| lever_arm_m | number > 0 or null | torque calibration arm (only for torque loads given as masses or forces) |
| g0_m_s2 | number 9.7 to 9.9 | local gravity; 9.80665 standard |
| template_note, field_notes | | explanations (optional) |

Template: `hardware/calibration/fixture_geometry.TEMPLATE.json` (all measured values null). Copy it, fill in measured values, set `status`, `id` and `date`.

## 6. Applying calibrations (`tools/daqcal/apply.py`)

Writes one `<channel>_calibrated.csv` per calibrated channel:

- `axial_adc`, `torque_adc`: `provenance, t_s, session_t_s, counter, status, raw_counts, force_n | torque_nm, calibration_id`
- `frame_imu`, `drill_imu`: `provenance, t_s, session_t_s, counter, ax_counts ... gz_counts, ax_g, ay_g, az_g, gx_dps, gy_dps, gz_dps, calibration_id` (gyro: bias calibrated, nominal scale)

plus `drilling_force.csv` when `--geometry` is given, and `apply_info.json` (session, provenance, calibration ids, row counts, channels not converted, warnings). `t_s` is MCU seconds since boot. A channel named with `--channel` but lacking a calibration is refused; without `--channel` uncalibrated channels are listed as not converted. Two files for the same channel, a TEMPLATE, a FAIL file (without `--allow-failed`), a gain or range mismatch, or a SYNTHETIC calibration on REAL data (without `--allow-synthetic-calibration`) are refused before any output is written. Power and RPM are not converted here: their scale factors are header declarations (logcheck exports), not calibrations made by these tools.

## 7. Command reference

Run in PowerShell from the project folder with the project venv (Python 3.13; these tools use only the standard library). Square brackets mark optional arguments and `|` separates choices; neither is typed.

```powershell
.venv\Scripts\python.exe -m tools.daqcal.loadcell TABLE.csv --channel axial_adc|torque_adc --out CAL.json
    [--session SESSION_DIR] [--load-unit N|kg|"N m"] [--lever-arm-m M | --geometry GEOM.json] [--g0 9.80665]
    [--degree 1|2] [--residual-limit X] [--holdout-limit 0.01] [--no-auto-holdout]
    [--hysteresis-limit X] [--repeatability-limit X] [--provenance REAL|SYNTHETIC|UNSPECIFIED] [--note TEXT] [--json]
.venv\Scripts\python.exe -m tools.daqcal.imu6 WINDOWS.csv --source frame_imu|drill_imu --out CAL.json
    [--session SESSION_DIR] [--accel-range-g G --gyro-range-dps D] [--residual-limit 0.01] [--scale-limit 0.05]
    [--gyro-spread-limit 0.5] [--provenance ...] [--note TEXT] [--json]
.venv\Scripts\python.exe -m tools.daqcal.inertial SESSION_DIR --axial-cal AXIAL.json --imu-cal FRAME.json
    --geometry GEOM.json --out drilling_force.csv [--imu-time-offset-s 0] [--max-gap-s S]
    [--allow-synthetic-calibration] [--allow-failed]
.venv\Scripts\python.exe -m tools.daqcal.apply SESSION_DIR --cal CAL.json [--cal ...] --out DIR [--channel NAME ...]
    [--geometry GEOM.json] [--allow-synthetic-calibration] [--allow-failed] [--imu-time-offset-s 0]
.venv\Scripts\python.exe -m tools.daqcal.validate FILE.json [FILE.json ...]
.venv\Scripts\python.exe -m unittest tests.test_daqcal -v
```

Exit status: `loadcell` and `imu6` 0 PASS, 1 FAIL (file written with status FAIL), 2 error; `inertial` and `apply` 0 written, 2 refused or error; `validate` 0 all valid, 1 otherwise.

## 8. Synthetic rehearsal

The virtual logger can produce calibration sessions (all SYNTHETIC, labelled in every block and header). `OUT` is any empty folder outside the repository, for example `C:\Users\<you>\OrbitalDAQ-cal\synthetic`. Each run prints the session folder it created (`S00001_<id>` and so on); use those names where the commands below say `<id>` (PowerShell does not expand `*` in arguments to Python).

```powershell
.venv\Scripts\python.exe -m tools.daqlog.virtual_logger OUT --profile deadweight --write-plan OUT\plan
.venv\Scripts\python.exe -m tools.daqlog.virtual_logger OUT --profile six_position --session-number 2 --write-plan OUT\plan
.venv\Scripts\python.exe -m tools.daqlog.virtual_logger OUT --duration 60 --session-number 3
.venv\Scripts\python.exe -m tools.daqcal.loadcell OUT\plan\axial_adc_plan.csv --channel axial_adc --session OUT\S00001_<id> --out OUT\cal\axial.json
.venv\Scripts\python.exe -m tools.daqcal.loadcell OUT\plan\torque_adc_plan.csv --channel torque_adc --session OUT\S00001_<id> --lever-arm-m 0.1 --out OUT\cal\torque.json
.venv\Scripts\python.exe -m tools.daqcal.imu6 OUT\plan\imu_six_position_plan.csv --source frame_imu --session OUT\S00002_<id> --out OUT\cal\frame.json
.venv\Scripts\python.exe -m tools.daqcal.apply OUT\S00003_<id> --cal OUT\cal\axial.json --cal OUT\cal\torque.json --cal OUT\cal\frame.json --out OUT\applied
```

Add `--geometry GEOM.json` to the last command to also write `drilling_force.csv`.

Injected truth (declared in the session header): axial `count = -48000 + 15000 * N` with up to 0.05 N extra while unloading (mid-range), torque `count = 21000 + 220000 * T - 1100 * T^2` (T in N m; masses 0 to 1 kg on a 0.1 m arm), frame IMU bias (40, -25, 60) counts and scale error (+0.8%, -0.5%, +1.2%), gyro bias (4, 0, -2) counts; flight sled 0.35 kg along frame +z with sign +1. Write the geometry for the flight profile to a temporary file, never into `hardware/calibration/`.

## 9. What only real hardware can settle

- Real load-cell linearity, hysteresis, creep and temperature drift (the synthetic cells are idealised), and whether a quadratic term is ever justified on the real cells.
- Whether the 0.5 N / 0.02 N m residual and 1% hold-out limits are achievable with the actual cells, weights and lever arm; the dead-weight masses and lever arm need their own traceable measurement.
- The supported mass, the feed-axis mapping and sign of the frame IMU, and whether the real fixture behaves as one rigid mass (mount compliance and resonances would make the single-mass correction incomplete at higher frequencies).
- The relative filter delay between the NAU7802 (sinc filter at 320 SPS) and the ISM330DHCX (ODR-dependent digital filter), plus the status-polling timestamp delay (up to about 1 to 2 ms, docs/LOG_FORMAT.md "Status polling"), which set `--imu-time-offset-s`; measure it with a sharp tap seen by both.
- ISM330DHCX cross-axis sensitivity and misalignment (the six-position model removes bias and scale only; residual_1g shows what is left), gyro scale (nominal here; needs a rate table or a known rotation), and bias drift with temperature.
- Header keys: checked 2026-11-27, no longer open. The tools read `accel_range_g`, `gyro_range_dps`, `accel_mg_per_lsb`, `gyro_mdps_per_lsb` (IMUs), `gain` (ADCs) and `rate_hz` (`tools/daqcal/imu6.py`, `session.py`, `inertial.py`). The firmware writes all six in each source's header entry (`firmware/orbital_daq_logger/sd_writer.cpp`, `writeImuSource` and `writeAdcSource`, plus `rate_hz` for every source). A real session confirms it: S00006 (firmware 0.3.1, frame IMU) carries `accel_range_g` 4, `gyro_range_dps` 500, `accel_mg_per_lsb` 0.122, `gyro_mdps_per_lsb` 17.5, `rate_hz` 416, and `gain` 128 with `rate_hz` 320 in both ADC entries (both ADCs were absent in that session, so these are the configured values). What remains open is a full calibration run on a real session.
