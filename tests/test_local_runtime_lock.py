import hashlib
from pathlib import Path
import tempfile
import unittest
import zipfile

from tools.lock_local_tts_runtime import build_lock


class LocalRuntimeLockTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)

    def wheel(self, filename, name='Demo', version='1.0', license_id='MIT'):
        path = self.root / filename
        with zipfile.ZipFile(path, 'w') as archive:
            archive.writestr(f'{name}-{version}.dist-info/METADATA',
                f'Metadata-Version: 2.4\nName: {name}\nVersion: {version}\nLicense-Expression: {license_id}\n\n')
        return path

    def test_digest_and_license_metadata(self):
        path = self.wheel('Demo-1.0-py3-none-any.whl')
        rows, lock = build_lock(self.root)
        digest = hashlib.sha256(path.read_bytes()).hexdigest()
        self.assertEqual(lock, f'demo==1.0 --hash=sha256:{digest}\n')
        self.assertEqual(rows[0]['license_expression'], 'MIT')
        self.assertEqual(rows[0]['filename'], path.name)

    def test_reject_duplicate_distribution(self):
        self.wheel('Demo-1.0-py3-none-any.whl')
        self.wheel('Demo-1.0-cp312-cp312-win_amd64.whl')
        with self.assertRaises(ValueError):
            build_lock(self.root)

    def test_reject_empty_and_non_wheel(self):
        with self.assertRaises(ValueError):
            build_lock(self.root)
        self.wheel('Demo-1.0-py3-none-any.whl')
        (self.root / 'unknown.tar.gz').write_bytes(b'')
        with self.assertRaises(ValueError):
            build_lock(self.root)

    def test_reject_identity_mismatch(self):
        self.wheel('Demo-1.0-py3-none-any.whl', version='2.0')
        with self.assertRaises(ValueError):
            build_lock(self.root)
