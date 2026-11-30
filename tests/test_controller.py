import tempfile
import time
import unittest
from pathlib import Path

from portable_daq import RunStore

TEMP_ROOT = Path(__file__).resolve().parents[1] / '.test-tmp'
TEMP_ROOT.mkdir(exist_ok=True)


class VirtualOperationTests(unittest.TestCase):
    def test_connect_check_arm_and_record_virtual_drilling_sequence(self):
        from virtual_controller import VirtualController
        with tempfile.TemporaryDirectory(dir=TEMP_ROOT) as folder:
            store = RunStore(Path(folder))
            now = [100.0]
            control = VirtualController(store, clock=lambda:now[0], background=False)
            try:
                control.command('connect', {'project':'microgravity'})
                now[0] += 1
                control.tick()
                self.assertEqual(control.snapshot()['state'], 'CONNECTED')
                control.command('system_check', {})
                now[0] += 2
                control.tick()
                self.assertEqual(control.snapshot()['state'], 'READY')
                self.assertTrue(all(c['status'] == 'pass' for c in control.snapshot()['checks']))
                control.command('arm', {})
                control.command('start_drilling', {'duration':2, 'speed':10})
                deadline = time.monotonic() + 3
                while control.snapshot()['state'] == 'RUNNING' and time.monotonic() < deadline:
                    now[0] += 0.05
                    control.tick()
                    time.sleep(0.02)
                snapshot = control.snapshot()
                self.assertEqual(snapshot['state'], 'COMPLETE')
                run = store.get(snapshot['run_id'])
                self.assertEqual(run['status'], 'complete')
                self.assertTrue(any('FEED' in e['message'] for e in run['events']))
                self.assertEqual(snapshot['provenance'], 'SYNTHETIC')
                self.assertFalse(snapshot['hardware_enabled'])
            finally:
                control.close()
                store.close()

    def test_invalid_readiness_and_sensor_faults_block_or_abort(self):
        from virtual_controller import VirtualController
        with tempfile.TemporaryDirectory(dir=TEMP_ROOT) as folder:
            store = RunStore(Path(folder))
            now = [0.0]
            control = VirtualController(store,clock=lambda:now[0],background=False)
            try:
                for action in ['arm','start_drilling','system_check','abort']:
                    with self.assertRaises(ValueError):
                        control.command(action,{})
                control.command('connect',{})
                now[0] += 1; control.tick()
                control.command('configure_sensor',{'id':'axial','enabled':False})
                control.command('system_check',{})
                now[0] += 2; control.tick()
                self.assertEqual(control.snapshot()['state'],'CHECK_FAILED')
                with self.assertRaises(ValueError): control.command('arm',{})
                control.command('configure_sensor',{'id':'axial','enabled':True})
                control.command('system_check',{})
                now[0] += 2; control.tick()
                control.command('arm',{})
                control.command('start_drilling',{'duration':20})
                control.command('fault',{'id':'frame_imu','mode':'stale'})
                now[0] += 1; control.tick()
                snapshot = control.snapshot()
                self.assertEqual(snapshot['state'],'FAULT')
                self.assertEqual(store.get(snapshot['run_id'])['status'],'stopped')
                self.assertTrue(any('ABORT' in e['message'] for e in store.get(snapshot['run_id'])['events']))
            finally:
                control.close(); store.close()

    def test_new_runs_record_imu_orientation_and_virtual_retraction(self):
        with tempfile.TemporaryDirectory(dir=TEMP_ROOT) as folder:
            store = RunStore(Path(folder))
            run = store.simulate('microgravity',duration=2)
            self.assertIn('frame_roll',run['frames'][0]['values'])
            self.assertIn('drill_yaw',run['frames'][0]['values'])
            self.assertLess(run['frames'][-1]['values']['depth'],1)

    def test_frozen_imu_does_not_keep_producing_fresh_orientation(self):
        from virtual_controller import VirtualController
        with tempfile.TemporaryDirectory(dir=TEMP_ROOT) as folder:
            store=RunStore(Path(folder));now=[0.0]
            control=VirtualController(store,clock=lambda:now[0],background=False)
            try:
                control.command('connect',{});now[0]=1;control.tick()
                before=control.snapshot()['latest']['values']['frame_roll']
                control.command('fault',{'id':'frame_imu','mode':'stale'})
                now[0]+=0.2;control.tick()
                self.assertEqual(control.snapshot()['latest']['values']['frame_roll'],before)
            finally: control.close();store.close()


if __name__ == '__main__':
    unittest.main()
