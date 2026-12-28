"""Private Qwen lifecycle; synthetic archives, weights and consent only."""
from dataclasses import replace
import hashlib
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch, Mock
import zipfile

from videotranslator.models.local_manifest import ModelFile
from videotranslator.models.local_packages import _item, _consent_bytes
from videotranslator.models.manager_v8 import RuntimeModelManager
from videotranslator.models.runtime_archive import RuntimeArchivePin, runtime_tree_digest
from videotranslator.tts.local_contract import LocalTTSError, LocalTTSRequest, require_local_pipeline_ready
from videotranslator.tts import qwen_runtime as q


class QwenLifecycleTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.manager = RuntimeModelManager(self.root / 'store')
        runtime = self.root / 'runtime'; runtime.mkdir()
        (runtime / 'python.exe').write_bytes(b'fixture only')
        self.archive = self.root / 'runtime.zip'
        with zipfile.ZipFile(self.archive, 'w') as archive:
            archive.write(runtime / 'python.exe', 'python.exe')
        self.pin = RuntimeArchivePin(hashlib.sha256(self.archive.read_bytes()).hexdigest(), runtime_tree_digest(runtime))
        data = b'fixture weight'
        record = ModelFile('model.safetensors', 'https://example.invalid/model', len(data), hashlib.sha256(data).hexdigest())
        p = patch('videotranslator.models.local_packages.package_records', return_value=(record,))
        p.start(); self.addCleanup(p.stop)
        version = '85e237c12c027371202489a0ec509ded67b5e4b5'
        item, _ = _item('qwen_custom', version)
        model = self.manager._item_path(item); model.mkdir(parents=True)
        (model / record.name).write_bytes(data)
        self.receipt = model / '.license-consent.json'; self.receipt.write_bytes(_consent_bytes(item))
        self.request = LocalTTSRequest('Привет', 'ru', 'qwen_custom', 'vivian', item['sha256'], version, True, device='cpu')
        self.self_test = Mock()

    def install(self, **kw):
        return q._install_private_qwen_runtime(self.manager, self.archive, self.pin, self.self_test, **kw)

    def context(self, **kw):
        return q._resolve_private_qwen_context(self.manager, kw.pop('request', self.request), None,
            runtime_pin=kw.pop('runtime_pin', self.pin), source_root=self.root,
            source_revision='b'*40, **kw)

    def test_explicit_install_and_reopen_shared_store(self):
        with self.assertRaises(LocalTTSError):
            self.context()
        path = self.install()
        self.self_test.assert_called_once()
        self.manager = RuntimeModelManager(self.manager.root)
        self.assertEqual(self.context()['runtime_root'], path)
        self.assertEqual(self.context()['request'], self.request)
        self.assertEqual(self.install(), path)
        self.self_test.assert_called_once()
        with self.assertRaises(LocalTTSError):
            require_local_pipeline_ready('qwen_custom')

    def test_revocation_and_corruption_fail_closed(self):
        path = self.install()
        with self.assertRaises(LocalTTSError) as exc:
            self.context(request=replace(self.request, license_accepted=False))
        self.assertEqual(exc.exception.code, 'LICENSE_REQUIRED')
        self.receipt.unlink()
        with self.assertRaises(LocalTTSError) as exc:
            self.context()
        self.assertEqual(exc.exception.code, 'LICENSE_REQUIRED')
        (path / 'python.exe').write_bytes(b'tampered')
        with self.assertRaises(LocalTTSError):
            self.install()
        self.assertEqual((path / 'python.exe').read_bytes(), b'tampered')

    def test_cancel_wrong_pin_no_publication(self):
        with self.assertRaises(LocalTTSError) as exc:
            self.install(cancelled=lambda: True)
        self.assertEqual(exc.exception.code, 'CANCELLED')
        with self.assertRaises(LocalTTSError):
            self.context(runtime_pin=RuntimeArchivePin('a'*64, '../escape'))
        self.self_test.assert_not_called()
        with self.assertRaises(LocalTTSError):
            self.context()

    def test_runtime_tamper_rejected_by_resolution(self):
        path = self.install()
        (path / 'python.exe').write_bytes(b'tampered')
        with self.assertRaises(LocalTTSError) as exc:
            self.context()
        self.assertEqual(exc.exception.code, 'RUNTIME_MISSING')

    def test_job_checkpoint_and_final_publication(self):
        from videotranslator.pipeline.qwen_job import _PrivateQwenJob
        from videotranslator.recovery.stages import StageRecovery
        from videotranslator.media.final_video import publish_video_candidate
        from videotranslator.core.cancel import CancelledError
        import threading
        import wave
        import errno
        self.install()
        stop = threading.Event()
        job = _PrivateQwenJob(self.manager, self.request, None, self.pin, self.root, 'b'*40)
        plan = ((1, 'Привет'), (2, 'Мир'))
        identity = job.identity(plan)
        self.assertNotEqual(identity, job.identity(((1, 'Привет'), (2, 'Другой текст'))))
        self.assertEqual(job.segment_context(2, 'Мир', identity)['request'].normalized_text, 'Мир')
        with self.assertRaises(LocalTTSError):
            job.segment_context(2, 'Привет', identity)
        source = self.root / 'source.mp4'; source.write_bytes(b'input')
        wav = self.root / 'voice.wav'
        with wave.open(str(wav), 'wb') as stream:
            stream.setparams((1, 2, 8000, 0, 'NONE', ''))
            stream.writeframes(b'\x11\x01'*8000)
        settings = {'private_qwen_job': identity}
        store = StageRecovery(self.root / 'recovery', source, {'model': 'small'}, stop)
        with job.authorize(stop):
            store.save_audio(settings, wav, [], 1.0, {'created': 2})
        reopened = StageRecovery(self.root / 'recovery', source, {'model': 'small'}, stop)
        with job.authorize(stop):
            self.assertIsNotNone(reopened.load_audio(settings))
            self.assertIsNone(reopened.load_audio({'private_qwen_job': job.identity(((1, 'Мир'),))}))
        receipt = self.receipt.read_bytes()
        self.receipt.unlink()
        with self.assertRaises(LocalTTSError):
            with job.authorize(stop):
                reopened.load_audio(settings)
        self.receipt.write_bytes(receipt)
        candidate = self.root / 'candidate.mp4'; candidate.write_bytes(b'encoded')
        output = self.root / 'out.mp4'
        def revoke(_):
            self.receipt.unlink()
            return True
        with patch('videotranslator.media.final_video.os.link', side_effect=OSError(errno.EXDEV, 'cross device')):
            with self.assertRaises(LocalTTSError):
                publish_video_candidate(str(candidate), str(output), revoke, _publication_guard=lambda: job.authorize(stop))
        self.assertFalse(output.exists())
        self.assertEqual(candidate.read_bytes(), b'encoded')
        self.assertFalse(list(self.root.glob('.vt-video-*')))
        self.receipt.write_bytes(receipt)
        stop.set()
        with self.assertRaises(CancelledError):
            publish_video_candidate(str(candidate), str(output), lambda _: True, _publication_guard=lambda: job.authorize(stop))
        self.assertFalse(output.exists())
        stop.clear()
        publish_video_candidate(str(candidate), str(output), lambda _: True, _publication_guard=lambda: job.authorize(stop))
        self.assertEqual(output.read_bytes(), b'encoded')

    def test_private_process_resumes_timeline_and_guards_export(self):
        import threading
        import types
        import wave
        from contextlib import ExitStack
        import video_translator as vt
        from videotranslator.pipeline.qwen_job import _PrivateQwenJob
        from videotranslator.media.final_video import publish_video_candidate
        self.install()
        job = _PrivateQwenJob(self.manager, self.request, None, self.pin, self.root, 'b'*40)
        source = self.root / 'input.mp4'; source.write_bytes(b'fixture input')
        target = self.root / 'output.mp4'
        checkpoint = self.root / 'translations.json'
        receipt = self.receipt.read_bytes()
        model = types.SimpleNamespace(transcribe=lambda *a, **k: {
            'language': 'en', 'text': 'hello world',
            'segments': [{'start': 0.0, 'end': 2.0, 'text': 'hello world'}],
        })
        vt.save_translation_checkpoint(checkpoint, str(source), 'en', 'ru', [
            {'start': 0.0, 'end': 2.0, 'source': 'hello world', 'translated': 'Привет мир'},
        ])
        def wav(path, duration=1.0):
            with wave.open(str(path), 'wb') as stream:
                stream.setparams((1, 2, 24000, 0, 'NONE', ''))
                stream.writeframes(b'\x11\x01'*round(24000*duration))
        def worker(request, manager, reference_path, output, **kwargs):
            self.assertEqual(request.engine, 'qwen_custom')
            wav(output)
        def polish(ffmpeg, raw, output, *args, **kwargs):
            Path(output).write_bytes(Path(raw).read_bytes()); return True
        logs, events = [], []
        def translator():
            t = vt.VideoTranslator(logs.append, cancel_event=threading.Event(),
                                   problem_cb=lambda event, **kw: events.append(event))
            t.generate_tts = Mock(side_effect=AssertionError('cloud TTS'))
            t._await_selected_voice_or_fallback = Mock(side_effect=AssertionError('cloud recovery'))
            t._get_local_translation_manager = Mock(side_effect=AssertionError('unnecessary translation'))
            def mix(segments, duration):
                self.assertEqual(len(segments), 1)
                path = Path(t.temp_dir) / 'mixed.wav'; wav(path, duration); return str(path)
            t._mix_in_batches = Mock(side_effect=mix)
            t._master_timeline_voice = Mock(side_effect=lambda path, duration: path)
            return t
        with ExitStack() as stack:
            for name, value in {
                'videotranslator.tts.cache.get_tts_cache_dir': self.root / 'cache',
                'videotranslator.pipeline.process.get_translation_checkpoints_dir': self.root / 'stages',
                'videotranslator.pipeline.process.get_translation_glossary_path': self.root / 'glossary.json',
                'videotranslator.pipeline.process.is_cuda_available': False,
                'videotranslator.pipeline.process.select_audio_stream': 1,
                'videotranslator.pipeline.process.write_subtitle_files': {},
                'videotranslator.pipeline.process.write_translation_report': None,
                'videotranslator.pipeline.process.write_translated_text_file': None,
                'videotranslator.tts.cache.ffmpeg_audio_ok': True,
            }.items():
                stack.enter_context(patch(name, return_value=value))
            for name, value in {'find_ffmpeg': 'ffmpeg', 'find_ffprobe': 'ffprobe',
                                'get_media_duration': 2.0, 'extract_audio_for_whisper': True,
                                'get_whisper_model': model, 'translation_checkpoint_path': checkpoint}.items():
                stack.enter_context(patch.object(vt, name, return_value=value))
            synth = stack.enter_context(patch.object(q, 'synthesize_qwen_external', side_effect=worker))
            stack.enter_context(patch('videotranslator.pipeline.tts_prepare.polish_tts_audio', side_effect=polish))
            args = (str(source), str(target), 'vivian', 'small', False, 0)
            settings = {'voice_mode': 'qwen_custom', 'auto_install_argos_pairs': False}
            first = translator()
            with patch.object(vt, 'assemble_final_video', side_effect=vt.CancelledError()) as assemble:
                self.assertFalse(first.process(*args, audio_settings=settings, _qwen_job=job))
                self.assertTrue(assemble.called, '\n'.join(logs))
            synth.assert_called_once()
            first.generate_tts.assert_not_called(); first._await_selected_voice_or_fallback.assert_not_called()
            self.assertTrue(list((self.root / 'stages').rglob('*.wav')))
            for revoke in (True, False):
                self.receipt.write_bytes(receipt)
                resumed = translator()
                resumed.build_timeline = Mock(side_effect=AssertionError('repeated timeline'))
                def assemble(*a, **kw):
                    self.assertTrue(Path(a[3]).is_file())
                    candidate = Path(a[5]) / 'candidate.mp4'; candidate.write_bytes(b'encoded')
                    if revoke:
                        self.receipt.unlink()
                    publish_video_candidate(str(candidate), a[4], lambda _: True,
                                            _publication_guard=kw['_publication_guard'])
                    return a[4]
                with patch.object(vt, 'assemble_final_video', side_effect=assemble):
                    self.assertEqual(resumed.process(*args, audio_settings=settings, _qwen_job=job), not revoke,
                                     '\n'.join(logs))
                resumed.build_timeline.assert_not_called()
                resumed.generate_tts.assert_not_called()
                self.assertEqual(target.exists(), not revoke)
            synth.assert_called_once()
            self.assertEqual(events.count('voice_checkpoint_restored'), 2)
            self.assertTrue(source.is_file())
            self.assertEqual(target.read_bytes(), b'encoded')
            public = translator()
            with patch.object(vt, 'assemble_final_video') as assemble:
                self.assertFalse(public.process(*args, audio_settings=settings))
                assemble.assert_not_called()

    def test_base_job_requires_live_reference_rights_and_exact_bytes(self):
        import threading
        import wave
        from videotranslator.pipeline.qwen_job import _PrivateQwenJob
        self.install()
        reference = self.root / 'reference.wav'
        with wave.open(str(reference), 'wb') as stream:
            stream.setparams((1, 2, 24000, 0, 'NONE', ''))
            stream.writeframes(b'\x11\x01'*24000)
        version = '5d83992436eae1d760afd27aff78a71d676296fc'
        item, _ = _item('qwen_base', version)
        model = self.manager._item_path(item); model.mkdir(parents=True)
        (model / 'model.safetensors').write_bytes(b'fixture weight')
        (model / '.license-consent.json').write_bytes(_consent_bytes(item))
        request = replace(self.request, engine='qwen_base', voice='reference', model_version=version,
                          model_sha256=item['sha256'], reference_authorized=True,
                          reference_text='Текст образца', reference_sha256=hashlib.sha256(reference.read_bytes()).hexdigest())
        args = (self.manager, request, reference, self.pin, self.root, 'b'*40)
        with self.assertRaises(LocalTTSError):
            _PrivateQwenJob(*args)
        rights = Mock(return_value=True)
        job = _PrivateQwenJob(*args, reference_rights_current=rights)
        stop = threading.Event()
        with job.authorize(stop):
            pass
        identity = job.identity(((1, 'Новый текст'),))
        rights.return_value = False
        with self.assertRaises(LocalTTSError):
            job.segment_context(1, 'Новый текст', identity)
        with self.assertRaises(LocalTTSError):
            with job.authorize(stop):
                self.fail('revoked rights accepted')
        rights.return_value = True
        reference.write_bytes(b'changed reference')
        with self.assertRaises(LocalTTSError):
            with job.authorize(stop):
                self.fail('changed reference accepted')
