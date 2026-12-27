import hashlib
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from videotranslator.models.local_manifest import LocalModelManifest, ModelFile
from videotranslator.models.local_silero import resolve_installed_silero
from videotranslator.tts.local_contract import LocalTTSError, SILERO_VOICES


class SileroResolutionTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.payload = b'verified fake model'
        self.record = ModelFile('v5_6_ru.pt', 'https://example.com/model.pt',
                                len(self.payload), hashlib.sha256(self.payload).hexdigest())
        self.manifest = LocalModelManifest('silero', 'v5_6_ru', 'test', 'https://example.com',
                                           'fixture only', (self.record,))
        self.path = self.root / 'local_tts' / 'silero' / 'v5_6_ru' / self.record.name
        self.path.parent.mkdir(parents=True)
        self.path.write_bytes(self.payload)
        self.lookup = patch('videotranslator.models.local_silero.get_local_manifest', return_value=self.manifest)
        self.lookup.start()
        self.addCleanup(self.lookup.stop)

    def resolve(self, voice='aidar', accepted=True, cancelled=lambda: False):
        return resolve_installed_silero(self.root, voice, license_accepted=accepted, cancelled=cancelled)

    def assert_code(self, code, **kwargs):
        with self.assertRaises(LocalTTSError) as exc:
            self.resolve(**kwargs)
        self.assertEqual(exc.exception.code, code)

    def test_all_five_voice_ids_resolve_same_verified_model(self):
        for voice in SILERO_VOICES:
            with self.subTest(voice=voice):
                self.assertEqual(self.resolve(voice), (self.path, self.record))

    def test_consent_is_explicit_boolean(self):
        for value in (False, None, 'true', 1):
            with self.subTest(value=value):
                self.assert_code('LICENSE_REQUIRED', accepted=value)

    def test_unknown_voice_rejected(self):
        self.assert_code('UNSUPPORTED', voice='../aidar')

    def test_missing_model_never_creates_file(self):
        self.path.unlink()
        self.assert_code('MODEL_MISSING')
        self.assertFalse(self.path.exists())

    def test_tampered_same_size_model(self):
        self.path.write_bytes(b'x' * len(self.payload))
        self.assert_code('MODEL_INTEGRITY')

    def test_cancel_before_and_during_verification(self):
        self.assert_code('CANCELLED', cancelled=lambda: True)
        stopped = False
        def verify(*args, **kwargs):
            nonlocal stopped
            stopped = True
            return False
        with patch('videotranslator.models.local_silero.verify_model_file', side_effect=verify):
            self.assert_code('CANCELLED', cancelled=lambda: stopped)

    def test_linked_model_rejected(self):
        target = self.root / 'elsewhere.pt'
        target.write_bytes(self.payload)
        self.path.unlink()
        try:
            self.path.symlink_to(target)
        except OSError:
            self.skipTest('symlink creation unavailable')
        self.assert_code('MODEL_INTEGRITY')
