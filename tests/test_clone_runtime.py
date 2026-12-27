import tempfile
import unittest
import wave
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from videotranslator.tts.clone_runtime import _load_xtts, _load_f5, _reference_duration, _pcm, _chunks
from videotranslator.tts.local_contract import LocalTTSError


class CloneRuntimeTests(unittest.TestCase):
    def test_xtts_loads_verified_local_paths_and_conditions_once(self):
        root = Path('verified')
        ref = root / 'reference.wav'
        cfg = Mock()
        model = Mock()
        model.get_conditioning_latents.return_value = ('latent', 'speaker')
        model.inference.return_value = {'wav': [0.2, -0.2]}
        modules = {
            'TTS.tts.configs.xtts_config': SimpleNamespace(XttsConfig=lambda: cfg),
            'TTS.tts.models.xtts': SimpleNamespace(Xtts=SimpleNamespace(init_from_config=lambda config: model)),
        }
        with patch('videotranslator.tts.clone_runtime.importlib.import_module', side_effect=modules.__getitem__):
            infer = _load_xtts(root, ref)
            self.assertEqual(infer('Привет.'), [0.2, -0.2])
            infer('Ещё фраза.')
        cfg.load_json.assert_called_once_with(str(root / 'config.json'))
        model.load_checkpoint.assert_called_once_with(cfg, checkpoint_dir=str(root), checkpoint_path=str(root / 'model.pth'), vocab_path=str(root / 'vocab.json'), speaker_file_path=str(root / 'speakers_xtts.pth'), eval=True, strict=True, use_deepspeed=False)
        model.to.assert_called_once_with('cpu')
        model.get_conditioning_latents.assert_called_once_with(audio_path=str(ref))
        model.inference.assert_called_with('Ещё фраза.', 'ru', 'latent', 'speaker', enable_text_splitting=True)

    def test_f5_uses_local_vocab_vocoder_and_transcript(self):
        root = Path('verified')
        ref = root / 'reference.wav'
        model, vocoder, audio = Mock(), Mock(), object()
        utils = Mock()
        utils.load_model.return_value = model
        utils.load_vocoder.return_value = vocoder
        utils.infer_batch_process.return_value = iter([([0.3, -0.3], 24000, None)])
        dit = object()
        modules = {'f5_tts.infer.utils_infer': utils, 'f5_tts.model': SimpleNamespace(DiT=dit),
                   'torchaudio': SimpleNamespace(load=Mock(return_value=(audio, 24000)))}
        with patch('videotranslator.tts.clone_runtime.importlib.import_module', side_effect=modules.__getitem__):
            infer = _load_f5(root, ref, 'Текст образца')
            self.assertEqual(infer('Привет.'), [0.3, -0.3])
        args, kwargs = utils.load_model.call_args
        self.assertIs(args[0], dit)
        self.assertEqual(args[2], str(root / 'model_last.safetensors'))
        self.assertEqual(kwargs, {'mel_spec_type': 'vocos', 'vocab_file': str(root / 'vocab.txt'), 'device': 'cpu', 'use_ema': True})
        utils.load_vocoder.assert_called_once_with(vocoder_name='vocos', is_local=True, local_path=str(root), device='cpu')
        utils.infer_batch_process.assert_called_once_with((audio, 24000), 'Текст образца.', ['Привет.'], model, vocoder, mel_spec_type='vocos', progress=None, device='cpu', cross_fade_duration=0)
        utils.preprocess_ref_audio_text.assert_not_called()
        utils.transcribe.assert_not_called()

    def test_invalid_reference_and_audio(self):
        with tempfile.TemporaryDirectory() as temp:
            ref = Path(temp) / 'ref.wav'
            with wave.open(str(ref), 'wb') as stream:
                stream.setparams((1, 2, 24000, 0, 'NONE', 'not compressed'))
                stream.writeframes(b'\x01\x00' * 24000)
            self.assertEqual(_reference_duration(ref), 1)
            ref.write_bytes(b'bad')
            with self.assertRaises(LocalTTSError) as exc:
                _reference_duration(ref)
            self.assertEqual(exc.exception.code, 'REFERENCE_REQUIRED')
        for bad in ([], [0.0], [float('nan')], [float('inf')], [[0.2]]):
            with self.subTest(bad=bad), self.assertRaises(LocalTTSError) as exc:
                _pcm(bad)
            self.assertEqual(exc.exception.code, 'INVALID_AUDIO')
        self.assertEqual(len(_pcm([0.2, -0.2])), 4)

    def test_chunks_prefer_words_and_preserve_long_token(self):
        self.assertEqual(list(_chunks('один два три', 14)), ['один', 'два три'])
        token = 'ё' * 40
        chunks = list(_chunks(token, 15))
        self.assertEqual(''.join(chunks), token)
        self.assertTrue(all(len(chunk.encode('utf-8')) <= 15 for chunk in chunks))

    def test_f5_blank_transcript_stops_before_import(self):
        with patch('videotranslator.tts.clone_runtime.importlib.import_module') as importer:
            with self.assertRaises(LocalTTSError) as exc:
                _load_f5(Path('verified'), Path('ref.wav'), '  ')
            self.assertEqual(exc.exception.code, 'REFERENCE_TEXT_REQUIRED')
            importer.assert_not_called()
