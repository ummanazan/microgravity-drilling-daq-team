"""Compile the passive Teensy probe with loader notification disabled. Never upload."""
import hashlib
import json
import os
import subprocess
from pathlib import Path

ROOT=Path(__file__).resolve().parents[1]
TOOLS=ROOT/'.tools'/'arduino'
receipt=json.loads((TOOLS/'toolchain-receipt.json').read_text(encoding='utf-8'))
exe=TOOLS/'cli'/'arduino-cli.exe'
assert hashlib.sha256(exe.read_bytes()).hexdigest()==receipt['cli_executable_sha256']
config=TOOLS/'arduino-cli.yaml'
settings=json.loads(config.read_text(encoding='utf-8'))
assert all(Path(p).resolve().is_relative_to(TOOLS.resolve()) for p in settings['directories'].values())
assert Path(settings['build_cache']['path']).resolve().is_relative_to(TOOLS.resolve())
platform=TOOLS/'data'/'packages'/'teensy'/'hardware'/'avr'/receipt['teensy_core_version']
properties=dict(line.split('=',1) for line in (platform/'platform.txt').read_text().splitlines() if line and not line.startswith('#') and '=' in line)
hook='recipe.hooks.postbuild.1.pattern'
assert 'teensy_post_compile' in properties[hook], 'Review changed platform hooks before compiling'
sketch=ROOT/'firmware'/'teensy_usb_link_probe'
build=TOOLS/'build'/'teensy_usb_link_probe';build.mkdir(parents=True,exist_ok=True)
artifacts=TOOLS/'artifacts'/'teensy_usb_link_probe';artifacts.mkdir(parents=True,exist_ok=True)
scratch=TOOLS/'tmp';scratch.mkdir(parents=True,exist_ok=True)  # arduino-cli temporary files stay in .tools/arduino
env=os.environ.copy()
env.update({'TMPDIR':str(scratch),'TMP':str(scratch),'TEMP':str(scratch),
 'ARDUINO_DIRECTORIES_DATA':settings['directories']['data'],'ARDUINO_DIRECTORIES_DOWNLOADS':settings['directories']['downloads'],
 'ARDUINO_DIRECTORIES_USER':settings['directories']['user'],'ARDUINO_BUILD_CACHE_PATH':settings['build_cache']['path']})
fqbn='teensy:avr:teensy41:usb=serial,speed=600,opt=o2std,keys=en-us'
command=[str(exe),'--config-file',str(config),'compile','--fqbn',fqbn,'--build-path',str(build),
         '--output-dir',str(artifacts),'--build-property',hook+'=',str(sketch)]
# Inspect the expanded recipe before running it: the normal Teensy hook informs Loader.
dry=subprocess.run(command[:-1]+['--show-properties=expanded',command[-1]],env=env,capture_output=True,text=True,timeout=90)
if dry.returncode:raise RuntimeError(dry.stdout+dry.stderr)
expanded=dict(line.split('=',1) for line in dry.stdout.splitlines() if '=' in line)
assert hook in expanded and not expanded[hook].strip(),'Loader-notification hook was not disabled'
for key,value in expanded.items():
    if key.startswith('recipe.hooks.') and key.endswith('.pattern'):
        assert not any(token in value for token in ['teensy_post_compile','teensy_reboot','teensy_loader_cli']), (key,value)
run=subprocess.run(command,env=env,capture_output=True,text=True,timeout=300)
DOCS=artifacts  # probe build receipt and compile log go next to the HEX in .tools/arduino/artifacts
(DOCS/'firmware-compile-output.txt').write_text(run.stdout+run.stderr,encoding='utf-8')
if run.returncode:
    print((run.stdout+run.stderr)[-6000:])
    raise SystemExit(run.returncode)
files=[p for p in artifacts.iterdir() if p.suffix in {'.hex','.elf','.ehex'}]
assert any(p.suffix=='.hex' and p.stat().st_size for p in files),'No HEX artifact was produced'
result={'status':'compiled','fqbn':fqbn,'arduino_cli':receipt['cli_tag'],'teensy_core':receipt['teensy_core_version'],
        'command':command,'loader_notification_hook_disabled':True,'upload_requested':False,'board_flashed':False,
        'drivers_installed':False,'physical_execution_tested':False,'sensor_drivers_included':False,
        'probe_channels':['board_uptime_ms','loop_interval_us'],
        'source_files':[{ 'path':str(p.relative_to(ROOT)), 'sha256':hashlib.sha256(p.read_bytes()).hexdigest()} for p in sorted(sketch.glob('*')) if p.is_file()],
        'artifacts':[{'path':str(p),'bytes':p.stat().st_size,'sha256':hashlib.sha256(p.read_bytes()).hexdigest()} for p in files]}
(DOCS/'firmware-build.json').write_text(json.dumps(result,indent=2),encoding='utf-8')
print(json.dumps(result,indent=2))
print((run.stdout+run.stderr)[-2000:])
