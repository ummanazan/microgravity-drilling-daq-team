"""Project-local DAQ settings. No shell execution, interpolation or secret logging.

The data folder (where recorded runs are saved) is chosen in this order:
  1. DAQ_DATA_DIR in the environment or in a .env file          -> data_dir_source 'environment'
  2. the folder saved by Settings > Change data folder           -> data_dir_source 'saved'
     (a small JSON file on this computer, tools/app/paths.py machine_settings_file())
  3. the default ~/OrbitalDAQ/runs (C:\\Users\\<name>\\OrbitalDAQ\\runs) -> data_dir_source 'default'
"""
import json
import math
import os
from dataclasses import dataclass, field
from pathlib import Path

from tools.app.paths import default_data_dir, machine_settings_file, settings_root

# Folder where an optional .env is read: the repo folder, or the folder holding OrbitalDAQ.exe.
ROOT=settings_root()

@dataclass(frozen=True)
class Settings:
    host:str='127.0.0.1'
    port:int=8767
    # Recorded runs go to ~/OrbitalDAQ/runs unless DAQ_DATA_DIR or a saved choice says otherwise.
    data_dir:Path=field(default_factory=default_data_dir)
    # Where data_dir came from: 'environment' (DAQ_DATA_DIR), 'saved' (Change data folder) or 'default'.
    data_dir_source:str='default'
    baud:int=115200
    serial_timeout:float=0.1
    manifest_timeout:float=10.0
    heartbeat_timeout:float=2.0
    max_frame_bytes:int=16384
    dtr:bool=False
    rts:bool=False
    # Serial captures stream every frame to disk; the browser sees a rolling in-memory window.
    live_window_s:float=300.0
    max_capture_s:float=86400.0


def read_saved_data_dir(settings_file=None):
    """The folder saved by Settings > Change data folder, or None if there is no usable saved choice.
    A missing, unreadable or malformed settings file, or a relative path in it, is ignored (the default
    folder is used and the next save writes a fresh file)."""
    path=Path(settings_file) if settings_file is not None else machine_settings_file()
    try:
        saved=json.loads(path.read_text(encoding='utf-8'))
    except (OSError, ValueError, UnicodeDecodeError):
        return None
    folder=saved.get('data_dir') if isinstance(saved, dict) else None
    if not isinstance(folder, str) or not folder.strip():
        return None
    folder=Path(folder.strip())
    return folder if folder.is_absolute() else None


def save_data_dir_choice(folder, settings_file=None):
    """Remember `folder` as this computer's data folder. Other keys already in the settings file are
    kept. The file is written to a temporary name first and then renamed over the old one, so a crash
    halfway never leaves a half-written settings file."""
    path=Path(settings_file) if settings_file is not None else machine_settings_file()
    try:
        saved=json.loads(path.read_text(encoding='utf-8'))
        if not isinstance(saved, dict):
            saved={}
    except (OSError, ValueError, UnicodeDecodeError):
        saved={}
    saved['data_dir']=str(Path(folder))
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary=path.with_name(path.name+'.tmp')
    temporary.write_text(json.dumps(saved, indent=2)+'\n', encoding='utf-8')
    os.replace(temporary, path)


def load_settings(root=None,environ=None,settings_file=None):
    """Read the settings: built-in defaults, then a .env file in `root`, then DAQ_* environment
    variables (which win over .env). `settings_file` is this computer's saved settings (the data folder
    choice); None means the real one in tools/app/paths.py machine_settings_file()."""
    root=Path(root if root is not None else ROOT).resolve()
    values={}
    path=root/'.env'
    if path.exists():
        for number,line in enumerate(path.read_text(encoding='utf-8-sig').splitlines(),1):
            line=line.strip()
            if not line or line.startswith('#'): continue
            if '=' not in line: raise ValueError(f'Invalid .env assignment at line {number}')
            key,value=line.split('=',1);key=key.strip();value=value.strip()
            if not key.startswith('DAQ_'): continue
            if value[:1] in {'"',"'"}:
                if len(value)<2 or value[-1]!=value[0]: raise ValueError(f'Unclosed .env quote at line {number}')
                value=value[1:-1]
            else: value=value.split(' #',1)[0].strip()
            values[key]=value
    values.update({key:value for key,value in (os.environ if environ is None else environ).items() if key.startswith('DAQ_')})
    known={'DAQ_HOST','DAQ_PORT','DAQ_DATA_DIR','DAQ_SERIAL_BAUD','DAQ_SERIAL_TIMEOUT_S','DAQ_MANIFEST_TIMEOUT_S',
           'DAQ_HEARTBEAT_TIMEOUT_S','DAQ_MAX_FRAME_BYTES','DAQ_SERIAL_DTR','DAQ_SERIAL_RTS'}
    unknown=set(values)-known
    if unknown: raise ValueError('Unknown DAQ setting: '+', '.join(sorted(unknown)))
    def integer(key,default,low,high):
        try: value=int(values.get(key,default))
        except (ValueError,TypeError): raise ValueError(key+' must be an integer') from None
        if not low<=value<=high: raise ValueError(key+' is outside allowed limits')
        return value
    def number(key,default,low,high):
        try: value=float(values.get(key,default))
        except (ValueError,TypeError): raise ValueError(key+' must be numeric') from None
        if not math.isfinite(value) or not low<=value<=high: raise ValueError(key+' is outside allowed limits')
        return value
    def boolean(key):
        value=str(values.get(key,'false')).lower()
        if value not in {'true','false','1','0'}: raise ValueError(key+' must be true or false')
        return value in {'true','1'}
    host=values.get('DAQ_HOST','127.0.0.1')
    if host not in {'127.0.0.1','localhost'}: raise ValueError('DAQ_HOST must stay loopback-only')
    # The data folder, in the order described at the top of this file. A relative DAQ_DATA_DIR is
    # relative to the .env folder.
    raw_data=values.get('DAQ_DATA_DIR','').strip()
    saved=None if raw_data else read_saved_data_dir(settings_file)
    if raw_data:
        data_dir,data_dir_source=(root/Path(raw_data).expanduser()).resolve(),'environment'
    elif saved is not None:
        data_dir,data_dir_source=saved,'saved'
    else:
        data_dir,data_dir_source=default_data_dir(),'default'
    return Settings(host='127.0.0.1',port=integer('DAQ_PORT',8767,1,65535),data_dir=data_dir,
                    data_dir_source=data_dir_source,
                    baud=integer('DAQ_SERIAL_BAUD',115200,300,4000000),
                    serial_timeout=number('DAQ_SERIAL_TIMEOUT_S',.1,.01,2),
                    manifest_timeout=number('DAQ_MANIFEST_TIMEOUT_S',10,.1,120),
                    heartbeat_timeout=number('DAQ_HEARTBEAT_TIMEOUT_S',2,.1,120),
                    max_frame_bytes=integer('DAQ_MAX_FRAME_BYTES',16384,256,65536),
                    dtr=boolean('DAQ_SERIAL_DTR'),rts=boolean('DAQ_SERIAL_RTS'))
