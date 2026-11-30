"""Calibration and fixture-geometry file format (docs/CALIBRATION.md, "File formats").

Calibration files: schema "orbital-daq-calibration", schema_version 1, one channel per file.
Fixture geometry: schema "orbital-daq-fixture-geometry", schema_version 1; values stay null
until measured, and tools that need a null value refuse to run and name it.
"""
import json
import math
import re
from datetime import datetime, timezone
from pathlib import Path

from . import TOOL_VERSION

CAL_SCHEMA = 'orbital-daq-calibration'
GEOMETRY_SCHEMA = 'orbital-daq-fixture-geometry'
SCHEMA_VERSION = 1
STATUSES = ('PASS', 'FAIL', 'TEMPLATE')
PROVENANCES = ('REAL', 'SYNTHETIC', 'UNSPECIFIED')
CHANNEL_UNITS = {'axial_adc': 'N', 'torque_adc': 'N m', 'frame_imu': 'g', 'drill_imu': 'g'}
LOADCELL_CHANNELS = ('axial_adc', 'torque_adc')
IMU_CHANNELS = ('frame_imu', 'drill_imu')
REQUIRED_KEYS = ('schema', 'schema_version', 'status', 'id', 'date', 'channel', 'provenance', 'model', 'units',
                 'sensor_config', 'applied_loads', 'source', 'operator_note', 'tool', 'fit_statistics')
G0 = 9.80665
GEOMETRY_KEYS = ('schema', 'schema_version', 'status', 'id', 'date', 'operator_note', 'supported_mass_kg',
                 'frame_imu_axis', 'frame_imu_sign', 'axial_calibration_zero', 'lever_arm_m', 'g0_m_s2')
GEOMETRY_STATUSES = ('TEMPLATE', 'MEASURED')
DRILLING_FORCE_REQUIRES = ('supported_mass_kg', 'frame_imu_axis', 'frame_imu_sign', 'axial_calibration_zero')
TORQUE_LEVER_REQUIRES = ('lever_arm_m',)


class CalFileError(ValueError):
    pass


def utc_now():
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace('+00:00', 'Z')


def new_id(channel, provenance, when=None):
    stamp = (when or datetime.now(timezone.utc)).strftime('%Y%m%dT%H%M%SZ')
    prefix = 'SYNTHETIC-' if provenance == 'SYNTHETIC' else ''
    return f'{prefix}{channel}-{stamp}'


def _num(v):
    return isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v)


def _check_numbers(obj, path, errors, allow_null):
    if obj is None:
        if not allow_null:
            errors.append(f'{path} is null')
    elif not _num(obj):
        errors.append(f'{path} must be a finite number')


def validate(doc):
    """Return a list of problems (empty when the calibration document is valid)."""
    errors = []
    if not isinstance(doc, dict):
        return ['calibration file must hold a JSON object']
    for key in REQUIRED_KEYS:
        if key not in doc:
            errors.append(f'missing key {key}')
    if errors:
        return errors
    if doc['schema'] != CAL_SCHEMA:
        errors.append(f'schema must be {CAL_SCHEMA!r}')
    if doc['schema_version'] != SCHEMA_VERSION:
        errors.append(f'schema_version must be {SCHEMA_VERSION}')
    status = doc['status']
    if status not in STATUSES:
        errors.append(f'status must be one of {STATUSES}')
    template = status == 'TEMPLATE'
    if template and 'TEMPLATE' not in str(doc.get('template_note', '')):
        errors.append('TEMPLATE files must carry a template_note saying TEMPLATE')
    if not isinstance(doc['id'], str) or not doc['id']:
        errors.append('id must be a non-empty string')
    if template and not str(doc['id']).startswith('TEMPLATE'):
        errors.append('TEMPLATE file ids must start with TEMPLATE')
    if not template and not (isinstance(doc['date'], str) and re.match(r'^\d{4}-\d{2}-\d{2}T', doc['date'])):
        errors.append('date must be an ISO 8601 date-time string')
    channel = doc['channel']
    if channel not in CHANNEL_UNITS:
        errors.append(f'channel must be one of {tuple(CHANNEL_UNITS)}')
        return errors
    if doc['provenance'] not in PROVENANCES:
        errors.append(f'provenance must be one of {PROVENANCES}')
    units = doc['units']
    if not isinstance(units, dict) or units.get('input') != 'counts':
        errors.append('units.input must be "counts"')
    model = doc['model']
    if not isinstance(model, dict):
        errors.append('model must be an object')
        return errors
    if channel in LOADCELL_CHANNELS:
        if model.get('type') != 'polynomial':
            errors.append('load-cell model.type must be "polynomial"')
        deg = model.get('degree')
        if deg not in (1, 2):
            errors.append('model.degree must be 1 or 2')
        coeffs = model.get('coefficients')
        if not isinstance(coeffs, list) or (deg in (1, 2) and len(coeffs) != deg + 1):
            errors.append('model.coefficients must be a list of degree + 1 numbers [c0, c1, (c2)]')
        else:
            for i, c in enumerate(coeffs):
                _check_numbers(c, f'model.coefficients[{i}]', errors, template)
        if isinstance(units, dict) and units.get('output') != CHANNEL_UNITS[channel]:
            errors.append(f'units.output must be {CHANNEL_UNITS[channel]!r} for {channel}')
    else:
        if model.get('type') != 'six_position':
            errors.append('IMU model.type must be "six_position"')
        for key in ('accel_bias_counts', 'accel_counts_per_g', 'gyro_bias_counts'):
            block = model.get(key)
            if not isinstance(block, dict) or set(block) != {'x', 'y', 'z'}:
                errors.append(f'model.{key} must be an object with keys x, y, z')
                continue
            for axis, v in block.items():
                _check_numbers(v, f'model.{key}.{axis}', errors, template)
                if key == 'accel_counts_per_g' and _num(v) and v <= 0:
                    errors.append(f'model.{key}.{axis} must be positive')
        _check_numbers(model.get('gyro_dps_per_lsb'), 'model.gyro_dps_per_lsb', errors, template)
        if isinstance(units, dict) and (units.get('accel') != 'g' or units.get('gyro') != 'deg/s'):
            errors.append('units.accel must be "g" and units.gyro "deg/s" for IMU calibrations')
    if not isinstance(doc['applied_loads'], list):
        errors.append('applied_loads must be a list')
    if not isinstance(doc['source'], dict):
        errors.append('source must be an object')
    if not isinstance(doc['tool'], dict) or not doc['tool'].get('name') or not doc['tool'].get('version'):
        errors.append('tool must name the tool and its version')
    if not template and not isinstance(doc['fit_statistics'], dict):
        errors.append('fit_statistics must be an object')
    if doc['sensor_config'] is not None and not isinstance(doc['sensor_config'], dict):
        errors.append('sensor_config must be an object or null')
    if not isinstance(doc['operator_note'], str):
        errors.append('operator_note must be a string')
    return errors


def save(doc, path):
    problems = validate(doc)
    if problems:
        raise CalFileError('refusing to write an invalid calibration file: ' + '; '.join(problems))
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(doc, indent=2, allow_nan=False) + '\n', encoding='utf-8')
    return path


def load(path):
    path = Path(path)
    try:
        doc = json.loads(path.read_text(encoding='utf-8'))
    except (OSError, ValueError) as error:
        raise CalFileError(f'{path}: cannot read calibration file: {error}') from error
    problems = validate(doc)
    if problems:
        raise CalFileError(f'{path}: invalid calibration file: ' + '; '.join(problems))
    return doc


def usable(doc, allow_failed=False):
    """Raise CalFileError unless the calibration may be applied to data."""
    if doc['status'] == 'TEMPLATE':
        raise CalFileError(f"{doc['id']}: is a TEMPLATE with null values, not a calibration")
    if doc['status'] == 'FAIL' and not allow_failed:
        raise CalFileError(f"{doc['id']}: status FAIL (fit checks failed); pass --allow-failed to use it anyway")


def base_document(channel, provenance, tool_name, operator_note=''):
    return {'schema': CAL_SCHEMA, 'schema_version': SCHEMA_VERSION, 'status': 'FAIL',
            'id': new_id(channel, provenance), 'date': utc_now(), 'channel': channel, 'provenance': provenance,
            'model': None, 'units': None, 'sensor_config': None, 'applied_loads': [], 'source': {},
            'operator_note': operator_note, 'tool': {'name': tool_name, 'version': TOOL_VERSION},
            'fit_statistics': {}, 'checks': []}


# ---------------------------------------------------------------------------
# Fixture geometry

def validate_geometry(doc):
    """Return problems with types and values (nulls are allowed here; see missing())."""
    errors = []
    if not isinstance(doc, dict):
        return ['geometry file must hold a JSON object']
    for key in GEOMETRY_KEYS:
        if key not in doc:
            errors.append(f'missing key {key}')
    if errors:
        return errors
    if doc['schema'] != GEOMETRY_SCHEMA:
        errors.append(f'schema must be {GEOMETRY_SCHEMA!r}')
    if doc['schema_version'] != SCHEMA_VERSION:
        errors.append(f'schema_version must be {SCHEMA_VERSION}')
    if doc['status'] not in GEOMETRY_STATUSES:
        errors.append(f'status must be one of {GEOMETRY_STATUSES}')
    for key in ('supported_mass_kg', 'lever_arm_m'):
        v = doc[key]
        if v is not None and (not _num(v) or v <= 0):
            errors.append(f'{key} must be null or a positive number')
    if doc['frame_imu_axis'] not in (None, 'x', 'y', 'z'):
        errors.append('frame_imu_axis must be null, "x", "y" or "z"')
    if doc['frame_imu_sign'] not in (None, 1, -1) or isinstance(doc['frame_imu_sign'], bool):
        errors.append('frame_imu_sign must be null, 1 or -1')
    if doc['axial_calibration_zero'] not in (None, 'unloaded'):
        errors.append('axial_calibration_zero must be null or "unloaded" (the axial calibration must be zeroed '
                      'with nothing on the cell, because the inertial term includes the supported weight)')
    g = doc['g0_m_s2']
    if not _num(g) or not 9.7 < g < 9.9:
        errors.append('g0_m_s2 must be a number between 9.7 and 9.9 (local gravity, m/s^2)')
    return errors


def load_geometry(path):
    path = Path(path)
    try:
        doc = json.loads(path.read_text(encoding='utf-8'))
    except (OSError, ValueError) as error:
        raise CalFileError(f'{path}: cannot read geometry file: {error}') from error
    problems = validate_geometry(doc)
    if problems:
        raise CalFileError(f'{path}: invalid geometry file: ' + '; '.join(problems))
    return doc


def missing(doc, required):
    """Names of required geometry values that are still null."""
    return [k for k in required if doc.get(k) is None]


def require_geometry(doc, required, purpose):
    gaps = missing(doc, required)
    if gaps:
        raise CalFileError(f'{purpose} refused: fixture geometry {doc.get("id")!r} has null values for '
                           f'{", ".join(gaps)} (measure them and fill in the geometry file)')
    if doc['status'] != 'MEASURED':
        raise CalFileError(f'{purpose} refused: fixture geometry {doc.get("id")!r} has status {doc["status"]}; '
                           'set status MEASURED once the values are measured')
