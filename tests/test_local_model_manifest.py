import hashlib
from pathlib import Path
import tempfile
import unittest
from dataclasses import replace

from videotranslator.models.local_manifest import (
    SILERO, ModelFile, get_local_manifest, verify_model_file,
)


class LocalModelManifestTests(unittest.TestCase):
    def test_pinned_silero_record(self):
        self.assertIs(get_local_manifest('silero', 'v5_6_ru'), SILERO)
        self.assertEqual(SILERO.files[0].size_bytes, 147664410)
        self.assertEqual(SILERO.files[0].sha256,
                         '04cc9b1d08ce38bcaa9d02c488d80d3e6806d17f7eaa7c95982f36a3cbf50b2e')
        self.assertEqual(SILERO.license_id, 'CC-BY-NC-SA-4.0')
        self.assertEqual(len(SILERO.files), 1)

    def test_unknown_versions_fail_closed(self):
        for engine, version in [('silero', 'latest'), ('xtts', 'v2.0.2'), ('f5', 'main')]:
            with self.subTest(engine=engine, version=version):
                with self.assertRaises(KeyError):
                    get_local_manifest(engine, version)

    def test_reject_invalid_file_records(self):
        file = SILERO.files[0]
        for changes in [{'name': '../model.pt'}, {'name': 'C:bad.pt'},
                        {'url': 'http://example.org/model.pt'}, {'sha256': 'x' * 64},
                        {'size_bytes': 0}, {'size_bytes': True}]:
            with self.subTest(changes=changes), self.assertRaises(ValueError):
                replace(file, **changes)

    def test_size_hash_and_cancel(self):
        data = b'PK\x03\x04demo'
        file = ModelFile('test.pt', 'https://example.org/test.pt', len(data),
                         hashlib.sha256(data).hexdigest())
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / file.name
            self.assertFalse(verify_model_file(path, file))
            path.write_bytes(data)
            self.assertTrue(verify_model_file(path, file))
            self.assertFalse(verify_model_file(path, file, cancelled=lambda: True))
            path.write_bytes(b'X' + data[1:])
            self.assertFalse(verify_model_file(path, file))
            path.write_bytes(data + b'X')
            self.assertFalse(verify_model_file(path, file))
