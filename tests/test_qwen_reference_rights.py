"""Synthetic reference authorization; no real user consent or model inference."""
from dataclasses import replace
import hashlib
from pathlib import Path
import tempfile
import threading
import unittest
from unittest.mock import patch, Mock
import wave

from videotranslator.models.local_packages import _item
from videotranslator.models.manager_v8 import RuntimeModelManager
from videotranslator.models.runtime_archive import RuntimeArchivePin
from videotranslator.tts.local_contract import LocalTTSError, LocalTTSRequest
from videotranslator.tts.reference_rights import ReferenceRightsStore
from videotranslator.pipeline.qwen_job import _PrivateQwenJob


class QwenReferenceRightsTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.manager = RuntimeModelManager(self.root / 'store')
        self.store = ReferenceRightsStore(self.manager)
        self.reference = self.root / 'private.wav'
        with wave.open(str(self.reference), 'wb') as stream:
            stream.setparams((1, 2, 24000, 0, 'NONE', ''))
            stream.writeframes(b'\x11\x01'*24000)
        version = '5d83992436eae1d760afd27aff78a71d676296fc'
        item, _ = _item('qwen_base', version)
        self.request = LocalTTSRequest('Привет', 'ru', 'qwen_base', 'reference',
            item['sha256'], version, True, device='cpu',
            reference_sha256=hashlib.sha256(self.reference.read_bytes()).hexdigest(),
            reference_authorized=True, reference_text='Точный текст образца')

    def grant(self, **kw):
        return self.store.grant(self.request, self.reference, **dict({'confirmed': True}, **kw))

    def test_explicit_choice_and_verified_sample_required(self):
        for choice in (False, None, 1, 'true'):
            with self.assertRaises(LocalTTSError):
                self.grant(confirmed=choice)
        self.assertIsNone(self.store.current(self.request))
        self.reference.write_bytes(b'wrong')
        with self.assertRaises(LocalTTSError):
            self.grant()
        self.assertIsNone(self.store.current(self.request))

    def test_reopen_revocation_regrant_invalidates_old_generation(self):
        first = self.grant()
        reopened = ReferenceRightsStore(RuntimeModelManager(self.manager.root))
        self.assertEqual(reopened.current(self.request), first)
        self.assertTrue(reopened.is_current(self.request, first))
        self.assertTrue(reopened.revoke(self.request, expected_generation=first))
        self.assertFalse(self.store.is_current(self.request, first))
        self.assertIsNone(self.store.current(self.request))
        second = self.grant()
        self.assertNotEqual(first, second)
        self.assertFalse(reopened.is_current(self.request, first))
        self.assertFalse(reopened.revoke(self.request, expected_generation=first))
        self.assertTrue(reopened.is_current(self.request, second))

    def test_bound_to_reference_transcript_model_and_not_speech_text(self):
        token = self.grant()
        self.assertTrue(self.store.is_current(replace(self.request, text='Другой сегмент'), token))
        for other in (replace(self.request, reference_text='Подмена текста'),
                      replace(self.request, reference_sha256='b'*64),
                      replace(self.request, model_sha256='b'*64),
                      replace(self.request, model_version='wrong'),
                      replace(self.request, reference_authorized=False)):
            self.assertFalse(self.store.is_current(other, token))
        path = next((self.manager.root / '.reference-rights').glob('*.json'))
        receipt = path.read_bytes()
        self.assertNotIn(self.request.reference_text.encode(), receipt)
        self.assertNotIn(str(self.reference).encode(), receipt)
        self.assertNotIn(b'private.wav', receipt)

    def test_malformed_and_oversized_receipts_fail_closed(self):
        token = self.grant()
        path = next((self.manager.root / '.reference-rights').glob('*.json'))
        good = path.read_bytes()
        for bad in (b'{', b' '*9000, good+b' ', good.replace(token.encode(), b'0'*32)):
            path.write_bytes(bad)
            self.assertFalse(self.store.is_current(self.request, token))
        path.write_bytes(good)
        self.assertTrue(self.store.is_current(self.request, token))

    def test_failed_atomic_write_preserves_previous_grant(self):
        token = self.grant()
        with patch('videotranslator.tts.reference_rights.os.replace', side_effect=OSError('failure')):
            with self.assertRaises(LocalTTSError):
                self.grant()
        self.assertTrue(self.store.is_current(self.request, token))
        self.assertEqual(len(list((self.manager.root / '.reference-rights').iterdir())), 1)

    def test_linked_store_rejected(self):
        outside = self.root / 'outside'; outside.mkdir()
        try:
            (self.manager.root / '.reference-rights').symlink_to(outside, target_is_directory=True)
        except OSError:
            self.skipTest('symlink not available')
        with self.assertRaises(LocalTTSError):
            self.grant()
        self.assertEqual(list(outside.iterdir()), [])

    def test_persistent_job_identity_and_revocation(self):
        token = self.grant()
        args = (self.manager, self.request, self.reference,
                RuntimeArchivePin('a'*64, 'b'*64), self.root, 'c'*40)
        job = _PrivateQwenJob.from_reference_grant(*args, expected_generation=token)
        plan = ((1, 'Привет'),)
        identity = job.identity(plan)
        self.assertEqual(identity['reference_grant_generation'], token)
        self.store.revoke(self.request, expected_generation=token)
        with self.assertRaises(LocalTTSError):
            job.segment_context(1, 'Привет', identity)
        with self.assertRaises(LocalTTSError):
            with job.authorize(threading.Event()):
                self.fail('revoked grant accepted')
        new = self.grant()
        with self.assertRaises(LocalTTSError):
            _PrivateQwenJob.from_reference_grant(*args, expected_generation=token)
        fresh = _PrivateQwenJob.from_reference_grant(*args, expected_generation=new)
        self.assertNotEqual(fresh.identity(plan), identity)
        with self.assertRaises(LocalTTSError):
            fresh.segment_context(1, 'Привет', identity)

    def test_cross_request_grant_not_accepted(self):
        token = self.grant()
        job = _PrivateQwenJob.from_reference_grant(self.manager, self.request, self.reference,
            RuntimeArchivePin('a'*64, 'b'*64), self.root, 'c'*40, expected_generation=token)
        with self.assertRaises(LocalTTSError):
            replace(job, request=replace(self.request, reference_text='Другой образец'))

    def test_cache_new_and_restored_audio_follow_generation(self):
        from videotranslator.tts import qwen_runtime as q
        from videotranslator.tts.cache import TTSCache
        token = self.grant()
        grant = self.store.resolve(self.request, token)
        output = self.root / 'out.wav'
        cache = TTSCache(self.root / 'cache')
        args = dict(request=self.request, manager=self.manager, reference_path=self.reference,
                    runtime_root=self.root, runtime_pin=RuntimeArchivePin('a'*64, 'b'*64),
                    source_root=self.root, source_revision='c'*40, timeout=1,
                    reference_grant=grant)
        def worker(request, manager, reference_path, path, **kwargs):
            Path(path).write_bytes(self.reference.read_bytes())
        with patch.object(q, '_verify_qwen_cache_trust'), patch.object(q, 'synthesize_qwen_external', side_effect=worker) as synth, patch('videotranslator.tts.cache.ffmpeg_audio_ok', return_value=True):
            self.assertFalse(q.synthesize_qwen_cached(cache, output, **args))
            self.assertTrue(q.synthesize_qwen_cached(cache, output, **args))
            synth.assert_called_once()
            self.store.revoke(self.request, expected_generation=token)
            with self.assertRaises(LocalTTSError):
                q.synthesize_qwen_cached(cache, output, **args)
            new = self.grant()
            args['reference_grant'] = self.store.resolve(self.request, new)
            self.assertFalse(q.synthesize_qwen_cached(cache, output, **args))
            self.assertEqual(synth.call_count, 2)

    def test_revocation_during_synthesis_preserves_previous_output(self):
        from videotranslator.tts import qwen_runtime as q
        from videotranslator.tts.cache import TTSCache
        token = self.grant()
        output = self.root / 'out.wav'; output.write_bytes(b'old')
        cache = TTSCache(self.root / 'cache')
        def worker(request, manager, reference_path, path, **kwargs):
            Path(path).write_bytes(self.reference.read_bytes())
            self.store.revoke(request, expected_generation=token)
        with patch.object(q, '_verify_qwen_cache_trust'), patch.object(q, 'synthesize_qwen_external', side_effect=worker):
            with self.assertRaises(LocalTTSError):
                q.synthesize_qwen_cached(cache, output, request=self.request, manager=self.manager,
                    reference_path=self.reference, runtime_root=self.root,
                    runtime_pin=RuntimeArchivePin('a'*64, 'b'*64), source_root=self.root,
                    source_revision='c'*40, timeout=1, reference_grant=self.store.resolve(self.request, token))
        self.assertEqual(output.read_bytes(), b'old')
        self.assertFalse(list(cache.directory.glob('*.wav')))

    def test_revocation_during_mastering_preserves_prepared_output(self):
        from videotranslator.tts import qwen_runtime as q
        from videotranslator.pipeline.tts_prepare import TTSPrepareMixin
        token = self.grant()
        p = TTSPrepareMixin()
        p._voice_mode = 'qwen_base'; p.target_info = {'code': 'ru'}
        p.temp_dir = str(self.root); p.tts_cache = Mock(); p.cancel = threading.Event()
        p.ffmpeg = 'ffmpeg'; p.audio_settings = {}; p.generate_tts = Mock()
        p._increment_tts_stat = Mock(); p._tts_segment_log = Mock()
        destination = self.root / 'seg_00001_qwen.wav'; destination.write_bytes(b'old')
        def polish(ffmpeg, raw, output, *args, **kwargs):
            Path(output).write_bytes(self.reference.read_bytes())
            self.store.revoke(self.request, expected_generation=token)
            return True
        with patch.object(q, '_verify_qwen_cache_trust'), patch.object(q, 'synthesize_qwen_cached', return_value=False), patch('videotranslator.pipeline.tts_prepare.polish_tts_audio', side_effect=polish):
            with self.assertRaises(LocalTTSError):
                p._get_prepared_tts_audio('Привет', 'reference', 1, 0, 'qwen', _qwen_candidate=dict(
                    request=self.request, manager=self.manager, reference_path=self.reference,
                    runtime_root=self.root, runtime_pin=RuntimeArchivePin('a'*64, 'b'*64),
                    source_root=self.root, source_revision='c'*40, reference_grant=self.store.resolve(self.request, token)))
        self.assertEqual(destination.read_bytes(), b'old')
        p.generate_tts.assert_not_called()

    def test_persistent_preview_rechecks_after_mastering(self):
        from videotranslator.ui.voice_preview import render_sample
        from videotranslator.tts import qwen_runtime as q
        token = self.grant()
        output = self.root / 'sample.wav'; output.write_bytes(b'old')
        context = dict(request=self.request, manager=self.manager, reference_path=self.reference,
                       runtime_root=self.root, runtime_pin=RuntimeArchivePin('a'*64, 'b'*64),
                       source_root=self.root, source_revision='c'*40,
                       reference_grant=self.store.resolve(self.request, token))
        def worker(request, manager, reference_path, path, **kwargs):
            self.assertIs(kwargs['reference_grant'], context['reference_grant'])
            Path(path).write_bytes(self.reference.read_bytes())
        def master(ffmpeg, raw, path, **kwargs):
            Path(path).write_bytes(Path(raw).read_bytes())
            return path
        def revoke(*args, **kwargs):
            path = master(*args, **kwargs)
            self.store.revoke(self.request, expected_generation=token)
            return path
        with patch.object(q, '_verify_qwen_cache_trust'), patch.object(q, 'synthesize_qwen_external', side_effect=worker) as synth, patch('videotranslator.ui.voice_preview.find_ffmpeg', return_value='ffmpeg'), patch('videotranslator.ui.voice_preview.master_voice_audio', side_effect=revoke) as process:
            with self.assertRaises(LocalTTSError):
                render_sample(self.root, 'Привет', 'qwen_base', 'reference', {}, 1, threading.Event(), _qwen_candidate=context)
            self.assertEqual(output.read_bytes(), b'old')
            with self.assertRaises(LocalTTSError):
                render_sample(self.root, 'Привет', 'qwen_base', 'reference', {}, 1, threading.Event(), _qwen_candidate=context)
            synth.assert_called_once()
            context['reference_grant'] = self.store.resolve(self.request, self.grant())
            process.side_effect = master
            self.assertEqual(render_sample(self.root, 'Привет', 'qwen_base', 'reference', {}, 1, threading.Event(), _qwen_candidate=context), str(output))
            self.assertEqual(output.read_bytes(), self.reference.read_bytes())
