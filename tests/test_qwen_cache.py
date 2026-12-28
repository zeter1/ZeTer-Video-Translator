"""Private Qwen pipeline/cache tests, synthetic weights and consent only."""
from dataclasses import replace
import hashlib
from pathlib import Path
import tempfile
import threading
import unittest
from unittest.mock import Mock, patch
import wave

from videotranslator.models.local_manifest import ModelFile
from videotranslator.models.local_packages import _item, _consent_bytes
from videotranslator.models.manager_v8 import RuntimeModelManager
from videotranslator.models.runtime_archive import RuntimeArchivePin, runtime_tree_digest
from videotranslator.tts.cache import TTSCache
from videotranslator.tts.local_contract import LocalTTSError, LocalTTSRequest
from videotranslator.tts import qwen_runtime as q
from videotranslator.pipeline.tts_prepare import TTSPrepareMixin
from videotranslator.core.cancel import CancelledError


class QwenCacheTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.manager = RuntimeModelManager(self.root / 'store')
        self.runtime = self.root / 'runtime'
        self.runtime.mkdir()
        (self.runtime / 'python.exe').write_bytes(b'test only')
        self.pin = RuntimeArchivePin('a'*64, runtime_tree_digest(self.runtime))
        data = b'test model only'
        record = ModelFile('model.safetensors', 'https://example.invalid/model', len(data), hashlib.sha256(data).hexdigest())
        p = patch('videotranslator.models.local_packages.package_records', return_value=(record,))
        p.start(); self.addCleanup(p.stop)
        version = '85e237c12c027371202489a0ec509ded67b5e4b5'
        item, _ = _item('qwen_custom', version)
        self.model = self.manager._item_path(item)
        self.model.mkdir(parents=True)
        self.weight = self.model / record.name
        self.weight.write_bytes(data)
        self.receipt = self.model / '.license-consent.json'
        self.receipt.write_bytes(_consent_bytes(item))
        self.request = LocalTTSRequest('Привет', 'ru', 'qwen_custom', 'vivian', item['sha256'], version, True, device='cpu')
        self.cache = TTSCache(self.root / 'cache')
        self.output = self.root / 'out.wav'
        self.context = dict(request=self.request, manager=self.manager, reference_path=None,
                            runtime_root=self.runtime, runtime_pin=self.pin, source_root=self.root,
                            source_revision='b'*40)
        self.stop = threading.Event()
        p = patch.object(q, 'synthesize_qwen_external', side_effect=self.worker)
        self.synth = p.start(); self.addCleanup(p.stop)
        p = patch('videotranslator.tts.cache.ffmpeg_audio_ok', return_value=True)
        p.start(); self.addCleanup(p.stop)

    @staticmethod
    def worker(request, manager, reference_path, output, **kwargs):
        with wave.open(str(output), 'wb') as stream:
            stream.setparams((1, 2, 24000, 0, 'NONE', ''))
            stream.writeframes(b'\x11\x01'*24000)

    def run_cache(self, **changes):
        ctx = dict(self.context, **changes)
        return q.synthesize_qwen_cached(self.cache, self.output, timeout=1, cancelled=self.stop.is_set, **ctx)

    def test_recovery_hit_and_identity(self):
        self.assertFalse(self.run_cache())
        original = self.output.read_bytes()
        self.output.unlink()
        self.cache = TTSCache(self.root / 'cache')
        self.assertTrue(self.run_cache())
        self.assertEqual(self.output.read_bytes(), original)
        self.synth.assert_called_once()
        self.assertFalse(self.run_cache(source_revision='c'*40))
        self.assertFalse(self.run_cache(request=replace(self.request, text='Другой текст')))
        self.assertEqual(self.synth.call_count, 3)

    def test_hit_rejects_revocation_runtime_and_model_changes(self):
        self.run_cache()
        original = self.output.read_bytes()
        for path, code in ((self.receipt, 'LICENSE_REQUIRED'), (self.weight, 'MODEL_INTEGRITY'),
                           (self.runtime / 'python.exe', 'RUNTIME_MISSING')):
            data = path.read_bytes(); path.write_bytes(b'changed')
            with self.subTest(path=path), self.assertRaises(LocalTTSError) as exc:
                self.run_cache()
            self.assertEqual(exc.exception.code, code)
            self.assertEqual(self.output.read_bytes(), original)
            path.write_bytes(data)
        with self.assertRaises(LocalTTSError):
            self.run_cache(request=replace(self.request, license_accepted=False))
        self.synth.assert_called_once()

    def test_new_output_rechecks_consent_before_publication(self):
        self.output.write_bytes(b'previous output')
        def revoke(*args, **kwargs):
            self.worker(*args, **kwargs)
            self.receipt.unlink()
        self.synth.side_effect = revoke
        with self.assertRaises(LocalTTSError) as exc:
            self.run_cache()
        self.assertEqual(exc.exception.code, 'LICENSE_REQUIRED')
        self.assertEqual(self.output.read_bytes(), b'previous output')
        self.assertFalse(list(self.cache.directory.glob('*.wav')))

    def test_corrupt_cache_regenerates_and_cancel_preserves_output(self):
        self.run_cache()
        wav = next(self.cache.directory.glob('*.wav'))
        data = bytearray(wav.read_bytes()); data[-1] ^= 1; wav.write_bytes(data)
        self.assertFalse(self.run_cache())
        self.assertEqual(self.synth.call_count, 2)
        original = self.output.read_bytes()
        self.stop.set()
        with self.assertRaises(LocalTTSError) as exc:
            self.run_cache()
        self.assertEqual(exc.exception.code, 'CANCELLED')
        self.assertEqual(self.output.read_bytes(), original)

    def test_private_pipeline_prepares_without_cloud_and_public_stays_closed(self):
        p = TTSPrepareMixin()
        p._voice_mode = 'qwen_custom'; p.target_info = {'code': 'ru'}
        p.temp_dir = str(self.root); p.tts_cache = self.cache; p.cancel = self.stop
        p.ffmpeg = 'ffmpeg'; p.audio_settings = {}; p.generate_tts = Mock()
        p._increment_tts_stat = Mock(); p._tts_segment_log = Mock()
        def polish(ffmpeg, raw, output, *args, **kwargs):
            Path(output).write_bytes(Path(raw).read_bytes()); return True
        with patch('videotranslator.pipeline.tts_prepare.polish_tts_audio', side_effect=polish):
            with self.assertRaises(LocalTTSError):
                p._get_prepared_tts_audio('Привет', 'vivian', 1, 0, 'qwen')
            result, provider = p._get_prepared_tts_audio('Привет', 'vivian', 1, 0, 'qwen', _qwen_candidate=self.context)
            self.assertEqual(provider, 'qwen_custom'); self.assertTrue(Path(result).exists())
            with self.assertRaises(LocalTTSError):
                p._get_prepared_tts_audio('Другой', 'vivian', 1, 0, 'qwen', _qwen_candidate=self.context)
            self.stop.set()
            with self.assertRaises(CancelledError):
                p._get_prepared_tts_audio('Привет', 'vivian', 1, 0, 'qwen', _qwen_candidate=self.context)
        p.generate_tts.assert_not_called()

    def test_managed_context_prepared_publication_rechecks_consent(self):
        import zipfile
        archive = self.root / 'runtime.zip'
        with zipfile.ZipFile(archive, 'w') as bundle:
            bundle.write(self.runtime / 'python.exe', 'python.exe')
        pin = RuntimeArchivePin(hashlib.sha256(archive.read_bytes()).hexdigest(), self.pin.tree_sha256)
        q._install_private_qwen_runtime(self.manager, archive, pin, Mock())
        context = q._resolve_private_qwen_context(
            self.manager, self.request, None, runtime_pin=pin,
            source_root=self.root, source_revision='b'*40)
        p = TTSPrepareMixin()
        p._voice_mode = 'qwen_custom'; p.target_info = {'code': 'ru'}
        p.temp_dir = str(self.root); p.tts_cache = self.cache; p.cancel = self.stop
        p.ffmpeg = 'ffmpeg'; p.audio_settings = {}; p.generate_tts = Mock()
        p._increment_tts_stat = Mock(); p._tts_segment_log = Mock()
        destination = self.root / 'seg_00001_qwen.wav'
        destination.write_bytes(b'previous output')
        receipt = self.receipt.read_bytes()
        def polish(ffmpeg, raw, output, *args, **kwargs):
            Path(output).write_bytes(Path(raw).read_bytes())
            self.receipt.unlink()
            return True
        for _ in range(2):  # both new synthesis and recovered raw PCM
            self.receipt.write_bytes(receipt)
            with patch('videotranslator.pipeline.tts_prepare.polish_tts_audio', side_effect=polish):
                with self.assertRaises(LocalTTSError) as exc:
                    p._get_prepared_tts_audio('Привет', 'vivian', 1, 0, 'qwen', _qwen_candidate=context)
            self.assertEqual(exc.exception.code, 'LICENSE_REQUIRED')
            self.assertEqual(destination.read_bytes(), b'previous output')
            self.assertFalse(list(self.root.glob('.qwen-prepare-*')))
        self.receipt.write_bytes(receipt)
        def valid_polish(ffmpeg, raw, output, *args, **kwargs):
            Path(output).write_bytes(Path(raw).read_bytes()); return True
        with patch('videotranslator.pipeline.tts_prepare.polish_tts_audio', side_effect=valid_polish):
            result, provider = p._get_prepared_tts_audio('Привет', 'vivian', 1, 0, 'qwen', _qwen_candidate=context)
        self.assertEqual((result, provider), (str(destination), 'qwen_custom'))
        self.assertNotEqual(destination.read_bytes(), b'previous output')
        self.synth.assert_called_once()
        p.generate_tts.assert_not_called()

    def test_base_cache_requires_current_reference_bytes_and_rights(self):
        ref = self.root / 'reference.wav'
        self.worker(None, None, None, ref)
        version = '5d83992436eae1d760afd27aff78a71d676296fc'
        item, _ = _item('qwen_base', version)
        model = self.manager._item_path(item)
        model.mkdir(parents=True)
        (model / 'model.safetensors').write_bytes(self.weight.read_bytes())
        (model / '.license-consent.json').write_bytes(_consent_bytes(item))
        request = replace(self.request, engine='qwen_base', voice='reference', model_version=version,
                          model_sha256=item['sha256'], reference_authorized=True,
                          reference_text='Текст образца', reference_sha256=hashlib.sha256(ref.read_bytes()).hexdigest())
        self.assertFalse(self.run_cache(request=request, reference_path=ref))
        self.assertTrue(self.run_cache(request=request, reference_path=ref))
        with self.assertRaises(LocalTTSError):
            self.run_cache(request=replace(request, reference_authorized=False), reference_path=ref)
        ref.write_bytes(b'changed reference')
        with self.assertRaises(LocalTTSError) as exc:
            self.run_cache(request=request, reference_path=ref)
        self.assertEqual(exc.exception.code, 'REFERENCE_REQUIRED')
        self.synth.assert_called_once()

    def test_private_pause_sync_segment_keeps_actual_voice(self):
        p = TTSPrepareMixin()
        p._voice_mode = 'qwen_custom'; p.target_info = {'code': 'ru'}
        p.temp_dir = str(self.root); p.tts_cache = self.cache; p.cancel = self.stop
        p.ffmpeg = 'ffmpeg'; p.ffprobe = 'ffprobe'; p.audio_settings = {}; p.generate_tts = Mock()
        p.speech_speed_limit = 1.15; p._increment_tts_stat = Mock(); p._tts_segment_log = Mock()
        p._check_cancel = Mock(); p._set_final_tts_provider = Mock()
        def polish(ffmpeg, raw, output, *args, **kwargs):
            Path(output).write_bytes(Path(raw).read_bytes()); return True
        with patch('videotranslator.pipeline.tts_prepare.polish_tts_audio', side_effect=polish):
            path, duration, stats = p._prepare_tts_segment('Привет', 'vivian', 1, 1.5, 1.5,
                                                          _qwen_candidate=self.context)
        self.assertEqual(duration, 1.0)
        self.assertEqual(stats['actual_voice'], 'vivian')
        self.assertEqual(stats['source_provider'], 'qwen_custom')
        p._set_final_tts_provider.assert_called_once_with(1, 'qwen_custom')
        p.generate_tts.assert_not_called()

    def test_private_post_tempo_publication_rechecks_trust_and_preserves_output(self):
        p = TTSPrepareMixin()
        p._voice_mode = 'qwen_custom'; p.target_info = {'code': 'ru'}
        p.temp_dir = str(self.root); p.tts_cache = self.cache; p.cancel = self.stop
        p.ffmpeg = 'ffmpeg'; p.ffprobe = 'ffprobe'; p.audio_settings = {}; p.generate_tts = Mock()
        p.speech_speed_limit = 1.5; p._increment_tts_stat = Mock(); p._tts_segment_log = Mock()
        p._check_cancel = Mock(); p._set_final_tts_provider = Mock()
        destination = self.root / 'seg_00001_tempo.wav'
        receipt = self.receipt.read_bytes()
        def polish(ffmpeg, raw, output, *args, **kwargs):
            Path(output).write_bytes(Path(raw).read_bytes()); return True
        def stretch(ffmpeg, raw, output, tempo, **kwargs):
            with wave.open(str(output), 'wb') as stream:
                stream.setparams((1, 2, 24000, 0, 'NONE', ''))
                stream.writeframes(b'\x11\x01'*18000)
            if action == 'revoke':
                self.receipt.unlink()
            elif action == 'cancel':
                self.stop.set()
            return True, 'test'
        for action in ('revoke', 'cancel', 'success'):
            with self.subTest(action=action):
                self.receipt.write_bytes(receipt); self.stop.clear()
                destination.write_bytes(b'previous output')
                p._set_final_tts_provider.reset_mock()
                with (patch('videotranslator.pipeline.tts_prepare.polish_tts_audio', side_effect=polish),
                      patch('videotranslator.pipeline.tts_prepare.time_stretch_audio', side_effect=stretch)):
                    if action == 'success':
                        result, duration, stats = p._prepare_tts_segment('Привет', 'vivian', 1, .7, .8,
                                                                         _qwen_candidate=self.context)
                        self.assertEqual(result, str(destination))
                        self.assertAlmostEqual(duration, .75)
                        self.assertEqual(stats['tempo_method'], 'test')
                        p._set_final_tts_provider.assert_called_once_with(1, 'qwen_custom')
                    else:
                        with self.assertRaises(LocalTTSError if action == 'revoke' else CancelledError) as exc:
                            p._prepare_tts_segment('Привет', 'vivian', 1, .7, .8, _qwen_candidate=self.context)
                        if action == 'revoke':
                            self.assertEqual(exc.exception.code, 'LICENSE_REQUIRED')
                        self.assertEqual(destination.read_bytes(), b'previous output')
                        p._set_final_tts_provider.assert_not_called()
                self.assertFalse(list(self.root.glob('.qwen-tempo-*')))
        self.synth.assert_called_once()
        p.generate_tts.assert_not_called()
