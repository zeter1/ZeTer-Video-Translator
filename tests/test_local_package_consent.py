import hashlib
from pathlib import Path
import shutil
import tempfile
import unittest
from unittest.mock import patch

from videotranslator.models.local_manifest import ModelFile
from videotranslator.models.manager_v8 import RuntimeModelManager
from videotranslator.tts.local_contract import LocalTTSError


class LocalPackageConsentTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name) / 'store'
        self.source = Path(temp.name) / 'source'
        self.source.mkdir()
        self.data = b'synthetic verified bytes'
        self.record = ModelFile('v5_6_ru.pt', 'https://example.invalid/model', len(self.data),
                                hashlib.sha256(self.data).hexdigest())
        (self.source / self.record.name).write_bytes(self.data)
        mock = patch('videotranslator.models.local_packages.package_records', return_value=(self.record,))
        mock.start()
        self.addCleanup(mock.stop)
        self.manager = RuntimeModelManager(self.root)
        self.target = self.root / 'local_tts' / 'silero' / 'v5_6_ru'
        self.backup = self.target.with_name('.v5_6_ru.previous')
        self.receipt = self.target / '.license-consent.json'

    def install(self, **kwargs):
        return self.manager.prepare_local_package('silero', 'v5_6_ru', source_dir=self.source, **kwargs)

    def status(self, manager=None):
        return (manager or self.manager).local_package_status('silero', 'v5_6_ru')

    def test_explicit_consent_persisted_but_not_runtime_readiness(self):
        self.assertFalse(self.status()['license_accepted'])
        result = self.install(license_accepted=True)
        self.assertTrue(result['license_accepted'])
        self.assertFalse(result['ready'])
        self.assertTrue(self.status(RuntimeModelManager(self.root))['license_accepted'])
        self.assertTrue(self.manager.remove_local_package('silero', 'v5_6_ru'))
        self.assertFalse(self.status()['license_accepted'])

    def test_missing_corrupt_or_different_identity_receipt_fails_closed(self):
        self.install(license_accepted=True)
        raw = self.receipt.read_bytes()
        self.receipt.unlink()
        self.assertFalse(self.status()['license_accepted'])
        self.assertEqual(self.status()['model_files'], 'verified')
        for bad in (b'{}', b'x' * 8193, raw.replace(b'v5_6_ru', b'other'), raw.replace(b'true', b'1')):
            self.receipt.write_bytes(bad)
            self.assertFalse(self.status()['license_accepted'])
        self.receipt.write_bytes(raw)
        self.assertTrue(self.status()['license_accepted'])
        with patch('videotranslator.models.local_packages.package_records', return_value=(ModelFile(
                self.record.name, 'https://example.invalid/other', self.record.size_bytes, self.record.sha256),)):
            self.assertFalse(self.status()['license_accepted'])

    def test_failed_install_keeps_active_consent(self):
        self.install(license_accepted=True)
        raw = self.receipt.read_bytes()
        (self.source / self.record.name).write_bytes(b'bad')
        with self.assertRaises(LocalTTSError):
            self.install(license_accepted=True)
        self.assertEqual(self.receipt.read_bytes(), raw)
        self.assertTrue(self.status()['license_accepted'])

    def test_startup_restores_verified_backup_and_cleans_verified_commit(self):
        self.install(license_accepted=True)
        self.target.rename(self.backup)
        fresh = RuntimeModelManager(self.root)
        self.assertTrue(self.target.is_dir())
        self.assertFalse(self.backup.exists())
        self.assertTrue(self.status(fresh)['license_accepted'])
        shutil.copytree(self.target, self.backup)
        fresh = RuntimeModelManager(self.root)
        self.assertFalse(self.backup.exists())
        self.assertTrue(self.status(fresh)['license_accepted'])

    def test_deferred_recovery_can_be_cancelled_and_retried(self):
        self.install(license_accepted=True)
        self.target.rename(self.backup)
        fresh = RuntimeModelManager(self.root, defer_local_recovery=True)
        self.assertFalse(self.target.exists())
        self.assertTrue(self.backup.exists())
        from videotranslator.models.local_manifest import verify_model_file
        stopped = [False]

        def interrupted(path, record, cancelled=lambda: False):
            stopped[0] = True
            return verify_model_file(path, record, cancelled=cancelled)

        with patch('videotranslator.models.local_packages.verify_model_file', side_effect=interrupted):
            with self.assertRaises(LocalTTSError) as exc:
                fresh.recover_local_packages(cancelled=lambda: stopped[0])
        self.assertEqual(exc.exception.code, 'CANCELLED')
        self.assertFalse(self.target.exists())
        self.assertTrue(self.backup.exists())
        self.assertEqual(fresh.recover_local_packages(), [])
        self.assertTrue(self.status(fresh)['license_accepted'])
        self.assertFalse(self.backup.exists())

    def test_prepare_cancels_during_recovery_before_replacing_active(self):
        self.install(license_accepted=True)
        shutil.copytree(self.target, self.backup)
        stopped = [False]
        from videotranslator.models.local_manifest import verify_model_file

        def interrupted(path, record, cancelled=lambda: False):
            stopped[0] = True
            return verify_model_file(path, record, cancelled=cancelled)

        with patch('videotranslator.models.local_packages.verify_model_file', side_effect=interrupted):
            with self.assertRaises(LocalTTSError) as exc:
                self.install(license_accepted=True, cancelled=lambda: stopped[0])
        self.assertEqual(exc.exception.code, 'CANCELLED')
        self.assertEqual((self.target / self.record.name).read_bytes(), self.data)
        self.assertEqual((self.backup / self.record.name).read_bytes(), self.data)

    def test_background_recovery_reports_ambiguous_backup(self):
        self.install(license_accepted=True)
        shutil.copytree(self.target, self.backup)
        (self.target / self.record.name).write_bytes(b'bad')
        fresh = RuntimeModelManager(self.root, defer_local_recovery=True)
        self.assertEqual(fresh.recover_local_packages(), [{'engine': 'silero', 'code': 'MODEL_INTEGRITY'}])
        self.assertEqual((self.backup / self.record.name).read_bytes(), self.data)

    def test_startup_preserves_ambiguous_or_unrelated_paths(self):
        self.install(license_accepted=True)
        shutil.copytree(self.target, self.backup)
        (self.target / self.record.name).write_bytes(b'bad')
        RuntimeModelManager(self.root)
        self.assertTrue(self.backup.is_dir())
        self.assertEqual((self.backup / self.record.name).read_bytes(), self.data)
        with self.assertRaises(LocalTTSError):
            self.install(license_accepted=True)
        foreign = self.backup / 'user.txt'
        foreign.write_bytes(b'keep')
        RuntimeModelManager(self.root)
        self.assertEqual(foreign.read_bytes(), b'keep')


if __name__ == '__main__':
    unittest.main()
