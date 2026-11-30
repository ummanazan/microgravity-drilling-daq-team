import csv
import importlib
import io
import os
import tempfile
import time
import unittest
from unittest.mock import patch
from pathlib import Path

TEMP_ROOT = Path(os.environ.get('TMPDIR') or Path(__file__).resolve().parents[1] / '.test-tmp')
TEMP_ROOT.mkdir(parents=True, exist_ok=True)
tempfile.tempdir = str(TEMP_ROOT)


class FirstRunTests(unittest.TestCase):
    def test_declared_slow_channels_use_their_own_freshness_window(self):
        daq = importlib.import_module('portable_daq')
        with tempfile.TemporaryDirectory() as folder:
            run=daq.RunStore(Path(folder)).simulate('bench',duration=1)
            run['config']['channels'][0]['rate_hz']=.1
            for frame in run['frames'][1:]:frame['values'].pop('temperature')
            self.assertEqual(daq.health(run,1)['channels'][0]['state'],'valid')

    def test_synthetic_run_round_trips_and_export_is_deterministic(self):
        daq = importlib.import_module('portable_daq')
        with tempfile.TemporaryDirectory() as folder:
            store = daq.RunStore(Path(folder))
            run = store.simulate('microgravity', duration=2, seed=7)
            self.assertEqual(run['provenance'], 'SYNTHETIC')
            self.assertEqual(run['status'], 'complete')
            self.assertGreater(len(run['frames']), 1)
            self.assertEqual(store.get(run['id']), run)
            exported = store.export_csv(run['id'])
            self.assertEqual(exported, store.export_csv(run['id']))
            rows = list(csv.DictReader(io.StringIO(exported)))
            expected = sum(len(frame['values']) for frame in run['frames'])
            self.assertEqual(len(rows), expected)
            self.assertEqual(rows[0]['provenance'], 'SYNTHETIC')
            reloaded = daq.RunStore(Path(folder))
            self.assertEqual(reloaded.get(run['id'])['frames'], run['frames'])
            self.assertEqual(reloaded.export_csv(run['id']), exported)

    def test_faults_are_visible_and_seek_does_not_keep_future_alerts(self):
        daq = importlib.import_module('portable_daq')
        with tempfile.TemporaryDirectory() as folder:
            store = daq.RunStore(Path(folder))
            for fault in ['gap', 'malformed', 'stale', 'disconnect']:
                with self.subTest(fault=fault):
                    run = store.simulate('microgravity', duration=2, fault=fault)
                    self.assertTrue(daq.health(run, run['duration'])['alerts'])
                    self.assertEqual(daq.health(run, 0.1)['alerts'], [])
                    self.assertEqual(store.get(run['id'])['provenance'], 'SYNTHETIC')

    def test_simulated_acquisition_arrives_over_time_without_hardware(self):
        daq = importlib.import_module('portable_daq')
        with tempfile.TemporaryDirectory() as folder:
            store = daq.RunStore(Path(folder))
            run = store.start('bench', duration=0.3, speed=1)
            first = len(store.get(run['id'])['frames'])
            deadline = time.monotonic() + 3
            while store.get(run['id'])['status'] == 'acquiring' and time.monotonic() < deadline:
                time.sleep(0.02)
            final = store.get(run['id'])
            self.assertEqual(final['status'], 'complete')
            self.assertGreater(len(final['frames']), first)
            self.assertEqual(final['config']['id'], 'bench')
            self.assertNotIn('depth', final['frames'][0]['values'])

    def test_recording_failure_is_not_reported_healthy(self):
        daq = importlib.import_module('portable_daq')
        with tempfile.TemporaryDirectory() as folder:
            store = daq.RunStore(Path(folder))
            with patch.object(store, '_persist_frame', side_effect=OSError('disk full')):
                run = store.simulate('bench', duration=1)
            self.assertEqual(run['status'], 'recording_error')
            self.assertIn('recording_error', [a['code'] for a in daq.health(run, 1)['alerts']])

    def test_import_round_trip_preserves_values_units_and_provenance(self):
        daq = importlib.import_module('portable_daq')
        with tempfile.TemporaryDirectory() as folder:
            store = daq.RunStore(Path(folder))
            run = store.simulate('bench', duration=1)
            copy = store.import_csv('bench', store.export_csv(run['id']))
            self.assertEqual(run['frames'], copy['frames'])
            self.assertEqual(copy['provenance'], 'SYNTHETIC')
            invalid = store.export_csv(run['id']).replace('degC', 'N')
            with self.assertRaises(ValueError):
                store.import_csv('bench', invalid)

    def test_shutdown_stops_workers_and_writes_final_run(self):
        daq = importlib.import_module('portable_daq')
        with tempfile.TemporaryDirectory() as folder:
            store = daq.RunStore(Path(folder))
            run = store.start('bench', duration=2)
            store.close()
            self.assertEqual(store.get(run['id'])['status'], 'stopped')
            self.assertEqual(daq.RunStore(Path(folder)).get(run['id'])['status'], 'stopped')

    def test_wire_parser_rejects_nonfinite_out_of_order_and_malformed_frames(self):
        daq = importlib.import_module('portable_daq')
        with tempfile.TemporaryDirectory() as folder:
            store = daq.RunStore(Path(folder))
            run = store._create('bench', duration=1)
            self.assertTrue(store.accept_wire(run['id'], '{"sequence":0,"t":0,"values":{"temperature":22}}', 0))
            for wire in ['{broken:', '{"sequence":1,"t":0.05,"values":{"temperature":NaN}}',
                         '{"sequence":0,"t":0,"values":{"temperature":23}}',
                         '{"sequence":2,"t":0.1,"values":{"unknown":9}}']:
                self.assertFalse(store.accept_wire(run['id'], wire, 0.1))
            self.assertEqual(len(store.get(run['id'])['frames']), 1)
            self.assertEqual(len(store.get(run['id'])['events']), 4)
            # Writes go through the run's background writer; flush is the barrier before reading files.
            self.assertTrue(store.flush(run['id']))
            self.assertTrue((Path(folder) / run['id'] / 'rejected.jsonl').exists())
            store.close()

    def test_interrupted_run_recovers_raw_samples_and_persisted_events(self):
        daq = importlib.import_module('portable_daq')
        with tempfile.TemporaryDirectory() as folder:
            store = daq.RunStore(Path(folder))
            run = store._create('bench', duration=1)
            store.accept_wire(run['id'], '{"sequence":0,"t":0,"values":{"temperature":22}}', 0)
            store._event(run, 0, 'annotation', 'Persisted before crash')
            # A crash can lose at most what the writer has not flushed yet (flush interval); the
            # barrier makes this test about recovery, not about that window.
            self.assertTrue(store.flush(run['id']))
            recovered = daq.RunStore(Path(folder)).get(run['id'])
            self.assertEqual(recovered['status'], 'interrupted')
            self.assertEqual(len(recovered['frames']), 1)
            self.assertIn('Persisted before crash', [e['message'] for e in recovered['events']])
            store.close()

    def test_reproducible_model_and_missing_samples_are_not_filled(self):
        daq = importlib.import_module('portable_daq')
        with tempfile.TemporaryDirectory() as folder:
            store = daq.RunStore(Path(folder))
            first = store.simulate('bench', duration=1, seed=33)
            second = store.simulate('bench', duration=1, seed=33)
            self.assertEqual(first['frames'], second['frames'])
            broken = store.simulate('bench', duration=1, seed=33, fault='stale')
            last = broken['frames'][-1]
            self.assertNotIn('temperature', last['values'])
            info = daq.health(broken, 1)
            self.assertEqual(info['channels'][0]['state'], 'stale')

    def test_mixed_run_csv_is_rejected_and_annotations_are_bounded(self):
        daq = importlib.import_module('portable_daq')
        with tempfile.TemporaryDirectory() as folder:
            store = daq.RunStore(Path(folder))
            run = store.simulate('bench', duration=1)
            text = store.export_csv(run['id'])
            lines = text.splitlines()
            lines[-1] = lines[-1].replace(run['id'], 'a' * 32)
            with self.assertRaises(ValueError):
                store.import_csv('bench', '\n'.join(lines))
            for t, note in [(float('nan'), 'bad'), (2, 'outside'), (0, ''), (0, 'x' * 241)]:
                with self.assertRaises(ValueError):
                    store.annotate(run['id'], t, note)


if __name__ == '__main__':
    unittest.main()
