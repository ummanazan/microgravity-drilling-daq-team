"""Counts to physical units with calibration files, plus the checks that decide whether a
calibration may be applied to a given session (shared by apply and inertial)."""
from . import calfile, fit

AXES = ('x', 'y', 'z')


class ConvertError(ValueError):
    pass


def loadcell_value(doc, counts):
    return fit.polyval(doc['model']['coefficients'], counts)


def imu_accel_g(doc, axis, counts):
    m = doc['model']
    return (counts - m['accel_bias_counts'][axis]) / m['accel_counts_per_g'][axis]


def imu_gyro_dps(doc, axis, counts):
    m = doc['model']
    return (counts - m['gyro_bias_counts'][axis]) * m['gyro_dps_per_lsb']


def check_applicable(doc, header, allow_synthetic=False, allow_failed=False):
    """Raise ConvertError unless doc may be applied to a session with this header. Returns warnings."""
    try:
        calfile.usable(doc, allow_failed)
    except calfile.CalFileError as error:
        raise ConvertError(str(error)) from None
    channel = doc['channel']
    decl = ((header or {}).get('sources') or {}).get(channel)
    if not isinstance(decl, dict):
        raise ConvertError(f'{doc["id"]}: the session header does not declare {channel}')
    if decl.get('provenance') == 'ABSENT':
        raise ConvertError(f'{doc["id"]}: {channel} is declared ABSENT in this session')
    warnings = []
    if doc['provenance'] == 'SYNTHETIC' and decl.get('provenance') == 'REAL' and not allow_synthetic:
        raise ConvertError(f'{doc["id"]}: a SYNTHETIC calibration cannot be applied to REAL {channel} data '
                           '(pass --allow-synthetic-calibration only for pipeline tests)')
    if doc['provenance'] == 'SYNTHETIC' and decl.get('provenance') == 'REAL':
        warnings.append(f'{doc["id"]}: SYNTHETIC calibration applied to REAL data (allowed by option)')
    if doc['provenance'] == 'UNSPECIFIED':
        warnings.append(f'{doc["id"]}: calibration provenance UNSPECIFIED')
    cfg = doc.get('sensor_config') or {}
    keys = ('gain',) if channel in calfile.LOADCELL_CHANNELS else ('accel_range_g', 'gyro_range_dps')
    if not cfg:
        warnings.append(f'{doc["id"]}: no sensor_config recorded; gain or range could not be checked')
    for k in keys:
        if cfg.get(k) is not None and decl.get(k) is not None and cfg[k] != decl[k]:
            raise ConvertError(f'{doc["id"]}: calibrated with {k} {cfg[k]} but the session has {k} {decl[k]}')
    return warnings
