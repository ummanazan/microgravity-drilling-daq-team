import json
import socket
import tempfile
import time
import unittest
from contextlib import contextmanager
from pathlib import Path

try:
    import serial  # noqa: F401  (pyserial 3.5 provides the socket:// loopback transport used below)
except ImportError as error:
    # Fail loudly: a skipped serial suite once hid an untested reader (found 2026-11-15).
    raise ImportError('pyserial 3.5 is required for the serial acquisition tests. Run the suite with the project '
                      'environment: .venv/Scripts/python.exe -m unittest discover -s tests') from error

ROOT=Path(__file__).resolve().parents[1]
TMP=ROOT/'.test-tmp';TMP.mkdir(exist_ok=True)

class SerialAcquisitionTests(unittest.TestCase):
    def test_passive_os_stream_is_validated_recorded_and_exported(self):
        from portable_daq import RunStore
        from daq_settings import Settings
        from serial_acquisition import SerialAcquisition
        import serial
        with tempfile.TemporaryDirectory(dir=TMP) as folder:
            store=RunStore(Path(folder))
            listener=socket.socket();listener.bind(('127.0.0.1',0));listener.listen(1);listener.settimeout(3)
            factory=lambda port,settings:serial.serial_for_url('socket://127.0.0.1:'+str(listener.getsockname()[1]),timeout=.05)
            reader=SerialAcquisition(store,Settings(),port_provider=lambda:[{'device':'test-fixture'}],transport_factory=factory)
            peer=None
            try:
                reader.command('connect',{'port':'test-fixture','confirm_safe_open':True,'project':'microgravity'})
                peer,_=listener.accept()
                hello={'type':'hello','protocol':'orbital-daq/1','device_id':'fixture-only','boot_id':'boot-1','firmware':'test-only',
                       'provenance':'SYNTHETIC','channels':[{'id':'axial_force','name':'Axial force','unit':'N','rate_hz':20}]}
                wire=(json.dumps(hello)+'\n').encode()
                peer.sendall(wire[:20]);peer.sendall(wire[20:])
                self.wait(lambda:reader.snapshot()['manifest'] is not None)
                reader.command('start_recording',{'duration':2})
                run_id=reader.snapshot()['run_id']
                for sequence in [10,11]:
                    peer.sendall((json.dumps({'type':'sample','boot_id':'boot-1','sequence':sequence,'timestamp_us':1000000+(sequence-10)*50000,'values':{'axial_force':float(sequence)}})+'\n').encode())
                self.wait(lambda:len(store.get(run_id)['frames'])==2)
                reader.command('stop_recording',{})
                run=store.get(run_id)
                self.assertEqual(run['provenance'],'SYNTHETIC')
                self.assertEqual([f['t'] for f in run['frames']],[0,.05])
                self.assertEqual(run['frames'][1]['values']['axial_force'],11)
                self.assertIn('axial_force,11.0,N',store.export_csv(run_id))
                self.assertTrue((Path(folder)/run_id/'source-wire.jsonl').exists())
                self.assertEqual(run['controller']['device_id'],'fixture-only')
                self.assertFalse(reader.snapshot()['actuation_enabled'])
                # socket transport would expose any unintended serial payload written by the reader.
                peer.settimeout(.1)
                with self.assertRaises(socket.timeout):peer.recv(1)
            finally:
                reader.close();store.close();listener.close()
                if peer:peer.close()

    @contextmanager
    def stream(self,settings=None):
        import serial
        from serial_acquisition import SerialAcquisition
        from portable_daq import RunStore
        from daq_settings import Settings
        with tempfile.TemporaryDirectory(dir=TMP) as folder:
            store=RunStore(Path(folder));listener=socket.socket();listener.bind(('127.0.0.1',0));listener.listen(1)
            factory=lambda port,config:serial.serial_for_url('socket://127.0.0.1:'+str(listener.getsockname()[1]),timeout=.02)
            reader=SerialAcquisition(store,settings or Settings(),port_provider=lambda:[{'device':'test-fixture'}],transport_factory=factory)
            peer=None
            try:
                reader.command('connect',{'port':'test-fixture','confirm_safe_open':True})
                peer,_=listener.accept()
                yield reader,peer,store
            finally:
                reader.close();store.close();listener.close()
                if peer:peer.close()

    def hello(self):
        return {'type':'hello','protocol':'orbital-daq/1','device_id':'fixture-only','boot_id':'boot-1','firmware':'test-only',
                'provenance':'LIVE','channels':[{'id':'axial_force','unit':'N','rate_hz':20}]}

    def send(self,peer,packet):
        peer.sendall((json.dumps(packet)+'\n').encode())

    def test_periodic_identical_hello_preserves_recording_and_clock(self):
        with self.stream() as (reader,peer,store):
            self.send(peer,self.hello());self.wait(lambda:reader.snapshot()['manifest'] is not None)
            reader.command('start_recording',{})
            self.send(peer,{'type':'sample','boot_id':'boot-1','sequence':1,'timestamp_us':100,'values':{'axial_force':1}})
            self.wait(lambda:len(store.get(reader.run_id)['frames'])==1)
            self.send(peer,self.hello())
            self.send(peer,{'type':'sample','boot_id':'boot-1','sequence':2,'timestamp_us':50100,'values':{'axial_force':2}})
            self.wait(lambda:len(reader.snapshot()['raw_preview'])>=4)
            self.assertTrue(reader.snapshot()['recording'])
            self.assertEqual(len(store.get(reader.run_id)['frames']),2)
            self.assertEqual(store.get(reader.run_id)['provenance'],'LIVE')

    def test_disconnect_never_leaves_last_channel_values_marked_valid(self):
        with self.stream() as (reader,peer,store):
            self.send(peer,self.hello());self.wait(lambda:reader.snapshot()['manifest'] is not None)
            self.send(peer,{'type':'sample','boot_id':'boot-1','sequence':1,'timestamp_us':10,'values':{'axial_force':1}})
            self.wait(lambda:reader.snapshot()['channels'][0]['state']=='valid')
            reader.command('disconnect',{})
            self.assertEqual(reader.snapshot()['channels'][0]['state'],'disconnected')

    def test_missing_confirmation_and_actuator_commands_are_rejected(self):
        from serial_acquisition import SerialAcquisition
        from portable_daq import RunStore
        with tempfile.TemporaryDirectory(dir=TMP) as folder:
            reader=SerialAcquisition(RunStore(Path(folder)),port_provider=lambda:[])
            for action,params in [('connect',{'port':'COM3'}),('connect',{'port':'socket://bad','confirm_safe_open':True}),('arm',{}),('flash',{}),('start_drilling',{})]:
                with self.assertRaises(ValueError):reader.command(action,params)

    def test_boot_change_interrupts_capture_without_automatic_restart(self):
        with self.stream() as (reader,peer,store):
            self.send(peer,self.hello());self.wait(lambda:reader.snapshot()['manifest'] is not None)
            reader.command('start_recording',{})
            run_id=reader.run_id
            self.send(peer,{'type':'sample','boot_id':'new-boot','sequence':1,'timestamp_us':1,'values':{'axial_force':1}})
            self.wait(lambda:reader.snapshot()['state']=='WAITING_MANIFEST')
            self.assertEqual(store.get(run_id)['status'],'interrupted')
            self.assertFalse(reader.snapshot()['recording'])

    def test_manifest_and_stream_timeouts_do_not_report_healthy_capture(self):
        from daq_settings import Settings
        with self.stream(Settings(manifest_timeout=.15,heartbeat_timeout=.15)) as (reader,peer,store):
            self.wait(lambda:reader.snapshot()['state']=='ERROR')
            self.assertFalse(reader.snapshot()['recording'])
        with self.stream(Settings(heartbeat_timeout=.15)) as (reader,peer,store):
            self.send(peer,self.hello());self.wait(lambda:reader.snapshot()['manifest'] is not None)
            reader.command('start_recording',{})
            self.send(peer,{'type':'sample','boot_id':'boot-1','sequence':1,'timestamp_us':10,'values':{'axial_force':1}})
            self.wait(lambda:reader.snapshot()['state']=='STALE')
            self.assertEqual(store.get(reader.run_id)['status'],'disconnected')

    def test_backwards_source_clock_interrupts_even_if_boot_id_was_reused(self):
        with self.stream() as (reader,peer,store):
            self.send(peer,self.hello());self.wait(lambda:reader.snapshot()['manifest'] is not None)
            reader.command('start_recording',{})
            run_id=reader.run_id
            self.send(peer,{'type':'sample','boot_id':'boot-1','sequence':10,'timestamp_us':1000000,'values':{'axial_force':1}})
            self.wait(lambda:len(store.get(run_id)['frames'])==1)
            self.send(peer,{'type':'sample','boot_id':'boot-1','sequence':11,'timestamp_us':100,'values':{'axial_force':2}})
            self.wait(lambda:reader.snapshot()['state']=='WAITING_MANIFEST')
            self.assertFalse(reader.snapshot()['recording'])
            self.assertEqual(store.get(run_id)['status'],'interrupted')

    def test_hello_heartbeat_does_not_hide_missing_sample_stream(self):
        from daq_settings import Settings
        with self.stream(Settings(heartbeat_timeout=.15)) as (reader,peer,store):
            self.send(peer,self.hello());self.wait(lambda:reader.snapshot()['manifest'] is not None)
            reader.command('start_recording',{})
            self.send(peer,{'type':'sample','boot_id':'boot-1','sequence':1,'timestamp_us':10,'values':{'axial_force':1}})
            self.wait(lambda:len(store.get(reader.run_id)['frames'])==1)
            for _ in range(12):
                self.send(peer,self.hello());time.sleep(.04)
            self.assertFalse(reader.snapshot()['recording'])
            self.assertTrue(all(c['state']=='stale' for c in reader.snapshot()['channels']))

    def test_oversize_line_discards_until_delimiter_before_resynchronizing(self):
        from daq_settings import Settings
        with self.stream(Settings(max_frame_bytes=1024)) as (reader,peer,store):
            self.send(peer,self.hello());self.wait(lambda:reader.snapshot()['manifest'] is not None)
            peer.sendall(b'x'*4096);time.sleep(.1)
            packet={'type':'sample','boot_id':'boot-1','sequence':1,'timestamp_us':10,'values':{'axial_force':1}}
            self.send(peer,packet);time.sleep(.1)
            self.assertEqual(reader.snapshot()['channels'][0]['state'],'missing')
            self.send(peer,packet)
            self.wait(lambda:reader.snapshot()['channels'][0]['state']=='valid')

    def wait(self,condition,timeout=3):
        deadline=time.monotonic()+timeout
        while not condition():
            if time.monotonic()>deadline:self.fail('Timed out waiting for stream state')
            time.sleep(.02)
