"""Small, versioned firmware-to-host protocol.

orbital-daq/1: newline-delimited compact JSON (no integrity check), kept for the probe firmware.
orbital-daq/2: compact JSON, then '*', then 8 lowercase hex digits of CRC-32 (zlib polynomial)
over the JSON bytes, then newline. See docs/USB_PROTOCOL.md.
Logger firmware 0.4.0 and later also answer a short allowlist of PC commands (orbital-cmd/1, and /2 since
0.4.1; team rule 2026-11-22: commands from a short allowlist only, see docs/USB_PROTOCOL.md);
its hello advertises them in "commands". The requests and replies live in tools/daqlink/proto.py; this
module only reads the hello and health fields. The live view itself never sends anything.
"""
import copy
import json
import math
import re
import zlib
from portable_daq import projects

PROTOCOL='orbital-daq/1'
PROTOCOL_V1=PROTOCOL
PROTOCOL_V2='orbital-daq/2'
PROTOCOLS={PROTOCOL_V1,PROTOCOL_V2}
IDENTIFIER=re.compile(r'[A-Za-z][A-Za-z0-9_.-]{0,63}\Z')
BOOT_ID_V2=re.compile(r'[0-9a-f]{32}\Z')
SESSION_V2=re.compile(r'S[0-9]{5}\Z')
CRC_SUFFIX=re.compile(rb'\*([0-9A-Fa-f]{8})\Z')
COLORS=['#71dfd0','#6eb6ff','#ffba6b','#a9a1ff']
U64=2**64
CHANNEL_PROVENANCE={'REAL','SYNTHETIC','ABSENT'}
# Event codes mirror firmware/orbital_daq_logger/log_format.h (EventCode). Read-only copy.
EVENT_CODES={1:'BOOT',2:'MARK',3:'STOP',4:'HALL_EDGE',5:'SYNC_LED',6:'SD_ERROR',7:'CLOSE',
             8:'MOTOR_STATE',9:'MOTOR_POS',10:'MOTOR_RATE',11:'MOTOR_CMD',12:'MOTOR_PARAM'}   # 8 to 12: motor builds
EVENT_NAMES={name:code for code,name in EVENT_CODES.items()}
TIMELINE_EVENTS={'MARK','STOP','CLOSE','BOOT','SD_ERROR'}


class CrcError(ValueError):
    """A v2 line whose CRC suffix is malformed, missing or does not match."""


def text(value,label,limit=128):
    if not isinstance(value,str) or not value.strip() or len(value)>limit or any(ord(c)<32 for c in value):
        raise ValueError('Invalid '+label)
    return value


def crc32_hex(payload):
    return format(zlib.crc32(payload)&0xffffffff,'08x')


def encode_v2(packet):
    """Encode one orbital-daq/2 line (bytes, including the newline). Used by fixtures and docs."""
    payload=json.dumps(packet,separators=(',',':'),allow_nan=False).encode('utf-8')
    return payload+b'*'+crc32_hex(payload).encode('ascii')+b'\n'


def split_crc(line):
    """Split one received line (bytes, no newline) into (payload_bytes, has_crc).

    A CRC suffix is recognised only after a closing brace. A recognised suffix must be lowercase
    and must match, otherwise CrcError. Lines without a suffix return has_crc False; the caller
    decides whether the active protocol allows that.
    """
    match=CRC_SUFFIX.search(line)
    if not match or not line[:match.start()].endswith(b'}'):
        return line,False
    payload,digits=line[:match.start()],match.group(1)
    if digits!=digits.lower():
        raise CrcError('CRC suffix must be lowercase hex')
    if crc32_hex(payload).encode('ascii')!=digits:
        raise CrcError('CRC-32 mismatch; line rejected')
    return payload,True


def _number(value,label,low=None,high=None,integer=False):
    if integer:
        if type(value) is not int:raise ValueError(label+' must be an integer')
    elif type(value) not in (int,float) or not math.isfinite(value):
        raise ValueError(label+' must be a finite number')
    if (low is not None and value<low) or (high is not None and value>high):
        raise ValueError(label+' is out of range')
    return value


def _flag(value,label):
    if type(value) is not bool:raise ValueError(label+' must be true or false')
    return value


def _base(project):
    base=copy.deepcopy(projects()[project])
    expected={c['id']:c for c in base['channels']+base.get('device_channels',[])}
    return base,expected


def _plots(base,seen,normalized):
    plots=[];assigned=set()
    for plot in base['plots']+base.get('device_plots',[]):
        ids=[name for name in plot['channels'] if name in seen]
        if ids and (plot['x']=='time' or plot['x'] in seen):
            plots.append({**plot,'channels':ids});assigned.update(ids)
    for channel in normalized:
        if channel['id'] not in assigned and len(plots)<8:
            plots.append({'name':channel['name'],'x':'time','channels':[channel['id']]})
    return plots


def manifest(packet,project):
    """Validate a hello of either protocol version and return the host definition."""
    if isinstance(packet,dict) and packet.get('protocol')==PROTOCOL_V2:
        return manifest_v2(packet,project)
    if not isinstance(packet,dict) or packet.get('type')!='hello' or packet.get('protocol')!=PROTOCOL:
        raise ValueError('Expected a passive hello manifest with protocol '+PROTOCOL+' or '+PROTOCOL_V2)
    for key in ['device_id','boot_id','firmware']:text(packet.get(key),key)
    provenance=packet.get('provenance')
    if provenance not in {'LIVE','SYNTHETIC'}:raise ValueError('Firmware must declare LIVE or SYNTHETIC provenance')
    channels=packet.get('channels')
    if not isinstance(channels,list) or not 1<=len(channels)<=64:raise ValueError('Manifest requires 1 to 64 channels')
    base,expected=_base(project)
    normalized=[];seen=set()
    for index,channel in enumerate(channels):
        if not isinstance(channel,dict):raise ValueError('Invalid channel descriptor')
        identifier=channel.get('id')
        if not isinstance(identifier,str) or not IDENTIFIER.fullmatch(identifier) or identifier in seen:
            raise ValueError('Duplicate or invalid channel id')
        seen.add(identifier)
        unit=text(channel.get('unit'),'unit',24)
        if identifier in expected and unit!=expected[identifier]['unit']:
            raise ValueError('Unit mismatch for '+identifier+'; use a raw channel name rather than claiming calibrated units')
        rate=channel.get('rate_hz')
        if type(rate) not in (int,float) or not math.isfinite(rate) or not .1<=rate<=10000:
            raise ValueError('Invalid declared channel rate')
        normalized.append({'id':identifier,'name':text(channel.get('name',identifier),'channel name',80),
            'unit':unit,'rate_hz':rate,'color':COLORS[index%len(COLORS)],'kind':'firmware reported',
            'provenance':'SYNTHETIC' if provenance=='SYNTHETIC' else 'REAL',
            'calibration_id':text(channel.get('calibration_id','UNVERIFIED'),'calibration id',128)})
    base.update({'channels':normalized,'plots':_plots(base,seen,normalized),'sample_rate_hz':max(c['rate_hz'] for c in normalized),
                 'notes':'Serial stream; units, rates and calibration are firmware-declared, not independently verified. Missing samples are not filled.'})
    base.pop('device_channels',None);base.pop('device_plots',None)
    return {'device_id':packet['device_id'],'boot_id':packet['boot_id'],'firmware':packet['firmware'],
            'protocol':PROTOCOL,'provenance':provenance,'config':base,'device_status':{},
            'identity_evidence':'firmware-declared; physical wiring and calibration not verified'}


def manifest_v2(packet,project):
    if not isinstance(packet,dict) or packet.get('type')!='hello' or packet.get('protocol')!=PROTOCOL_V2:
        raise ValueError('Expected an orbital-daq/2 hello')
    for key in ['device_id','firmware']:text(packet.get(key),key)
    boot_id=packet.get('boot_id')
    if not isinstance(boot_id,str) or not BOOT_ID_V2.fullmatch(boot_id):
        raise ValueError('orbital-daq/2 boot_id must be 32 lowercase hex digits')
    session=packet.get('session')
    if not isinstance(session,str) or not SESSION_V2.fullmatch(session):raise ValueError('session must look like S00001')
    log_format=_number(packet.get('log_format'),'log_format',1,65535,integer=True)
    sd_ok=_flag(packet.get('sd_ok'),'sd_ok');golden_ok=_flag(packet.get('golden_ok'),'golden_ok')
    provenance=packet.get('provenance')
    if provenance not in {'LIVE','SYNTHETIC'}:raise ValueError('Firmware must declare LIVE or SYNTHETIC provenance')
    channels=packet.get('channels')
    if not isinstance(channels,list) or not 1<=len(channels)<=64:raise ValueError('Manifest requires 1 to 64 channels')
    base,expected=_base(project)
    normalized=[];seen=set()
    for index,channel in enumerate(channels):
        if not isinstance(channel,dict):raise ValueError('Invalid channel descriptor')
        identifier=channel.get('id')
        if not isinstance(identifier,str) or not IDENTIFIER.fullmatch(identifier) or identifier in seen:
            raise ValueError('Duplicate or invalid channel id')
        seen.add(identifier)
        unit=text(channel.get('unit'),'unit',24)
        if identifier in expected and unit!=expected[identifier]['unit']:
            raise ValueError('Unit mismatch for '+identifier+'; orbital-daq/2 sends raw units only')
        rate=_number(channel.get('rate_hz'),'rate_hz for '+identifier,.1,10000)
        source_rate=_number(channel.get('source_rate_hz'),'source_rate_hz for '+identifier,0,100000)
        channel_provenance=channel.get('provenance')
        if channel_provenance not in CHANNEL_PROVENANCE:raise ValueError('Channel provenance must be REAL, SYNTHETIC or ABSENT')
        if provenance=='SYNTHETIC' and channel_provenance=='REAL':
            raise ValueError('A SYNTHETIC device cannot declare a REAL channel')
        scale=channel.get('scale');scaled_unit=channel.get('scaled_unit')
        if scale is None:
            if scaled_unit is not None:raise ValueError('scaled_unit requires a scale for '+identifier)
        else:
            _number(scale,'scale for '+identifier)
            text(scaled_unit,'scaled_unit for '+identifier,24)
        calibration=text(channel.get('calibration_id'),'calibration id',128)
        reference=expected.get(identifier,{})
        normalized.append({'id':identifier,'name':text(channel.get('name',identifier),'channel name',80),
            'unit':unit,'rate_hz':rate,'source_rate_hz':source_rate,'provenance':channel_provenance,
            'calibration_id':calibration,'scale':scale,'scaled_unit':scaled_unit,
            'color':reference.get('color',COLORS[index%len(COLORS)]),
            'kind':'raw '+unit+(' (synthetic)' if channel_provenance=='SYNTHETIC' else ''),
            'requires_calibration':calibration=='UNCALIBRATED' or reference.get('requires_calibration',False)})
    live=[c for c in normalized if c['provenance']!='ABSENT']
    run_provenance='SYNTHETIC' if provenance=='SYNTHETIC' or any(c['provenance']=='SYNTHETIC' for c in live) else 'LIVE'
    present=seen-{c['id'] for c in normalized if c['provenance']=='ABSENT'}
    base.update({'channels':normalized,'plots':_plots(base,present,live),
                 'sample_rate_hz':max([c['rate_hz'] for c in live] or [max(c['rate_hz'] for c in normalized)]),
                 'notes':'orbital-daq/2 stream of raw counts. Scaled values use firmware-declared nominal scales and are '
                         'not calibrated. Calibration is applied on the host at analysis time. The Teensy microSD log is the '
                         'primary record; missing samples are not filled.'})
    base.pop('device_channels',None);base.pop('device_plots',None);base.pop('device_config',None)
    return {'device_id':packet['device_id'],'boot_id':boot_id,'firmware':packet['firmware'],
            'protocol':PROTOCOL_V2,'provenance':run_provenance,'declared_provenance':provenance,'config':base,
            'log_format':log_format,'sensor_config':sensor_config(packet),
            'commands':_commands(packet),'imu_freq_fine':imu_freq_fine(packet),
            'device_status':{'session':session,'sd_ok':sd_ok,'golden_ok':golden_ok},
            'identity_evidence':'firmware-declared; physical wiring and calibration not verified'}


def _commands(packet):
    """The hello's "commands" block (logger firmware 0.4.0), checked by tools/daqlink/proto.py, or None."""
    from tools.daqlink.proto import commands_from_hello
    return commands_from_hello(packet)


def imu_freq_fine(packet):
    """The hello's "imu_freq_fine" (firmware 0.4.0): each ISM330DHCX's INTERNAL_FREQ_FINE clock trim as read at
    boot (signed, 0.15 % per step), None when unknown. Returns None when the hello has no such field."""
    block=packet.get('imu_freq_fine')
    if block is None:return None
    if not isinstance(block,dict) or set(block)!={'frame_imu','drill_imu'}:
        raise ValueError('imu_freq_fine must list frame_imu and drill_imu')
    out={}
    for role in ('frame_imu','drill_imu'):
        value=block[role]
        if value is not None:_number(value,'imu_freq_fine.'+role,-128,127,integer=True)
        out[role]=value
    return out


SENSOR_ROLES=('frame_imu','drill_imu','axial_adc','torque_adc','power')
SENSOR_BUSES={'wire0','wire1','wire2','spi','none'}
SENSOR_STATUSES={'FOUND','ABSENT','WRONG_ID','CONFIG_MISMATCH','SETUP_FAILED','DISABLED','SYNTHETIC','NOT_PROBED'}
HEX_BYTE=re.compile(r'0x[0-9A-F]{2}\Z');HEX_WORD=re.compile(r'0x[0-9A-F]{8}\Z')
HEX_ADDRESS=re.compile(r'0x[0-9A-F]{2}\Z')


def _address(value,label):
    if value is None:return None
    if not isinstance(value,str) or not HEX_ADDRESS.fullmatch(value):raise ValueError(label+' must be null or text like "0x6A"')
    return value


def sensor_config(packet):
    """The optional sensor-configuration fields of an orbital-daq/2 hello (logger firmware 0.3.0,
    docs/USB_PROTOCOL.md "Sensor configuration"): config, bus_map and detected. Returns None when the
    hello has none of them (older firmware). Shapes are checked; texts are kept as the firmware sent them."""
    if not any(key in packet for key in ('config','bus_map','detected')):return None
    config=packet.get('config')
    if not isinstance(config,dict):raise ValueError('config must be an object')
    source=config.get('source')
    if source not in {'file','default'}:raise ValueError('config.source must be file or default')
    reason=config.get('reason')
    if source=='default':text(reason,'config.reason',200)
    elif reason is not None:raise ValueError('config.reason is only sent with the built-in defaults')
    problems=config.get('problems')
    if not isinstance(problems,list) or len(problems)>16:raise ValueError('config.problems must be a list')
    problems=[text(item,'config problem',200) for item in problems]
    count=_number(config.get('problem_count'),'config.problem_count',len(problems),255,integer=True)
    load=config.get('bus_load_pct')
    if not isinstance(load,list) or len(load)!=3:raise ValueError('config.bus_load_pct must list wire0, wire1, wire2')
    load=[_number(value,'config.bus_load_pct',0,1000) for value in load]
    selftest=config.get('selftest')
    if not isinstance(selftest,dict):raise ValueError('config.selftest must be an object')
    checks=_number(selftest.get('checks'),'config.selftest.checks',0,65535,integer=True)
    failed=_number(selftest.get('failed'),'config.selftest.failed',0,checks,integer=True)
    total=_number(config.get('detected_total'),'config.detected_total',0,65535,integer=True)
    # config.card (firmware 0.3.1): SdFat start attempts at boot and the SdFat error of the last failed one.
    card=config.get('card')
    if card is not None:
        if not isinstance(card,dict):raise ValueError('config.card must be an object')
        attempts=_number(card.get('attempts'),'config.card.attempts',0,255,integer=True)
        code,data=card.get('sd_error'),card.get('sd_error_data')
        if not isinstance(code,str) or not HEX_BYTE.fullmatch(code):raise ValueError('config.card.sd_error must be text like "0x17"')
        if not isinstance(data,str) or not HEX_WORD.fullmatch(data):raise ValueError('config.card.sd_error_data must be text like "0x00000000"')
        card={'attempts':attempts,'sd_error':code,'sd_error_data':data}
    bus_map=packet.get('bus_map')
    if not isinstance(bus_map,dict) or set(bus_map)!=set(SENSOR_ROLES):raise ValueError('bus_map must list every sensor role')
    roles={}
    for role in SENSOR_ROLES:
        entry=bus_map[role]
        if not isinstance(entry,dict) or entry.get('bus') not in SENSOR_BUSES:raise ValueError('bus_map.'+role+' bus is invalid')
        if entry.get('status') not in SENSOR_STATUSES:raise ValueError('bus_map.'+role+' status is invalid')
        roles[role]={'bus':entry['bus'],'address':_address(entry.get('address'),'bus_map.'+role+'.address'),
                     'rate_hz':_number(entry.get('rate_hz'),'bus_map.'+role+'.rate_hz',0,100000,integer=True),
                     'status':entry['status'],'note':text(entry.get('note'),'bus_map.'+role+'.note',200)}
    detected=packet.get('detected')
    if not isinstance(detected,list) or len(detected)>32:raise ValueError('detected must be a list')
    found=[]
    for entry in detected:
        if not isinstance(entry,dict) or entry.get('bus') not in {'wire0','wire1','wire2'}:raise ValueError('detected bus is invalid')
        found.append({'bus':entry['bus'],'address':_address(entry.get('address'),'detected address'),
                      'part':text(entry.get('part'),'detected part',80)})
    return {'source':source,'reason':reason,'problems':problems,'problem_count':count,'bus_load_pct':load,
            'selftest':{'checks':checks,'failed':failed},'detected_total':total,'card':card,'bus_map':roles,
            'detected':found}


def same_identity(a,b):
    """True when two definitions describe the same boot and schema (volatile status ignored)."""
    if a is None or b is None:return False
    strip=lambda d:{k:v for k,v in d.items() if k!='device_status'}
    return strip(a)==strip(b)


def sample(packet,definition):
    if not isinstance(packet,dict) or packet.get('type')!='sample':raise ValueError('Expected a sample packet')
    if packet.get('boot_id')!=definition['boot_id']:raise ValueError('Boot identity changed; new hello required')
    v2=definition.get('protocol')==PROTOCOL_V2
    limit=U64 if v2 else 2**63
    sequence=packet.get('sequence');timestamp=packet.get('timestamp_us');values=packet.get('values')
    if type(sequence) is not int or not 0<=sequence<limit or type(timestamp) is not int or not 0<=timestamp<limit:
        raise ValueError('Sequence and timestamp_us must be nonnegative integers')
    allowed={c['id'] for c in definition['config']['channels'] if c.get('provenance')!='ABSENT'}
    if not isinstance(values,dict) or (not values and not v2) or any(key not in allowed for key in values):
        raise ValueError('Unknown or ABSENT channels, or empty values')
    if any(type(value) not in (int,float) or not math.isfinite(value) for value in values.values()):
        raise ValueError('Nonfinite or nonnumeric sample')
    return sequence,timestamp,values


def health_v2(packet,definition):
    if packet.get('boot_id')!=definition['boot_id']:raise ValueError('Boot identity changed; new hello required')
    result={'timestamp_us':_number(packet.get('timestamp_us'),'timestamp_us',0,U64-1,integer=True)}
    for key in ['ring_high_water','drops','sd_max_write_us','usb_dropped_lines','block_seq']:
        result[key]=_number(packet.get(key),key,0,U64-1,integer=True)
    # Firmware sends segment -1 while no SD segment is open (card missing or failed): keep the line.
    result['segment']=_number(packet.get('segment'),'segment',-1,U64-1,integer=True)
    if 'sd_errors' in packet:result['sd_errors']=_number(packet.get('sd_errors'),'sd_errors',0,U64-1,integer=True)
    errors=packet.get('i2c_errors')
    if not isinstance(errors,list) or len(errors)!=3:raise ValueError('i2c_errors must list three bus counters')
    result['i2c_errors']=[_number(value,'i2c_errors',0,U64-1,integer=True) for value in errors]
    result['sd_ok']=_flag(packet.get('sd_ok'),'sd_ok')
    # Status-polling counters (logger firmware 0.2.0 and later), one per polled sensor in the order
    # frame_imu, drill_imu, axial_adc, torque_adc. Optional so older firmware keeps working.
    for key in ['polls_empty','samples_missed']:
        if key in packet:
            values=packet.get(key)
            if not isinstance(values,list) or len(values)!=4:raise ValueError(key+' must list four sensor counters')
            result[key]=[_number(value,key,0,U64-1,integer=True) for value in values]
    # PC command channel counters (logger firmware 0.4.0). Optional so older firmware keeps working.
    for key in ['cmd_ok','cmd_rejected','cmd_bytes','cmd_pauses','cmd_aborted']:
        if key in packet:result[key]=_number(packet.get(key),key,0,U64-1,integer=True)
    return result


def event_v2(packet,definition):
    if packet.get('boot_id')!=definition['boot_id']:raise ValueError('Boot identity changed; new hello required')
    timestamp=_number(packet.get('timestamp_us'),'timestamp_us',0,U64-1,integer=True)
    code=packet.get('code')
    if isinstance(code,str) and code in EVENT_NAMES:code=EVENT_NAMES[code]
    code=_number(code,'event code',0,255,integer=True)
    arg=_number(packet.get('arg'),'event arg',0,U64-1,integer=True)
    return {'timestamp_us':timestamp,'code':code,'name':EVENT_CODES.get(code,'UNKNOWN_'+str(code)),'arg':arg}
