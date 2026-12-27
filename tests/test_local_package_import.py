import hashlib
import io
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from videotranslator.models.local_manifest import ModelFile
from videotranslator.models.manager_v8 import RuntimeModelManager
from videotranslator.tts.local_contract import LocalTTSError


class LocalPackageImportTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        root = Path(self.tmp.name)
        self.source = root / 'source'
        self.source.mkdir()
        self.manager = RuntimeModelManager(root / 'store')
        self.target = self.manager.root / 'local_tts' / 'silero' / 'v5_6_ru'
        self.data = b'verified synthetic model'
        self.record = ModelFile('v5_6_ru.pt', 'https://example.invalid/model',
                                len(self.data), hashlib.sha256(self.data).hexdigest())
        self.path = self.source / self.record.name
        self.path.write_bytes(self.data)

    def install(self, **kwargs):
        with patch('videotranslator.models.local_packages.package_records', return_value=(self.record,)):
            return self.manager.prepare_local_package('silero', 'v5_6_ru',
                source_dir=self.source, **kwargs)

    def test_import_verified(self):
        result = self.install(license_accepted=True)
        self.assertEqual((self.target / self.record.name).read_bytes(), self.data)
        self.assertEqual(result['model_files'], 'verified')
        self.assertFalse(result['ready'])
        self.assertEqual(self.path.read_bytes(), self.data)

    def test_explicit_consent(self):
        for value in (False, 'true', 1):
            with self.assertRaises(LocalTTSError) as exc:
                self.install(license_accepted=value)
            self.assertEqual(exc.exception.code, 'LICENSE_REQUIRED')
        self.assertFalse(self.target.exists())

    def test_invalid_hash_preserves_active(self):
        self.install(license_accepted=True)
        self.path.write_bytes(b'x' * len(self.data))
        with self.assertRaises(LocalTTSError):
            self.install(license_accepted=True)
        self.assertEqual((self.target / self.record.name).read_bytes(), self.data)

    def test_cancel_before_publication(self):
        def progress(done, total):
            stopped[0] = True
        stopped = [False]
        with self.assertRaises(LocalTTSError) as exc:
            self.install(license_accepted=True, cancelled=lambda: stopped[0], progress_cb=progress)
        self.assertEqual(exc.exception.code, 'CANCELLED')
        self.assertFalse(self.target.exists())
        self.install(license_accepted=True)
        self.assertTrue(self.target.is_dir())

    def test_no_space(self):
        with patch('videotranslator.models.local_packages.shutil.disk_usage', return_value=type('Disk', (), {'free': 0})()):
            with self.assertRaises(LocalTTSError) as exc:
                self.install(license_accepted=True)
        self.assertEqual(exc.exception.code, 'OUTPUT_FAILED')
        self.assertFalse(self.target.exists())

    def test_unknown_engine_path(self):
        with self.assertRaises(LocalTTSError):
            self.manager.prepare_local_package('../escape', 'v5_6_ru', source_dir=self.source, license_accepted=True)
        self.assertFalse(self.target.exists())

    def test_linked_source(self):
        other = self.source / 'other'
        self.path.rename(other)
        try:
            self.path.symlink_to(other)
        except OSError:
            self.skipTest('symlink creation unavailable')
        with self.assertRaises(LocalTTSError):
            self.install(license_accepted=True)
        self.assertFalse(self.target.exists())

    def test_unrelated_store_directory_is_not_deleted(self):
        self.target.mkdir(parents=True)
        unrelated = self.target / 'user.txt'
        unrelated.write_bytes(b'keep')
        with self.assertRaises(LocalTTSError):
            self.install(license_accepted=True)
        self.assertEqual(unrelated.read_bytes(), b'keep')

    def test_status_and_remove(self):
        with patch('videotranslator.models.local_packages.package_records', return_value=(self.record,)):
            self.assertEqual(self.manager.local_package_status('silero', 'v5_6_ru')['model_files'], 'missing')
            self.install(license_accepted=True)
            status = self.manager.local_package_status('silero', 'v5_6_ru')
            self.assertEqual(status['model_files'], 'verified')
            self.assertFalse(status['ready'])
            (self.target / self.record.name).write_bytes(b'bad')
            self.assertEqual(self.manager.local_package_status('silero', 'v5_6_ru')['model_files'], 'invalid')
            self.assertTrue(self.manager.remove_local_package('silero', 'v5_6_ru'))
            self.assertFalse(self.manager.remove_local_package('silero', 'v5_6_ru'))
            self.assertEqual(self.path.read_bytes(), self.data)

    def test_multi_file_bundle(self):
        second = ModelFile('config.json', 'https://example.invalid/config', 2, hashlib.sha256(b'{}').hexdigest())
        (self.source / second.name).write_bytes(b'{}')
        with patch('videotranslator.models.local_packages.package_records', return_value=(self.record, second)):
            result = self.manager.prepare_local_package('xtts', 'v2.0.2', source_dir=self.source, license_accepted=True)
            self.assertEqual(result['model_files'], 'verified')
            target = self.manager.root / 'local_tts' / 'xtts' / 'v2.0.2'
            self.assertEqual((target / second.name).read_bytes(), b'{}')
            (self.source / second.name).write_bytes(b'xx')
            with self.assertRaises(LocalTTSError):
                self.manager.prepare_local_package('xtts', 'v2.0.2', source_dir=self.source, license_accepted=True)
            self.assertEqual((target / second.name).read_bytes(), b'{}')

    def test_download_size_and_redirect(self):
        class Response(io.BytesIO):
            def geturl(self):
                return url[0]
        url = ['https://example.invalid/model']
        with patch('videotranslator.models.local_packages.package_records', return_value=(self.record,)), patch('videotranslator.models.local_packages.urllib.request.build_opener') as opener:
            opener.return_value.open.side_effect = lambda *a, **k: Response(self.data + b'extra')
            with self.assertRaises(LocalTTSError) as exc:
                self.manager.prepare_local_package('silero', 'v5_6_ru', license_accepted=True)
            self.assertEqual(exc.exception.code, 'MODEL_INTEGRITY')
            self.assertFalse(self.target.exists())
            opener.return_value.open.side_effect = lambda *a, **k: Response(self.data)
            url[0] = 'http://example.invalid/model'
            with self.assertRaises(LocalTTSError):
                self.manager.prepare_local_package('silero', 'v5_6_ru', license_accepted=True)
            self.assertFalse(self.target.exists())
            url[0] = 'https://example.invalid/model'
            result = self.manager.prepare_local_package('silero', 'v5_6_ru', license_accepted=True)
            self.assertEqual(result['model_files'], 'verified')
