import codecs
import hashlib
import json
import math
import re
import unittest
import zlib
from pathlib import Path
from daq_protocol import manifest,sample

ROOT=Path(__file__).resolve().parents[1]
FW=ROOT/'firmware'/'orbital_daq_logger'

class FirmwareContractTests(unittest.TestCase):
    def test_compiled_probe_literal_formats_match_the_passive_host_contract(self):
        text=(ROOT/'firmware/teensy_usb_link_probe/protocol_manifest.h').read_text(encoding='utf-8')
        literals=dict(re.findall(r'constexpr char (\w+)\[\] = R"json\((.*?)\)json";',text,re.S))
        boot='0123456789abcdef0123456789abcdef'
        definition=manifest(json.loads(literals['kManifestPrefix']+boot+literals['kManifestSuffix']),'microgravity')
        self.assertEqual(definition['provenance'],'LIVE')
        self.assertEqual({c['id'] for c in definition['config']['channels']},{'board_uptime_ms','loop_interval_us'})
        fmt=literals['kSampleFormat'].replace('%llu','%d').replace('%lu','%d')
        packet=json.loads(fmt%(boot,1,1000000,1000,50000))
        seq,timestamp,values=sample(packet,definition)
        self.assertEqual((seq,timestamp),(1,1000000))
        self.assertEqual(values['board_uptime_ms'],1000)
        self.assertNotIn('axial_force',values)


# ---------------------------------------------------------------------------
# W2 logger firmware (firmware/orbital_daq_logger): static contract checks on the sources.
# There is no PC C++ compiler here, so these parse the firmware text and compare it with the
# brief, docs/LOG_FORMAT.md (through tools/daqlog/codec.py) and the orbital-daq/2 framing.

BOOT='0123456789abcdef0123456789abcdef'
CHANNEL_IDS=['frame_ax','frame_ay','frame_az','frame_gx','frame_gy','frame_gz',
             'drill_ax','drill_ay','drill_az','drill_gx','drill_gy','drill_gz',
             'axial_counts','torque_counts','power_reg20','power_reg21','rpm_period_ticks']
HELLO_KEYS=['type','protocol','device_id','boot_id','firmware','log_format','session','sd_ok','golden_ok',
            'provenance','channels','config','bus_map','detected',   # config, bus_map, detected: firmware 0.3.0
            'imu_freq_fine','commands']                             # firmware 0.4.0
CHANNEL_KEYS=['id','name','unit','rate_hz','source_rate_hz','provenance','calibration_id','scale','scaled_unit']
SAMPLE_KEYS=['type','boot_id','sequence','timestamp_us','values']
HEALTH_KEYS=['type','boot_id','timestamp_us','ring_high_water','drops','i2c_errors','sd_ok','sd_max_write_us',
             'usb_dropped_lines','block_seq','segment']
POLL_KEYS=['sd_errors','polls_empty','samples_missed']   # appended after HEALTH_KEYS (firmware 0.2.0)
CMD_KEYS=['cmd_ok','cmd_rejected','cmd_bytes','cmd_pauses','cmd_aborted']   # appended after POLL_KEYS (firmware 0.4.0)
EVENT_KEYS=['type','boot_id','timestamp_us','code','arg']
ALLOWED_OUTPUT_PINS={'pins::kSyncLed','pins::kStatusLed','pins::kDrillCs'}
FREQMEASUREMULTI_PINS_T41={0,1,2,3,4,5,6,7,8,9,22,23,24,25,28,29,33,36,37,42,43,44,45,46,47,51,54}
SDIO_PINS={42,43,44,45,46,47}


def fw_sources():
    return {p.name:p.read_text(encoding='utf-8') for p in sorted(FW.iterdir())
            if p.suffix in {'.h','.cpp','.ino'}}


def code_only(text):
    """Firmware text without // and /* */ comments (string literals here never contain //)."""
    return re.sub(r'//[^\n]*','',re.sub(r'/\*.*?\*/','',text,flags=re.S))


def raw_literals(text):
    # one raw literal, or several adjacent ones (the compiler joins them)
    found={name:''.join(re.findall(r'R"json\((.*?)\)json"',body,re.S))
           for name,body in re.findall(r'constexpr char (\w+)\[\] =\s*((?:R"json\(.*?\)json"\s*)+);',text,re.S)}
    for name,value in re.findall(r'constexpr char (\w+)\[\] = "((?:[^"\\]|\\.)*)";',text):
        found[name]=codecs.decode(value,'unicode_escape')
    return found


def c_to_py(fmt):
    """Translate the printf conversions used by the firmware into Python %-formatting."""
    return re.sub(r'%(0?\d*)(?:ll|l)?([udxs])',
                  lambda m:'%'+m.group(1)+('d' if m.group(2) in 'ud' else m.group(2)),fmt)


def c_string(text,name):
    m=re.search(r'\b'+name+r'\s*=\s*"([^"]*)"',text)
    if not m:raise AssertionError(name+' literal not found')
    return m.group(1)


def channels():
    text=(FW/'usb_protocol.h').read_text(encoding='utf-8')
    rows=re.findall(r'\{"(\w+)", "([^"]+)", "(\w+)", (k\w+), (\d+), (true|false), "([^"]+)", "((?:\\.|[^"\\])*)"\}',text)
    return [{'id':r[0],'name':r[1],'unit':r[2],'field':r[3],'device':int(r[4]),'unsigned':r[5]=='true',
             'scale':r[6],'scaled_unit':codecs.decode(r[7],'unicode_escape')} for r in rows]


def frame(payload):
    lit=raw_literals((FW/'usb_protocol.h').read_text(encoding='utf-8'))
    body=payload.encode('utf-8')
    return body+(c_to_py(lit['kCrcSuffixFormat'])%(zlib.crc32(body)&0xffffffff)).encode('ascii')


def parse_framed(line):
    m=re.fullmatch(rb'(\{.*\})\*([0-9a-f]{8})\n',line,re.S)
    if not m:raise AssertionError('not an orbital-daq/2 line: '+repr(line[:80]))
    if format(zlib.crc32(m.group(1))&0xffffffff,'08x').encode()!=m.group(2):raise AssertionError('CRC mismatch')
    return json.loads(m.group(1),object_pairs_hook=lambda pairs:pairs)


def body_of(text,signature):
    start=text.index(signature)
    i=text.index('{',start)
    depth=0
    for k in range(i,len(text)):
        depth+={'{':1,'}':-1}.get(text[k],0)
        if depth==0:return text[i:k+1]
    raise AssertionError('unbalanced braces after '+signature)


def log_format_constants():
    text=(FW/'log_format.h').read_text(encoding='utf-8')
    consts={}
    for name,value in re.findall(r'\b(k\w+) = (0x[0-9A-Fa-f]+|\d+)',text):
        consts[name]=int(value,0)
    return text,consts


def json_key_order_violations(body,source_keys):
    """Walk JsonWriter calls in order and report objects whose literal keys are not sorted."""
    token=re.compile(r'j\.(beginObject|endObject|beginArray|endArray)\(\)'
                     r'|j\.(?:key|kv|kvRaw|kvU|kvI|kvB|kvNull|kvHex)\("([^"]+)"'
                     r'|write(?:Imu|Adc)Source\(j, drv::(k\w+)|(writePowerSource)\(j\)')
    stack=[[]]
    bad=[]
    for m in token.finditer(body):
        op,key,dev,power=m.groups()
        if op in ('beginObject','beginArray'):
            stack.append([] if op=='beginObject' else None)
        elif op in ('endObject','endArray'):
            keys=stack.pop()
            if keys is not None and keys!=sorted(keys):bad.append(keys)
        else:
            name=key or source_keys.get(dev) or ('power' if power else None)
            if stack[-1] is not None and name:stack[-1].append(name)
    while stack:
        keys=stack.pop()
        if keys and keys!=sorted(keys):bad.append(keys)
    return bad


class LoggerFirmwareContractTests(unittest.TestCase):
    def test_log_format_header_is_the_single_shared_definition(self):
        sources=fw_sources()
        self.assertEqual([p.name for p in ROOT.joinpath('firmware').rglob('log_format.h')],['log_format.h'])
        for name,text in sources.items():
            for inc in re.findall(r'#include\s+"([^"]+)"',text):
                self.assertTrue((FW/inc).is_file(),f'{name} includes {inc}, which is not in the sketch folder')
            if name!='log_format.h':
                self.assertNotRegex(text,r'namespace\s+odl\b',name+' must not redefine the odl namespace')
                self.assertNotRegex(text,r'\bkType\w+\s*=\s*0x',name+' must not define record type codes')
        for name in ['packer.cpp','packer.h','ring.cpp','sources.h','sd_writer.cpp','inputs.cpp','drivers.cpp']:
            self.assertIn('#include "log_format.h"',sources[name]+''.join(
                sources[h] for h in re.findall(r'#include\s+"([^"]+)"',sources[name]) if h in sources),name)

    def test_record_type_and_event_codes_used_exist_in_log_format(self):
        _,consts=log_format_constants()
        from tools.daqlog import codec
        self.assertEqual([consts[k] for k in ['kTypeFrameImu','kTypeDrillImu','kTypeAxialAdc','kTypeTorqueAdc',
                          'kTypePower','kTypeRpm','kTypeEvent','kTypeHealth','kTypeDrop']],
                         [codec.TYPE_FRAME_IMU,codec.TYPE_DRILL_IMU,codec.TYPE_AXIAL_ADC,codec.TYPE_TORQUE_ADC,
                          codec.TYPE_POWER,codec.TYPE_RPM,codec.TYPE_EVENT,codec.TYPE_HEALTH,codec.TYPE_DROP])
        used=set()
        for name,text in fw_sources().items():
            if name=='log_format.h':continue
            used|=set(re.findall(r'odl::(k(?:Type|Event|Flag|AdcStatus)\w+)',text))
        self.assertTrue(used)
        self.assertEqual(sorted(u for u in used if u not in consts),[],'firmware uses names missing from log_format.h')
        for code in ['kEventBoot','kEventMark','kEventStop','kEventHallEdge','kEventSyncLed','kEventSdError',
                     'kEventClose']:
            self.assertIn(code,used,code+' is never emitted')
        for rtype in ['kTypeFrameImu','kTypeDrillImu','kTypeAxialAdc','kTypeTorqueAdc','kTypePower','kTypeRpm',
                      'kTypeEvent','kTypeHealth','kTypeDrop']:
            self.assertIn(rtype,used,rtype+' is never produced')

    def test_golden_self_test_inputs_match_the_reference_codec(self):
        from tools.daqlog import codec
        _,consts=log_format_constants()
        body=body_of((FW/'packer.cpp').read_text(encoding='utf-8'),'GoldenResult goldenSelfTest()')
        rows=re.findall(r'odl::\w+Payload v = \{([^}]*)\};\s*p\.add\(odl::(kType\w+), (\d+), b ([+-]) (\d+),',body)
        self.assertEqual(len(rows),len(codec.GOLDEN_RECORDS))

        def value(token):
            total=0
            for part in token.split('|'):
                part=part.strip().replace('odl::','')
                total|=consts[part] if part in consts else int(re.sub(r'U?L$','',part),0)
            return total

        for (fields,rtype,counter,sign,dt),ref in zip(rows,codec.GOLDEN_RECORDS):
            vals=tuple(value(t) for t in fields.split(','))
            got=(consts[rtype],int(counter),int(dt)*(-1 if sign=='-' else 1),vals)
            self.assertEqual(got,(ref[0],ref[1],ref[2],tuple(ref[3])))
        self.assertIn('odl::kGoldenBlockSeq',body)
        self.assertIn('odl::kGoldenFlags',body)
        self.assertIn('odl::kGoldenBlock[i]',body)
        self.assertIn('odl::kGoldenCrc',body)
        self.assertIn('odl::kCrc32Check',body)
        self.assertIn('FastCRC32',(FW/'packer.cpp').read_text(encoding='utf-8'))

    def test_usb_literals_produce_valid_orbital_daq_2_lines(self):
        lit=raw_literals((FW/'usb_protocol.h').read_text(encoding='utf-8'))
        config=(FW/'config.h').read_text(encoding='utf-8')
        device=c_string(config,'kDeviceId');name=c_string(config,'kFirmwareName');version=c_string(config,'kFirmwareVersion')
        self.assertEqual(device,'TEENSY41-ORBITAL-LOGGER')
        self.assertEqual(lit['kProtocol'],'orbital-daq/2')
        self.assertEqual(lit['kCrcSuffixFormat'],'*%08lx\n')
        chans=channels()
        parts=[c_to_py(lit['kChannelFormat'])%(c['id'],c['name'],c['unit'],50,416,'REAL',c['scale'],c['scaled_unit'])
               for c in chans]
        bus_map=','.join(c_to_py(lit['kBusMapEntryFormat'])%(role,'wire0','null',416,'ABSENT')+'"why"'
                         +lit['kBusMapEntryTail'] for role in ('frame_imu','drill_imu','axial_adc','torque_adc','power'))
        detected=c_to_py(lit['kDetectedEntryFormat'])%('wire0','"0x6A"','ISM330DHCX')
        config=(c_to_py(lit['kConfigHeadFormat'])%'default'+c_to_py(lit['kConfigReasonFormat'])%'no file'
                +lit['kConfigProblemsHead']+'"line 2: x"'+c_to_py(lit['kConfigTailFormat'])%(1,27,6,64,1,12,5,65,0,1,2,0x17,0x1F)
                +lit['kBusMapHead']+bus_map+lit['kDetectedHead']+detected)
        hello=(c_to_py(lit['kHelloHeadFormat'])%(device,BOOT,name,version,1,42,'true','true','LIVE')
               +lit['kChannelSeparator'].join(parts)+lit['kChannelsEnd']+config+lit['kDetectedTail']
               +c_to_py(lit['kImuTrimFormat'])%('45','null')+c_to_py(lit['kCommandsFormat'])%('true',82,0)+lit['kHelloTail'])
        pairs=parse_framed(frame(hello))
        self.assertEqual([k for k,_ in pairs],HELLO_KEYS)
        packet=dict(pairs)
        self.assertEqual(packet['protocol'],'orbital-daq/2')
        self.assertEqual(packet['firmware'],f'{name}/{version}')
        self.assertRegex(packet['firmware'],r'^orbital-daq-logger/')
        self.assertEqual((packet['boot_id'],packet['session'],packet['log_format']),(BOOT,'S00042',1))
        self.assertIs(packet['sd_ok'],True)
        cfg=dict(packet['config'])
        self.assertEqual([k for k,_ in packet['config']],['source','reason','problems','problem_count','bus_load_pct',
                                                          'selftest','detected_total','card'])
        self.assertEqual(dict(cfg['card']),{'attempts':2,'sd_error':'0x17','sd_error_data':'0x0000001F'})
        self.assertEqual((cfg['bus_load_pct'],cfg['problems']),([27.6,64.1,12.5],['line 2: x']))
        self.assertEqual([k for k,_ in dict(packet['bus_map'])['power']],['bus','address','rate_hz','status','note'])
        self.assertEqual(dict(packet['detected'][0]),{'bus':'wire0','address':'0x6A','part':'ISM330DHCX'})
        self.assertEqual(dict(packet['imu_freq_fine']),{'frame_imu':45,'drill_imu':None})
        self.assertEqual([k for k,_ in packet['commands']],['protocol','enabled','selftest'])
        self.assertEqual(dict(packet['commands'])['protocol'],'orbital-cmd/2')   # firmware 0.4.1
        for channel in packet['channels']:
            self.assertEqual([k for k,_ in channel],CHANNEL_KEYS)
            c=dict(channel)
            self.assertEqual((c['rate_hz'],c['calibration_id']),(50,'UNCALIBRATED'))
            self.assertEqual(c['scale'] is None,c['scaled_unit'] is None)

        values=','.join((c_to_py(lit['kSampleUnsignedFormat'] if c['unsigned'] else lit['kSampleSignedFormat'])
                         %(c['id'],7 if c['unsigned'] else -7)) for c in chans)
        line=c_to_py(lit['kSampleHeadFormat'])%(BOOT,18446744073709551615,123456789012)+values+lit['kSampleTail']
        pairs=parse_framed(frame(line))
        self.assertEqual([k for k,_ in pairs],SAMPLE_KEYS)
        sample_packet=dict(pairs)
        self.assertEqual(sample_packet['sequence'],2**64-1)
        self.assertEqual([k for k,_ in sample_packet['values']],CHANNEL_IDS)

        health=c_to_py(lit['kHealthFormat'])%(BOOT,5,1024,0,0,1,2,'true',9000,3,1234,0,0,11,12,13,14,1,0,2,0,
                                              7,2,123456789,1,0)
        pairs=parse_framed(frame(health))
        keys=[k for k,_ in pairs]
        self.assertEqual(keys,HEALTH_KEYS+POLL_KEYS+CMD_KEYS)
        self.assertEqual([dict(pairs)[k] for k in CMD_KEYS],[7,2,123456789,1,0])
        self.assertEqual(dict(pairs)['i2c_errors'],[0,1,2])
        self.assertEqual((dict(pairs)['polls_empty'],dict(pairs)['samples_missed']),([11,12,13,14],[1,0,2,0]))
        event=c_to_py(lit['kEventFormat'])%(BOOT,99,2,1)
        pairs=parse_framed(frame(event))
        self.assertEqual([k for k,_ in pairs],EVENT_KEYS)
        self.assertEqual(dict(pairs)['type'],'event')

    def test_usb_link_frames_every_line_with_crc_and_never_blocks(self):
        text=(FW/'usb_link.cpp').read_text(encoding='utf-8')
        write=body_of(text,'int writeFramed(char *buf, int len, size_t cap)')
        self.assertRegex(write,r'pack::crc32\(reinterpret_cast<const uint8_t \*>\(buf\), static_cast<uint32_t>\(len\)\)')
        self.assertIn('usbproto::kCrcSuffixFormat',write)
        # room for the whole line is checked before anything is written
        self.assertLess(write.index('Serial.availableForWrite() < total'),write.index('Serial.write('))
        self.assertEqual(text.count('Serial.write('),1,'every USB write goes through writeFramed')
        for name,src in fw_sources().items():
            if name!='usb_link.cpp':self.assertNotIn('Serial.write(',code_only(src),name)
        # Firmware 0.4.1: a telemetry line that does not fit waits (bounded) instead of being dropped at once;
        # after its limit it is dropped and counted as before.
        send=body_of(text,'int sendLine(int len, uint64_t limit = kLineWaitUs)')
        self.assertIn('writeFramed(s_line, len, sizeof(s_line))',send)
        self.assertIn('s_waitLen = len;',send)
        waiting=body_of(text,'bool writeWaiting(uint64_t now)')
        self.assertLess(waiting.index('now - s_waitSince < s_waitLimit'),waiting.index('s_dropped++'))
        self.assertIn('constexpr uint64_t kLineWaitUs = 10000;',text)
        self.assertIn('constexpr uint64_t kHelloWaitUs = 250000;',text)
        self.assertIn('sendLine(len, kHelloWaitUs);',body_of(text,'void sendHello()'))
        service=body_of(text,'void service()')
        self.assertLess(service.index('if (!writeWaiting(now)) return;'),service.index('popUsbEvent'))
        reply=body_of(text,'bool sendReply(char *buf, int len, size_t cap)')
        self.assertIn('s_waitLen',reply)               # replies hold back while a telemetry line waits for room
        self.assertNotIn('s_dropped',reply)            # a reply is kept and retried, never counted as dropped
        for name,src in fw_sources().items():
            self.assertNotRegex(code_only(src),r'while\s*\(\s*!\s*Serial\s*\)',name)

    def test_channel_ids_units_and_scales_match_the_brief(self):
        chans=channels()
        self.assertEqual([c['id'] for c in chans],CHANNEL_IDS)
        for c in chans:
            if c['id'].startswith(('frame_','drill_')):
                self.assertEqual(c['unit'],'counts')
                if c['id'][-2]=='a':
                    self.assertEqual((c['scale'],c['scaled_unit']),('0.000122' if c['id'].startswith('frame') else '0.000488','"g"'))
                else:
                    self.assertEqual((c['scale'],c['scaled_unit']),('0.0175','"dps"'))
            elif c['id'] in ('axial_counts','torque_counts'):
                self.assertEqual((c['unit'],c['scale'],c['scaled_unit']),('counts','null','null'))
            elif c['id'].startswith('power_'):
                self.assertEqual((c['unit'],c['scale'],c['scaled_unit'],c['unsigned']),('raw','null','null',True))
            else:
                self.assertEqual((c['unit'],c['scale'],c['scaled_unit'],c['unsigned']),('ticks','null','null',True))

    def test_no_motor_outputs_and_only_led_and_chip_select_outputs(self):
        sources=fw_sources()
        pins_h=sources['pins.h']
        self.assertNotRegex(pins_h,r'constexpr\s+uint8_t\s+k\w*(Step|Dir|Enable|Motor|Pwm)\w*\s*=')
        # The motor package (ORBITAL_MOTOR=1 build only) drives its own pins, from motor_impl.h and nowhere else;
        # tests/test_motor.py checks that it is compiled only in the motor build and its pins avoid these.
        motor_pins={'mcfg::kPinStep','mcfg::kPinDir','mcfg::kPinEna','mcfg::kPinDrillEn','mcfg::kPinDrillDir',
                    'mcfg::kPinDrillPwm'}
        for name,text in ((n,code_only(s)) for n,s in sources.items()):
            allowed=ALLOWED_OUTPUT_PINS|motor_pins if name=='motor_impl.h' else ALLOWED_OUTPUT_PINS
            for target in re.findall(r'pinMode\(\s*([\w:.]+)\s*,\s*OUTPUT\s*\)',text):
                self.assertIn(target,allowed,f'{name}: pinMode({target}, OUTPUT)')
            for target in re.findall(r'digitalWrite(?:Fast)?\(\s*([\w:.]+)\s*,',text):
                self.assertIn(target,allowed,f'{name}: digitalWrite({target})')
            self.assertNotRegex(text,r'\b(analogWrite|tone|AccelStepper)\s*\(',name)
            if name!='i2c_engine.cpp':
                self.assertNotIn('portModeRegister',text,name+': raw GPIO direction changes are only for I2C recovery')
        values=dict((k,int(v)) for k,v in re.findall(r'constexpr uint8_t (k\w+) = (\d+);',pins_h))
        self.assertNotEqual(values['kSyncLed'],13,'pin 13 is SPI SCK')
        self.assertIn(values['kRpm'],FREQMEASUREMULTI_PINS_T41)
        board=[values[k] for k in ['kDrillCs','kRpm','kHall','kMarkButton','kStopButton','kSyncLed','kStatusLed']]
        # No-solder build: no interrupt or data-ready pins exist any more (status polling instead).
        self.assertFalse(re.search(r'k\w*(Int1|Drdy)\b',pins_h),'data-ready pins came back into pins.h')
        for name,text in ((n,code_only(s)) for n,s in sources.items()):
            self.assertNotRegex(text,r'attachInterrupt\(\s*pins::k\w*(Int|Drdy)',name)
        buses=[values[k] for k in ['kWireSda','kWireScl','kWire1Sda','kWire1Scl','kWire2Sda','kWire2Scl',
                                   'kSpiMosi','kSpiMiso','kSpiSck']]
        self.assertEqual(len(set(board+buses)),len(board+buses),'pin collision')
        self.assertFalse(set(board+buses)&SDIO_PINS)

    def test_host_bytes_are_read_only_by_the_command_channel(self):
        """Firmware 0.4.0 (team rule 2026-11-22, allowlisted commands): host bytes are read in one place, cmd_link.cpp
        readInput(), a bounded number per loop pass; nothing else in the firmware looks at them."""
        for name,text in ((n,code_only(s)) for n,s in fw_sources().items()):
            if name=='cmd_link.cpp':continue
            self.assertNotRegex(text,r'Serial\w*\.(read|readBytes|readString|readStringUntil|peek|parseInt|parseFloat|find)\s*\(',name)
            self.assertNotRegex(text,r'Serial\w*\.available\s*\(',name)
            self.assertNotRegex(text,r'(usb_serial_read|usb_serial_available|serialEvent\w*)',name)
        link=code_only((FW/'cmd_link.cpp').read_text(encoding='utf-8'))
        read=body_of(link,'void readInput()')
        rest=link.replace(read,'')
        self.assertNotRegex(rest,r'Serial\w*\.(read|available|peek|readBytes)\s*\(')
        self.assertIn('for (uint32_t i = 0; i < kRxPerPass && Serial.available() > 0; ++i)',read)
        self.assertIn('const int c = Serial.read();',read)
        self.assertNotRegex(read,r'readBytes|readString|parseInt|while')
        self.assertIn('constexpr uint32_t kRxPerPass = 512;',link)

    def test_segment_header_json_keys_are_sorted_and_complete(self):
        text=(FW/'sd_writer.cpp').read_text(encoding='utf-8')
        source_keys={'kAxial':'axial_adc','kTorque':'torque_adc','kDrill':'drill_imu','kFrame':'frame_imu'}
        header=body_of(text,'uint32_t buildHeader(')
        self.assertEqual(json_key_order_violations(header,source_keys),[])
        for fn in ['void writeImuSource(','void writeAdcSource(','void writePowerSource(','void writeConfig(']:
            self.assertEqual(json_key_order_violations(body_of(text,fn),source_keys),[],fn)
        top=set(re.findall(r'j\.(?:key|kv|kvRaw|kvU|kvB|kvHex)\("(\w+)"',header))
        for key in ['format','format_version','provenance','firmware','session_id','session_number','segment_index',
                    'segment_seconds','first_block_seq','segment_open_us','clock_hz','ring_bytes','sources']:
            self.assertIn(key,top)
        drivers=(FW/'drivers.cpp').read_text(encoding='utf-8')
        for fn in ['Status initImu(','Status initNau(']:
            names=re.findall(r'addReadback\(d, "(\w+)"',body_of(drivers,fn))
            self.assertTrue(names)
            self.assertEqual(names,sorted(names),fn)
        for part in body_of(drivers,'void beginSynthetic(').split('for (')[1:]:
            names=re.findall(r'addReadback\(d, "(\w+)"',part)
            self.assertEqual(names,sorted(names))
        acs=re.search(r'kNames\[5\] = \{([^}]*)\}',drivers).group(1)
        acs_names=re.findall(r'"(\w+)"',acs)
        self.assertEqual(acs_names,sorted(acs_names))

    def test_logging_constants_match_the_format_and_decisions(self):
        from tools.daqlog import virtual_logger
        config=(FW/'config.h').read_text(encoding='utf-8')
        self.assertEqual(int(re.search(r'kRingBytes = (\d+);',config).group(1)),virtual_logger.RING_BYTES)
        self.assertIn('kSegmentPreallocBytes = 64ULL * 1024ULL * 1024ULL',config)
        self.assertIn('kSyncIntervalUs = 1000000',config)
        self.assertIn('kSegmentUs = 600ULL * 1000000ULL',config)
        ring=(FW/'ring.cpp').read_text(encoding='utf-8')
        self.assertIn('DMAMEM uint8_t s_buf[cfg::kRingBytes]',ring)
        writer=(FW/'sd_writer.cpp').read_text(encoding='utf-8')
        self.assertIn('SdioConfig(FIFO_SDIO)',writer)
        self.assertIn('preAllocate(cfg::kSegmentPreallocBytes)',writer)
        self.assertIn('odl::kFlagSegmentEnd | odl::kFlagFinal',writer)
        self.assertIn('"/ODL/S%05lu_%.8s"',writer)
        self.assertIn('"%s/SEG%04lu.odl"',writer)

    def test_bench_profile_mirrors_pins_h_and_stays_provisional(self):
        profile=json.loads((ROOT/'hardware'/'teensy41_bench_profile.json').read_text(encoding='utf-8'))
        values=dict((k,int(v)) for k,v in re.findall(r'constexpr uint8_t (k\w+) = (\d+);',
                                                     (FW/'pins.h').read_text(encoding='utf-8')))
        self.assertIs(profile['ready_for_wiring'],False)
        self.assertIn('PROVISIONAL',profile['status'])
        self.assertEqual(profile['motor_outputs'],[])
        mapping={'drill_imu_cs':'kDrillCs','rpm_pulse':'kRpm','hall':'kHall',
                 'mark_button':'kMarkButton','stop_button':'kStopButton','sync_led':'kSyncLed','status_led':'kStatusLed'}
        self.assertEqual(profile['pins'],{k:values[v] for k,v in mapping.items()})
        buses=profile['buses']
        self.assertEqual((buses['Wire']['sda'],buses['Wire']['scl']),(values['kWireSda'],values['kWireScl']))
        self.assertEqual((buses['Wire1']['sda'],buses['Wire1']['scl']),(values['kWire1Sda'],values['kWire1Scl']))
        self.assertEqual((buses['Wire2']['sda'],buses['Wire2']['scl']),(values['kWire2Sda'],values['kWire2Scl']))
        spi=profile['spi']['SPI0']
        self.assertEqual((spi['mosi'],spi['miso'],spi['sck'],spi['cs']),
                         (values['kSpiMosi'],values['kSpiMiso'],values['kSpiSck'],values['kDrillCs']))
        for sensor in profile['sensors']:
            self.assertIs(sensor['interface_verified'],False)
            self.assertIn(sensor['bus'],set(buses)|set(profile['spi'])|{'GPIO'})

    def test_compile_receipt_is_current_and_warning_free(self):
        receipt=json.loads((ROOT/'docs'/'firmware-logger-build.json').read_text(encoding='utf-8'))
        self.assertEqual(receipt['status'],'compiled')
        self.assertIs(receipt['board_flashed'],False)
        self.assertIs(receipt['upload_requested'],False)
        self.assertIs(receipt['loader_notification_hook_disabled'],True)
        self.assertIs(receipt['own_files_warning_free'],True)
        built={b['variant'] for b in receipt['builds'] if not b['wextra'] and b['returncode']==0 and b.get('artifacts')}
        self.assertEqual(built,{'default','synth','stall_synth','drill_spi','motor','motor_nolimits','motor_estop'})
        for b in receipt['builds']:
            self.assertEqual(b['warnings_own_files'],[],b['variant'])
        current={str(p.relative_to(ROOT)):hashlib.sha256(p.read_bytes()).hexdigest()
                 for p in sorted(FW.iterdir()) if p.is_file()}
        recorded={f['path'].replace('\\','/'):f['sha256'] for f in receipt['source_files']}  # written on Windows
        self.assertEqual(recorded,{Path(k).as_posix():v for k,v in current.items()},
                         'firmware changed since the last compile; rerun tools/compile_teensy_logger.py')


def config_env(**macros):
    """Evaluate the bool/uint8_t/uint32_t constants of config.h for one build (macros as -D values)."""
    env={'ORBITAL_SYNTH':0,'ORBITAL_STALL_TEST':0,'ORBITAL_DRILL_IMU_SPI':0}
    env.update(macros)
    for name,expr in re.findall(r'constexpr (?:bool|uint8_t|uint32_t) (k\w+) = ([^;]+);',
                                code_only((FW/'config.h').read_text(encoding='utf-8'))):
        e=re.sub(r'\b(\d+)UL?\b',r'\1',expr.strip().replace('||',' or ').replace('&&',' and '))
        m=re.fullmatch(r'(.+?)\?(.+?):(.+)',e)
        if m:e=f'(({m.group(2)}) if ({m.group(1)}) else ({m.group(3)}))'
        try:env[name]=eval(e,{},env)
        except (NameError,SyntaxError,TypeError):pass
    return env


BUS_NAME={'kBus0':'Wire','kBus1':'Wire1','kBus2':'Wire2'}
# The no-solder bus layout (team rule, 2026-11-22).
BUS_LAYOUT={'kFrame':'Wire','kDrill':'Wire1','kAxial':'Wire1','kTorque':'Wire2'}


def pollers():
    """drivers.cpp startSampling(): one setupPoller(dev, bus, addr, statusReg, readyMask, dataReg, dataLen, ticks,
    spi) loop for the two IMUs (kFrame..kDrill) and one for the two ADCs (kAxial..kTorque). Since firmware
    0.3.0 the bus, address and poll period come from the effective layout (DAQCONFIG.TXT or the defaults)."""
    body=body_of(code_only((FW/'drivers.cpp').read_text(encoding='utf-8')),'void startSampling()')
    rows=re.findall(r'for \(uint8_t dev = (k\w+); dev <= (k\w+); \+\+dev\) \{\s*const DeviceInfo &d = g_dev\[dev\];\s*'
                    r'setupPoller\(dev, d\.busCode, s_addr\[dev\], (k\w+), cfg::(k\w+), (k\w+), (\d+),\s*'
                    r'dcfg::pollTicks\(d\.rateHz\), ([^)]+?)\);',body)
    out={}
    for first,last,status,ready,data,n,spi in rows:
        for dev in {'kFrame':('kFrame','kDrill'),'kAxial':('kAxial','kTorque')}[first]:
            out[dev]={'status_reg':status,'ready':ready,'data_reg':data,'len':int(n),'spi':spi.strip(),'last':last}
    return out


class PollingFirmwareContractTests(unittest.TestCase):
    """No-solder status-polling build (team rules of 2026-11-22: ISM330DHCX only, no solder, status polling, bus layout)."""

    def test_ism330dhcx_and_nau7802_registers_match_the_datasheets(self):
        drivers=code_only((FW/'drivers.cpp').read_text(encoding='utf-8'))
        regs={k:int(v,16) for k,v in re.findall(r'constexpr uint8_t (k\w+) = (0x[0-9A-Fa-f]+);',drivers)}
        # ST DS13012 Rev 7 sections 8 and 9; Nuvoton NAU7802 Rev 1.7 section 11.
        expected={'kImuWhoAmIReg':0x0F,'kImuCtrl1Xl':0x10,'kImuCtrl2G':0x11,'kImuCtrl3C':0x12,'kImuStatusReg':0x1E,
                  'kImuOutxLG':0x22,'kImuFreqFine':0x63,'kImuSwReset':0x01,'kNauPuCtrl':0x00,'kNauCtrl1':0x01,
                  'kNauCtrl2':0x02,'kNauAdco':0x12,'kNauRevision':0x1F}
        self.assertEqual({k:regs.get(k) for k in expected},expected)
        env=config_env()
        self.assertEqual(env['kImuWhoAmI'],0x6B)                      # Table 40
        self.assertEqual(env['kImuCtrl3C'],0x40|0x04)                 # BDU bit 6, IF_INC bit 2 (Table 48)
        self.assertEqual(env['kImuStatusXlda'],0x01)                  # STATUS_REG bit 0 (Table 75)
        self.assertEqual(env['kAdcPuCtrlCr'],0x20)                    # PU_CTRL bit 5 CR (11.1)
        self.assertEqual(env['kImuTurnOnMs']>=35,True)                # Table 3 Ton 35 ms
        from tools.bringup import decode
        self.assertEqual(decode.ISM330DHCX_WHO_AM_I,env['kImuWhoAmI'])
        for macros,drill_hz in (({},833.0),({'ORBITAL_DRILL_IMU_SPI':1},1666.0),({'ORBITAL_SYNTH':1},1666.0)):
            e=config_env(**macros)
            self.assertEqual(decode.decode_ism330dhcx({'CTRL1_XL':hex(e['kFrameCtrl1Xl']),'CTRL2_G':hex(e['kFrameCtrl2G'])})[0],
                             {'accel_odr_hz':416.0,'accel_range_g':4,'gyro_odr_hz':416.0,'gyro_range_dps':500})
            self.assertEqual(decode.decode_ism330dhcx({'CTRL1_XL':hex(e['kDrillCtrl1Xl']),'CTRL2_G':hex(e['kDrillCtrl2G'])})[0],
                             {'accel_odr_hz':drill_hz,'accel_range_g':16,'gyro_odr_hz':drill_hz,'gyro_range_dps':500})
        p=pollers()
        for dev in ('kFrame','kDrill'):
            self.assertEqual((p[dev]['status_reg'],p[dev]['ready'],p[dev]['data_reg'],p[dev]['len']),
                             ('kImuStatusReg','kImuStatusXlda','kImuOutxLG',12))
        for dev in ('kAxial','kTorque'):
            self.assertEqual((p[dev]['status_reg'],p[dev]['ready'],p[dev]['data_reg'],p[dev]['len']),
                             ('kNauPuCtrl','kAdcPuCtrlCr','kNauAdco',3))
        # The LSM6DSO driver is gone; the name survives only where the boot-time scan reports an unsupported
        # LSM6DSO-family IMU (daqconfig classify, and its generated test vectors).
        sources=code_only(''.join(text for name,text in fw_sources().items() if not name.startswith('daqconfig')))
        self.assertNotIn('LSM6DSO',sources)
        self.assertNotIn('0x6C',(FW/'config.h').read_text(encoding='utf-8'))

    def test_poll_periods_are_about_twice_the_output_rate_with_a_clear_missed_sample_margin(self):
        """Poll a little faster than 2x, so the 1.5-period missed-sample rule never fires on a healthy bus.

        With a poll every P/r, consecutive detections of consecutive samples are ceil(r') or floor(r') polls
        apart (r' = r times the sensor's real period error); a missed sample makes it floor(2 r') or more.
        Both must stay at least 0.1 nominal period away from 1.5 for a sensor oscillator up to 5% off."""
        self.assertIn('gapNs * 2ULL > 3ULL * s.periodNs',(FW/'sources.cpp').read_text(encoding='utf-8'))
        self.assertIn('s_pollTimer.begin(pollTick, cfg::kPollTickUs)',(FW/'drivers.cpp').read_text(encoding='utf-8'))
        for macros in ({},{'ORBITAL_DRILL_IMU_SPI':1}):
            env=config_env(**macros)
            tick=env['kPollTickUs']
            self.assertEqual(tick,100)
            for name,odr,ticks in (('frame',env['kFrameHz'],env['kFramePollTicks']),
                                   ('drill',env['kDrillHz'],env['kDrillPollTicks']),
                                   ('adc',env['kAdcHz'],env['kAdcPollTicks'])):
                with self.subTest(build=macros,source=name):
                    ratio=(1e6/odr)/(ticks*tick)
                    self.assertTrue(2.0<ratio<=3.05,f'{name}: poll ratio {ratio:.2f}')
                    for err in (-0.05,0.0,0.05):
                        r=ratio*(1+err)
                        self.assertLessEqual(math.ceil(r)/ratio,1.4,f'{name}: healthy gap too close to 1.5 periods')
                        self.assertGreaterEqual(math.floor(2*r)/ratio,1.6,f'{name}: missed sample hidden below 1.5')
        self.assertEqual((config_env()['kDrillHz'],config_env(ORBITAL_DRILL_IMU_SPI=1)['kDrillHz'],
                          config_env(ORBITAL_SYNTH=1)['kDrillHz']),(833,1666,1666))
        self.assertEqual(config_env(ORBITAL_SYNTH=1)['kFrameHz'],416)    # SYNTH rates as in Stage A
        self.assertEqual(config_env(ORBITAL_SYNTH=1)['kAdcHz'],320)
        self.assertEqual(config_env(ORBITAL_SYNTH=1)['kPowerHz'],50)

    def test_bus_assignment_table_matches_the_no_solder_layout(self):
        # Since firmware 0.3.0 the no-solder layout is the BUILT-IN DEFAULT of daqconfig.cpp (used without a
        # valid DAQCONFIG.TXT); tests/test_daqconfig.py checks that C table against tools/daqconfig.
        from tools import daqconfig
        layout={'kFrame':0,'kDrill':1,'kAxial':2,'kTorque':3}
        default=daqconfig.DEFAULTS['default']
        self.assertEqual({dev:['Wire','Wire1','Wire2'][default[i][0]] for dev,i in layout.items()},BUS_LAYOUT)
        self.assertEqual(daqconfig.DEFAULTS['drill_spi'][1][:3],(daqconfig.SPI,0,1666))
        p=pollers()
        self.assertEqual(sorted(p),sorted(layout))
        self.assertEqual(p['kDrill']['spi'],'d.busCode == dcfg::kSpi')
        self.assertEqual(p['kAxial']['spi'],'false')
        begin=body_of(code_only((FW/'drivers.cpp').read_text(encoding='utf-8')),'void begin(const dcfg::Result')
        self.assertIn('dcfg::matchRole(dev, rc, found.entries, found.count, m);',begin)
        self.assertIn('initImu(d, ImuLink{false, rc.bus, m.address}, ctrl1, ctrl2, f)',begin)
        self.assertIn('initNau(d, rc.bus, static_cast<uint8_t>(dcfg::nauCrsCode(rc.rateHz) << 4), f)',begin)
        self.assertIn('initAcs(d, rc.bus, m.address, f)',begin)
        self.assertLess(begin.index('matchRole'),begin.index('initImu'))   # no part is set up before it is matched
        pins_h=(FW/'pins.h').read_text(encoding='utf-8')
        self.assertIn('kImuAddrs[2] = {kImuAddrDefault, kImuAddrAlt}',pins_h)
        self.assertEqual(re.findall(r'kImuAddr(?:Default|Alt) = (0x\w+);',pins_h),['0x6A','0x6B'])   # 0x6A probed first
        profile=json.loads((ROOT/'hardware'/'teensy41_bench_profile.json').read_text(encoding='utf-8'))
        sensors={s['id']:s for s in profile['sensors']}
        self.assertEqual({k:sensors[k]['bus'] for k in ('frame_imu','drill_imu','axial','torque','power')},
                         {'frame_imu':'Wire','drill_imu':'Wire1','axial':'Wire1','torque':'Wire2','power':'Wire'})
        self.assertEqual((sensors['drill_imu']['rate_hz'],sensors['drill_imu']['after_soldering']['rate_hz']),(833,1666))

    def test_health_line_counts_empty_polls_and_suspected_missed_samples_per_sensor(self):
        link=code_only((FW/'usb_link.cpp').read_text(encoding='utf-8'))
        health=body_of(link,'void sendHealth(uint64_t now)')
        self.assertIn('src::emptyPolls(i)',health)
        self.assertIn('src::missedSamples(i)',health)
        self.assertRegex(health,r'empty\[0\], empty\[1\], empty\[2\], empty\[3\], missed\[0\],\s*missed\[1\], missed\[2\], missed\[3\]')
        drivers=code_only((FW/'drivers.cpp').read_text(encoding='utf-8'))
        done=body_of(drivers,'void jobDone(')
        # timestamp rule: the clock is read when the status read completes, before the new-data test
        self.assertLess(done.index('clk::nowUs()'),done.index('readyMask'))
        self.assertIn('src::slotRequest(j.source, t)',done)
        self.assertIn('src::noteEmptyPoll(j.source)',done)
        enum=re.search(r'enum SourceIndex : uint8_t \{([^}]*)\}',(FW/'sources.h').read_text(encoding='utf-8')).group(1)
        self.assertTrue(enum.startswith(' kFrame = 0, kDrill = 1, kAxial = 2, kTorque = 3'))   # order of the lists


class I2cEngineContractTests(unittest.TestCase):
    """i2c_engine.cpp after a failed transfer (firmware 0.3.1). On the real board (2026-11-22, firmware 0.3.0)
    the frame IMU answered the boot-time scan, WHO_AM_I 0x6B, and the very next transfer on that bus, the
    setup's WHO_AM_I read, failed with 1 Wire error. The engine flushed the FIFOs after a NACK (which also
    drops the queued STOP) and assumed the LPI2C master would send a STOP by itself, so after the scan's
    last NACK the master kept the bus and its pin-low timeout fired. Teensy's Wire and NXP's fsl_lpi2c both
    queue a STOP after a NACK. These checks keep every NACK and pin-low path ending with a STOP and a free bus.
    They read the source: the LPI2C itself cannot be simulated here, so the board run is the real test."""

    def setUp(self):
        self.code=code_only((FW/'i2c_engine.cpp').read_text(encoding='utf-8'))

    def test_a_nack_or_pin_low_timeout_ends_with_a_stop_and_a_free_bus(self):
        stop=body_of(self.code,'bool endWithStop(Bus &b, uint32_t us)')
        order=[stop.index(s) for s in ('p->MCR |= LPI2C_MCR_RTF | LPI2C_MCR_RRF;','p->MTDR = LPI2C_MTDR_CMD_STOP;',
                                      'while ((p->MSR & (LPI2C_MSR_MBF | LPI2C_MSR_BBF))','p->MSR = kClearFlags;')]
        self.assertEqual(order,sorted(order))   # flush, then STOP, wait for the bus, and only then clear NDF
        self.assertIn('return !(p->MSR & (LPI2C_MSR_MBF | LPI2C_MSR_BBF));',stop)
        for fn,wait in (('bool blockingXfer(',200),('void failAttempt(',100)):
            body=body_of(self.code,fn)
            with self.subTest(fn=fn):
                self.assertIn('if (msr & (LPI2C_MSR_NDF | LPI2C_MSR_PLTF)) {',body)
                self.assertIn(f'idle = endWithStop(b, {wait});',body)
        xfer=body_of(self.code,'bool blockingXfer(')
        self.assertIn('if (!idle) recover(b);',xfer)              # a bus still busy after the STOP is recovered
        self.assertIn('if (msr & LPI2C_MSR_PLTF) bumpError(b);',xfer)   # a NACK alone is not a bus error
        fail=body_of(self.code,'void failAttempt(')
        self.assertIn('if ((msr & LPI2C_MSR_PLTF) || !idle) b.needRecovery = true;',fail)
        # the scan probes with the same blocking transfer, so it inherits the STOP
        self.assertIn('bool probe(uint8_t bus, uint8_t addr) { return blockingXfer(bus, addr, nullptr, 0, nullptr, 0); }',
                      self.code)


if __name__=='__main__':unittest.main()
