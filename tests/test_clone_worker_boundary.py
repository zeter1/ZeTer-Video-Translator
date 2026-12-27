import hashlib
import os
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch
import wave
from dataclasses import replace

from videotranslator.models.local_manifest import ModelFile
from videotranslator.tts.clone_runtime import _clone_job, synthesize_clone_worker
from videotranslator.tts.local_clone import stage_clone_inputs, trusted_clone_files
from videotranslator.tts.local_contract import LocalTTSError, LocalTTSRequest


class CloneWorkerBoundaryTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.model = self.root / 'model'
        self.model.mkdir()
        self.scratch = self.root / 'scratch'
        self.scratch.mkdir()
        self.output = self.scratch / 'out.wav'
        self.reference = self.root / 'reference.wav'
        with wave.open(str(self.reference), 'wb') as stream:
            stream.setparams((1, 2, 24000, 0, 'NONE', 'not compressed'))
            stream.writeframes(b'\x01\x00' * 24000)
        payload = b'fake checkpoint'
        record = ModelFile('weights.bin', 'https://example.com/weights.bin', len(payload),
                           hashlib.sha256(payload).hexdigest())
        (self.model / record.name).write_bytes(payload)
        records = {('xtts', 'test'): (record,), ('f5', 'test'): (record,)}
        self.mock('videotranslator.tts.local_clone._RECORDS', new=records)
        env = patch.dict(os.environ)
        env.start()
        self.addCleanup(env.stop)
        self.version = self.mock('videotranslator.tts.clone_runtime.metadata.version',
                                 return_value='0.29.0')
        self.torch = Mock(return_value=SimpleNamespace())
        self.mock('videotranslator.tts.clone_runtime.importlib',
                  new=SimpleNamespace(import_module=self.torch))
        self.infer = Mock(return_value=[0.2, -0.2])
        self.xtts = self.mock('videotranslator.tts.clone_runtime._load_xtts', return_value=self.infer)
        self.f5 = self.mock('videotranslator.tts.clone_runtime._load_f5', return_value=self.infer)

    def mock(self, name, **kwargs):
        p = patch(name, **kwargs)
        self.addCleanup(p.stop)
        return p.start()

    def request(self, engine='xtts', **kwargs):
        digest, _ = trusted_clone_files(engine, 'test')
        request = LocalTTSRequest('Привет', 'ru', engine, 'reference', digest, 'test',
                                  license_accepted=True, device='cpu',
                                  reference_sha256=hashlib.sha256(self.reference.read_bytes()).hexdigest(),
                                  reference_authorized=True,
                                  reference_text='Текст образца' if engine == 'f5' else '')
        return replace(request, **kwargs)

    def job(self, request):
        return _clone_job(self.output, request, self.model, self.reference)

    def assert_code(self, code, request):
        with self.assertRaises(LocalTTSError) as exc:
            self.job(request)
        self.assertEqual(exc.exception.code, code)
        self.assertFalse(list(self.scratch.glob('.clone-*')))

    def test_real_request_and_staging_both_candidate_adapters(self):
        for engine, version, loader in (('xtts', '0.29.0', self.xtts), ('f5', '1.2.1', self.f5)):
            self.version.return_value = version
            self.job(self.request(engine))
            model, reference = loader.call_args.args[:2]
            self.assertNotEqual(model, self.model)
            self.assertNotEqual(reference, self.reference)
            self.assertFalse(model.exists())
            self.assertFalse(reference.exists())
            with wave.open(str(self.output), 'rb') as stream:
                self.assertEqual((stream.getnchannels(), stream.getsampwidth(), stream.getframerate()), (1, 2, 24000))
                self.assertEqual(stream.getnframes(), 2)
        self.assertEqual(os.environ['HF_HUB_OFFLINE'], '1')

    def test_tampered_weights_and_wrong_version_before_model_load(self):
        self.version.return_value = '0.0'
        self.assert_code('RUNTIME_MISSING', self.request())
        self.xtts.assert_not_called()
        (self.model / 'weights.bin').write_bytes(b'wrong')
        self.version.return_value = '0.29.0'
        self.assert_code('MODEL_INTEGRITY', self.request())
        self.xtts.assert_not_called()

    def test_silent_reference_and_oom(self):
        self.xtts.side_effect = MemoryError()
        self.assert_code('OUT_OF_MEMORY', self.request())
        self.xtts.side_effect = None
        self.xtts.reset_mock()
        with wave.open(str(self.reference), 'wb') as stream:
            stream.setparams((1, 2, 24000, 0, 'NONE', 'not compressed'))
            stream.writeframes(b'\x00\x00' * 24000)
        self.assert_code('REFERENCE_REQUIRED', self.request())
        self.xtts.assert_not_called()

    def test_large_text_and_transcript_rejected_before_staging(self):
        with patch('videotranslator.tts.clone_runtime.stage_clone_inputs') as stage:
            self.assert_code('UNSUPPORTED', self.request(text='ё' * 9000))
            self.assert_code('REFERENCE_TEXT_REQUIRED', self.request('f5', reference_text='ё' * 3000))
            stage.assert_not_called()

    def test_total_audio_cap(self):
        with patch('videotranslator.tts.clone_runtime._MAX_JOB_FRAMES', 1):
            self.assert_code('INVALID_AUDIO', self.request())

    def test_low_space_fails_before_copy(self):
        with patch('videotranslator.tts.local_clone.shutil.disk_usage', return_value=SimpleNamespace(free=0)), \
             patch('videotranslator.tts.local_clone._copy_checked') as copy:
            self.assert_code('OUTPUT_FAILED', self.request())
            copy.assert_not_called()

    def test_cancel_before_staging_and_gpu_rejected(self):
        with self.assertRaises(LocalTTSError) as exc:
            with stage_clone_inputs(self.request(), self.model, self.reference, scratch=self.scratch,
                                    cancelled=lambda: True):
                self.fail('unexpected staging')
        self.assertEqual(exc.exception.code, 'CANCELLED')
        with self.assertRaises(LocalTTSError) as exc:
            synthesize_clone_worker(self.request(device='cuda'), self.model, self.reference, self.output, timeout=1)
        self.assertEqual(exc.exception.code, 'DEVICE_UNAVAILABLE')
