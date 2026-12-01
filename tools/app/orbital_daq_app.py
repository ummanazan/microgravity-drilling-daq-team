"""Orbital DAQ desktop app: one process, one window.

OrbitalDAQ.exe runs this file, and so does Launch DAQ.cmd (with the project .venv's pythonw.exe, which
has no console window), so both behave the same. On a Mac, Launch DAQ.command runs it with the project
.venv's python (its Terminal window shows the log). Steps:

  1. Read the settings (daq_settings.py): port 8767 and the data folder. The data folder is
     DAQ_DATA_DIR (environment or .env) if set, else the folder picked with Settings > Change data
     folder (remembered on this computer), else C:\\Users\\<name>\\OrbitalDAQ\\runs (~/OrbitalDAQ/runs on a
     Mac).
  2. Ask 127.0.0.1:<port> what is already there:
       free     -> start the local DAQ server inside this process, in a background thread;
       running  -> Orbital DAQ is already open (a second double-click): only open another window;
       other    -> some other program holds the port: show a message box and stop.
  3. Open the window on http://127.0.0.1:<port>/?window=<id> (the app shell with tabs Connect, Checks,
     Live, Review; <id> is a random per-launch window id that the page's heartbeats repeat):
       - normally a native pywebview window (Microsoft Edge WebView2 inside a Windows form; on a Mac,
         WebKit's WKWebView inside a Cocoa window). It blocks until the user closes it, and the close
         is the signal to shut down;
       - if pywebview cannot start (for example the WebView2 runtime is missing), the slice 1
         fallback: an Edge app-mode window on Windows, otherwise the default browser (Safari or
         whatever the Mac uses). That window cannot tell us it closed, so the server's heartbeat
         watchdog stops it about 15 s after the heartbeats stop.
  4. Shut down cleanly: finalize any recording exactly as the Stop button does, stop the server,
     close the run store and any serial port, then exit. If another app window still sends heartbeats
     (a second double-click opened one), the server keeps running for it and stops about 15 s after
     the last window closes (shutdown_after_window_closed). Beats carrying this window's own id are
     ignored after it closes, because on a Mac the closed window's page keeps beating.

Where things live (tools/app/paths.py): bundled read-only files in the repo folder or the .exe's
temporary unpack folder; recorded runs in the data folder above; this app's log file, the window's
browser storage (skin and effects settings) and settings.json (the saved data folder choice) in
%LOCALAPPDATA%\\OrbitalDAQ (on a Mac ~/Library/Application Support/OrbitalDAQ).

The server never opens windows, dialogs or other programs itself. This file hands it three small
functions instead: folder_opener (Settings > Open data folder shows the folder in Explorer, or Finder),
folder_picker (Settings > Change data folder shows a native folder dialog in the app window) and
file_saver (Connect > Save SD config file shows a native Save dialog for DAQCONFIG.TXT).
"""
import json
import os
import secrets
import socket
import subprocess
import sys
import threading
import time
import traceback
import urllib.request
import webbrowser
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
# Run from the repo, the project modules (daq_settings.py, portable_server.py) sit two folders up.
# Inside the .exe every module is already bundled, so nothing is added to sys.path there.
if not getattr(sys, 'frozen', False) and str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
from daq_settings import load_settings  # noqa: E402  (needs ROOT on sys.path first)
from tools.app.paths import app_internal_dir, default_data_dir, resource_root  # noqa: E402

APP_TITLE = 'Orbital DAQ'
APP_DATA = app_internal_dir()                    # %LOCALAPPDATA%\OrbitalDAQ (Mac: ~/Library/Application Support/...)
LOG_FILE = APP_DATA / 'app.log'                  # what print() and errors write when there is no console
WEBVIEW_STORAGE = APP_DATA / 'webview'           # browser storage of the pywebview window (localStorage)
WINDOW_PROFILE = APP_DATA / 'window-profile'     # Edge profile used only by the fallback window
ICON = resource_root() / 'tools' / 'app' / 'orbital_daq.ico'
DEFAULT_WINDOW = (1440, 900)                     # width, height in screen points
MIN_WINDOW = (1024, 640)
EDGE_CANDIDATES = [
    Path(os.environ.get('ProgramFiles(x86)', r'C:\Program Files (x86)')) / 'Microsoft' / 'Edge' / 'Application' / 'msedge.exe',
    Path(os.environ.get('ProgramFiles', r'C:\Program Files')) / 'Microsoft' / 'Edge' / 'Application' / 'msedge.exe',
]
# Requests to our own loopback server must never go through a system proxy.
_LOCAL = urllib.request.build_opener(urllib.request.ProxyHandler({}))


# ---------------------------------------------------------------------------------------------------
# Is Orbital DAQ already running?

def port_is_free(port):
    """True if nothing holds 127.0.0.1:<port>. Trying to bind is instant, whereas Windows takes about
    2 s to refuse a connection to a closed loopback port.
    On macOS and Linux a port the app just closed stays in TIME_WAIT for up to a minute and a plain bind is
    refused, although the server itself can bind it again (http.server sets SO_REUSEADDR). The probe sets
    SO_REUSEADDR there too, so relaunching right after closing works; a port with a live listener still
    counts as taken. Windows is left as it was (its SO_REUSEADDR would also allow binding over a listener)."""
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
        if os.name != 'nt':
            probe.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            probe.bind(('127.0.0.1', port))
        except OSError:
            return False
    return True


def server_status(port, timeout=2.0):
    """What is listening on 127.0.0.1:<port>?
    'free':    nothing, so the server can be started
    'running': Orbital DAQ (it answers /api/app/info with app = orbital-daq)
    'other':   some other program, or an older Orbital DAQ build without /api/app/info"""
    if port_is_free(port):
        return 'free'
    try:
        with _LOCAL.open(f'http://127.0.0.1:{port}/api/app/info', timeout=timeout) as response:
            info = json.load(response)
        return 'running' if isinstance(info, dict) and info.get('app') == 'orbital-daq' else 'other'
    except (OSError, ValueError):  # HTTP error, timeout, refused, or a reply that is not JSON
        return 'other'


# ---------------------------------------------------------------------------------------------------
# The local server, inside this process

def open_in_explorer(folder):
    """Show one folder in Windows Explorer. The server calls this only for its own data folder
    (Settings > Open data folder); it checks the path before calling."""
    os.startfile(str(folder))


def open_in_finder(folder):
    """macOS twin of open_in_explorer: `open <folder>` shows the folder in a Finder window. The path is one
    argument (no shell), and the server checks it before calling."""
    subprocess.Popen(['open', str(folder)], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                     stderr=subprocess.DEVNULL)


def make_folder_picker(window):
    """Return folder_picker(start_folder) for the server's Settings > Change data folder. It shows the
    native Windows (or macOS) folder dialog over the app window and returns the chosen folder as text,
    or None if the user cancelled. The server calls it from one of its request threads; pywebview's
    window functions are meant to be called from a thread other than the window's own, as here."""
    import webview

    def pick_folder(start_folder):
        chosen = window.create_file_dialog(webview.FileDialog.FOLDER, directory=str(start_folder))
        return chosen[0] if chosen else None
    return pick_folder


def make_file_saver(window):
    """Return file_saver(suggested_name) for the server's Connect tab > Save SD config file. It shows the
    native Save dialog over the app window, suggesting `suggested_name` (DAQCONFIG.TXT), and returns the
    chosen path as text, or None if the user cancelled. The server writes the file; the user copies it
    to the root of the Teensy microSD card (nothing is ever sent to the Teensy)."""
    import webview

    def save_file(suggested_name):
        chosen = window.create_file_dialog(webview.FileDialog.SAVE, save_filename=suggested_name,
                                           file_types=('Text files (*.TXT;*.txt)', 'All files (*.*)'))
        if not chosen:
            return None
        return chosen if isinstance(chosen, str) else chosen[0]
    return save_file


def start_server(settings):
    """Start the DAQ server on 127.0.0.1:<port> in a background thread. Returns (server, thread).
    If a saved data folder cannot be opened (for example its drive is not plugged in), the server uses
    the default folder for this session and Settings says why, instead of the app failing to start."""
    from portable_server import build_server  # imported here so the checks above stay quick
    fallback = default_data_dir() if settings.data_dir_source == 'saved' else None
    server = build_server(settings.data_dir, settings.port, settings=settings, fallback_data_dir=fallback)
    if hasattr(os, 'startfile'):                 # Windows only
        server.folder_opener = open_in_explorer
    elif sys.platform == 'darwin':               # macOS: Finder
        server.folder_opener = open_in_finder
    thread = threading.Thread(target=server.serve_forever, name='daq-server', daemon=True)
    thread.start()
    print(f'Orbital DAQ server at http://127.0.0.1:{server.server_port}/, data folder {server.store.root}', flush=True)
    return server, thread


def finish_server(server, thread, timeout_s=15.0):
    """After serve_forever() has been told to stop: wait for it, then close the run store (flushes and
    closes run files) and the server (closes the serial port, if one is open)."""
    thread.join(timeout_s)
    server.store.close()
    server.server_close()


# Every app window sends a heartbeat every 2 s (web/shell.js). After this process's own window closes, a
# heartbeat within this time means another window (a second double-click, or a browser tab) is still open.
OTHER_WINDOW_WAIT_S = 4.5


def new_window_id():
    """A random per-launch id for the window this process opens (32 lowercase hex characters, the format
    portable_server.WINDOW_ID accepts). The page sends it with every heartbeat, so after this window closes
    its beats can be told apart from other windows' beats."""
    return secrets.token_hex(16)


def window_url(port, window_id):
    """The app shell for the window `window_id` opens; shell.js hands the id to its heartbeat worker."""
    return f'http://127.0.0.1:{port}/?window={window_id}'


def other_window_open(server, wait_s=OTHER_WINDOW_WAIT_S, clock=time.monotonic, sleep=time.sleep):
    """Wait up to `wait_s` for a heartbeat that arrives after this window closed. The caller has already told
    the server to forget this window's id (on macOS its page keeps running and beating after the window
    closes), so any counted beat after the first 0.25 s comes from another open window: another window id,
    or a page without one (a browser tab, or a page loaded before window ids existed)."""
    closed = clock()
    while clock() - closed < wait_s:
        if server.beat_since(closed + 0.25):
            return True
        sleep(0.1)
    return False


def shutdown_after_window_closed(server, thread, window_id=None, wait_s=OTHER_WINDOW_WAIT_S, watchdog_timeout_s=15.0):
    """The desktop window `window_id` was closed. If another app window is still open on this server, keep
    serving it and let the heartbeat watchdog stop the server about 15 s after the last window closes.
    Otherwise the same steps as the slice 1 watchdog: finalize any recording exactly like the Stop button,
    stop serve_forever(), then close the store and the serial port.
    The closed window's own beats are ignored from here on (server.forget_window), for this check and for
    the watchdog: WebView2 ends the page with the window, but macOS WKWebView keeps it (and its heartbeat
    worker) running after webview.start() returns."""
    server.forget_window(window_id)
    if wait_s > 0 and other_window_open(server, wait_s):
        print('Another Orbital DAQ window is still open; the server keeps running until it closes.', flush=True)
        server.start_watchdog(timeout_s=watchdog_timeout_s, first_beat_grace_s=2 * wait_s)
        thread.join()
        finish_server(server, thread)
        return
    server.stop_for_closed_window('desktop window closed')
    finish_server(server, thread)


# ---------------------------------------------------------------------------------------------------
# The window

def screen_size():
    """Usable screen size in points (Windows; on a Mac the main screen without the menu bar and Dock), or
    None if it cannot be read."""
    if sys.platform == 'darwin':
        return mac_screen_size()
    if os.name != 'nt':
        return None
    try:
        import ctypes
        metrics = ctypes.windll.user32.GetSystemMetrics
        width, height = metrics(16), metrics(17)   # SM_CXFULLSCREEN, SM_CYFULLSCREEN (above the taskbar)
        return (width, height) if width > 0 and height > 0 else None
    except (AttributeError, OSError):
        return None


def mac_screen_size():
    """The main screen's visible frame in points (AppKit through pyobjc, installed with pywebview), or None."""
    try:
        from AppKit import NSScreen
        frame = NSScreen.mainScreen().visibleFrame()
        width, height = int(frame.size.width), int(frame.size.height)
        return (width, height) if width > 0 and height > 0 else None
    except Exception:                             # no pyobjc, or no screen (for example over SSH)
        return None


def window_size(screen):
    """1440 x 900 when the screen has room, otherwise 95 % of it (a 1366 x 768 laptop gets about
    1297 x 690), never smaller than the minimum window size."""
    width, height = DEFAULT_WINDOW
    if screen:
        width = min(width, int(screen[0] * 0.95))
        height = min(height, int(screen[1] * 0.95))
    return max(width, MIN_WINDOW[0]), max(height, MIN_WINDOW[1])


def webview2_available():
    """True if pywebview is installed and can show this app natively. On Windows it must use Microsoft Edge
    WebView2: without the WebView2 runtime pywebview would fall back to the old Internet Explorer engine,
    which cannot show this app, so in that case the Edge app-mode window is used instead. On a Mac its Cocoa
    backend (WKWebView, through pyobjc) must load; otherwise the default browser is used."""
    try:
        import webview  # noqa: F401
        if sys.platform == 'darwin':
            from webview.platforms import cocoa  # noqa: F401  (pyobjc's AppKit and WebKit)
            return True
        if os.name != 'nt':
            return True
        from webview.platforms import winforms
    except Exception as error:  # ImportError, or .NET / pythonnet failing to load
        print(f'pywebview unavailable: {type(error).__name__}: {error}', flush=True)
        return False
    return getattr(winforms, 'renderer', None) == 'edgechromium'


def open_webview_window(url, server=None):
    """Show the native window and return True after the user closes it. Returns False if pywebview
    cannot start, so the caller can use the fallback window instead.
    `server` is the server this process started (None for a second window on an already running app):
    it gets the folder picker for Settings > Change data folder, which needs this window.

    Camera: pywebview 6.2.1 has no setting for camera permission and does not handle WebView2's
    permission requests, so WebView2 shows its own "allow camera" prompt the first time the Live tab's
    Enable camera button asks for the camera. Nothing here grants it automatically."""
    size = window_size(screen_size())   # read before pywebview changes how Windows scales this process
    if not webview2_available():
        return False
    import webview
    try:
        window = webview.create_window(APP_TITLE, url, width=size[0], height=size[1], min_size=MIN_WINDOW,
                                       resizable=True, text_select=True, background_color='#0b1020')
        if server is not None:
            server.folder_picker = make_folder_picker(window)
            server.file_saver = make_file_saver(window)
        # private_mode=False plus a fixed storage_path keeps localStorage (skin, effects) between runs.
        options = dict(private_mode=False, storage_path=str(WEBVIEW_STORAGE), debug=False,
                       icon=str(ICON) if ICON.is_file() else None)
        if sys.platform == 'darwin':
            options['gui'] = 'cocoa'         # WKWebView; never another toolkit (none is installed anyway)
        webview.start(**options)
    except Exception as error:
        print(f'pywebview window failed: {type(error).__name__}: {error}', flush=True)
        if server is not None:
            server.folder_picker = None      # the fallback window has no native folder dialog
            server.file_saver = None         # ... and no native Save dialog
        return False
    return True


def find_edge():
    """Microsoft Edge's msedge.exe on Windows; None elsewhere (a Mac uses the default browser)."""
    if os.name != 'nt':
        return None
    return next((path for path in EDGE_CANDIDATES if path.is_file()), None)


def open_edge_window(url):
    """Fallback window, as in slice 1. Returns 'edge' or 'browser'.
    Edge app mode shows a plain window with no address bar or tabs. Its own profile folder keeps it
    apart from normal browsing. A new Edge profile may sign in to the Windows Microsoft account and
    sync its extensions, which then open their own tabs and keep Edge running in the background after
    the window closes, so extensions, sync and background mode are switched off for this window.
    The three --disable-background... switches keep the 2 s heartbeat steady while the window is
    minimized. Without Edge (and always on a Mac), the default browser opens the same page."""
    edge = find_edge()
    if edge:
        subprocess.Popen([str(edge), f'--app={url}', f'--user-data-dir={WINDOW_PROFILE}',
                          '--no-first-run', '--no-default-browser-check',
                          '--disable-extensions', '--disable-sync', '--disable-background-mode',
                          '--disable-background-timer-throttling', '--disable-renderer-backgrounding',
                          '--disable-backgrounding-occluded-windows'])
        return 'edge'
    webbrowser.open(url)
    return 'browser'


def open_window(url, server=None):
    """Open the app window: pywebview first, the Edge app-mode window if pywebview cannot start.
    Returns 'webview' (the window has already been closed), 'edge' or 'browser'.
    `server` is the server this process started, or None when another process owns it. For the
    fallback window this process starts the server's heartbeat watchdog, because only the page's
    heartbeats can tell when an Edge or browser window has closed."""
    if open_webview_window(url, server):
        return 'webview'
    if server is not None:
        server.start_watchdog()
    return open_edge_window(url)


# ---------------------------------------------------------------------------------------------------
# Messages and logging (there is no console window)

def show_message(text):
    """Problems are shown in a Windows message box, because there is no console. On a Mac the text goes to
    the Terminal window that Launch DAQ.command opened."""
    print(text, flush=True)
    if os.name == 'nt':
        import ctypes
        ctypes.windll.user32.MessageBoxW(None, text, APP_TITLE, 0x10)  # 0x10 = error icon


def send_output_to_log():
    """pythonw.exe and the windowed .exe have no console, so sys.stdout and sys.stderr are None.
    Send print() output and error tracebacks to %LOCALAPPDATA%\\OrbitalDAQ\\app.log instead."""
    if sys.stdout is not None and sys.stderr is not None:
        return
    try:
        APP_DATA.mkdir(parents=True, exist_ok=True)
        log = open(LOG_FILE, 'w', encoding='utf-8', buffering=1)   # line-buffered, rewritten each start
    except OSError:
        return
    sys.stdout = sys.stdout or log
    sys.stderr = sys.stderr or log


# ---------------------------------------------------------------------------------------------------

def main():
    send_output_to_log()
    try:
        settings = load_settings()
    except ValueError as error:
        show_message('The Orbital DAQ settings (.env or DAQ_* variables) are invalid: ' + str(error))
        return 1
    port = settings.port
    window_id = new_window_id()
    url = window_url(port, window_id)
    status = server_status(port)
    if status == 'other':
        show_message(f'Port {port} is already used by another program, possibly an older Orbital DAQ '
                     'console. Close it and start Orbital DAQ again.')
        return 1
    if status == 'running':
        open_window(url)        # a second double-click: another window on the running app
        return 0
    try:
        server, thread = start_server(settings)
    except OSError as error:
        show_message(f'The Orbital DAQ server could not start: {error}\n\nDetails are in {LOG_FILE}.')
        return 1
    try:
        how = open_window(url, server)
    except BaseException:
        traceback.print_exc()
        shutdown_after_window_closed(server, thread, window_id)
        raise
    if how == 'webview':
        shutdown_after_window_closed(server, thread, window_id)
    else:
        # Fallback window: the watchdog stops serve_forever() about 15 s after the window closes.
        thread.join()
        finish_server(server, thread)
    print('Orbital DAQ closed.', flush=True)
    return 0


if __name__ == '__main__':
    sys.exit(main())
