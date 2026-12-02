"""Loopback-only HTTP surface. No hardware, cloud credentials or external assets."""
import argparse
import json
import math
import mimetypes
import os
import re
import threading
import time
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from portable_daq import ROOT, RunStore, health, projects
from controller_registry import ControllerRegistry
from daq_settings import Settings, load_settings, save_data_dir_choice
from tools.app.paths import default_data_dir, machine_settings_file
from media_store import attach_video, media_path, set_offset
from tools.bringup import webapi as bringup_api
from tools.daqlink import webapi as card_api
from tools.daqlink import motor_api

# Static files served from web/. "/" is the app shell; the three pages below it can also be opened on
# their own (old URLs, tests, terminal fallback) and are shown inside the shell's tabs.
PAGES = {'/': 'shell.html', '/mission': 'index.html', '/connections': 'connections.html', '/bringup': 'bringup.html',
         '/drill': 'drill.html'}
# Only these pages may be shown inside a frame, and only by a page from this same server.
EMBEDDABLE_PAGES = {'/mission', '/connections', '/bringup', '/drill'}
STATIC_FILES = ['app.js', 'style.css', 'workspace.js', 'workspace.css', 'mission.js', 'mission.css',
                'connections.js', 'connections.css', 'bringup.js', 'bringup.css',
                'theme.css', 'embed.js', 'background.js', 'shell.js', 'shell.css', 'heartbeat-worker.js',
                'drill.js', 'drill.css', 'motor-heartbeat-worker.js']
CSP = ("default-src 'self'; script-src 'self'; style-src 'self'; connect-src 'self'; img-src 'self' data:; "
       "media-src 'self' blob:; frame-ancestors ")
# A window the desktop app opens carries a per-launch id (tools/app/orbital_daq_app.py new_window_id) that
# its heartbeats repeat. Anything else in that field is refused. At most this many windows are tracked.
WINDOW_ID = re.compile(r'[0-9a-f]{32}')
MAX_TRACKED_WINDOWS = 64
# An empty data folder gets exactly one simulated example run, so Review has something to show.
EXAMPLE_RUN_NAME = 'Example run (SYNTHETIC)'
# Data folder sources that always win over Settings > Change data folder (see daq_settings.py).
FIXED_DATA_DIR_SOURCES = {
    'environment': 'The data folder is set by DAQ_DATA_DIR (environment or .env), which always wins. '
                   'Remove DAQ_DATA_DIR to use Change data folder.',
    'command line': 'The data folder was given when the server was started (--data-dir or a test fixture) and '
                    'is fixed for this session. Start without it to use Change data folder.',
}


def seed_example_run(store):
    """If the data folder holds no runs, add one SYNTHETIC example run named EXAMPLE_RUN_NAME.
    Returns the new run, or None when the folder already had runs (nothing is written then)."""
    if store.runs:
        return None
    run = store.simulate('microgravity', seed=7, condition=0.16)
    with store.lock:
        store.runs[run['id']]['name'] = EXAMPLE_RUN_NAME
        store._save(store.runs[run['id']])
    return store.get(run['id'])


def open_run_store(data_dir, fallback_dir=None):
    """Open the run store in `data_dir`. Returns (store, notice).
    If that folder cannot be opened (for example a saved folder on a drive that is not plugged in) and
    a fallback folder is given, the fallback is used for this session and `notice` says why, so the app
    still starts and Settings can show the reason. Without a fallback the error is raised."""
    try:
        return RunStore(data_dir), None
    except OSError as error:
        if fallback_dir is None or Path(fallback_dir) == Path(data_dir):
            raise
        notice = (f'The saved data folder {data_dir} could not be opened ({error}). This session uses '
                  f'{fallback_dir}. Plug the drive in and restart, or pick another folder with Change data folder.')
        print(notice, flush=True)
        return RunStore(fallback_dir), notice


def usb_support():
    """USB devices need pyserial, which lives in the project .venv. Returns (available, note for the UI)."""
    try:
        import serial  # noqa: F401  (imported only to see whether it is installed)
    except ImportError:
        return False, ('pyserial is not installed for this Python, so USB devices cannot be listed or opened. '
                       'Start the app with Launch DAQ.cmd from the project folder, which uses the project .venv. '
                       'Nothing was installed automatically.')
    return True, 'pyserial is available.'


class AppWatchdog:
    """In --app-mode the app window sends POST /api/app/heartbeat every 2 s. When the beats stop for
    `timeout_s` (the window was closed) this calls on_timeout once, which stops the server.

    It counts quiet ticks of `tick_s` instead of comparing wall-clock times, so a laptop that sleeps
    for an hour does not look like a closed window when it wakes up. Before the first beat it waits
    `first_beat_grace_s`, giving the window time to open."""

    def __init__(self, on_timeout, timeout_s=15.0, first_beat_grace_s=60.0, tick_s=1.0):
        self.on_timeout = on_timeout
        self.tick_s = tick_s
        self.timeout_ticks = max(1, round(timeout_s / tick_s))
        self.grace_ticks = max(1, round(first_beat_grace_s / tick_s))
        self.beat_since_last_tick = False
        self.seen_first_beat = False
        self.lock = threading.Lock()
        self.stopped = threading.Event()
        self.thread = threading.Thread(target=self.run, name='app-watchdog', daemon=True)

    def beat(self):
        with self.lock:
            self.beat_since_last_tick = True

    def start(self):
        self.thread.start()

    def stop(self):
        self.stopped.set()

    def run(self):
        quiet_ticks = 0
        while not self.stopped.wait(self.tick_s):
            with self.lock:
                beat, self.beat_since_last_tick = self.beat_since_last_tick, False
            if beat:
                self.seen_first_beat = True
                quiet_ticks = 0
                continue
            quiet_ticks += 1
            if quiet_ticks >= (self.timeout_ticks if self.seen_first_beat else self.grace_ticks):
                self.on_timeout()
                return


def project_sd_config(project_id):
    """DAQCONFIG.TXT for a project (tools/daqconfig generate(); the project's device_config block).
    Raises ValueError with a plain message when the project has no layout or the logger would refuse it."""
    from tools import daqconfig
    all_projects = projects()
    if project_id not in all_projects:
        raise ValueError(f'Unknown project {project_id!r}')
    return daqconfig.generate(all_projects[project_id])


class Handler(BaseHTTPRequestHandler):
    # Small replies (the 50 Hz orientation stream above all) go out at once instead of waiting for Nagle's
    # algorithm to batch them with the next write (which can hold a small packet for a delayed ACK).
    disable_nagle_algorithm = True

    def log_message(self, format_string, *args):
        return

    def orientation_stream(self):
        """Server-Sent Events: one `data:` line with the orientation estimate (serial_acquisition
        orientation_snapshot) each time a new IMU sample has been processed, and at least once a second while
        nothing changes (the link state and staleness still reach the browser). Ends when the browser closes
        the connection or the server stops."""
        self.send_response(200)
        self.send_header('Content-Type', 'text/event-stream')
        self.send_header('Cache-Control', 'no-store')
        self.send_header('X-Content-Type-Options', 'nosniff')
        self.send_header('Content-Security-Policy', CSP + "'none'")
        self.end_headers()
        self.close_connection = True
        version = None
        try:
            self.wfile.write(b'retry: 1000\n\n')
            while not self.server.stopping.is_set():
                reader = self.server.controllers.get('serial')   # can change with Change data folder
                version = reader.orientation.wait_for(version, 1.0)
                payload = reader.orientation_snapshot()
                version = payload['version']
                payload['sent_wall'] = time.time()
                self.wfile.write(b'data: ' + json.dumps(payload, allow_nan=False).encode() + b'\n\n')
        except (OSError, ValueError):
            pass

    def reply(self, status, body, content_type='application/json', filename=None, frame_ancestors="'none'"):
        if isinstance(body, (dict, list)):
            body = json.dumps(body, allow_nan=False).encode()
        elif isinstance(body, str):
            body = body.encode()
        self.send_response(status)
        self.send_header('Content-Type', content_type)
        self.send_header('Content-Length', str(len(body)))
        self.send_header('Cache-Control', 'no-store')
        self.send_header('X-Content-Type-Options', 'nosniff')
        self.send_header('Content-Security-Policy', CSP + frame_ancestors)
        if filename:
            self.send_header('Content-Disposition', 'attachment; filename="' + filename + '"')
        self.end_headers()
        self.wfile.write(body)

    def allowed(self):
        hosts = {'127.0.0.1:' + str(self.server.server_port), 'localhost:' + str(self.server.server_port)}
        if self.headers.get('Host') not in hosts:
            self.reply(403, {'error':'Loopback host required'})
            return False
        origin = self.headers.get('Origin')
        if origin and origin not in {'http://' + host for host in hosts}:
            self.reply(403, {'error':'Cross-origin requests are not permitted'})
            return False
        return True

    def send_media(self, path, mime):
        size=path.stat().st_size
        start,end=0,size-1
        requested=self.headers.get('Range')
        if requested:
            match=re.fullmatch(r'bytes=(\d*)-(\d*)',requested)
            if not match or not any(match.groups()):
                return self.reply(416,{'error':'Invalid byte range'})
            if match[1]:
                start=int(match[1]); end=min(end,int(match[2])) if match[2] else end
            else:
                start=max(0,size-int(match[2]))
            if start>end or start>=size:
                return self.reply(416,{'error':'Byte range outside video'})
        self.send_response(206 if requested else 200)
        self.send_header('Content-Type',mime)
        self.send_header('Content-Length',str(end-start+1))
        self.send_header('Accept-Ranges','bytes')
        self.send_header('X-Content-Type-Options','nosniff')
        self.send_header('Cache-Control','no-store')
        if requested:
            self.send_header('Content-Range',f'bytes {start}-{end}/{size}')
        self.end_headers()
        try:
            with path.open('rb') as file:
                file.seek(start); remaining=end-start+1
                while remaining:
                    chunk=file.read(min(1024*1024,remaining))
                    if not chunk: break
                    self.wfile.write(chunk); remaining-=len(chunk)
        except (BrokenPipeError,ConnectionResetError):
            pass

    def bringup(self, method, path, query=None, payload=None):
        """Bring-up page API (tools/bringup/webapi.py). Read-only listing and checks; never flashes, never
        opens a serial port, never starts another process."""
        service = self.server.bringup
        root = (query or {}).get('root', [''])[0]
        try:
            if method == 'GET':
                if path == '/bringup/wiring':
                    return self.reply(200, bringup_api.WIRING_DOC.read_bytes(), 'text/plain; charset=utf-8')
                if path == '/api/bringup/plan':
                    return self.reply(200, service.plan())
                if path == '/api/bringup/sessions':
                    return self.reply(200, service.sessions(root))
                if path == '/api/bringup/progress':
                    return self.reply(200, service.progress(root))
                if path == '/api/bringup/status':
                    return self.reply(200, service.status())
                if path == '/api/bringup/result':
                    return self.reply(200, service.load_result(root, (query or {}).get('path', [''])[0]))
            else:
                if path == '/api/bringup/root':
                    return self.reply(200, service.sessions(payload.get('root'), create=payload.get('create') is True))
                if path == '/api/bringup/run':
                    return self.reply(202, service.start(payload))
                if path == '/api/bringup/cancel':
                    return self.reply(200, service.cancel())
            return self.reply(404, {'error': 'No such bring-up operation; flashing is terminal-only'})
        except bringup_api.Busy as error:
            return self.reply(409, {'error': str(error)})
        except bringup_api.NotFound as error:
            return self.reply(404, {'error': str(error)})
        except (bringup_api.BringupError, ValueError, TypeError) as error:
            return self.reply(400, {'error': str(error)})
        except OSError as error:
            return self.reply(500, {'error': 'Local file error: ' + str(error)})

    def open_data_folder(self, payload):
        """Settings > Open data folder: show the run folder in Windows Explorer. It only ever opens the
        folder this server records into. The request may name that folder (the page sends what
        /api/app/info told it); any other path is refused and nothing is opened.
        This server never starts programs itself: the desktop app (tools/app/orbital_daq_app.py) hands
        it `folder_opener`, a function that shows one folder in Explorer. Without it (plain
        portable_server.py) the route answers 501 and the Settings menu shows only the folder path."""
        folder = Path(self.server.store.root).resolve()
        asked = payload.get('path')
        if asked is not None:
            if not isinstance(asked, str) or Path(asked).resolve() != folder:
                return self.reply(403, {'error':'Only the app data folder can be opened'})
        if self.server.folder_opener is None:
            return self.reply(501, {'error':'Opening the folder is only available in the desktop app; the folder is ' + str(folder)})
        folder.mkdir(parents=True, exist_ok=True)
        self.server.folder_opener(folder)
        return self.reply(200, {'ok':True, 'path':str(folder)})

    def change_data_folder(self):
        """Settings > Change data folder. Steps:
          1. refuse if the folder is fixed by DAQ_DATA_DIR or --data-dir, or if a device, the virtual rig
             or a recording is active (switching then could split a run between two folders);
          2. ask the desktop app's `folder_picker` for a folder (a native folder dialog in the window;
             the server itself never opens dialogs or starts programs);
          3. check again (something could have connected while the dialog was open), then switch:
             DAQServer.switch_data_folder opens the new folder, remembers it and starts using it.
        Existing runs are never moved, copied or deleted, in either folder.
        Without the desktop window (plain portable_server.py) there is no picker: the route answers
        501 and the Settings menu hides the button."""
        server = self.server
        if server.folder_picker is None:
            return self.reply(501, {'error':'Changing the data folder needs the Orbital DAQ desktop window. '
                                            'In a browser, set DAQ_DATA_DIR instead.'})
        if server.data_dir_source in FIXED_DATA_DIR_SOURCES:
            return self.reply(409, {'error':FIXED_DATA_DIR_SOURCES[server.data_dir_source]})
        busy = server.data_folder_busy()
        if busy:
            return self.reply(409, {'error':busy})
        if not server.switch_lock.acquire(blocking=False):
            return self.reply(409, {'error':'The folder dialog is already open.'})
        try:
            current = Path(server.store.root).resolve()
            chosen = server.folder_picker(current)          # waits until the user picks or cancels
            if not chosen:
                return self.reply(200, {'changed':False, 'data_dir':str(current)})
            chosen = Path(chosen).resolve()
            if chosen == current:
                return self.reply(200, {'changed':False, 'data_dir':str(current)})
            busy = server.data_folder_busy()
            if busy:
                return self.reply(409, {'error':busy})
            try:
                seeded = server.switch_data_folder(chosen)
            except OSError as error:
                return self.reply(500, {'error':f'Orbital DAQ cannot use {chosen}: {error}. The data folder is unchanged.'})
            return self.reply(200, {'changed':True, 'data_dir':str(chosen), 'example_added':seeded})
        finally:
            server.switch_lock.release()

    def sd_config_text(self, project_id):
        return project_sd_config(project_id)

    def card(self, method, path, payload=None):
        """Connect tab, Card on the Teensy (logger firmware 0.4.0; tools/daqlink/webapi.py). Only the allowlisted
        card commands (list sessions, download a session, send DAQCONFIG.TXT), through the Connect tab's open
        USB connection; nothing else can be sent to the device from here."""
        service = self.server.card
        try:
            if method == 'GET' and path == '/api/card/state':
                return self.reply(200, service.state())
            if method == 'POST':
                if path == '/api/card/sessions':
                    return self.reply(200, service.list_sessions())
                if path == '/api/card/download':
                    return self.reply(202, service.start_download(payload.get('session')))
                if path == '/api/card/cancel':
                    return self.reply(200, service.cancel())
                if path == '/api/card/send-config':
                    return self.reply(200, service.send_config(str(payload.get('project', ''))))
            return self.reply(404, {'error': 'No such card operation'})
        except card_api.CardBusy as error:
            return self.reply(409, {'error': str(error)})
        except (card_api.CardError, ValueError, TypeError) as error:
            return self.reply(400, {'error': str(error)})
        except OSError as error:
            return self.reply(500, {'error': 'Local file error: ' + str(error)})

    def motor(self, method, path, payload=None):
        """Drill tab and STOP bar (motor builds only; tools/daqlink/motor_api.py). Only the motor ops of
        tools/daqlink/motor_proto.py, through the Connect tab's open USB connection; the Teensy checks every
        value against its compiled-in ceilings and refuses, never clamps."""
        service = self.server.motor
        try:
            if method == 'GET' and path == '/api/motor/state':
                return self.reply(200, service.state())
            if method == 'POST':
                if path == '/api/motor/heartbeat':
                    return self.reply(200, service.page_beat())
                if path == '/api/motor/stop':
                    return self.reply(200, service.stop())
                if path == '/api/motor/command':
                    return self.reply(200, service.command(str(payload.get('action', '')), payload.get('params') or {}))
                if path == '/api/motor/params':
                    values = payload.get('values')
                    if not isinstance(values, dict):
                        raise motor_api.MotorError('values must be an object of parameter names and whole numbers')
                    return self.reply(200, {'replies': service.set_params(values)})
            return self.reply(404, {'error': 'No such motor operation'})
        except (motor_api.MotorError, ValueError, TypeError) as error:
            return self.reply(400, {'error': str(error)})
        except motor_api.CommandTimeout as error:
            return self.reply(504, {'error': 'The Teensy did not answer: ' + str(error)})
        except OSError as error:
            return self.reply(500, {'error': 'USB write error: ' + str(error)})

    def save_sd_config(self, payload):
        """Connect tab > Save SD config file. Steps:
          1. make the text for the chosen project (refused with the reason if the project has no
             device_config block or the logger would refuse the layout);
          2. ask the desktop app's `file_saver` where to save it (a native Save dialog in the app window,
             suggesting the name DAQCONFIG.TXT; the server itself never opens dialogs);
          3. write the file there. Nothing is sent to the Teensy: the user copies the file to the root of
             the microSD card and the logger reads it at its next power-up.
        Without the desktop window (plain portable_server.py) there is no dialog: the route answers 501
        and the Connect tab hides the button (GET /api/sd-config still shows the text)."""
        if self.server.file_saver is None:
            return self.reply(501, {'error':'Saving the SD config file needs the Orbital DAQ desktop window. '
                                            'In a browser, use: python -m tools.daqconfig generate <project> --out <file>'})
        from tools import daqconfig
        text = self.sd_config_text(str(payload.get('project', '')))
        chosen = self.server.file_saver(daqconfig.FILE_NAME)      # waits until the user saves or cancels
        if not chosen:
            return self.reply(200, {'saved':False})
        target = Path(chosen)
        target.write_text(text, encoding='ascii', newline='\n')
        note = '' if target.name.upper() == daqconfig.FILE_NAME else (
            f' The logger only reads a file named {daqconfig.FILE_NAME}: rename it on the card.')
        return self.reply(200, {'saved':True, 'path':str(target), 'bytes':len(text),
                                'message':f'Saved {target}. Copy it to the root of the Teensy microSD card; the logger '
                                          f'reads it at the next power-up.' + note})

    def stream_csv(self, run_id):
        """Stream the long-form CSV; disk-backed serial runs are read from raw.jsonl, not memory."""
        chunks = self.server.store.iter_export_csv(run_id)
        first = next(chunks)  # raises KeyError for unknown runs before headers are sent
        self.send_response(200)
        self.send_header('Content-Type', 'text/csv; charset=utf-8')
        self.send_header('Cache-Control', 'no-store')
        self.send_header('X-Content-Type-Options', 'nosniff')
        self.send_header('Content-Disposition', 'attachment; filename="' + run_id + '.csv"')
        self.send_header('Connection', 'close')
        self.end_headers()
        self.close_connection = True
        try:
            self.wfile.write(first.encode())
            for chunk in chunks:
                self.wfile.write(chunk.encode())
        except (BrokenPipeError, ConnectionResetError):
            pass

    def do_GET(self):
        if not self.allowed():
            return
        parsed = urlsplit(self.path)
        path = parsed.path
        store = self.server.store
        try:
            if path == '/api/hardware/teensy41':
                return self.reply(200,json.loads((ROOT/'hardware'/'teensy41_bench_profile.json').read_text(encoding='utf-8')))
            if path.startswith('/api/bringup/') or path == '/bringup/wiring':
                return self.bringup('GET', path, parse_qs(parsed.query))
            if path.startswith('/api/card/'):
                return self.card('GET', path)
            if path.startswith('/api/motor/'):
                return self.motor('GET', path)
            if path == '/api/connections/state':
                return self.reply(200,self.server.controllers.get('serial').snapshot())
            if path == '/api/connections/orientation':
                return self.reply(200,self.server.controllers.get('serial').orientation_snapshot())
            if path == '/api/connections/orientation/stream':
                return self.orientation_stream()
            if path == '/api/connections':
                reader=self.server.controllers.get('serial')
                return self.reply(200,{'discovery':reader.ports(),'acquisition':reader.snapshot()})
            if path == '/api/controller':
                return self.reply(200,self.server.controller.snapshot())
            if path == '/api/app/info':
                available, note = usb_support()
                return self.reply(200, {'app':'orbital-daq', 'app_mode':self.server.watchdog is not None,
                                        'usb_available':available, 'usb_note':note,
                                        'data_dir':str(self.server.store.root),
                                        'data_dir_source':self.server.data_dir_source,
                                        'data_dir_notice':self.server.data_dir_notice,
                                        'can_open_data_dir':self.server.folder_opener is not None,
                                        'can_change_data_dir':self.server.folder_picker is not None,
                                        'can_save_sd_config':self.server.file_saver is not None})
            if path == '/api/sd-config':
                from tools import daqconfig
                project_id = parse_qs(parsed.query).get('project', ['microgravity'])[0]
                text = self.sd_config_text(project_id)
                return self.reply(200, {'project':project_id, 'file_name':daqconfig.FILE_NAME, 'text':text,
                                        'bytes':len(text)})
            media_match=re.fullmatch(r'/api/media/([a-f0-9]{32})/([a-f0-9]{32})',path)
            if media_match:
                file=media_path(store,*media_match.groups())
                return self.send_media(file,'video/webm' if file.suffix=='.webm' else 'video/mp4')
            if path == '/demo-video.webm':
                return self.send_media(ROOT/'web'/'demo-video.webm','video/webm')
            if path.startswith('/assets/'):
                rel = path[len('/assets/'):].lstrip('/')
                target = (ROOT / 'web' / 'assets' / rel).resolve()
                assets_dir = (ROOT / 'web' / 'assets').resolve()
                if assets_dir in target.parents and target.is_file():
                    mime, _ = mimetypes.guess_type(target.name)
                    mime = mime or 'application/octet-stream'
                    if target.suffix in {'.webm', '.mp4', '.mov'}:
                        return self.send_media(target, mime)
                    return self.reply(200, target.read_bytes(), mime)
                return self.reply(404, {'error':'Asset not found'})
            if path == '/api/state':
                with store.lock:
                    runs = [{k:v for k,v in run.items() if k not in {'frames','config'}} for run in store.runs.values()]
                return self.reply(200, {'projects':list(projects().values()), 'runs':runs,
                                        'recovery_errors':store.recovery_errors, 'hardware_enabled':False})
            match = re.fullmatch(r'/api/run/([a-f0-9]{32})', path)
            if match:
                query = parse_qs(parsed.query)
                at = query.get('at', [None])[0]
                if at not in (None, 'latest'):
                    at = float(at)
                    if not math.isfinite(at):
                        raise ValueError('Replay time must be finite')
                after = query.get('after', [None])[0]
                if after is not None and not re.fullmatch(r'-1|\d{1,20}', after):
                    raise ValueError('after must be a frame sequence number')
                # Serialized under the store lock without deep-copying the run; `after` returns only newer frames.
                return self.reply(200, store.view(match[1], after=None if after is None else int(after), at=at))
            match = re.fullmatch(r'/api/run/([a-f0-9]{32})/orientation', path)
            if match:
                at = float(parse_qs(parsed.query).get('at', ['nan'])[0])
                if not math.isfinite(at):
                    raise ValueError('at must be a finite run time in seconds')
                return self.reply(200, store.orientation_at(match[1], at))
            match = re.fullmatch(r'/api/export/([a-f0-9]{32})', path)
            if match:
                return self.stream_csv(match[1])
            if path in PAGES:
                frame_ancestors = "'self'" if path in EMBEDDABLE_PAGES else "'none'"
                return self.reply(200, (ROOT / 'web' / PAGES[path]).read_bytes(), 'text/html; charset=utf-8',
                                  frame_ancestors=frame_ancestors)
            if path.lstrip('/') in STATIC_FILES:
                asset = ROOT / 'web' / path.lstrip('/')
                return self.reply(200, asset.read_bytes(), mimetypes.guess_type(asset.name)[0] or 'application/octet-stream')
            self.reply(404, {'error':'Not found'})
        except (KeyError,StopIteration):
            self.reply(404, {'error':'Run not found'})
        except (ValueError, TypeError) as error:
            self.reply(400, {'error':str(error)})
        except OSError:
            self.reply(500, {'error':'Unable to read local run or application files'})

    def do_POST(self):
        if not self.allowed():
            return
        try:
            parsed=urlsplit(self.path)
            if parsed.path == '/api/media/upload':
                size=int(self.headers.get('Content-Length','0'))
                run_id=parse_qs(parsed.query).get('run',[''])[0]
                mime=self.headers.get('Content-Type','').split(';')[0]
                media=attach_video(self.server.store,run_id,self.rfile,size,mime,self.headers.get('X-Media-Name','Local video'))
                return self.reply(200,media)
            if self.headers.get('Content-Type','').split(';')[0].strip() != 'application/json':
                return self.reply(415, {'error':'JSON requests only'})
            size = int(self.headers.get('Content-Length','0'))
            if not 0 < size <= 2_000_000:
                return self.reply(413, {'error':'Request must be under 2 MB'})
            payload = json.loads(self.rfile.read(size))
            if not isinstance(payload, dict):
                raise ValueError('JSON object required')
            store = self.server.store
            path = urlsplit(self.path).path
            if path == '/api/app/heartbeat':
                # An app window is still open. Every window sends one every 2 s (shell.js). The time is kept per
                # window so the desktop app can tell whether another window is still open when its own window
                # closes; --app-mode and the fallback window also feed the watchdog with it. A window the
                # desktop app opened names itself with {"window": <32 hex>}; browser tabs send {}.
                window_id = payload.get('window')
                if window_id is not None and not (isinstance(window_id, str) and WINDOW_ID.fullmatch(window_id)):
                    raise ValueError('window must be 32 lowercase hexadecimal characters')
                self.server.record_beat(window_id)
                return self.reply(200, {'ok':True, 'app_mode':self.server.watchdog is not None})
            if path == '/api/app/open-data-folder':
                return self.open_data_folder(payload)
            if path == '/api/app/change-data-folder':
                return self.change_data_folder()
            if path == '/api/app/save-sd-config':
                return self.save_sd_config(payload)
            if path.startswith('/api/bringup/'):
                return self.bringup('POST', path, payload=payload)
            if path.startswith('/api/card/'):
                return self.card('POST', path, payload=payload)
            if path.startswith('/api/motor/'):
                return self.motor('POST', path, payload=payload)
            if path == '/api/connections':
                try:
                    result=self.server.controllers.get('serial').command(payload.get('action'),payload)
                except OSError as error:
                    return self.reply(400,{'error':'Serial connection/storage error: '+str(error)})
                return self.reply(200,result)
            if path == '/api/connections/orientation':
                if payload.get('action') != 'zero':
                    raise ValueError('Only action zero is supported')
                reader=self.server.controllers.get('serial')
                reader.orientation.zero()
                return self.reply(200,reader.orientation_snapshot())
            if path == '/api/controller':
                return self.reply(200,self.server.controller.command(payload.get('action'),payload))
            if path == '/api/media/offset':
                return self.reply(200,set_offset(store,payload['run'],payload['media'],payload['offset_s']))
            if path in {'/api/start','/api/generate'}:
                config = {k:payload[k] for k in ('project','duration','seed','condition','fault') if k in payload}
                config.setdefault('project', 'microgravity')
                if path == '/api/start':
                    with store.lock:
                        if any(run['status'] == 'acquiring' for run in store.runs.values()):
                            return self.reply(409, {'error':'Stop or finish the current simulation first'})
                    run = store.start(**config, speed=payload.get('speed',1))
                else:
                    run = store.simulate(**config)
                return self.reply(200, run)
            if path == '/api/stop':
                reader=self.server.controllers.get('serial')
                if reader.recording and reader.run_id==payload['id']:
                    reader.command('stop_recording',{})
                    return self.reply(200,store.get(payload['id']))
                return self.reply(200, store.stop(payload['id']))
            if path == '/api/note':
                return self.reply(200, store.annotate(payload['id'], payload['t'], payload['text']))
            if path == '/api/import':
                return self.reply(200, store.import_csv(payload['project'], payload['csv']))
            self.reply(404, {'error':'No such operation; hardware commands are unavailable'})
        except (ValueError, KeyError, TypeError, OverflowError, StopIteration) as error:
            self.reply(400, {'error':str(error)})
        except OSError:
            self.reply(507, {'error':'Recording failed. Check local storage; run may be incomplete.'})


class DAQServer(ThreadingHTTPServer):
    watchdog = None       # an AppWatchdog in --app-mode, otherwise None
    folder_opener = None  # set by the desktop app: shows the data folder in Explorer (see open_data_folder)
    # Set by the desktop app: folder_picker(start_folder) shows a native folder dialog in the app window
    # and returns the chosen folder, or None if the user cancelled (see change_data_folder).
    folder_picker = None
    # Set by the desktop app: file_saver(suggested_name) shows a native Save dialog in the app window and
    # returns the chosen file path, or None if the user cancelled (see save_sd_config).
    file_saver = None

    def __init__(self, *args, **kwargs):
        self.stopping = threading.Event()   # set when the server stops; ends open orientation streams
        self.last_beat = None               # time.monotonic() of the last counted heartbeat from any app window
        self.window_beats = {}              # window id (None: a window without one) -> its last heartbeat time
        self.closed_windows = set()         # window ids whose beats no longer count (forget_window)
        self.beat_lock = threading.Lock()
        super().__init__(*args, **kwargs)

    def record_beat(self, window_id=None, now=None):
        """Note a heartbeat from window `window_id` (None for a page without an id, such as a browser tab).
        Beats from a window the desktop app has closed (forget_window) are dropped: on macOS the closed
        window's page keeps running and beating after the window is gone. Returns True if the beat counted."""
        now = time.monotonic() if now is None else now
        with self.beat_lock:
            if window_id in self.closed_windows:
                return False
            self.window_beats.pop(window_id, None)          # re-insert so the dict stays oldest first
            self.window_beats[window_id] = now
            while len(self.window_beats) > MAX_TRACKED_WINDOWS:
                self.window_beats.pop(next(iter(self.window_beats)))
            self.last_beat = now
        if self.watchdog:
            self.watchdog.beat()
        return True

    def forget_window(self, window_id):
        """The desktop app closed the window `window_id`: from now on its heartbeats count for nothing (not
        for beat_since, not for the watchdog). A window without an id cannot be forgotten."""
        if window_id is None:
            return
        with self.beat_lock:
            self.closed_windows.add(window_id)
            self.window_beats.pop(window_id, None)

    def beat_since(self, moment):
        """True if an app window that still counts sent a heartbeat after `moment` (time.monotonic())."""
        with self.beat_lock:
            return any(beat > moment for beat in self.window_beats.values())

    def data_folder_busy(self):
        """Why the data folder cannot be changed right now, or None if it can. A switch is refused while
        anything could still write into the current folder."""
        reader = self.controllers.get('serial')
        with self.store.lock:
            simulating = any(run['status'] == 'acquiring' for run in self.store.runs.values())
        if reader.recording or simulating:
            return 'A recording is running. Stop it before changing the data folder.'
        if reader.state not in {'DISCONNECTED', 'ERROR'}:
            return 'A USB device is connected. Disconnect it on the Connect tab before changing the data folder.'
        if self.controller.state != 'DISCONNECTED':
            return 'The virtual rig is connected. Disconnect it on the Connect tab before changing the data folder.'
        return None

    def switch_data_folder(self, folder):
        """Start using `folder` for recorded runs, in this process, without a restart:
          1. open a RunStore there (raises OSError if the folder cannot be created or read; nothing has
             changed at that point);
          2. remember the choice in this computer's settings file;
          3. add the one SYNTHETIC example run if the folder is empty;
          4. swap in the new store and fresh controllers (they hold the store), then close the old ones.
        Only called when nothing is connected or recording (data_folder_busy), so the old controllers
        have no open port and no running recording. Runs already on disk are never moved or copied.
        Returns True if the example run was added."""
        new_store = RunStore(folder)
        try:
            save_data_dir_choice(folder, self.settings_file)
        except OSError:
            new_store.close()
            raise
        seeded = seed_example_run(new_store) is not None
        old_store, old_controllers = self.store, self.controllers
        self.store = new_store
        self.controllers = ControllerRegistry(new_store, self.settings, serial_factory=self.serial_factory)
        self.controller = self.controllers.get('virtual')
        self.data_dir_source, self.data_dir_notice = 'saved', None
        old_controllers.close()
        old_store.close()
        print(f'Data folder changed to {folder}', flush=True)
        return seeded

    def server_close(self):
        self.stopping.set()
        if self.watchdog:
            self.watchdog.stop()
        if getattr(self, 'motor', None) is not None:
            self.motor.close()
        if hasattr(self,'controllers'):
            self.controllers.close()
        super().server_close()

    def start_watchdog(self, timeout_s=15.0, first_beat_grace_s=60.0, tick_s=1.0):
        """Stop the server by itself once the app window stops sending heartbeats (--app-mode, and the
        Edge fallback window of tools/app/orbital_daq_app.py)."""
        self.watchdog = AppWatchdog(self.stop_for_closed_window, timeout_s=timeout_s,
                                    first_beat_grace_s=first_beat_grace_s, tick_s=tick_s)
        self.watchdog.start()

    def stop_recordings(self):
        """Finalize every active recording the same way the Stop button does (POST /api/stop): a USB
        host recording through the serial reader, a simulated recording through the run store."""
        reader = self.controllers.get('serial')
        if reader.recording:
            reader.command('stop_recording', {})
        with self.store.lock:
            active = [run_id for run_id, run in self.store.runs.items() if run['status'] == 'acquiring']
        for run_id in active:
            self.store.stop(run_id)

    def stop_for_closed_window(self, reason='no heartbeat'):
        """Called when the app window has gone (by the watchdog, or by tools/app/orbital_daq_app.py when
        the desktop window closes). Finalizes active recordings exactly like the Stop button, then ends
        serve_forever(). The caller then closes the store and the serial port, as main() does after
        Ctrl+C."""
        self.stop_recordings()
        print(f'App window closed ({reason}); stopping the local server.', flush=True)
        self.stopping.set()
        self.shutdown()


SIM_MOTOR_PORT = 'SIM-MOTOR'


def sim_motor_serial_factory():
    """A serial factory whose port list has one extra port, SIM-MOTOR: a SYNTHETIC logger with the motor package
    (tools/daqlink/fake_device.FakeLogger with motor_sim.MotorSim). Real ports are listed and opened as usual.
    Each connect to SIM-MOTOR starts a fresh simulated rig. Used when ORBITAL_SIM_MOTOR=1 or --sim-motor."""
    from serial_acquisition import SerialAcquisition, discover_ports, open_read_only_port
    from tools.daqlink.fake_device import FakeLogger
    from tools.daqlink.motor_sim import MotorSim

    def ports():
        return discover_ports()['ports'] + [{'device': SIM_MOTOR_PORT, 'description': 'SYNTHETIC Teensy with the motor package '
                                    '(simulated rig, no hardware)', 'vid': None, 'pid': None}]

    def transport(port, settings):
        if port == SIM_MOTOR_PORT:
            return FakeLogger(None, motor=MotorSim()).factory(port, settings)
        return open_read_only_port(port, settings)

    return lambda store, settings: SerialAcquisition(store, settings, port_provider=ports, transport_factory=transport)


def build_server(data_dir, port=8765, seed=True,settings=None,serial_factory=None,bringup_live_dir=None,
                 bringup_lister=None,bringup_session_timeout=bringup_api.SESSION_TIMEOUT_S,
                 app_mode=False, app_timeout_s=15.0, app_first_beat_grace_s=60.0, app_tick_s=1.0,
                 settings_file=None, data_dir_source=None, fallback_data_dir=None, sim_motor=None):
    """Create the local server (not started yet). Besides the obvious arguments:
    settings_file      this computer's settings file that Change data folder writes (None: the real one)
    data_dir_source    where data_dir came from ('environment', 'saved', 'default' or 'command line');
                       None takes it from `settings`, or 'command line' if data_dir is not the settings folder
    fallback_data_dir  folder to use for this session if data_dir cannot be opened (see open_run_store)"""
    settings = settings or Settings()
    if sim_motor is None:
        sim_motor = os.environ.get('ORBITAL_SIM_MOTOR') == '1'
    if sim_motor and serial_factory is None:
        serial_factory = sim_motor_serial_factory()
    store, notice = open_run_store(data_dir, fallback_data_dir)
    if seed:
        seed_example_run(store)
    server = DAQServer(('127.0.0.1', port), Handler)
    server.daemon_threads = True
    server.store = store
    server.settings = settings
    server.serial_factory = serial_factory
    server.settings_file = settings_file if settings_file is not None else machine_settings_file()
    # A folder passed in that is not the settings folder (--data-dir, a test fixture) is fixed for this session.
    if data_dir_source is None:
        data_dir_source = settings.data_dir_source if Path(data_dir) == Path(settings.data_dir) else 'command line'
    server.data_dir_source = data_dir_source
    server.data_dir_notice = notice
    server.switch_lock = threading.Lock()   # one Change data folder at a time
    server.controllers = ControllerRegistry(store,settings,serial_factory=serial_factory)
    server.controller = server.controllers.get('virtual')
    server.bringup = bringup_api.BringupService(acquisition=lambda: server.controllers.get('serial'),
                                                live_dir=bringup_live_dir,lister=bringup_lister,
                                                session_timeout_s=bringup_session_timeout,
                                                data_dir=lambda: server.store.root)
    server.card = card_api.CardService(acquisition=lambda: server.controllers.get('serial'),
                                       data_dir=lambda: server.store.root, project_text=project_sd_config)
    server.motor = motor_api.MotorService(acquisition=lambda: server.controllers.get('serial'))
    if app_mode:
        server.start_watchdog(timeout_s=app_timeout_s, first_beat_grace_s=app_first_beat_grace_s, tick_s=app_tick_s)
    return server


def main():
    parser = argparse.ArgumentParser(description='Orbital DAQ: virtual operation and explicit passive serial acquisition; no physical actuator commands')
    parser.add_argument('--port',type=int,default=None)
    parser.add_argument('--data-dir',type=Path,default=None)
    parser.add_argument('--open-browser',action='store_true',help='Open this local console in your desktop browser')
    parser.add_argument('--open-connections',action='store_true',help='Open the read-only serial connection page; does not open a port')
    parser.add_argument('--sim-motor',action='store_true',
                        help='Add the SIM-MOTOR port: a SYNTHETIC Teensy with the motor package (same as ORBITAL_SIM_MOTOR=1)')
    parser.add_argument('--app-mode',action='store_true',
                        help='Stop by itself about 15 s after the app window stops sending heartbeats (for an Edge '
                             'or browser window; the desktop app in tools/app/orbital_daq_app.py does the same)')
    args = parser.parse_args()
    settings=load_settings()
    # --data-dir wins for this session; a saved folder that cannot be opened falls back to the default.
    source = 'command line' if args.data_dir else settings.data_dir_source
    fallback = default_data_dir() if source == 'saved' else None
    server = build_server(args.data_dir or settings.data_dir, args.port if args.port is not None else settings.port,settings=settings,
                          app_mode=args.app_mode, data_dir_source=source, fallback_data_dir=fallback,
                          sim_motor=True if args.sim_motor else None)
    print('Portable DAQ running at http://127.0.0.1:' + str(server.server_port), flush=True)
    print('Data folder: ' + str(server.store.root), flush=True)
    print('Serial ports stay CLOSED until explicit safe-open confirmation. No flash commands; motor commands only to a motor build (Drill tab). Ctrl+C stops the server.', flush=True)
    if args.open_browser or args.open_connections:
        path='/connections' if args.open_connections else '/'
        opener = threading.Timer(0.5, webbrowser.open, args=('http://127.0.0.1:' + str(server.server_port)+path,))
        opener.daemon = True
        opener.start()
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print('Stopping local simulator.', flush=True)
    finally:
        server.store.close()
        server.server_close()


if __name__ == '__main__':
    main()
