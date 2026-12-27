import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from videotranslator.tts.local_contract import LocalTTSRequest, LocalTTSError
from videotranslator.tts.qwen_runtime import _load_qwen_candidate


class QwenCandidateTests(unittest.TestCase):
    def request(self, **kw):
        base = dict(text='Привет.', language='ru', engine='qwen_custom', voice='vivian',
                    model_sha256='a'*64, model_version='candidate', license_accepted=True)
        return LocalTTSRequest(**(base | kw))

    def test_custom_uses_local_cpu_and_russian(self):
        model, factory = Mock(), Mock()
        factory.from_pretrained.return_value = model
        model.generate_custom_voice.return_value = ([[0.2, -0.2]], 24000)
        modules = {'torch': SimpleNamespace(float32='fp32'),
                   'qwen_tts': SimpleNamespace(Qwen3TTSModel=factory)}
        with tempfile.TemporaryDirectory() as temp, patch(
                'videotranslator.tts.qwen_runtime.importlib.import_module', side_effect=modules.__getitem__):
            root = Path(temp)
            infer = _load_qwen_candidate(root, self.request())
            self.assertEqual(infer('Привет.'), [0.2, -0.2])
            factory.from_pretrained.assert_called_once_with(str(root), device_map='cpu', dtype='fp32',
                attn_implementation='eager', local_files_only=True, use_safetensors=True, trust_remote_code=False)
        model.generate_custom_voice.assert_called_once_with(text='Привет.', language='Russian', speaker='vivian')

    def test_clone_requires_transcript_and_reuses_prompt(self):
        model, factory = Mock(), Mock()
        factory.from_pretrained.return_value = model
        model.create_voice_clone_prompt.return_value = 'prompt'
        model.generate_voice_clone.return_value = ([[0.3]], 24000)
        modules = {'torch': SimpleNamespace(float32='fp32'),
                   'qwen_tts': SimpleNamespace(Qwen3TTSModel=factory)}
        request = self.request(engine='qwen_base', voice='reference', reference_authorized=True,
                               reference_sha256='b'*64, reference_text=' Текст образца. ')
        with tempfile.TemporaryDirectory() as temp, patch(
                'videotranslator.tts.qwen_runtime.importlib.import_module', side_effect=modules.__getitem__):
            root = Path(temp)
            ref = root / 'reference.wav'
            ref.touch()
            infer = _load_qwen_candidate(root, request, ref)
            infer('Первая фраза.')
            infer('Вторая фраза.')
            model.create_voice_clone_prompt.assert_called_once_with(ref_audio=str(ref), ref_text='Текст образца.',
                                                                   x_vector_only_mode=False)
            model.generate_voice_clone.assert_called_with(text='Вторая фраза.', language='Russian',
                                                        voice_clone_prompt='prompt')
            self.assertEqual(model.generate_voice_clone.call_count, 2)
        with self.assertRaises(LocalTTSError):
            self.request(engine='qwen_base', voice='reference', reference_authorized=True,
                         reference_sha256='b'*64).validate()

    def test_invalid_requests_stop_before_loading(self):
        with tempfile.TemporaryDirectory() as temp, patch('videotranslator.tts.qwen_runtime.importlib.import_module') as importer:
            for request in (self.request(device='cuda'), self.request(voice='missing'),
                            self.request(engine='chatterbox', voice='reference', reference_authorized=True,
                                         reference_sha256='b'*64), self.request(license_accepted=False)):
                with self.assertRaises(LocalTTSError):
                    _load_qwen_candidate(Path(temp), request)
            importer.assert_not_called()

    def test_wrong_output_rate_and_batch_rejected(self):
        model, factory = Mock(), Mock()
        factory.from_pretrained.return_value = model
        modules = {'torch': SimpleNamespace(float32='fp32'),
                   'qwen_tts': SimpleNamespace(Qwen3TTSModel=factory)}
        with tempfile.TemporaryDirectory() as temp, patch(
                'videotranslator.tts.qwen_runtime.importlib.import_module', side_effect=modules.__getitem__):
            infer = _load_qwen_candidate(Path(temp), self.request())
            for output in (([[0.1]], 16000), ([[0.1], [0.2]], 24000), ([], 24000)):
                model.generate_custom_voice.return_value = output
                with self.assertRaises(LocalTTSError) as exc:
                    infer('Привет.')
                self.assertEqual(exc.exception.code, 'INVALID_AUDIO')
