"""Synthetic private worker tests; no weights, network or actual consent."""
import hashlib
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch, Mock
import wave

from videotranslator.models.local_manifest import ModelFile
from videotranslator.models.local_packages import _item, _consent_bytes
from videotranslator.tts.local_contract import LocalTTSError, LocalTTSRequest
from videotranslator.tts import qwen_runtime as q

CUSTOM = '85e237c12c027371202489a0ec509ded67b5e4b5'
BASE = '5d83992436eae1d760afd27aff78a71d676296fc'


class QwenWorkerTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        # Avoid importing the real torch in fixture-only tests.
        import sys
        importer = patch.dict(sys.modules, {'torch': Mock()})
        importer.start()
        self.addCleanup(importer.stop)
        self.model = self.root / 'installed'
        self.model.mkdir()
        self.output = self.root / 'speech.wav'
        self.data = b'synthetic model fixture'
        records = tuple(ModelFile(name, 'https://example.invalid/' + name, len(self.data),
                            hashlib.sha256(self.data).hexdigest()) for name in
                        ('config.json', 'speech_tokenizer/model.safetensors'))
        patcher = patch('videotranslator.models.local_packages.package_records', return_value=records)
        patcher.start()
        self.addCleanup(patcher.stop)
        for record in records:
            path = self.model / record.name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(self.data)

    def request(self, engine='qwen_custom', **overrides):
        version = CUSTOM if engine == 'qwen_custom' else BASE
        item, _ = _item(engine, version)
        # Test fixture only; never records real user consent.
        (self.model / '.license-consent.json').write_bytes(_consent_bytes(item))
        return LocalTTSRequest(**(dict(text='Первая фраза. ' * 60, language='ru', engine=engine,
            voice='vivian', model_sha256=item['sha256'], model_version=version,
            license_accepted=True) | overrides))

    def test_worker_stages_nested_files_loads_once_and_writes_pcm(self):
        request = self.request()
        infer = Mock(return_value=[0.1, -0.1])
        def load(root, req, ref):
            self.assertNotEqual(root, self.model)
            self.assertEqual((root / 'speech_tokenizer/model.safetensors').read_bytes(), self.data)
            self.assertIsNone(ref)
            self.assertFalse((root / '.license-consent.json').exists())
            return infer
        with patch.object(q, '_load_qwen_candidate', side_effect=load) as loader, patch(
                'importlib.metadata.version', return_value='0.1.1'):
            q._qwen_job(self.output, request, self.model, None)
        loader.assert_called_once()
        self.assertGreater(infer.call_count, 1)
        with wave.open(str(self.output), 'rb') as stream:
            self.assertEqual((stream.getframerate(), stream.getnchannels(), stream.getsampwidth()), (24000, 1, 2))
            self.assertEqual(stream.getnframes(), 2 * infer.call_count)
        self.assertFalse(list(self.root.glob('.qwen-*')))

    def test_tampering_missing_consent_and_identity_fail_before_load(self):
        for kind, code in [('identity', 'MODEL_INTEGRITY'), ('receipt', 'LICENSE_REQUIRED'),
                           ('weight', 'MODEL_INTEGRITY'), ('extra', 'MODEL_INTEGRITY')]:
            with self.subTest(kind=kind):
                request = self.request(**({'model_sha256':'a'*64} if kind == 'identity' else {}))
                weight = self.model / 'speech_tokenizer/model.safetensors'
                weight.write_bytes(self.data)
                extra = self.model / 'extra.py'
                extra.unlink(missing_ok=True)
                if kind == 'receipt': (self.model / '.license-consent.json').unlink()
                if kind == 'weight': weight.write_bytes(b'wrong')
                if kind == 'extra': extra.write_bytes(b'wrong')
                with patch.object(q, '_load_qwen_candidate') as loader, self.assertRaises(LocalTTSError) as exc:
                    q._qwen_job(self.output, request, self.model, None)
                self.assertEqual(exc.exception.code, code)
                loader.assert_not_called()
                self.assertFalse(self.output.exists())

    def test_base_stages_validated_reference_and_reuses_loader(self):
        ref = self.root / 'reference.wav'
        with wave.open(str(ref), 'wb') as stream:
            stream.setparams((1, 2, 24000, 0, 'NONE', ''))
            stream.writeframes(b'\x01\x00' * 24000)
        request = self.request('qwen_base', voice='reference', reference_authorized=True,
            reference_text='Текст образца.', reference_sha256=hashlib.sha256(ref.read_bytes()).hexdigest())
        def load(root, req, staged):
            self.assertNotEqual(ref, staged)
            self.assertEqual(ref.read_bytes(), staged.read_bytes())
            return lambda text: [0.2, -0.2]
        with patch.object(q, '_load_qwen_candidate', side_effect=load) as loader, patch(
                'importlib.metadata.version', return_value='0.1.1'):
            q._qwen_job(self.output, request, self.model, ref)
        loader.assert_called_once()

    def test_invalid_audio_or_version_fails(self):
        request = self.request()
        with patch('importlib.metadata.version', return_value='wrong'), patch.object(q, '_load_qwen_candidate') as loader:
            with self.assertRaises(LocalTTSError) as exc:
                q._qwen_job(self.output, request, self.model, None)
            self.assertEqual(exc.exception.code, 'RUNTIME_MISSING')
            loader.assert_not_called()
        with patch('importlib.metadata.version', return_value='0.1.1'), patch.object(q, '_load_qwen_candidate', return_value=lambda text: [0.0]):
            with self.assertRaises(LocalTTSError) as exc:
                q._qwen_job(self.output, request, self.model, None)
            self.assertEqual(exc.exception.code, 'INVALID_AUDIO')

    def test_private_external_route_checks_pin_before_launch(self):
        request = self.request()
        from videotranslator.models.runtime_archive import RuntimeArchivePin
        from videotranslator.models.manager_v8 import RuntimeModelManager
        manager = RuntimeModelManager(self.root / 'store')
        with patch('videotranslator.models.runtime_archive.runtime_tree_digest', return_value='a'*64), patch(
                'videotranslator.tts.local_worker.run_external_staged_worker') as runner:
            with self.assertRaises(LocalTTSError) as exc:
                q.synthesize_qwen_external(request, manager, None, self.output, runtime_root=self.root,
                    runtime_pin=RuntimeArchivePin('b'*64, 'c'*64), source_root=self.root, timeout=1)
            self.assertEqual(exc.exception.code, 'RUNTIME_MISSING')
            runner.assert_not_called()

    def test_both_qwen_engines_require_native_tree_transport(self):
        from videotranslator.models.runtime_archive import RuntimeArchivePin
        from videotranslator.models.manager_v8 import RuntimeModelManager
        manager = RuntimeModelManager(self.root / 'store')
        (self.root / 'python.exe').write_bytes(b'fixture only')
        reference = self.root / 'ref.wav'
        reference.write_bytes(b'fixture only')
        for engine in ('qwen_custom', 'qwen_base'):
            with self.subTest(engine=engine):
                is_base = engine == 'qwen_base'
                options = dict(voice='reference', reference_authorized=True,
                    reference_text='Текст образца.', reference_sha256='a'*64) if is_base else {}
                request = self.request(engine, **options)
                with patch('videotranslator.models.runtime_archive.runtime_tree_digest', return_value='c'*64), \
                        patch('videotranslator.models.local_packages._paths', return_value=(self.model, None, None)), \
                        patch.object(q, '_check_reference_grant'), \
                        patch('videotranslator.tts.local_worker.run_external_staged_worker') as runner:
                    q.synthesize_qwen_external(request, manager, reference if is_base else None,
                        self.output, runtime_root=self.root, runtime_pin=RuntimeArchivePin('b'*64, 'c'*64),
                        source_root=self.root, timeout=1)
                    runner.assert_called_once()
                    self.assertIs(runner.call_args.kwargs['contain_tree'], True)
