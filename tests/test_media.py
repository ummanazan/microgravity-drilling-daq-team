import io
import tempfile
import unittest
from pathlib import Path
from portable_daq import RunStore

TEMP_ROOT=Path(__file__).resolve().parents[1]/'.test-tmp'
TEMP_ROOT.mkdir(exist_ok=True)

class MediaTests(unittest.TestCase):
    def test_attach_and_sync_run_linked_local_media(self):
        from media_store import attach_video, set_offset, media_path
        with tempfile.TemporaryDirectory(dir=TEMP_ROOT) as folder:
            store=RunStore(Path(folder))
            run=store.simulate('bench',duration=1)
            data=b'\x1aE\xdf\xa3'+b'fixture-container-bytes'*5
            media=attach_video(store,run['id'],io.BytesIO(data),len(data),'video/webm','test.webm')
            self.assertEqual(media_path(store,run['id'],media['id']).read_bytes(),data)
            set_offset(store,run['id'],media['id'],0.25)
            self.assertEqual(store.get(run['id'])['media'][0]['offset_s'],0.25)
            self.assertEqual(RunStore(Path(folder)).get(run['id'])['media'][0]['id'],media['id'])
            with self.assertRaises(ValueError): set_offset(store,run['id'],media['id'],float('nan'))
            with self.assertRaises(ValueError): attach_video(store,run['id'],io.BytesIO(b'not a video'),11,'video/webm','bad')
            with self.assertRaises((KeyError,ValueError)): media_path(store,'../bad',media['id'])
