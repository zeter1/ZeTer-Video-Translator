import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
import zipfile

from tools import probe_portable_xtts as probe


class PortableXTTSProbeTests(unittest.TestCase):
    def test_only_docopt_rebuild_can_change(self):
        rows = [('docopt', '0.6.2', 'docopt.whl', 'a', 1), ('torch', '2', 'torch.whl', 'b', 2)]
        actual = [dict(name=n, version=v, filename=f, sha256=s, size_bytes=z) for n,v,f,s,z in rows]
        self.assertFalse(probe.verify_rebuilt(rows, actual))
        actual[0]['sha256'] = 'c'
        self.assertTrue(probe.verify_rebuilt(rows, actual))
        actual[1]['sha256'] = 'd'
        with self.assertRaises(ValueError):
            probe.verify_rebuilt(rows, actual)
        with self.assertRaises(ValueError):
            probe.verify_rebuilt(rows, actual[:1])

    def test_archive_pin_and_relative_paths(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            source = root / 'python.zip'
            with zipfile.ZipFile(source, 'w') as archive:
                for name in ('python.exe', 'python312.dll', 'python312.zip', 'python312._pth', 'LICENSE.txt'):
                    archive.writestr(name, 'fixture')
            with self.assertRaises(ValueError):
                probe.unpack_python(source, root / 'runtime')
            with patch.object(probe, 'PYTHON_SHA', probe.digest(source)):
                probe.unpack_python(source, root / 'runtime')
            self.assertEqual((root / 'runtime/python312._pth').read_text(), 'python312.zip\n.\nLib/site-packages\nimport site\n')
            with zipfile.ZipFile(source, 'a') as archive:
                archive.writestr('../outside', 'unsafe')
            with patch.object(probe, 'PYTHON_SHA', probe.digest(source)), self.assertRaises(ValueError):
                probe.unpack_python(source, root / 'bad')
            self.assertFalse((root / 'bad').exists())

    def test_exact_hash_requirements(self):
        self.assertEqual(probe.requirements([('torch','2+cpu','torch.whl','abc',12)]), 'torch==2+cpu --hash=sha256:abc\n')

    def test_private_environment_supports_windows_getpass_and_cache(self):
        import getpass
        import os
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            home = root / 'home'
            runtime = root / 'runtime'
            env = probe.private_runtime_env(runtime, home, {'SystemRoot': str(root / 'Windows'),
                'USERNAME': 'actual-user', 'HF_TOKEN': 'secret', 'TORCHINDUCTOR_CACHE_DIR': 'foreign'})
            with patch.dict(os.environ, env, clear=True):
                self.assertEqual(getpass.getuser(), 'zeter-local-tts')
            self.assertEqual(env['TORCHINDUCTOR_CACHE_DIR'], str(home / 'torchinductor'))
            self.assertEqual(env['HF_HOME'], str(home / 'hf'))
            self.assertNotIn('HF_TOKEN', env)
            self.assertNotIn('PYTHONPATH', env)

    def test_inventory_reads_actual_notice_and_native_bytes(self):
        import hashlib
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            with zipfile.ZipFile(root / 'fixture.whl', 'w') as archive:
                archive.writestr('fixture.dist-info/licenses/LICENSE', 'MIT fixture')
                archive.writestr('fixture/native.dll', b'native fixture')
                archive.writestr('fixture/code.py', 'not evidence')
            row, = probe.wheel_license_inventory(root)
            notice, = row['notices']
            dll, = row['native']
            self.assertEqual(notice['text'], 'MIT fixture')
            self.assertEqual(dll['sha256'], hashlib.sha256(b'native fixture').hexdigest())
