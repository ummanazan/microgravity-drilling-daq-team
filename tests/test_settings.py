import tempfile
import unittest
from pathlib import Path

ROOT=Path(__file__).resolve().parents[1]
TMP=ROOT/'.test-tmp';TMP.mkdir(exist_ok=True)

class SettingsTests(unittest.TestCase):
    def test_dotenv_environment_and_explicit_values_have_documented_precedence(self):
        from daq_settings import load_settings
        with tempfile.TemporaryDirectory(dir=TMP) as folder:
            root=Path(folder)
            (root/'.env').write_text('DAQ_PORT=8771\nDAQ_DATA_DIR="data records"\nDAQ_SERIAL_DTR=false\n')
            settings=load_settings(root,environ={'DAQ_PORT':'8772'})
            self.assertEqual(settings.port,8772)
            self.assertEqual(settings.data_dir,root/'data records')
            self.assertFalse(settings.dtr)
            with self.assertRaises(ValueError): load_settings(root,environ={'DAQ_HOST':'0.0.0.0'})
            with self.assertRaises(ValueError): load_settings(root,environ={'DAQ_PORT':'NaN'})
            with self.assertRaises(ValueError): load_settings(root,environ={'DAQ_SERIAL_DTR':'maybe'})
