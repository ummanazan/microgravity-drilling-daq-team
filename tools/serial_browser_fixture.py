"""Disposable browser QA sender over a local socket; never opens physical serial ports.

Serves the whole app (the shell at /, plus /connections, /bringup and /mission) with a TEST-FIXTURE
port that streams SYNTHETIC data, so the app can be driven in a browser without hardware.

--protocol v1 (default) emits the original orbital-daq/1 two-channel stream at 20 Hz.
--protocol v2 emits SYNTHETIC orbital-daq/2 at 50 Hz with all 17 channels, health at 1 Hz, hello
every 5 s, and the faults requested in the --control JSON file (see tools/orbital_v2_stream.py
FaultPlan): corrupt_crc, undecodable, gap, usb_drop, reboot, mark (cumulative counts), sd_ok,
golden_ok and pause_samples (booleans). The v2 hello carries the logger's sensor map (firmware 0.3.0);
--sensor-example makes it the SYNTHETIC example of a bad DAQCONFIG.TXT and a drill IMU on the wrong bus.
"""
import argparse
import json
import socket
import sys
import threading
import time
from pathlib import Path

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))
import serial
from daq_settings import Settings
from portable_server import build_server
from serial_acquisition import SerialAcquisition
sys.path.insert(0,str(ROOT/'tools'))
from orbital_v2_stream import FaultPlan, V2Stream

parser=argparse.ArgumentParser()
parser.add_argument('--port',type=int,default=8771)
parser.add_argument('--data-dir',type=Path,required=True)
parser.add_argument('--control',type=Path,required=True)
parser.add_argument('--protocol',choices=['v1','v2'],default='v1')
parser.add_argument('--bringup-live-dir',type=Path,default=None,
                    help='where the /bringup page saves live-check results (default: the CLI default, ~/OrbitalDAQ-bringup)')
parser.add_argument('--sensor-example',action='store_true',
                    help='v2 only: hello reports a DAQCONFIG.TXT with a mistake and a drill IMU on the wrong bus (SYNTHETIC)')
args=parser.parse_args()
args.control.parent.mkdir(parents=True,exist_ok=True)
if not args.control.exists():args.control.write_text('{}',encoding='utf-8')
listener=socket.socket();listener.bind(('127.0.0.1',0));listener.listen(1);listener.settimeout(.2)
stop=threading.Event()


def read_control(previous):
    try:return json.loads(args.control.read_text(encoding='utf-8'))
    except (ValueError,OSError):return previous


def sender_v1(peer):
    origin=time.monotonic();sequence=0;last_hello=-1
    while not stop.wait(.05):
        control=read_control({})
        now=time.monotonic()-origin
        if now-last_hello>=.5:
            hello={'type':'hello','protocol':'orbital-daq/1','device_id':'SYNTHETIC-BROWSER-FIXTURE',
                   'boot_id':'fixture-boot-1','firmware':'TEST-FIXTURE-NOT-HARDWARE','provenance':'SYNTHETIC',
                   'channels':[{'id':'axial_force','name':'Fixture axial force','unit':'N','rate_hz':20},
                               {'id':'frame_roll','name':'Fixture roll','unit':'deg','rate_hz':20}]}
            peer.sendall((json.dumps(hello)+'\n').encode());last_hello=now
        if not control.get('pause_samples',False):
            packet={'type':'sample','boot_id':'fixture-boot-1','sequence':sequence,'timestamp_us':int(now*1_000_000),
                    'values':{'axial_force':float(sequence%25),'frame_roll':float(sequence%15)}}
            peer.sendall((json.dumps(packet)+'\n').encode());sequence+=1


def sender_v2(peer):
    stream=V2Stream(sensor_example=args.sensor_example);plan=FaultPlan();control={}
    origin=time.monotonic();ticks=0;last_hello=None;last_health=0.0
    while not stop.is_set():
        due=origin+ticks/stream.rate_hz
        delay=due-time.monotonic()
        if delay>0 and stop.wait(delay):break
        ticks+=1
        if ticks%5==0 or not control:control=read_control(control)
        elapsed=time.monotonic()-origin
        extras=[]
        hello=plan.before_sample(stream,control,extras.append)
        lines=[]
        if hello or last_hello is None or elapsed-last_hello>=5:
            lines.append(stream.hello());last_hello=elapsed
        lines.extend(extras)
        if not control.get('pause_samples',False):lines.append(plan.sample_line(stream))
        if elapsed-last_health>=1:
            lines.append(stream.health());last_health=elapsed
        peer.sendall(b''.join(lines))


def sender():
    while not stop.is_set():
        try:peer,_=listener.accept()
        except socket.timeout:continue
        try:
            (sender_v2 if args.protocol=='v2' else sender_v1)(peer)
        except (ConnectionError,OSError):
            if not stop.is_set():print('Fixture peer disconnected',flush=True)
        finally:peer.close()


def factory(store,settings):
    return SerialAcquisition(store,settings,
        port_provider=lambda:[{'device':'TEST-FIXTURE','description':'Synthetic QA stream, not hardware','vid':None,'pid':None}],
        transport_factory=lambda port,config:serial.serial_for_url('socket://127.0.0.1:'+str(listener.getsockname()[1]),timeout=.05))

thread=threading.Thread(target=sender,daemon=True);thread.start()
heartbeat=.5 if args.protocol=='v1' else 2.0
server=build_server(args.data_dir,port=args.port,seed=False,settings=Settings(heartbeat_timeout=heartbeat),serial_factory=factory,
                    bringup_live_dir=args.bringup_live_dir)
base='http://127.0.0.1:'+str(server.server_port)
print('Fixture app shell: '+base+'/ (Connect tab lists TEST-FIXTURE; '+args.protocol+', SYNTHETIC)',flush=True)
print('Single pages: '+base+'/connections  '+base+'/bringup  '+base+'/mission',flush=True)
print('Physical serial ports are not accessed by this fixture.',flush=True)
try:server.serve_forever()
except KeyboardInterrupt:pass
finally:
    stop.set();server.server_close();server.store.close();listener.close();thread.join(timeout=2)
