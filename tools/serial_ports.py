"""Serial port names on Windows and macOS, in one place. Standard library only; it never opens a port.

Windows names serial ports COM3, COM5, ... macOS names each USB serial device twice:
/dev/cu.usbmodem<id> (the "call-out" device, for programs that start the conversation) and
/dev/tty.usbmodem<id> (the "dial-in" device, meant for incoming connections, which can wait for a carrier
signal the Teensy never raises). Orbital DAQ always uses the cu. device on a Mac. pyserial's macOS port
list already returns only the cu. devices; drop_tty_twins() also removes a tty. twin if a lister ever
returns both, so one Teensy is never counted as two.

The Teensy logger is recognised by its USB id 16C0:0483 (Teensyduino's USB Serial type), the same on
every system.
"""
import sys

TEENSY_VID = 0x16C0
TEENSY_LOGGER_PID = 0x0483
EXAMPLE_PORT = {'win32': 'COM5', 'darwin': '/dev/cu.usbmodem123456701'}


def _get(port, key):
    """A field of one port, whether the lister gave dicts (the server's JSON) or pyserial objects."""
    return port.get(key) if isinstance(port, dict) else getattr(port, key, None)


def drop_tty_twins(ports):
    """The ports without any /dev/tty.X whose call-out twin /dev/cu.X is also listed (order kept).
    Windows COM names and Linux /dev/ttyACM names pass through unchanged."""
    ports = list(ports)
    devices = {str(_get(p, 'device')) for p in ports}
    return [p for p in ports
            if not (str(_get(p, 'device')).startswith('/dev/tty.')
                    and '/dev/cu.' + str(_get(p, 'device'))[len('/dev/tty.'):] in devices)]


def is_teensy_logger(port):
    return _get(port, 'vid') == TEENSY_VID and _get(port, 'pid') == TEENSY_LOGGER_PID


def logger_first(ports):
    """drop_tty_twins(), then the Teensy logger port(s) first and every other port after, each group in
    the lister's order. The Connect tab preselects the first port, so with the logger plugged in it is
    preselected (on a Mac the list otherwise starts with built-in ports such as
    /dev/cu.Bluetooth-Incoming-Port)."""
    ports = drop_tty_twins(ports)
    return [p for p in ports if is_teensy_logger(p)] + [p for p in ports if not is_teensy_logger(p)]


def example_port(platform=sys.platform):
    """A port name as this system writes it, for help text: COM5 on Windows, /dev/cu.usbmodem... on a Mac."""
    return EXAMPLE_PORT.get(platform, '/dev/ttyACM0')


def venv_python(platform=sys.platform):
    """How help text names the project Python on this system, run from the repo folder."""
    return '.venv\\Scripts\\python.exe' if platform == 'win32' else '.venv/bin/python'
