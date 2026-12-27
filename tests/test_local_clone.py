import hashlib
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from videotranslator.tts.local_clone import stage_clone_inputs
from videotranslator.tts.local_contract import LocalTTSError


class CloneInputTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.model = self.root / 'model'
        self.model.mkdir()
        self.weight = self.model / 'weights.bin'
        self.weight.write_bytes(b'weights')
        self.reference = self.root / 'ref.wav'
        self.reference.write_bytes(b'reference')
        self.record = SimpleNamespace(name='weights.bin', size_bytes=7,
                                      sha256=hashlib.sha256(b'weights').hexdigest())

    def request(self, engine):
        return SimpleNamespace(engine=engine, model_version='test', model_sha256='a'*64,
                               reference_sha256=hashlib.sha256(b'reference').hexdigest(),
                               validate=lambda: None)

    def test_both_engines_stage_exact_bytes_and_cleanup(self):
        for engine in ('xtts', 'f5'):
            with self.subTest(engine=engine), patch('videotranslator.tts.local_clone.trusted_clone_files', return_value=('a'*64, (self.record,))):
                with stage_clone_inputs(self.request(engine), self.model, self.reference, scratch=self.root) as (model, reference):
                    self.assertNotEqual(model, self.model)
                    self.assertEqual((model / 'weights.bin').read_bytes(), b'weights')
                    self.assertEqual(reference.read_bytes(), b'reference')
                self.assertFalse(model.exists())
                self.assertFalse(reference.exists())

    def test_tampered_weights_and_reference_fail_closed(self):
        for engine in ('xtts', 'f5'):
            for tamper in ('weight', 'reference'):
                self.weight.write_bytes(b'weights' if tamper != 'weight' else b'corrupt')
                self.reference.write_bytes(b'reference' if tamper != 'reference' else b'changed')
                with self.subTest(engine=engine, tamper=tamper), patch('videotranslator.tts.local_clone.trusted_clone_files', return_value=('a'*64, (self.record,))):
                    with self.assertRaises(LocalTTSError) as exc:
                        with stage_clone_inputs(self.request(engine), self.model, self.reference, scratch=self.root):
                            self.fail('untrusted input exposed')
                    self.assertEqual(exc.exception.code, 'MODEL_INTEGRITY' if tamper == 'weight' else 'REFERENCE_REQUIRED')
                    self.assertEqual(set(self.root.iterdir()), {self.model, self.reference})

    def test_wrong_identity_and_cancel_fail_before_loading(self):
        for identity, cancelled, code in [('b'*64, False, 'MODEL_INTEGRITY'), ('a'*64, True, 'CANCELLED')]:
            with patch('videotranslator.tts.local_clone.trusted_clone_files', return_value=(identity, (self.record,))):
                with self.assertRaises(LocalTTSError) as exc:
                    with stage_clone_inputs(self.request('xtts'), self.model, self.reference, scratch=self.root, cancelled=lambda: cancelled):
                        self.fail('input exposed')
                self.assertEqual(exc.exception.code, code)
