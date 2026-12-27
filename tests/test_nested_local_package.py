"""Synthetic package transaction coverage; no real weights or network."""
import hashlib
from pathlib import Path
import shutil
import tempfile
import unittest
from unittest.mock import patch

from videotranslator.models.local_manifest import ModelFile
from videotranslator.models.manager_v8 import RuntimeModelManager
from videotranslator.tts.local_contract import LocalTTSError


class NestedLocalPackageTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.source = Path(tmp.name) / 'source'
        self.source.mkdir()
        self.manager = RuntimeModelManager(Path(tmp.name) / 'store')
        self.target = self.manager.root / 'local_tts' / 'silero' / 'v5_6_ru'
        self.data = b'synthetic nested package'

    def record(self, name):
        return ModelFile(name, 'https://example.invalid/file', len(self.data),
                         hashlib.sha256(self.data).hexdigest())

    def install(self, records, **kwargs):
        with patch('videotranslator.models.local_packages.package_records', return_value=records):
            return self.manager.prepare_local_package('silero', 'v5_6_ru',
                source_dir=self.source, license_accepted=True, **kwargs)

    def fixture(self):
        records = tuple(self.record(name) for name in ('config.json', 'speech_tokenizer/model.safetensors', 'speech_tokenizer/config.json'))
        for record in records:
            path = self.source / record.name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(self.data)
        return records

    def test_nested_import_status_remove(self):
        records = self.fixture()
        result = self.install(records)
        self.assertEqual(result['model_files'], 'verified')
        self.assertTrue(result['license_accepted'])
        self.assertFalse(result['ready'])
        for record in records:
            self.assertEqual((self.target / record.name).read_bytes(), self.data)
        with patch('videotranslator.models.local_packages.package_records', return_value=records):
            self.assertEqual(self.manager.local_package_status('silero', 'v5_6_ru')['model_files'], 'verified')
            self.assertTrue(self.manager.remove_local_package('silero', 'v5_6_ru'))
        self.assertFalse(self.target.exists())
        self.assertTrue((self.source / records[1].name).is_file())

    def test_nested_bad_hash_preserves_active(self):
        records = self.fixture()
        self.install(records)
        (self.source / records[1].name).write_bytes(b'bad')
        with self.assertRaises(LocalTTSError):
            self.install(records)
        self.assertEqual((self.target / records[1].name).read_bytes(), self.data)

    def test_nested_cancel_then_resume(self):
        records = self.fixture()
        stop = [False]
        def progress(done, total):
            stop[0] = done > len(self.data)
        with self.assertRaises(LocalTTSError) as exc:
            self.install(records, cancelled=lambda: stop[0], progress_cb=progress)
        self.assertEqual(exc.exception.code, 'CANCELLED')
        self.assertFalse(self.target.exists())
        self.assertEqual(self.install(records)['model_files'], 'verified')

    def test_nested_unrelated_file_not_removed(self):
        records = self.fixture()
        self.install(records)
        foreign = self.target / 'speech_tokenizer/user.txt'
        foreign.write_bytes(b'keep')
        with patch('videotranslator.models.local_packages.package_records', return_value=records):
            with self.assertRaises(LocalTTSError):
                self.manager.remove_local_package('silero', 'v5_6_ru')
        self.assertEqual(foreign.read_bytes(), b'keep')

    def test_nested_source_symlink_rejected(self):
        records = self.fixture()
        folder = self.source / 'speech_tokenizer'
        other = self.source / 'other'
        folder.rename(other)
        try:
            folder.symlink_to(other, target_is_directory=True)
        except OSError:
            self.skipTest('directory symlink unavailable')
        with self.assertRaises(LocalTTSError):
            self.install(records)
        self.assertFalse(self.target.exists())

    def test_nested_store_symlink_rejected(self):
        records = self.fixture()
        self.install(records)
        folder = self.target / 'speech_tokenizer'
        shutil.rmtree(folder)
        other = self.source / 'speech_tokenizer'
        try:
            folder.symlink_to(other, target_is_directory=True)
        except OSError:
            self.skipTest('directory symlink unavailable')
        with patch('videotranslator.models.local_packages.package_records', return_value=records):
            with self.assertRaises(LocalTTSError):
                self.manager.remove_local_package('silero', 'v5_6_ru')
        self.assertEqual((other / 'config.json').read_bytes(), self.data)

    def test_path_aliases_and_reserved_names_rejected(self):
        for name in ('../x', 'a/../x', 'a//x', '/a/x', 'a\\x', 'a/CON.txt',
                     'NUL/x', 'a/COM1', 'a/LPT9.bin', 'a/PRN', 'a./x', 'a/x.',
                     'a/x ', 'a/x:stream', 'a/.hidden'):
            with self.subTest(name=name), self.assertRaises(ValueError):
                self.record(name)

    def test_manifest_collisions_fail_before_touching_store(self):
        for names in [('a', 'a/b'), ('a/b', 'A/c'), ('a/b', 'a/B'),
                      ('a', 'a.part'), ('a', 'a.part/b'), ('a/b', 'a/b'),
                      ('a/b', 'a/b.part')]:
            with self.subTest(names=names), self.assertRaises(LocalTTSError):
                self.install(tuple(self.record(name) for name in names))
        self.assertFalse(self.target.exists())

    def test_nested_backup_recovery(self):
        records = self.fixture()
        self.install(records)
        backup = self.manager._transaction_backup_path({'id': 'local-tts-silero', 'type': 'local_tts', 'engine': 'silero', 'source_revision': 'v5_6_ru'})
        self.target.rename(backup)
        with patch('videotranslator.models.local_packages.package_records', return_value=records):
            self.assertEqual(self.manager.recover_local_packages(), [])
            self.assertEqual(self.manager.local_package_status('silero', 'v5_6_ru')['model_files'], 'verified')
        self.assertFalse(backup.exists())
