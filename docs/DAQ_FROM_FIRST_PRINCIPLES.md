# The drilling experiment, from physical parts to usable data

Prepared November 8, 2026. Written for readers with a physics or computing background, without assumed instrumentation or mechanical-engineering knowledge.

**Status note (2026-11-27):** this explainer was written before the logger firmware existed. Its teaching content still holds; for what currently works on the real board, use the status table in [README.md](../README.md#status), which is the current record. Status sentences below have been corrected to match it.

**Read this as a map, not as permission to wire or run the rig.** Most of the installed hardware, wiring and calibration, and all motion safety, are still unverified (status note above). This guide adds no motor control and changes no firmware.

## Start here: what you are actually building

DAQ means **data acquisition**: obtaining measurements from the physical experiment and recording them in a form you can analyze.

There are three connected systems:

1. **The experiment:** the drill, its moving support, the material being drilled, and the mechanical structure. This creates the physical event.
2. **The electronics:** sensors measure the event; interface boards make their signals readable; a Teensy runs the local program and gathers the readings.
3. **The laptop application:** receives readings, checks them, displays them, records them, and lets you replay/export a run.

The dashboard is the last part of this chain. A moving graph does not establish that any real instrument was connected or that its numbers mean what the axis label says.

In CS terms: sensors are peripherals, Teensy firmware is the device-side program, the USB message format is an API contract, the Python backend is the local receiving service, and the browser is its client.

### The measurement path

```text
Physical experiment
    |
    +-- Frame and drill motion --> two IMUs -------------------+
    +-- Axial drilling force --> load cell --> ADC board ------+
    +-- Reaction force for torque --> load cell --> ADC board -+
    +-- Electrical consumption --> power-meter board ---------+--> Teensy
    +-- Actual shaft speed --> suitable RPM feedback ----------+    |
    +-- End-of-travel/driver status --> verified inputs --------+    | USB cable
                                                                   v
                                                        Python service on laptop
                                                                   |
                                                    +--------------+-------------+
                                                    |                            |
                                               Saved run                    Browser display
                                                    |
                                             Replay / CSV / analysis
```

ADC means analog-to-digital converter. It turns an electrical voltage into a digital number.

The sensors generally connect to the Teensy, **not separately to the laptop**. The browser generally communicates with the laptop service, **not directly with sensor wires**.

### The motion path is different

```text
Future approved experiment commands
    --> controller firmware and safety logic
    --> verified signal interface
    --> motor driver, powered by the motor supply
    --> motor
    --> mechanical motion
```

A motor driver is power electronics. It is not the same thing as a software driver/library. The Teensy's small signal tells the motor driver what to do; the motor's energy comes from its power supply, not the Teensy USB cable.

**Current state:** the real-acquisition software is read-only. There is no implemented real drill/arm/motor-command path. The virtual console can rehearse a sequence; that does not move actual hardware.

## 1. What the science needs from the instruments

Your supplied experiment description concerns drilling and cuttings transport in regolith simulant, including comparisons between gravity conditions and a ground baseline. It proposes varying drill rotation and percussion. These are scientific goals from the supplied documents, not capabilities already demonstrated by this build.

Useful recorded quantities are:

| Scientific question | Measurement needed | Important distinction |
|---|---|---|
| How hard must the drill push? | Axial force, in newtons | A raw load-cell reading is not yet calibrated force. |
| How much twisting resistance is there? | Torque, in newton-metres | The planned reaction-cell method also needs verified lever geometry. |
| How fast does the drill actually rotate? | Shaft speed, in RPM | A commanded speed is not measured speed. |
| How far does it penetrate? | A defined, referenced position/depth measurement | Motor step commands alone are not independent proof of drill-tip penetration. |
| How much electrical power/energy is consumed? | Voltage/current/power and a valid time history | Electrical input is not identical to mechanical work delivered to the material. |
| What motion/vibration did the experiment experience? | Frame and drill-assembly acceleration/angular-rate data | An IMU is not a standalone gravity-field meter or a direct depth sensor. |
| What happened to the cuttings? | Camera footage related to the telemetry timeline | Uploading a video is not proof of precise clock synchronization. |

A useful scientific run needs the test configuration too: sample/material, drill bit, intended settings, instrument IDs, mounting orientation, calibration records, relevant events, and any faults or missing data. Without those, comparing two attractive plots can be meaningless.

Two measurement-design points matter especially for this experiment:

- **Sampling:** sensor sampling rate, USB transmission rate and browser refresh rate are different. Rates/filtering must match the physical bandwidth you want to study. A smooth slow plot cannot establish that high-frequency drill vibration was captured without aliasing. Advertised ADC bit depth also is not demonstrated instrument accuracy.
- **Force during changing acceleration:** this is physical reasoning, not a correction already implemented in the app. A cell under the cartridge may carry the cartridge's apparent weight and inertial loads as well as drilling force. A ground tare does not automatically subtract those contributions during a different acceleration condition. The scientific measurement model needs the actual load path, masses, orientations and relevant acceleration data; otherwise a perfectly functioning sensor can answer the wrong physical question.

## 2. Your parts list, translated into jobs

The following entries come from the supplied `Microgravity/BOM/BOM Order 1.xlsx` (the team's first parts order, kept outside this repository). A spreadsheet entry establishes a **specified part**, not that it was purchased, installed, wired correctly or tested. Prices in that historical sheet are not current purchasing advice.

### A. Frame, linear rails, ball screw, brackets and couplers

These are the mechanical support and feed system. **Feed** here means advancing the drill into the sample, not streaming data.

- **Frame/brackets:** hold the assembly and react the loads.
- **HGR15 rails and sliding blocks:** constrain the moving carriage to its intended path.
- **SFU1605 ball screw and nut:** the proposed mechanism for converting feed-motor rotation into linear carriage motion.
- **Shaft couplers:** join rotating shafts. Their alignment, grip and load ratings matter.
- **Bearing/support blocks:** support the rotating screw/shaft.
- **Chuck and bit:** hold the tool and contact the material. A chuck needs verified retention and appropriate mechanical connections.
- **Regolith simulant/cartridge/containment:** the test material and its containment are experiment hardware, not software accessories. Your proposal calls for sealed cartridges. Handling and containment need the team's physical safety review.

Software cannot establish that these components are strong enough, aligned, retained, or safe for flight. A model or animation also cannot establish this.

### B. Feed motor and its CL57T-family driver

The BOM lists a NEMA 23 motor/driver kit for linear feed. NEMA 23 describes a mounting/frame category, not a complete electrical specification.

Its intended job is to turn the feed screw, moving the drill carriage toward or away from the sample. The motor driver supplies and switches motor power in response to control signals. Actual driver revision, motor connections, feedback, signal compatibility, travel limits and stopping behavior still need verification.

Even if a motor has an encoder, that does not automatically measure the bit's depth relative to the sample: reference position, screw/shaft connections, mounting compliance and sample motion still matter.

### C. Brushless drill motor and BLD-510B-family driver

The BOM proposes a geared brushless motor and a separate brushless driver for drill rotation. This is a different motion from feeding downward.

The controller must eventually distinguish **requested speed** from **measured speed**. The exact speed-command and feedback interfaces require the actual driver documentation/revision.

**Percussion gap:** a motor rotating a chuck does not, by itself, create a hammering/percussion mechanism. The science proposal includes percussion, but a physically verified implementation of that function has not been established here. A UI toggle cannot supply a missing mechanism.

### D. Teensy 4.1: the local controller

This is a small programmable computer near the sensors. Its intended jobs include reading sensors, associating readings with a clock, reporting instrument faults, and sending data to the laptop. Local logging and motion control require additional implemented and tested firmware; the board does not provide those behaviors merely by existing.

The Teensy has physical electrical pins and a USB connection. Its I/O signals are 3.3 V and are not 5 V tolerant. USB input power and safe voltage at a signal pin are different things.[8]

**Never infer that a sensor's 5 V supply option makes its signals safe for a Teensy.** The final power/ground/pull-up/USB arrangement must be checked against the actual boards. Combining external power and USB also needs review; it is not a guessed wiring step.

### E. Two SparkFun LSM6DSO IMU boards, SEN-18020 in the BOM

IMU means inertial measurement unit. The LSM6DSO contains a three-axis accelerometer and a three-axis gyroscope.[2]

Proposed placement: one on the frame and one on an appropriately chosen drill assembly location. The second sensor's exact mounting, cable routing and physical clearance need review; do not attach an ordinary wired module to a spinning shaft as a casual test.

These let you study movement/vibration at different locations. A simple orientation graphic is an interpretation of measurements, not a direct camera view of the rig. Raw acceleration/angular-rate data and recorded axis orientations remain important.

A physics note: an accelerometer measures specific force, not the gravitational field independently of motion. The BOM phrase "get real gravity" is too loose. In an ideal supported stationary bench test its acceleration magnitude is approximately one g; in ideal free fall the specific-force reading approaches zero even though a gravitational field still exists. Vibration and rotation complicate interpretation. NASA also describes microgravity experiments as subject to residual accelerations/disturbances.[7] Do not treat a plotted IMU magnitude as a fully validated gravity reconstruction.

### F. Two S-type load cells, A-ST01 / 50 kg (the BOM named Phidgets FRC4163_0)

A load cell is a force-sensitive mechanical element. Under load, its strain gauges change resistance. Their bridge circuit produces a very small differential electrical signal. It does not natively send newtons over USB.

The proposed uses are:

- **Axial channel:** measure drilling/pull-out force through the designed axial load path.
- **Reaction channel:** measure force in a reaction bracket, then infer torque using its known geometry.

For the planned perpendicular force/lever arrangement, torque equals force multiplied by the effective perpendicular lever arm. General geometry requires the appropriate cross-product component. A guessed radius or a bracket that lets the load bypass the sensor produces misleading torque.

**The physical load path matters:** force passing around a load cell through another support is not measured by that cell. Orientation, preload, side loads and mounting cannot be fixed by changing a plot label.

The delivered cell is not the Phidgets part the BOM named. Its label (2026-12-01) shows an S-type "A-ST01", 50 kg, 2.0 mV/V plus or minus 0.2%, input resistance 380 plus or minus 10 ohm, output resistance 350 plus or minus 5 ohm, excitation 5 to 18 V DC, safe overload 150% of full scale; wires: excitation + red, excitation - black, signal + green, signal - white (from its label, photographed 2026-12-01). Whether the second cell is the same model is not confirmed. The NAU7802 board excites the bridge at 3.0 V, below the cell's stated 5 V minimum. That only lowers the signal: 2.0 mV/V x 3.0 V = 6 mV at full scale, inside the NAU7802 input range at gain 128 (plus or minus 0.5 x 3.0 V / 128 = 11.7 mV, calculated from the datasheet formula). Before wiring, check the bridge with a meter, cell disconnected: E+ to E- (red to black) about 380 ohm, A+ to A- (green to white) about 350 ohm. Capacity is not a promise of useful resolution or accuracy at every load, and its suitability for the expected small forces is still open.

### G. Two Adafruit NAU7802 boards, product 4538

These are the interface between load cells and the Teensy. Each board provides differential ADC functionality with gain suitable for small strain-gauge bridge signals. The output is a digital reading, often called raw **counts**.[3]

```text
Force on metal --> small bridge-voltage change --> NAU7802 reading
    --> Teensy --> USB --> laptop record/display
```

The load cell connects to its ADC board; the ADC communicates digitally with the Teensy. A load cell is not connected as if it were an ordinary digital switch.

The NAU7802 has a fixed I2C address.[3] Our provisional plan uses different Teensy I2C buses for the two separate ADC boards, avoiding an address collision. That is a design proposal, not a verified wiring instruction. The currently sold Adafruit board has revision differences in its exposed terminals; match the board actually in hand rather than relying on a remembered connector layout.[3]

A zero/tare and a calibration factor are distinct from obtaining raw counts. Manufacturer library documentation explicitly separates raw readings, zero offset and calibration-factor operations.[4] Your experiment still needs its own measured calibration and independent validation.

### H. SparkFun ACS37800 power-meter board

Your BOM does identify a **SparkFun ACS37800 Qwiic power-meter board**, not merely an unspecified chip family. The manufacturer's current product page identifies that board as SEN-29259; the actual installed board/revision is not confirmed here.[5]

Its intended role is measuring electrical voltage/current/power. The logic/data connection to the Teensy is different from the motor-energy path being measured. The latter needs a proper reviewed circuit, appropriate protection and a compatible installation.

Important: SparkFun restricts this board to its stated low-voltage DC applications and explicitly does not recommend its use in AC power systems.[5] This guide does not provide a mains or high-current wiring procedure. The IC family's capabilities must not be substituted for the finished board's limits.

A valid power-versus-time record can support energy analysis. Missing data and timing errors affect that integral. Electrical input includes losses in drivers/motors and is not automatically cutting energy at the bit.

### I. AH1815 Hall sensor: a proposed RPM-feedback fallback

The BOM includes this as an alternative if usable speed feedback is not available from the selected motor/driver. Conceptually, a Hall sensor detects a passing magnetic feature and produces pulses; pulse timing/counts can represent shaft speed once pulses per revolution and shaft location are established.

Motor-shaft speed and drill-shaft speed may differ through gearing. Output voltage/pull-up arrangement, usable speed range, physical mounting and any rotating magnet retention need verification. Do not attach an improvised magnet and spin the assembly as an initial test.

### J. SN74AHCT125N logic buffer

The BOM proposes this between Teensy control outputs and the feed driver's control inputs. It is a digital signal buffer/translator candidate, **not a motor power supply or a motor driver**. TI documents its 5 V-class supply range and TTL-compatible inputs.[6]

Whether this is the correct interface depends on the exact driver input circuit and operating mode. It is not a universal bidirectional converter to insert into every sensor cable, and no motor-control wiring is authorized by this guide.

### K. Qwiic cables, USB cable and microSD card

- **Qwiic/STEMMA QT cables:** make compatible small-board sensor-bus connections convenient. Matching plugs do not prove an entire assembled bus has compatible voltage, addresses or pull-ups.
- **USB Micro-B data cable:** provides the intended Teensy-to-laptop data link. A charge-only cable is not a data link. USB logic power is not drill-motor power.
- **microSD card:** the primary record at the controller (team decision, 2026-11-15; the laptop is a live viewer). A card/socket does not automatically log readings: firmware must create/write/finalize files and recover from errors. The logger firmware now does this; it logged 43.7 minutes with zero loss on the real board (SYNTH build, 2026-11-22).

### L. Necessary integration items, not confirmed by the ordered-parts spreadsheet

The complete experiment also needs appropriately specified supplies, connectors and wiring, motor-power protection, grounding/isolation decisions, travel-reference/limit arrangements, a mechanically suitable emergency-stop strategy, secure sensor mounts, calibration fixtures/reference instruments, and optionally a camera with its mounting/lighting/storage.

This is not an instruction to buy more parts. First reconcile **what the documents specify, what the team owns, and what is physically installed**. Selection needs the real operating loads, desired accuracy, environment and team safety requirements.

## 3. How the physical sensor connections work

### Digital sensors: I2C in plain English

I2C is a small-device communication bus. It has two signal lines: **SDA** carries data and **SCL** carries the clock. Appropriate power and a ground/reference arrangement are also needed; "two-wire bus" does not mean the complete sensor needs only two wires.

Multiple devices can share a bus if the electrical arrangement and addressing are compatible. An address identifies which device is being spoken to. Two devices with the same fixed address cannot simply be treated as two individually addressable instruments on that same bus.

Pull-up resistors establish the released/high level on the bus. Breakout boards may already contain them. Their voltage and combined loading matter. A breakout board is the small circuit board around the sensor chip; its added components can change supply/connection details compared with the bare-chip datasheet.

### Logical grouping (original plan, 2026-11-08)

The plan as first proposed, kept for its reasoning. What was built from it: frame IMU and ACS37800 on Wire, axial ADC and drill IMU on Wire1, torque ADC on Wire2, wired as in `docs/WIRING_BENCH.md`.

- Frame IMU and drill IMU: a shared I2C bus only if distinct addresses and compatible boards are confirmed.
- Axial load cell: its ADC on another bus.
- Reaction load cell: its ADC on a separate bus, avoiding the other ADC's fixed-address collision.
- Power meter: final bus/address/power path still to be confirmed against the installed board and complete assembly.
- RPM/limits/driver feedback: separate verified input arrangements, not assumed interchangeable with I2C.

The pin assignments live in `hardware/teensy41_bench_profile.json`, which still marks itself provisional (`ready_for_wiring: false`). The bench wiring actually used, pin by pin, is in `docs/WIRING_BENCH.md`.

## 4. What runs where

### Firmware: program on the Teensy

Firmware is ordinary software compiled for the controller. The sensor program (the logger in `firmware/orbital_daq_logger/`) must initialize the selected instruments, check identity/configuration, read actual measurements, preserve timing and fault information, and send messages the laptop understands.

**Compile** means translating/checking the source into controller machine code. It does not by itself alter a board. **Flash/upload** means replacing the program stored on the board. That is a separate consequential step.

The `teensy_usb_link_probe` sketch was an early test written before the logger: it only reports MCU uptime/timing and does not read sensors or log to microSD. It was compiled for Teensy 4.1 on November 8, 2026 (`tools/compile_teensy_probe.py` rebuilds it, compile only). The logger firmware (`firmware/orbital_daq_logger/`) has replaced it for all bench work.

### USB serial: the transport

The board sends a stream of bytes. Windows exposes a compatible board as a serial device/COM port. The port name alone does not prove the device is a Teensy or that its firmware matches our protocol.

Our proposed board messages identify the controller/channels first, then carry timestamped samples. The host validates the declared structure before accepting a recording. A board program using a different message format does not become compatible just because the cable fits.

### Backend: the Python service on the laptop

This is the actual receiver. It opens an explicitly selected/confirmed device connection, parses messages, manages recording and exposes data/status to the browser. It can distinguish stopped samples from a stream of device introductions and mark old data as stale.

It cannot recover a reading the sensor never made. If a controller sends plausible but incorrectly scaled values, valid JSON and successful recording do not prove measurement accuracy.

### Frontend: the browser page

This is the display/control surface for the laptop program. Opening a local page does not itself connect the physical rig. The app can display simulated data, replay stored data, or show real data if a working physical acquisition chain supplies it.

A **channel** is one named measurement stream, such as axial-force raw counts or frame acceleration on one axis. A **pin** is a physical electrical connection. A **bus** is a shared communication route. They are not the same thing.

## 5. Follow one force measurement all the way through

This is the intended future physical workflow, not a report of a test already performed:

1. The fixture directs an applied axial load through the force sensor.
2. The sensor bridge produces a small voltage change.
3. The NAU7802 produces digital counts from that signal.
4. Sensor-reading firmware retrieves those counts and records the channel identity and measurement timing.
5. The Teensy transmits a compatible packet over USB.
6. The Python receiver validates and saves it.
7. The browser shows the channel changing.
8. A measured, versioned calibration maps counts to force. Until that mapping is implemented and validated, display **counts**, not an unsupported newton value.
9. A saved run preserves the readings and the information needed to interpret them later.

The live view shows raw counts. The calibration tools in `tools/daqcal` (docs/CALIBRATION.md) fit counts to force from a dead-weight test, but so far they have only been run on SYNTHETIC data, not on a real cell. Selecting a unit label is not a calibration operation.

The same separation applies to torque, RPM, depth, power and orientation. Derived quantities require an explicit method and evidence, not just a computed-looking number.

## 6. What the delivered software actually establishes

This section first recorded the state on November 8, 2026, before the logger firmware existed. The current record is the status table in [README.md](../README.md#status); in short, as of 2026-11-27:

| Piece | Status | What remains |
|---|---|---|
| Simulated mission console and virtual rig | Implemented | Virtual only; not physical proof |
| PC acquisition and desktop app | Implemented; used with the real board over USB (50 Hz live stream with CRC, session download) | The live IMU orientation view with the board moving |
| Logger firmware 0.4.1 | Runs on the real board: clock, microSD logging, USB stream, sensor auto-detect, card commands | Load-cell ADCs, the second IMU board and both IMUs at once, power sensor and RPM input on hardware |
| Teensy-local microSD logging | Demonstrated: 43.7 min with zero loss (SYNTH build) and clean real IMU sessions (for example S00013, 153,356 blocks) | Long runs with every sensor connected |
| USB timing probe | Compiled; superseded by the logger | Nothing |
| Physical wiring and calibration | One ISM330DHCX board has passed its stage checks on Wire and, moved, on Wire1; calibration tools tested on SYNTHETIC data only | The second IMU board and both IMUs together; load cells, power sensor, Hall input; calibrations on real data |
| Real motor control and emergency-stop integration | Not implemented | Separate design, safety review and approval |
| Camera handling | UI/media functions exist; checked with generated media and streams | Actual camera operation and experiment timing validation |
| CAD/wiring visualization | Deferred | Not required for the first real measurement |

**The honest description is a working bench logger and laptop app, not yet a validated drilling DAQ.**

## 7. How you will know it works: an acceptance ladder

These are proposed physical tests, **not tests performed or permission to perform them now**. Each begins only after its prerequisites have been reviewed. Motor power remains isolated during initial electronics work. Power down before changing sensor wiring; do not casually hot-plug unknown boards.

### Gate 0: inventory and review

**Action:** reconcile the supplied BOM with the actual board labels/revisions, installed load-cell capacity, mounts and power arrangements. Review wiring before energizing.

**Pass:** a specific controller and first sensor are identified; their interfaces and an isolated bench setup are confirmed. The parts already supplied in the archive do not need to be uploaded again.

**Does not prove:** any communication or sensor accuracy.

### Gate 1: Teensy to laptop, no sensor acquisition yet

**Action (original plan, 2026-11-08):** after compile/review and separate flash permission, run the timing-only probe on the identified isolated board, open the confirmed connection and record its timing channels.

**Status (2026-11-27):** reached with the logger firmware instead of the probe: the 50 Hz USB live stream with CRC, recording and session download have worked on the real board (README status). This guide does not record a controlled USB-disconnect test.

**Pass:** correct device/channel declaration, increasing source time, expected updates, a saved/replayable short run. A controlled USB-disconnect test ends/flags the stream rather than leaving a false healthy indication.

**Does not prove:** force, torque, motion sensing or sensor wiring. An uptime plot is a cable/protocol test, not your experiment result.

### Gate 2: one real IMU

**Action:** add one confirmed IMU through reviewed wiring and actual sensor firmware, with motors isolated. Compare stationary readings and gentle, known orientation changes. Check the device identity and axis mapping.

**Pass:** physically reproducible changes appear on the correct channels with believable units/timing, without saturation or stale-data substitution. The known mounting/orientation matches the signs/axes.

**Does not prove:** final accuracy, vibration bandwidth, gravity reconstruction, or a second sensor's operation.

**Status (2026-11-27):** partly reached: one ISM330DHCX board passed its stage checks on Wire and on Wire1, at rest (1 g at rest, gyro near zero, rate, no loss). The axis-mapping check with known orientation changes has not been recorded, and the second IMU board is untested.

### Gate 3: one force channel, then calibration

**Action:** use the verified cell/ADC and a secure appropriate fixture. Establish the unloaded baseline, apply known reference loads within the reviewed limits, remove them, and repeat. Keep reference/validation measurements not all used to fit the conversion.

**Pass for basic acquisition:** raw counts change reproducibly with applied load and return near their unloaded baseline.

**Pass for a calibrated instrument:** independently checked force values meet agreed error/repeatability/drift limits across the intended measurement range. Preserve calibration ID/date, zero, scale, units and uncertainty.

**Does not prove:** torque geometry, force accuracy outside the validated range, or a mechanically correct load path in a different installation. Tare means choosing the zero baseline; it is not a full calibration.[4]

Numerical tolerances cannot honestly be invented before the actual sensor and scientific requirements are established. A green badge is not a substitute for an error budget. The calibration tool's default limits (residual within 0.5 N axial or 0.02 N m torque, hold-out point within 1%; [CALIBRATION.md, section 2](CALIBRATION.md#checks-and-thresholds)) are starting values, not yet shown to be achievable on a real cell.

### Gate 4: remaining instruments, individually

**Action:** repeat instrument-specific tests for the second IMU, the reaction cell/lever geometry, electrical sensing against an appropriate independent reference, RPM against an independent speed reference, and travel reference/feedback.

**Pass:** each channel independently measures the intended physical quantity with correct signs, units, rates, range and defined accuracy. Missing instruments and faults are explicit, not filled with fabricated zeros.

### Gate 5: combined recording and failure behavior

**Action:** record a motion-disabled multi-instrument bench run, export it, close/reopen/replay it, and compare saved values and events. Use the current implementation's run limits for the initial check; full-duration/endurance qualification is a later requirement. Test approved missing-device/restart/disconnect scenarios without unsafe wiring changes.

**Pass:** the file contains the intended channels and metadata, time is coherent, expected update rates are achieved, and outages/restarts are visible rather than silently stitched into a healthy run. Camera alignment, if used, is checked against identifiable shared events rather than assumed from two play buttons.

### Gate 6: motion and full experiment, last

**Action:** only after controller-side limits, power interfaces, guards/containment, safe stopping behavior and mechanical load paths have been reviewed by the relevant team members, perform staged motor and ground-baseline tests.

**Pass:** motion matches commands within defined limits; faults and operator stops produce the reviewed safe behavior; actual measurements remain valid during motor noise/vibration; the complete experiment can be repeated and its data explained.

**Does not prove:** aircraft/flight approval. That is a separate physical and operational qualification. A laptop button is not an independent emergency-stop system, and cutting power is not automatically a safe mechanical state for a loaded vertical mechanism.

## 8. What the eventual complete deliverable should include

Not just a prettier dashboard:

1. An actual-parts inventory with photos/labels/revisions and approved power/interface assumptions.
2. A checked connection drawing matching that inventory, with connector names, signal levels, protection and safety boundaries.
3. Inspectable Teensy firmware for real instruments, clearly separated from simulated/test sources.
4. The PC receiver, recording/replay/export application, and clear live/simulated/replay labels.
5. Measured calibration files and documented derivations for force, torque, speed, depth and any inferred quantities.
6. A plain-language setup/test/run/stop/recovery checklist with observable acceptance criteria and agreed numerical tolerances.
7. A demonstrated end-to-end bench record: physical stimulus, correct channel response, saved data, replay and independent checks.
8. Explicitly preserved known-working packages before later visual/CAD additions.

The reusable software platform is the instrument registry, channel/schema handling, recording, health, replay, media and analysis structure. A new project still needs the appropriate physical instruments, interface program and calibration; "modular" cannot make arbitrary hardware automatically compatible.

### The next small step

**Now (2026-11-27):** that smallest chain is proven (Teensy, one IMU board, microSD log, USB link); the next bring-up stage is C, the load cells (docs/HARDWARE_BRINGUP.md, docs/BENCH_GUIDE.md). The paragraph below is the original plan from 2026-11-08.

**Not the whole rig. Identify the actual Teensy and one IMU, then prove that smallest chain.** Before wiring, the missing evidence is which listed parts are physically in hand and their labels/revisions. The timer probe now compiles successfully, but compiling did not change hardware. A board execution/link test still needs separate flashing permission and an identified, reviewed isolated setup; it is not automatically authorized by the build.

A software-focused team member can own the data side while an electrical/mechanical teammate checks the physical circuit and load path. Nobody should infer safe motor wiring from a web page, or declare an instrument accurate because its graph looks plausible.

## Evidence and reading

Project evidence: the original project proposal and parts order (kept outside this repository); `hardware/teensy41_bench_profile.json`; `firmware/teensy_usb_link_probe/teensy_usb_link_probe.ino`; the host tests in `tests/`. These distinguish proposal, implemented host behavior and untested hardware.

Manufacturer references are numbered inline and listed below. They establish component facts, not that your installed system matches or has passed testing.

## Sources

[2] https://www.st.com/content/st_com/en/products/mems-and-sensors/inemo-inertial-modules/lsm6dso.html
[3] https://www.adafruit.com/product/4538
[4] https://learn.sparkfun.com/tutorials/qwiic-scale-hookup-guide/qwiic-scale-arduino-library-and-overview
[5] https://www.sparkfun.com/sparkfun-power-meter-acs37800-qwiic.html
[6] https://www.ti.com/product/SN74AHCT125
[7] https://spinoff.nasa.gov/Spinoff2013/it_6.html
[8] https://www.pjrc.com/store/teensy41.html
