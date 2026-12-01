"""Serial port names on Windows and macOS (tools/serial_ports.py) and where they are used: the server's port
list for the Connect tab, the bring-up ports check and the doctor. Ports are faked; nothing is opened."""
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import serial_acquisition  # noqa: E402
from tools import doctor  # noqa: E402
from tools import serial_ports as sp  # noqa: E402
from tools.bringup import live  # noqa: E402


def port(device, vid=None, pid=None, description=''):
    return SimpleNamespace(device=device, vid=vid, pid=pid, description=description, serial_number=None,
                           manufacturer=None)


MAC = [port('/dev/cu.Bluetooth-Incoming-Port', description='n/a'),
       port('/dev/tty.Bluetooth-Incoming-Port', description='n/a'),
       port('/dev/cu.usbmodem123456701', 0x16C0, 0x0483, 'USB Serial'),
       port('/dev/tty.usbmodem123456701', 0x16C0, 0x0483, 'USB Serial')]


class SerialPortNameTests(unittest.TestCase):
    def test_tty_twins_are_dropped_and_the_cu_device_kept(self):
        kept = [p.device for p in sp.drop_tty_twins(MAC)]
        self.assertEqual(kept, ['/dev/cu.Bluetooth-Incoming-Port', '/dev/cu.usbmodem123456701'])
        as_dicts = [vars(p) for p in MAC]
        self.assertEqual([p['device'] for p in sp.drop_tty_twins(as_dicts)], kept)
        lonely = [port('/dev/tty.usbserial-1')]                      # no cu. twin listed: kept as it is
        self.assertEqual(sp.drop_tty_twins(lonely), lonely)
        windows = [port('COM3'), port('COM5', 0x16C0, 0x0483)]
        self.assertEqual(sp.drop_tty_twins(windows), windows)

    def test_logger_first_puts_the_teensy_logger_first_and_keeps_the_rest_in_order(self):
        ordered = [p.device for p in sp.logger_first(MAC)]
        self.assertEqual(ordered, ['/dev/cu.usbmodem123456701', '/dev/cu.Bluetooth-Incoming-Port'])
        windows = [port('COM3'), port('COM7', 0x16C0, 0x048B), port('COM5', 0x16C0, 0x0483)]
        self.assertEqual([p.device for p in sp.logger_first(windows)], ['COM5', 'COM3', 'COM7'])
        no_teensy = [port('COM4'), port('COM3')]
        self.assertEqual(sp.logger_first(no_teensy), no_teensy)

    def test_help_text_names(self):
        self.assertEqual(sp.example_port('win32'), 'COM5')
        self.assertTrue(sp.example_port('darwin').startswith('/dev/cu.usbmodem'))
        self.assertEqual(sp.venv_python('win32'), '.venv\\Scripts\\python.exe')
        self.assertEqual(sp.venv_python('darwin'), '.venv/bin/python')


class WhereThePortListIsUsedTests(unittest.TestCase):
    def test_server_port_list_preselects_the_teensy_cu_device(self):
        with mock.patch('serial.tools.list_ports.comports', return_value=MAC):
            found = serial_acquisition.discover_ports()
        self.assertTrue(found['available'])
        self.assertEqual([p['device'] for p in found['ports']],
                         ['/dev/cu.usbmodem123456701', '/dev/cu.Bluetooth-Incoming-Port'])
        self.assertEqual(found['ports'][0]['vid'], 0x16C0)

    def test_bringup_ports_check_counts_one_teensy_on_a_mac(self):
        res = live.ports(lambda: MAC)
        found = next(c for c in res.checks if c.name == 'Teensy found')
        self.assertEqual(found.status, 'PASS')
        self.assertEqual(found.detail, '/dev/cu.usbmodem123456701 (USB 16C0:0483)')
        self.assertIn('--port /dev/cu.usbmodem123456701', res.next_step())
        self.assertIn(sp.venv_python(), res.next_step())

    def test_doctor_finds_one_logger_on_a_mac(self):
        probe = {'version': [3, 13, 9], 'packages': {}, 'ports_error': None,
                 'ports': [{'device': p.device, 'vid': p.vid, 'pid': p.pid, 'description': p.description} for p in MAC]}
        check = doctor.check_usb(probe)
        self.assertEqual(check.status, 'PASS')
        self.assertIn('/dev/cu.usbmodem123456701', check.detail)


if __name__ == '__main__':
    unittest.main()
