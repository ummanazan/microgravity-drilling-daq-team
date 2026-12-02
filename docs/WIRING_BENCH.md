# Bench wiring for the delivered boards, stages A to E (PROVISIONAL)

Status: PROVISIONAL and UNVERIFIED. Rewritten 2026-11-22 for the delivered parts (identified from photos only) and the no-solder status-polling firmware (`firmware/orbital_daq_logger/pins.h`; team decisions of 2026-11-22: poll each sensor's status register instead of wiring data-ready pins, and put the two IMUs on separate I2C buses). On the real board so far: one ISM330DHCX board has worked on Wire (pins 18/19, stage-b PASS) and, with its wires moved, on Wire1 (pins 17/16, stage-d PASS), 2026-11-22. The second ISM330DHCX board has not been tested, and neither have both IMUs together. The NAU7802, ACS37800 and Hall sensor wiring has not been connected or measured yet, and the cable colours are still unchecked. `tests/test_integration_contract.py` checks that every pin row below matches `pins.h`.

No motor wiring. No motor driver, step, direction or enable wire is connected to the Teensy at any stage in this document (team rule, 2026-11-15: flash only on USB power with no motor driver connected; motor outputs need a separate approval).

## What is wired with what

Every sensor connects with a STEMMA QT / Qwiic cable that carries only four wires: 3.3 V, GND, SDA and SCL. The interrupt and data-ready pads (ISM330DHCX INT1/INT2, NAU7802 DRDY) are bare holes and stay unconnected, so the firmware polls each sensor's status register instead (docs/LOG_FORMAT.md, "Status polling").

| Bus (Teensy pins) | Devices on it (7-bit address) | Rate read by the firmware |
|---|---|---|
| Wire: SDA 18, SCL 19 | frame IMU ISM330DHCX (0x6A), ACS37800 power meter (0x60) | IMU 416 Hz, status polled every 1 ms; power 50 Hz |
| Wire1: SDA 17, SCL 16 | drill IMU ISM330DHCX (0x6A), axial NAU7802 (0x2A) | IMU 833 Hz, polled every 0.5 ms; ADC 320 SPS, polled every 1.4 ms |
| Wire2: SDA 25, SCL 24 | torque NAU7802 (0x2A) | 320 SPS, polled every 1.4 ms |

Why this layout: both IMUs answer at 0x6A and changing an Adafruit ISM330DHCX to 0x6B needs solder; both NAU7802 have the fixed address 0x2A. So the two IMUs sit on different buses and so do the two ADCs. Boards whose addresses differ may share a bus by daisy-chaining their STEMMA QT / Qwiic connectors (frame IMU plus ACS37800 on Wire; axial NAU7802 plus drill IMU on Wire1). Pins 18/19, 17/16 and 25/24 were checked against the Teensy core 1.62.0 Wire tables (`WireIMXRT.cpp`). Fallback if two IMUs misbehave: frame IMU only (unplug the drill IMU; the logger reports it ABSENT and keeps logging everything else).

### This layout is the built-in default; DAQCONFIG.TXT can change it (firmware 0.3.0)

The table above is what the logger uses when the microSD card has no `DAQCONFIG.TXT` (or a wrong one). At every power-up the logger also scans all three buses (every address 0x08 to 0x77) and reports what answered, so a sensor plugged into the wrong bus is reported as, for example, "drill IMU expected on wire1 at 0x6A or 0x6B; ISM330DHCX found on wire0 0x6A, wire2 0x6A" on the Connect tab and in the listen check, instead of a bare ABSENT. To use another layout (a different bus, the alternate IMU address 0x6B, a lower rate, or a sensor switched off), put a `DAQCONFIG.TXT` at the card root: the app's Connect tab writes one (Save SD config file), and docs/SENSOR_CONFIG.md has the format and every message. The file names buses `wire0`, `wire1`, `wire2`, which are the Teensy's Wire, Wire1 and Wire2 on the pins in the table above; the pins themselves are fixed by the chip. The logger refuses a layout whose estimated bus load (the model in "Bus-load budget" below) is over 70% on any bus and then uses this default layout.

## Rules for every stage

1. **Unplug USB before you touch any wire.** The Teensy is powered only by USB in these stages.
2. **3.3 V only.** Power every breakout from a Teensy **3.3V** pin. Never connect 5 V (the Teensy VIN or 5V pin) to any sensor or to any Teensy I/O pin: Teensy 4.1 pins are not 5 V tolerant (PJRC, https://www.pjrc.com/store/teensy41.html).
3. One sensor group per stage. Run the stage command and get PASS before wiring the next group.
4. Every ground goes to a Teensy **GND** pin.
5. Cable colours: the Qwiic and STEMMA QT convention is black GND, red 3.3 V, blue SDA, yellow SCL. UNVERIFIED for the delivered cables: check each cable against the silkscreen labels on the board end before trusting the colours.
6. Cable ends: the cables have pin ends on the Teensy side. If they are female sockets they plug straight onto the Teensy header pins; if they are male pins they go into the same breadboard rows as the Teensy pins. UNVERIFIED until the cables are in hand.
7. Pull-ups: each Adafruit board carries its own SDA/SCL pull-ups (Adafruit guides); the SparkFun ACS37800 board has its own as well. Two or three boards in parallel on one bus is fine at 3.3 V; values on the delivered boards are UNVERIFIED.
8. The Teensy 4.1 3.3 V regulator supplies about 250 mA (PJRC Teensy 4.1 page); the four breakouts plus two bridges are far below that (estimate, not measured).

## Stage A: bare Teensy plus microSD card

Nothing is wired. Only the microSD card goes into the Teensy 4.1's built-in card slot (contacts facing the board, push until it sits flush). The logger writes the card through the built-in SDIO slot (pins 42 to 47, never used for anything else). Passed on the real board with the SYNTH build on 2026-11-22.

## Stage B: frame IMU (Adafruit ISM330DHCX, product 4502) on Wire

Plug a STEMMA QT cable into either STEMMA QT connector of the frame IMU board and wire the pin ends to the Teensy:

| Teensy pin | pins.h | Breakout pin | Signal | Qwiic colour (UNVERIFIED) | Notes |
|---|---|---|---|---|---|
| 18 | `kWireSda` | SDA | Wire SDA | blue | |
| 19 | `kWireScl` | SCL | Wire SCL | yellow | |
| 3V3 | | VIN / 3V | 3.3 V power | red | never 5 V |
| GND | | GND | ground | black | |

The firmware probes 0x6A first, then 0x6B. INT1 and INT2 stay unconnected.

## Stage C: two load-cell ADCs (Adafruit NAU7802, product 4538) on Wire1 and Wire2

Each NAU7802 has the same fixed address (0x2A), so each gets its own bus. Leave the board's AV pin unconnected: the firmware sets the NAU7802's internal LDO to 3.0 V and E+ is tied to AVDD on this board (Adafruit), so the bridge is excited at 3.0 V. DRDY stays unconnected.

Axial ADC on Wire1 (its second STEMMA QT connector later takes the drill IMU in Stage D):

| Teensy pin | pins.h | Breakout pin | Signal | Qwiic colour (UNVERIFIED) | Notes |
|---|---|---|---|---|---|
| 17 | `kWire1Sda` | SDA | Wire1 SDA | blue | |
| 16 | `kWire1Scl` | SCL | Wire1 SCL | yellow | |
| 3V3 | | VIN | 3.3 V power | red | never 5 V |
| GND | | GND | ground | black | |

Torque ADC on Wire2:

| Teensy pin | pins.h | Breakout pin | Signal | Qwiic colour (UNVERIFIED) | Notes |
|---|---|---|---|---|---|
| 25 | `kWire2Sda` | SDA | Wire2 SDA | blue | further along the board edge than pin 12; check the PJRC pin card |
| 24 | `kWire2Scl` | SCL | Wire2 SCL | yellow | further along the board edge than pin 12; check the PJRC pin card |
| 3V3 | | VIN | 3.3 V power | red | never 5 V |
| GND | | GND | ground | black | |

Load cell to each ADC board (screw terminal). The delivered cell is an S-type "A-ST01", 50 kg, 2.0 mV/V plus or minus 0.2%, input resistance 380 plus or minus 10 ohm, output resistance 350 plus or minus 5 ohm, excitation 5 to 18 V DC, safe overload 150% of full scale; wires: excitation + red, excitation - black, signal + green, signal - white (from its label, photographed 2026-12-01). Whether the second cell is the same model is not confirmed. The NAU7802 board excites the bridge at 3.0 V, below the cell's stated 5 V minimum. That only lowers the signal: 2.0 mV/V x 3.0 V = 6 mV at full scale, inside the NAU7802 input range at gain 128 (plus or minus 0.5 x 3.0 V / 128 = 11.7 mV, calculated from the datasheet formula). Before wiring, check the bridge with a meter, cell disconnected: E+ to E- (red to black) about 380 ohm, A+ to A- (green to white) about 350 ohm.

| ADC terminal | Bridge wire | A-ST01 colour (label) |
|---|---|---|
| E+ | excitation + | red |
| E- | excitation - | black |
| A+ | signal + | green |
| A- | signal - | white |
| B+ / B- | not used | leave empty |

If the cell reads backwards (counts go down when pushed), that is fine: the calibration fit takes the sign. If stage C reports the reading near the end of the range, a bridge wire is off or two colours are swapped.

## Stage D: drill IMU (second Adafruit ISM330DHCX) on Wire1, no solder

Connect the drill IMU to Wire1 with a STEMMA QT cable from the axial NAU7802 board's free STEMMA QT connector (daisy chain), or wire a second cable's pin ends to the same Wire1 pins. Both IMUs answer at 0x6A; that is fine because they are on different buses. The firmware reads it at 833 Hz.

| Teensy pin | pins.h | Breakout pin | Signal | Qwiic colour (UNVERIFIED) | Notes |
|---|---|---|---|---|---|
| 17 | `kWire1Sda` | SDA | Wire1 SDA | blue | shared with the axial ADC |
| 16 | `kWire1Scl` | SCL | Wire1 SCL | yellow | shared with the axial ADC |
| 3V3 | | VIN / 3V | 3.3 V power | red | never 5 V |
| GND | | GND | ground | black | |

After soldering at the Makerspace (later, as agreed 2026-11-22): the drill IMU moves to SPI at 1,666 Hz with `--variant drill_spi`. That build still polls the status register, so INT1 needs no wire. TODO when the board is soldered: confirm the Adafruit 4502 SPI pin names (SCL = SCK, SDA = MOSI/SDI, DO = MISO/SDO, CS) on the board itself.

| Teensy pin | pins.h | Breakout pin | Signal | Suggested colour | Notes |
|---|---|---|---|---|---|
| 11 | `kSpiMosi` | SDA (SDI) | SPI data into the IMU | blue | after soldering only |
| 12 | `kSpiMiso` | DO (SDO) | SPI data out of the IMU | green | after soldering only |
| 13 | `kSpiSck` | SCL (SCK) | SPI clock | yellow | pin 13 is also the Teensy LED; it flickers |
| 10 | `kDrillCs` | CS | chip select | orange | the only Teensy output wired to a sensor |

## Stage E preview (wiring kept minimal; motor stays disconnected)

- ACS37800 power meter (SparkFun Qwiic power meter; default I2C address 0x60; SELV use up to 60 V DC only): Qwiic cable onto the Wire chain, daisy-chained from the frame IMU board's free STEMMA QT connector. Nothing on its high-current terminals in this kit. Its address jumpers stay as delivered (0x60); UNVERIFIED until the board is checked.
- Hall sensor to pin 2: only if its output is open-collector or 3.3 V; never a 5 V output. Part and wiring UNVERIFIED.

| Teensy pin | pins.h | Use | Notes |
|---|---|---|---|
| 18 | `kWireSda` | ACS37800 SDA (Wire chain) | shared with the frame IMU |
| 19 | `kWireScl` | ACS37800 SCL (Wire chain) | shared with the frame IMU |
| 2 | `kHall` | Hall sensor output (optional, Stage E) | internal pull-up, falling edge |
| 22 | `kRpm` | motor driver pulse output | NOT CONNECTED: the motor driver stays disconnected |
| 3 | `kMarkButton` | MARK button to GND (optional) | internal pull-up |
| 4 | `kStopButton` | STOP button to GND (optional) | hold 2 s for a clean close |
| 5 | `kSyncLed` | camera sync LED (optional) | output, with a series resistor |
| 6 | `kStatusLed` | status LED (optional) | output, with a series resistor |

## Bus-load budget (400 kHz)

Method: one register read is START, address+W, register, repeated START, address+R, n data bytes, STOP, which is 30 + 9n bit-times (each byte is 9 bits with its acknowledge; START, repeated START and STOP counted as one bit-time each). At 400 kHz one bit-time is 2.5 us. "Bytes" is what crosses the bus: two address bytes, the register byte and the data. The conservative column uses a 2.6 us bit (the Teensy core's 400 kHz LPI2C timing at 24 MHz gives about 2.5 to 2.6 us once the SCL filter and rise time are added; estimate, not measured) plus 5 us per transaction for bus free time and the interrupt hand-off. Rates use the ISM330DHCX nominal ODRs 6667/16 and 6667/8 Hz (DS13012 Table 139) and the poll periods in config.h.

| Bus | Transaction | Bytes | Bit-times | Time each | Per second | Bus busy |
|---|---|---|---|---|---|---|
| Wire | frame IMU status poll (STATUS_REG) | 4 | 39 | 97.5 us | 1000 | 9.8% |
| Wire | frame IMU data (OUTX_L_G, 12 B) | 15 | 138 | 345.0 us | 416.7 | 14.4% |
| Wire | ACS37800 0x20 and 0x21 (4 B each) | 2 x 7 | 2 x 66 | 2 x 165.0 us | 50 | 1.7% |
| Wire | total | | | | | 25.8% (conservative 27.6%) |
| Wire1 | drill IMU status poll | 4 | 39 | 97.5 us | 2000 | 19.5% |
| Wire1 | drill IMU data (12 B) | 15 | 138 | 345.0 us | 833.4 | 28.8% |
| Wire1 | axial NAU7802 status poll (PU_CTRL) | 4 | 39 | 97.5 us | 714.3 | 7.0% |
| Wire1 | axial NAU7802 data (ADCO, 3 B) | 6 | 57 | 142.5 us | 320 | 4.6% |
| Wire1 | total | | | | | 59.8% (conservative 64.1%) |
| Wire2 | torque NAU7802 status poll | 4 | 39 | 97.5 us | 714.3 | 7.0% |
| Wire2 | torque NAU7802 data (3 B) | 6 | 57 | 142.5 us | 320 | 4.6% |
| Wire2 | total | | | | | 11.5% (conservative 12.5%) |

Margin against the 70% limit: Wire about 42 points, Wire2 about 57 points, Wire1 about 6 points (conservative). Wire1 is the busy bus because the drill IMU and its polls dominate it; it is under the limit, but adding anything else to Wire1, or raising the drill IMU above 833 Hz on I2C, would cross it. Polling at exactly 2.0x instead of 2.4x would save about 3 points on Wire1 but would make the missed-sample rule ambiguous (docs/LOG_FORMAT.md, "Status polling"). The 1,666 Hz drill IMU after soldering moves to SPI and leaves Wire1 at about 12%.

Since firmware 0.3.0 the logger computes this same estimate at boot for whatever layout DAQCONFIG.TXT asks for (conservative column, with the poll period of each chosen rate from the rule in docs/SENSOR_CONFIG.md) and refuses the file when any bus would be over 70%; `tools/daqconfig` (`python -m tools.daqconfig load <project>`) computes it the same way on the laptop, and tests/test_daqconfig.py checks that it reproduces the table above. Examples, conservative: the frame IMU alone at 833 Hz with the ACS37800 on Wire is about 53%; both IMUs at 416 Hz on one bus (addresses 0x6A and 0x6B) about 52%; both at 833 Hz on one bus about 103%, or 105% with the ACS37800 on the same bus (refused).

## Before flashing the real-sensor build: physical checklist

- [ ] Each STEMMA QT / Qwiic cable: compare the wire colours with the SDA/SCL/VIN/GND labels on the board end (rule 5) and note any cable that differs.
- [ ] Each cable's Teensy end: socket or pin (rule 6), and that it lands on the pin numbers in the tables above (check against the PJRC pin card, not by counting).
- [ ] Red goes to a 3.3V pin, never VIN or 5V.
- [ ] Which ISM330DHCX is the frame IMU and which is the drill IMU: label them (tape) before plugging in; the frame IMU goes to Wire (18/19), the drill IMU to Wire1 (17/16).
- [ ] Neither IMU board has a solder bridge on its address pads (both should answer at 0x6A); the listen and stage results print the address that answered.
- [ ] The ACS37800 board's address jumpers are as delivered (0x60).
- [ ] Nothing connected to INT1, INT2, DRDY, the ACS37800 high-current terminals, pin 22 or any motor driver.

## Motor package wiring (PROVISIONAL, motor build only)

Status 2026-12-01: designed and compiled, never flashed, never wired. Only the `motor` and `motor_nolimits` firmware builds (`ORBITAL_MOTOR=1`, `tools/compile_teensy_logger.py`) drive these pins; the default logger build drives none of them. The flash tool does not list the motor builds (they are compiled and flashed with `--hex`): flashing them, and wiring any of this, needs a separate go-ahead for each stage (M0 power and E-stop, M1 inputs only, then M2 feed jog, M3 homing and limits, M4 drill). The step-by-step procedure, simulation first, is [LAB_WALKTHROUGH.md, walkthrough 3](LAB_WALKTHROUGH.md#walkthrough-3-motors-simulation-then-stages-m0-to-m4). The `motor_estop` build (`ORBITAL_MOTOR_ESTOP=1`) adds the E-stop sense input on pin 27, for use once the E-stop is wired. Pin source: `firmware/orbital_daq_logger/motor_config.h` (mirrored in `hardware/teensy41_bench_profile.json` under `motor_build`).

There is no hardware E-stop yet. Until one is fitted, the hardware backup is the lab supply's output switch, with a hand on it. The app's STOP (Space or Esc) is the main stop.

### Teensy pins

Terminal names below are the ones printed on the delivered drivers (photos of the CL57T and BLD-510B labels, 2026-12-01).

| Teensy pin | Direction | Function | Goes to | Level at boot | Verified? |
|---|---|---|---|---|---|
| 7 | output | feed STEP | SN74AHCT125N pin 2 (1A); 1Y (pin 3) to CL57T PUL+; CL57T PUL- to GND | LOW (no pulse) | no |
| 8 | output | feed DIR | SN74AHCT125N pin 5 (2A); 2Y (pin 6) to CL57T DIR+; CL57T DIR- to GND | LOW | no |
| 9 | output | feed ENA | NOT WIRED (decision 2026-12-01): CL57T ENA+ and ENA- stay open | HIGH (unused) | not used |
| 14 | output | drill EN | SN74AHCT125N pin 9 (3A); 3Y (pin 8) to BLD-510B EN | HIGH = drill off | no: EN logic assumed |
| 15 | output | drill F/R | SN74AHCT125N pin 12 (4A); 4Y (pin 11) to BLD-510B F/R. Not wired for now (direction fixed) | LOW | not used |
| 33 | output | drill speed | not wired: BLD-510B SV is a 0 to 5 V analog input; pin held LOW, never driven | LOW | not used |
| 20 | input, pull-up | top limit | NC switch contact to GND | open = tripped | no |
| 21 | input, pull-up | bottom limit | NC switch contact to GND | open = tripped | no |
| 26 | input, pull-up | CL57T ALM | CL57T ALM (an output referred to the driver's COM-, there is no ALM+/ALM-), COM- to GND. Not wired for now; ignored in this build | LOW = alarm (assumed) | no: output type and polarity |
| 27 | input, pull-up | E-stop sense | the SN74AHCT125N OE node: E-stop contact 2 to GND, 10 kOhm pull-up to Teensy 3.3 V (stage M0, [LAB_WALKTHROUGH.md](LAB_WALKTHROUGH.md#the-e-stop-parked-design)); read only by the `motor_estop` build, ignored by the others | HIGH = pressed or broken wire | not fitted |
| 22 | input (logger, stage E) | drill speed pulses | BLD-510B PG: NOT CONNECTED until its output level and pulses per rev are measured (3.3 V maximum at the pin) | | no |

The outputs are set to these levels in `startup_early_hook()`, microseconds after reset (before setup and the 300 ms USB start-up delay). Before that the pins float, so fit the pull resistors below.

### Feed ENA is not wired (2026-12-01)

The CL57T manual gives ENA as "effective high level 3.5 to 24 V, effective low 0 to 0.5 V" and "default no connection". With ENA+ and ENA- left open the driver is enabled whenever it has power, so it holds the vertical carriage from power-up. Nothing in the motor build depends on ENA: pin 9 still follows Arm and Disarm, but it goes nowhere, so Arm only allows motion and Disarm only ends it (it does not release the motor). The status reply and the Drill tab say `ena: not wired`. To wire it later: AHCT125 output to ENA+, ENA- to GND (HIGH = disabled, matching the manual), and build with `ORBITAL_MOTOR_ENA=1`; then Disarm releases the motor and the carriage may slide down.

### SN74AHCT125N (3.3 V in, 5 V out)

- One chip covers all four signals: STEP (1A/1Y), DIR (2A/2Y), drill EN (3A/3Y), drill F/R (4A/4Y).
- Pin 14 VCC to the Teensy **VIN** pin (USB 5 V), not to any driver supply. Pin 7 GND to Teensy GND and to the signal grounds (CL57T PUL-, DIR-; BLD-510B GND).
- OE pins 1, 4, 10, 13: to GND for now (outputs on). The parked E-stop proposal lifts them high with a 10 kOhm pull-up when the button opens, so step and direction go high-impedance while the feed driver keeps holding.
- Pull resistors on the buffer INPUTS (Teensy side), so a Teensy in reset or in the bootloader leaves the motors safe: STEP (1A) 10 kOhm to GND; drill EN (3A) 10 kOhm to 3.3 V (drill off).
- 100 nF from VCC to GND at the chip.
- The AHCT125 sources about 8 mA per output at 5 V. Wire the CL57T common-cathode: PUL+ and DIR+ from the buffer outputs, PUL- and DIR- to GND. Measure the input current in stage M1 before relying on it.

### CL57T (feed), from its label

- Control terminals: PUL+, PUL-, DIR+, DIR-, ENA+, ENA-, ALM, BRK, COM- (ALM and BRK are outputs referred to COM-). Encoder: EB+, EB-, EA+, EA-, VCC, EGND. Motor: A+, A-, B+, B-. Power: +Vdc, GND, 18 to 50 V DC.
- **Signal-level selector "5V | 24V"** next to PWR/ALM: set it to **5V** for these 5 V signals. A manual snippet says the factory setting is 24 V; check it before the first pulse.
- Microstep DIP table on the label: 1600 pulses per rev = SW1 on, SW2 off, SW3 on, SW4 on (the firmware assumes 1600, `kPulsesPerRev`: 320 steps per mm on the 5 mm screw). SW5 direction (off CCW, on CW), SW6 control mode (off = closed loop), SW7 pulse mode (off = PUL/DIR), SW8 pulse filter (off = none). Check the switches on the bench.
- Current rotary S1: codes 0 to 3 = 2.8 A peak (2 A RMS), 4 to 9 = 5.6 A peak (4 A RMS), A to F = 7 A peak (5 A RMS). Pick it from the motor's rated current (not chosen here).
- Timing the firmware gives: 50 us pulse width, at least 450 us low at the 2 kHz ceiling, DIR set at least 100 us before the first pulse. Assumed driver needs: 2.5 us pulse, 5 us direction set-up (figures for this driver family, UNVERIFIED for this unit).
- ALM: not read in this build (`ORBITAL_MOTOR_ALARM=0`). To use it: measure the ALM output (type, polarity, level against COM-), tie COM- to GND, ALM to pin 26, set `kAlarmActiveLevel`, build with `ORBITAL_MOTOR_ALARM=1`.
- The axis is vertical and the SFU1605 screw is not self-locking. STOP keeps the driver enabled so the motor holds. With 24 V off the driver cannot hold: stage M0 checks whether the unpowered carriage creeps.

### BLD-510B (drill), from its label and manual page

- Control terminals: +5V (a 5 V power output), ALM (alarm output), PG (speed pulse output), SV (analog speed input, 0 to 5 V), BK (brake), EN (stop/start), F/R (CW/CCW), GND (signal ground). Control I/O is fully isolated. Hall block: +5V, HC, HB, HA, GND. Power: MC, MB, MA, GND, V+ (24 to 48 V DC; at 24 V 8.3 A continuous, 200 W, 15 A peak).
- The logic page for EN, BK and SV is not photographed yet. Assumed: EN to GND = run (so the buffer output LOW runs the drill and HIGH, the boot level, stops it), BK to GND = brake (BK not wired), SV 0 to 5 V analog (not wired; the speed comes from the R-SL "Speed Limited" potentiometer). Check that page before wiring EN.
- R-CS sets the current limit (0 = 0%, 5 = 50%, 10 = 100% of 10 A maximum).
- F/R: not wired for now (fixed direction). The firmware's drill direction output is ignored until it is.
- PG to pin 22: NOT CONNECTED until its output level and pulses per rev are measured (3.3 V maximum at the pin; stage E). The Hall cross-check stays on pin 2.

### Power

One Jesverty SPS-3010 bench supply (0 to 30 V, 0 to 10 A, one channel) feeds both drivers: the CL57T accepts 18 to 50 V, the BLD-510B 24 to 48 V, so set 24 V. The drill alone may draw 8.3 A continuous at 24 V, and the supply's 10 A limit is shared with the stepper. Its output switch is the hardware stop until the E-stop exists.

### Limit switches (normally closed)

- Snap-action switches, wired NC: common to GND, NC contact to pin 20 (top) or 21 (bottom). Closed = healthy (pin LOW), open = tripped or broken wire (pin HIGH, internal pull-up). Debounce: 4 samples at 20 kHz (200 us).
- The `motor` build expects both switches. A missing switch reads as tripped: the carriage then cannot move toward it (fail-safe). For a first jog without switches use the `motor_nolimits` build (soft limits and the 10 mm jog cap only).
- Long switch wires near the motor cables pick up noise; keep them twisted with their ground and away from the stepper phases.

### Values that are PROVISIONAL (all in motor_config.h)

Microstepping 1600 pulses per rev (matches the label's DIP table; the switches are not checked); drill EN logic (EN to GND = run); DIR direction (HIGH = down); ALM output type and polarity; ceilings: 2,000 pulses per s, feed 1 mm/s, moves 5 mm/s, jog 2 mm/s and 10 mm, travel 150 mm from home, run 10 min, dwell 60 s, spin-up 10 s, force limit at most 4,000,000 counts; ramp 10 mm/s^2; 300 ms enable settle; heartbeat timeout 1 s.

## Sources

- Adafruit ISM330DHCX guide: https://learn.adafruit.com/lsm6dsox-and-ism330dhc-6-dof-imu (STEMMA QT, default address 0x6A, address change by solder jumper, INT pins; not re-read for this revision, the address facts come from the brief and DS13012)
- ST ISM330DHCX datasheet DS13012 Rev 7 (I2C address 0x6A/0x6B in section 5.1.1.1, register map section 8, register descriptions section 9)
- Adafruit NAU7802 pinouts: https://learn.adafruit.com/adafruit-nau7802-24-bit-adc-stemma-qt-qwiic/pinouts (VIN, pull-ups, DRDY, E+ tied to AVDD, A+/A-)
- SparkFun ACS37800 power meter product page: https://www.sparkfun.com/products/17873 (default address 0x60, SELV up to 60 V DC)
- PJRC Teensy 4.1: https://www.pjrc.com/store/teensy41.html and Wire pins: https://www.pjrc.com/teensy/td_libs_Wire.html; Teensy core 1.62.0 `libraries/Wire/WireIMXRT.cpp` (LPI2C1 18/19, LPI2C3 17/16, LPI2C4 25/24)
- Load-cell label (A-ST01, 50 kg, photographed 2026-12-01): rated output, bridge resistances, excitation range and wire colours. No full datasheet consulted
