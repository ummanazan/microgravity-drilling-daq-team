"""Register decoders and plain-English hints for the bring-up stages.

Register fields come from the datasheets the firmware was written from (ST DS13012 Rev 7
ISM330DHCX, Nuvoton NAU7802 Rev 1.7). Pins come from firmware/orbital_daq_logger/pins.h (PROVISIONAL).
"""

# ISM330DHCX CTRL1_XL / CTRL2_G (DS13012 9.12, 9.13, Tables 41 to 46): ODR in bits 7..4, full scale
# in bits 3..2; CTRL2_G bit 1 is FS_125 and bit 0 FS_4000.
ISM330DHCX_ODR_HZ = {0x0: 0.0, 0x1: 12.5, 0x2: 26.0, 0x3: 52.0, 0x4: 104.0, 0x5: 208.0, 0x6: 416.0, 0x7: 833.0,
                     0x8: 1666.0, 0x9: 3332.0, 0xA: 6667.0}
ISM330DHCX_FS_XL_G = {0b00: 2, 0b01: 16, 0b10: 4, 0b11: 8}
ISM330DHCX_FS_G_DPS = {0b00: 250, 0b01: 500, 0b10: 1000, 0b11: 2000}
ISM330DHCX_WHO_AM_I = 0x6B          # DS13012 9.11, Table 40
# The chip's own clock error (DS13012 Rev 7 section 9.52, Table 139): INTERNAL_FREQ_FINE (63h), read only,
# 8-bit two's complement, 0.15 % per LSB. ODR_Actual = (6667 + 0.0015 * FREQ_FINE * 6667) / ODR_Coeff, with
# ODR_Coeff from the table below Table 139, keyed here by the CTRL1_XL ODR code (bits 7..4).
ISM330DHCX_FREQ_FINE_REG = 'INTERNAL_FREQ_FINE'
ISM330DHCX_FREQ_FINE_STEP = 0.0015
ISM330DHCX_BASE_HZ = 6667.0
ISM330DHCX_ODR_COEFF = {0x1: 512, 0x2: 256, 0x3: 128, 0x4: 64, 0x5: 32, 0x6: 16, 0x7: 8, 0x8: 4, 0x9: 2, 0xA: 1}
# ST's spread of the real ODR around the nominal one when the trim is not known (community answers quote
# typically 1 to 3 %, up to about 10 %); used only for sessions whose header has no INTERNAL_FREQ_FINE.
ISM330DHCX_UNTRIMMED_SPREAD = 0.10
# Nominal sensitivities (DS13012 Table 2), used only for at-rest sanity checks before calibration.
ACCEL_MG_PER_LSB = {2: 0.061, 4: 0.122, 8: 0.244, 16: 0.488}
GYRO_MDPS_PER_LSB = {125: 4.375, 250: 8.75, 500: 17.5, 1000: 35.0, 2000: 70.0, 4000: 140.0}

# NAU7802 CTRL1: gain bits 2..0, VLDO bits 5..3. CTRL2: conversion rate bits 6..4.
NAU7802_GAIN = {0: 1, 1: 2, 2: 4, 3: 8, 4: 16, 5: 32, 6: 64, 7: 128}
NAU7802_VLDO_V = {0: 4.5, 1: 4.2, 2: 3.9, 3: 3.6, 4: 3.3, 5: 3.0, 6: 2.7, 7: 2.4}
NAU7802_RATE_SPS = {0: 10.0, 1: 20.0, 2: 40.0, 3: 80.0, 7: 320.0}
NAU7802_FULL_SCALE_COUNTS = 1 << 23

# What each stage expects the firmware to have configured (config.h). The default build polls the
# drill IMU on Wire1 at 833 Hz; the ORBITAL_DRILL_IMU_SPI build (after soldering) runs it at 1666 Hz.
EXPECTED = {
    'frame_imu': {'rate_hz': 416.0, 'accel_range_g': 4, 'gyro_range_dps': 500},
    'drill_imu': {'rate_hz': 833.0, 'accel_range_g': 16, 'gyro_range_dps': 500},
    'drill_imu_spi': {'rate_hz': 1666.0, 'accel_range_g': 16, 'gyro_range_dps': 500},
    'axial_adc': {'rate_hz': 320.0, 'gain': 128},
    'torque_adc': {'rate_hz': 320.0, 'gain': 128},
    'power': {'rate_hz': 50.0},
}

FRIENDLY = {'frame_imu': 'frame IMU', 'drill_imu': 'drill IMU', 'axial_adc': 'axial load cell ADC',
            'torque_adc': 'torque load cell ADC', 'power': 'power sensor', 'rpm': 'RPM input'}

# Order of the per-sensor numbers in the health line's polls_empty and samples_missed lists
# (firmware usb_protocol.h kHealthFormat).
POLLED_DEVICES = ('frame_imu', 'drill_imu', 'axial_adc', 'torque_adc')

# Which USB channel ids belong to which device.
DEVICE_CHANNELS = {
    'frame_imu': ['frame_ax', 'frame_ay', 'frame_az', 'frame_gx', 'frame_gy', 'frame_gz'],
    'drill_imu': ['drill_ax', 'drill_ay', 'drill_az', 'drill_gx', 'drill_gy', 'drill_gz'],
    'axial_adc': ['axial_counts'],
    'torque_adc': ['torque_counts'],
    'power': ['power_reg20', 'power_reg21'],
    'rpm': ['rpm_period_ticks'],
}


def parse_hex(value):
    if isinstance(value, int):
        return value
    if isinstance(value, str):
        try:
            return int(value, 16)
        except ValueError:
            return None
    return None


def decode_ism330dhcx(readback):
    """Return (dict, missing) with accel ODR/range and gyro ODR/range from CTRL1_XL and CTRL2_G."""
    c1 = parse_hex((readback or {}).get('CTRL1_XL'))
    c2 = parse_hex((readback or {}).get('CTRL2_G'))
    missing = [n for n, v in (('CTRL1_XL', c1), ('CTRL2_G', c2)) if v is None]
    out = {}
    if c1 is not None:
        out['accel_odr_hz'] = ISM330DHCX_ODR_HZ.get(c1 >> 4)
        out['accel_range_g'] = ISM330DHCX_FS_XL_G[(c1 >> 2) & 0x3]
    if c2 is not None:
        out['gyro_odr_hz'] = ISM330DHCX_ODR_HZ.get(c2 >> 4)
        if c2 & 0x01:
            out['gyro_range_dps'] = 4000
        elif c2 & 0x02:
            out['gyro_range_dps'] = 125
        else:
            out['gyro_range_dps'] = ISM330DHCX_FS_G_DPS[(c2 >> 2) & 0x3]
    return out, missing


def ism330dhcx_freq_fine(readback):
    """INTERNAL_FREQ_FINE from a config readback as a signed int (two's complement), or None when the key is
    missing or unreadable (headers written before firmware 0.2.0, or the laptop virtual logger)."""
    raw = parse_hex((readback or {}).get(ISM330DHCX_FREQ_FINE_REG))
    if raw is None or not 0 <= raw <= 0xFF:
        return None
    return raw - 0x100 if raw & 0x80 else raw


def ism330dhcx_odr_code(readback, nominal_hz=None):
    """The accelerometer ODR code (CTRL1_XL bits 7..4; the firmware polls XLDA, so this sets the record rate).
    Falls back to the code whose nominal rate equals nominal_hz when CTRL1_XL is missing."""
    c1 = parse_hex((readback or {}).get('CTRL1_XL'))
    if c1 is not None and (c1 >> 4) in ISM330DHCX_ODR_COEFF:
        return c1 >> 4
    for code, hz in ISM330DHCX_ODR_HZ.items():
        if code in ISM330DHCX_ODR_COEFF and nominal_hz and abs(hz - nominal_hz) < 1.0:
            return code
    return None


def ism330dhcx_trimmed_odr(code, freq_fine):
    """DS13012 Table 139: the ODR this chip should really run at, from its factory trim."""
    return (ISM330DHCX_BASE_HZ + ISM330DHCX_FREQ_FINE_STEP * freq_fine * ISM330DHCX_BASE_HZ) / ISM330DHCX_ODR_COEFF[code]


def expected_rate(device, decl, default):
    """The rate a stage should expect: the rate the header declares when it is one DAQCONFIG.TXT allows for
    that part (firmware 0.3.0, docs/SENSOR_CONFIG.md), otherwise the built-in default."""
    from tools import daqconfig
    part = 'NAU7802' if device in ('axial_adc', 'torque_adc') else ('ACS37800' if device == 'power' else 'ISM330DHCX')
    declared = (decl or {}).get('rate_hz')
    if isinstance(declared, (int, float)) and declared in daqconfig.PART_RATES[part]:
        return float(declared)
    return default


def imu_expected_key(device, bus):
    """EXPECTED key for an IMU source: the drill IMU on SPI is the 1666 Hz build."""
    return 'drill_imu_spi' if device == 'drill_imu' and bus == 'SPI' else device


def decode_nau7802(readback):
    c1 = parse_hex((readback or {}).get('CTRL1'))
    c2 = parse_hex((readback or {}).get('CTRL2'))
    missing = [n for n, v in (('CTRL1', c1), ('CTRL2', c2)) if v is None]
    out = {}
    if c1 is not None:
        out['gain'] = NAU7802_GAIN[c1 & 0x7]
        out['ldo_v'] = NAU7802_VLDO_V[(c1 >> 3) & 0x7]
    if c2 is not None:
        out['rate_sps'] = NAU7802_RATE_SPS.get((c2 >> 4) & 0x7)
    return out, missing


def loadcell_estimate(noise_counts, ldo_v=3.0, gain=128, mv_per_v=2.0, capacity_n=None):
    """Convert ADC noise counts to input microvolts and to a fraction of the cell's rated output.

    Assumptions, stated in every report: the NAU7802 input range is +-0.5 * VREF / gain with
    VREF = AVDD = the internal LDO voltage, the bridge is excited from AVDD (Adafruit 4538 ties E+
    to AVDD), and the cell's rated output is a nominal 2 mV/V (check the cell's datasheet or label).
    """
    span_v = 0.5 * ldo_v / gain
    volts_per_count = span_v / NAU7802_FULL_SCALE_COUNTS
    full_output_v = mv_per_v * 1e-3 * ldo_v
    counts_full_output = full_output_v / volts_per_count
    out = {'input_uV_rms': noise_counts * volts_per_count * 1e6,
           'counts_at_rated_output': counts_full_output,
           'fraction_of_rated_output': noise_counts / counts_full_output,
           'assumptions': f'VREF = excitation = LDO {ldo_v} V, gain {gain}, nominal {mv_per_v} mV/V rated output '
                          '(verify on the cell label or datasheet)'}
    if capacity_n:
        out['noise_n_rms'] = noise_counts / counts_full_output * capacity_n
        out['capacity_n'] = capacity_n
    return out


# ---------------------------------------------------------------------------
# Plain-English hints, written for someone new to electronics.

ABSENT_HINT = {
    'frame_imu': ('the frame IMU did not answer on the I2C bus (Wire, pins 18 SDA and 19 SCL, address 0x6A or 0x6B)',
                  'Check the STEMMA QT cable is pushed fully into the frame IMU board, that its pin ends go to '
                  'Teensy pins 18 (SDA, blue) and 19 (SCL, yellow), 3.3 V (red) and GND (black), and that the '
                  'board\'s power LED is on. Unplug USB before touching wires, then replug and rerun.'),
    'drill_imu': ('the drill IMU did not answer on Wire1 (pins 17 SDA and 16 SCL, address 0x6A or 0x6B)',
                  'Check the drill IMU cable goes to Wire1: SDA (blue) to pin 17, SCL (yellow) to pin 16, 3.3 V and '
                  'GND, or that it is daisy-chained from the axial NAU7802 board. The frame IMU keeps logging; '
                  'the fallback is frame IMU only (team rule, 2026-11-22).'),
    'drill_imu_spi': ('the drill IMU did not answer on SPI (CS pin 10, MOSI 11, MISO 12, SCK 13)',
                      'Check the soldered SPI wires and 3.3 V/GND to the drill IMU and that CS goes to pin 10. If SPI '
                      'still fails, flash the default build and put the drill IMU back on Wire1 with its STEMMA QT '
                      'cable.'),
    'axial_adc': ('the axial NAU7802 did not answer on Wire1 (pins 17 SDA and 16 SCL, address 0x2A)',
                  'Check the axial ADC board is wired to Wire1: SDA to pin 17, SCL to pin 16, VIN to 3.3 V, '
                  'GND to GND. Its green "on" LED should light. Do not use 5 V.'),
    'torque_adc': ('the torque NAU7802 did not answer on Wire2 (pins 25 SDA and 24 SCL, address 0x2A)',
                   'Check the torque ADC board is wired to Wire2: SDA to pin 25, SCL to pin 24, VIN to 3.3 V, '
                   'GND to GND. Its green "on" LED should light. Do not use 5 V.'),
    'power': ('the ACS37800 did not acknowledge any address 0x60 to 0x6F on Wire',
              'Check the power meter Qwiic cable on the Wire chain and its power LED. Do not connect anything to '
              'its high-current terminals for this stage.'),
    'rpm': ('the RPM capture input was not set up by the firmware',
            'This is a firmware or pin problem, not wiring: report it; nothing to rewire for this stage.'),
}

STATUS_HINT = {
    'WRONG_ID': ('a chip answered at the expected address but its identity byte is not the expected part',
                 'Check the part number printed on the board. Two boards set to the same address on one bus also '
                 'cause this: unplug every board except the one under test and run again.'),
    'SETUP_FAILED': ('the boot-time scan found the chip where expected, but it stopped answering while the firmware '
                     'set it up (the note names the register)',
                     'Unplug USB for 5 s and listen again. If it repeats, reseat the cable at both ends and check that '
                     'only one board on that bus has its pull-ups enabled, then report the Sensor map note.'),
    'CONFIG_MISMATCH': ('the chip answered but did not keep the settings the firmware wrote',
                        'Usually a marginal bus: shorten the cable, make sure only one set of pull-ups is enabled '
                        'on long chains, reseat the connectors, then power-cycle and rerun.'),
    'DISABLED': ('DAQCONFIG.TXT on the microSD card switches this sensor off (role = none)',
                 'If it should be logged, change its line in DAQCONFIG.TXT to the bus it is wired to (or delete the '
                 'file to use the built-in layout), then power-cycle the Teensy. docs/SENSOR_CONFIG.md.'),
    'NOT_PROBED': ('the firmware never probed this device (wrong build flashed?)',
                   'Flash the default build for sensor stages (tools/flash_teensy_logger.py --variant default).'),
}


def absent_hint(device, bus=None):
    return ABSENT_HINT[imu_expected_key(device, bus)]
