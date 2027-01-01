import tempfile
import unittest
import wave
from pathlib import Path
from unittest.mock import patch

from videotranslator.recovery.stages import StageRecovery
from videotranslator.media.process import read_encode_progress


class StageResumeTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.source = self.root / "source.mp4"
        self.source.write_bytes(b"source")
        self.store = StageRecovery(self.root / "recovery", self.source, {"model": "small"})
        self.result = {"text": "hello", "language": "en", "segments": [
            {"start": 0.0, "end": 1.0, "text": "hello"}]}
        self.wav = self.root / "voice.wav"
        with wave.open(str(self.wav), "wb") as w:
            w.setparams((1, 2, 8000, 0, "NONE", "not compressed"))
            w.writeframes(b"\x00\x01" * 8000)

    def test_asr_round_trip_and_source_invalidation(self):
        self.store.save_asr(self.result, {"precision": "float32"})
        fresh = StageRecovery(self.root / "recovery", self.source, {"model": "small"})
        self.assertEqual(fresh.load_asr()[0], self.result)
        self.assertIsNone(StageRecovery(self.root / "recovery", self.source, {"model": "medium"}).load_asr())
        self.source.write_bytes(b"changed source")
        self.assertIsNone(fresh.load_asr())

    def test_audio_round_trip_and_corruption(self):
        settings = {"voice": "one", "translated": ["hello"]}
        self.store.save_audio(settings, self.wav, [], 1.0, {"created": 1})
        loaded = self.store.load_audio(settings)
        self.assertEqual(loaded[1:], ([], 1.0, {"created": 1}))
        self.assertEqual(Path(loaded[0]).read_bytes(), self.wav.read_bytes())
        self.assertIsNone(self.store.load_audio({"voice": "two"}))
        with open(loaded[0], "r+b") as f:
            f.seek(-1, 2)
            f.write(b"\x99")
        self.assertIsNone(self.store.load_audio(settings))

    def test_partial_audio_not_published(self):
        self.wav.write_bytes(b"truncated")
        with self.assertRaises((ValueError, EOFError, wave.Error)):
            self.store.save_audio({"voice": "one"}, self.wav, [], 1.0, {})
        self.assertIsNone(self.store.load_audio({"voice": "one"}))

    def test_cancelled_checkpoint_is_not_used_or_published(self):
        import threading
        from videotranslator.core.cancel import CancelledError
        event = threading.Event()
        settings = {"voice": "one"}
        self.store.save_asr(self.result, {})
        self.store.save_audio(settings, self.wav, [], 1.0, {})
        fresh = StageRecovery(self.root / "recovery", self.source, {"model": "small"}, event)
        event.set()
        for action in (fresh.load_asr, lambda: fresh.load_audio(settings),
                       lambda: fresh.save_audio({"voice": "two"}, self.wav, [], 1.0, {})):
            with self.assertRaises(CancelledError):
                action()
        event.clear()
        self.assertIsNotNone(fresh.load_asr())
        self.assertIsNotNone(fresh.load_audio(settings))
        self.assertIsNone(fresh.load_audio({"voice": "two"}))

    def test_incomplete_asr_and_missing_audio_manifest_not_reused(self):
        self.store.save_asr(self.result, {"early_language_stop": True})
        self.assertIsNone(self.store.load_asr())
        settings = {"voice": "one"}
        self.store.save_audio(settings, self.wav, [], 1.0, {})
        audio, manifest = self.store._audio_paths(settings)
        manifest.unlink()
        self.assertTrue(audio.is_file())
        self.assertIsNone(self.store.load_audio(settings))

    def test_capacity_refuses_new_writes_without_eviction(self):
        settings = {"voice": "one"}
        self.store.save_asr(self.result, {})
        self.store.save_audio(settings, self.wav, [], 1.0, {})
        before = {p.name: p.read_bytes() for p in self.store.root.iterdir()}
        with patch("videotranslator.recovery.stages.MAX_STAGE_RECOVERY_BYTES", 1):
            with self.assertRaises(OSError):
                self.store.save_audio({"voice": "two"}, self.wav, [], 1.0, {})
            with self.assertRaises(OSError):
                self.store.save_asr(self.result, {})
        with patch("videotranslator.recovery.stages.MIN_STAGE_RECOVERY_FREE_BYTES", 10 ** 18):
            with self.assertRaises(OSError):
                self.store.save_audio({"voice": "two"}, self.wav, [], 1.0, {})
        self.assertEqual(before, {p.name: p.read_bytes() for p in self.store.root.iterdir()})
        self.assertIsNotNone(self.store.load_audio(settings))

    def test_relocated_runtime_preserves_asr_and_voice_for_unchanged_source(self):
        import shutil
        settings = {"voice": "one"}
        self.store.save_asr(self.result, {})
        self.store.save_audio(settings, self.wav, [], 1.0, {})
        relocated = self.root / "новая папка"
        shutil.copytree(self.store.root.parent, relocated)
        fresh = StageRecovery(relocated, self.source, {"model": "small"})
        self.assertEqual(self.store.root.name, fresh.root.name)
        self.assertEqual(fresh.load_asr()[0], self.result)
        audio = Path(fresh.load_audio(settings)[0])
        self.assertEqual(audio.parent, fresh.root)
        self.assertEqual(audio.read_bytes(), self.wav.read_bytes())
        self.assertTrue((self.store.root / "asr.json").is_file())
        # A different external source is not equivalent merely by name/size.
        replacement = self.root / "other" / self.source.name
        replacement.parent.mkdir()
        shutil.copy2(self.source, replacement)
        other = StageRecovery(relocated, replacement, {"model": "small"})
        self.assertIsNone(other.load_asr())
        self.assertIsNone(other.load_audio(settings))

    def test_hardlinked_checkpoint_is_not_reused_written_or_discarded(self):
        import os
        settings = {"voice": "one"}
        self.store.save_asr(self.result, {})
        self.store.save_audio(settings, self.wav, [], 1.0, {})
        audio, manifest = self.store._audio_paths(settings)
        foreign = self.root / "foreign.wav"
        audio.rename(foreign)
        try:
            os.link(foreign, audio)
        except OSError as exc:
            self.skipTest(f"hardlink unavailable: {exc}")
        original = foreign.read_bytes()
        asr = self.store.root / "asr.json"
        before = asr.read_bytes()
        self.assertIsNone(self.store.load_audio(settings))
        with self.assertRaises(OSError):
            self.store.save_audio(settings, self.wav, [], 1.0, {})
        with self.assertRaises(OSError):
            self.store.discard(settings)
        self.assertEqual(foreign.read_bytes(), original)
        self.assertEqual(audio.read_bytes(), original)
        self.assertEqual(asr.read_bytes(), before)
        self.assertTrue(manifest.is_file())

    def test_progress_complete_records_only(self):
        p = self.root / "progress.txt"
        p.write_text("frame=12\nout_time_us=2000000\ntotal_size=100\nspeed=1.5x\nprogress=continue\nframe=13\nout_time_us=3000000\n", encoding="ascii")
        self.assertEqual(read_encode_progress(p)["out_time_us"], "2000000")
        with p.open("a") as f:
            f.write("progress=end\n")
        self.assertEqual(read_encode_progress(p)["out_time_us"], "3000000")


class PipelineResumeTests(unittest.TestCase):
    def test_interrupted_final_then_resume_skips_expensive_stages(self):
        import threading
        import types
        from contextlib import ExitStack
        import video_translator as vt
        with tempfile.TemporaryDirectory() as directory, ExitStack() as stack:
            root = Path(directory)
            source = root / "source.mp4"
            source.write_bytes(b"synthetic source")
            checkpoint = root / "translations.json"
            target = root / "out.mp4"
            stack.enter_context(patch("videotranslator.tts.cache.get_tts_cache_dir", return_value=root / "cache"))
            stack.enter_context(patch("videotranslator.pipeline.process.get_translation_checkpoints_dir", return_value=root / "stages"))
            stack.enter_context(patch("videotranslator.pipeline.process.is_cuda_available", return_value=False))
            stack.enter_context(patch("videotranslator.pipeline.process.select_audio_stream", return_value=1))
            stack.enter_context(patch("videotranslator.pipeline.process.write_subtitle_files", return_value={}))
            stack.enter_context(patch("videotranslator.pipeline.process.write_translation_report"))
            stack.enter_context(patch("videotranslator.pipeline.process.write_translated_text_file"))
            model = types.SimpleNamespace(transcribe=lambda *a, **k: {
                "language": "en", "text": "hello world",
                "segments": [{"start": 0.0, "end": 2.0, "text": "hello world"}],
            })
            mocks = {}
            for name, value in {
                "find_ffmpeg": "ffmpeg", "find_ffprobe": "ffprobe",
                "get_media_duration": 2.0, "extract_audio_for_whisper": True,
                "get_whisper_model": model, "translation_checkpoint_path": checkpoint,
            }.items():
                mocks[name] = stack.enter_context(patch.object(vt, name, return_value=value))
            vt.save_translation_checkpoint(checkpoint, str(source), "en", "ru", [
                {"start": 0.0, "end": 2.0, "source": "hello world",
                 "translated": "Привет мир"},
            ])
            events, ui_progress = [], []
            def make_translator():
                return vt.VideoTranslator(lambda _: None,
                    progress_cb=lambda value, text="": ui_progress.append((value, text)),
                    cancel_event=threading.Event(),
                    problem_cb=lambda event, **details: events.append(event))
            first = make_translator()
            def build(*args):
                voice = Path(first.temp_dir) / "voice.wav"
                with wave.open(str(voice), "wb") as w:
                    w.setparams((1, 2, 8000, 0, "NONE", "not compressed"))
                    w.writeframes(b"\x00\x01" * 16000)
                return str(voice), [], 2.0
            first.build_timeline = __import__("unittest").mock.Mock(side_effect=build)
            args = (str(source), str(target), "ru-RU-DmitryNeural", "small", False, 0)
            settings = {"hybrid_local_first": True, "auto_install_argos_pairs": False}
            first._get_local_translation_manager = __import__("unittest").mock.Mock(side_effect=AssertionError("unnecessary route probe"))
            with patch.object(vt, "assemble_final_video", side_effect=vt.CancelledError()):
                self.assertFalse(first.process(*args, audio_settings=settings))
            first.build_timeline.assert_called_once()
            first._get_local_translation_manager.assert_not_called()
            self.assertEqual(mocks["get_whisper_model"].call_count, 1)
            second = make_translator()
            second._get_local_translation_manager = __import__("unittest").mock.Mock(side_effect=AssertionError("unnecessary route probe"))
            second.build_timeline = __import__("unittest").mock.Mock(side_effect=AssertionError("repeated TTS"))
            def assemble(*args, **kwargs):
                self.assertTrue(Path(args[3]).is_file())
                kwargs["diagnostic"]("video_encode_progress", encoded_seconds=1.0, speed="1x")
                start = len(ui_progress)
                diagnostic = kwargs["diagnostic"]
                diagnostic("fragment_path_selected", fragments=2)
                diagnostic("fragment_reused", index=0)
                diagnostic("video_encode_progress", encoded_seconds=1.0, speed="2x")
                diagnostic("video_encode_progress", encoded_seconds=.5, speed="2x")
                diagnostic("fragment_finalizing", phase="audio")
                diagnostic("fragment_finalizing", phase="mux")
                values = [value for value, _ in ui_progress[start:]]
                self.assertEqual(values, sorted(values))
                self.assertEqual(values[-1], 99)
                self.assertIn((94, "Запись видео: 50.0% | скорость записи видео 2x | осталось — | восстановлено 1/2"), ui_progress)
                self.assertIn((99, "Сборка MP4: финальная запись | восстановлено 1/2"), ui_progress)
                diagnostic("video_encode_progress", encoded_seconds=2.0, speed="25.7x")
                self.assertEqual(ui_progress[-1][0], 99)
                self.assertNotIn("100%", ui_progress[-1][1])
                diagnostic("video_output_validation_started")
                self.assertIn("Проверяю видео", ui_progress[-1][1])
                diagnostic("video_publication", phase="publish")
                self.assertEqual(ui_progress[-1], (99, "Сохраняю проверенное видео…"))
                target.write_bytes(b"fixture published by mocked assembler")
                return str(target)
            with patch.object(vt, "assemble_final_video", side_effect=assemble):
                self.assertTrue(second.process(*args, audio_settings=settings))
            second.build_timeline.assert_not_called()
            second._get_local_translation_manager.assert_not_called()
            self.assertEqual(mocks["get_whisper_model"].call_count, 1)
            self.assertEqual(mocks["extract_audio_for_whisper"].call_count, 1)
            self.assertIn("asr_checkpoint_restored", events)
            self.assertIn("voice_checkpoint_restored", events)
            self.assertIn((94, "Запись видео: 50.0% | скорость записи видео 1x | осталось 00:01"), ui_progress)
            self.assertFalse(list((root / "stages").rglob("*.wav")))


    def test_quality_modes_partial_checkpoint_resume_preserves_manual_and_timing(self):
        import json
        import threading
        import types
        from contextlib import ExitStack
        from unittest.mock import Mock
        import video_translator as vt
        from videotranslator.translation.batching import build_translation_batch
        neutral = ('We are ready.', 'Please continue.', 'Мы готовы.', 'Продолжайте.')
        music = ('The guitar and metronome are ready.', 'Please continue.',
                 'Гитара и метроном готовы.', 'Продолжайте.')
        mixed = (music[0], 'Check the compiler and pull request.',
                 music[2], 'Проверьте компилятор и запрос на слияние.')
        legacy_it = ('Python code is ready.', neutral[1],
                     'Код Python готов.', neutral[3])
        cases = [
            ('smart', None, neutral, 'general', ''),
            ('max', None, neutral, 'general', ''),
            ('fast', None, neutral, 'general', ''),
            ('smart', 'general', music, 'general', ''),
            ('max', 'music', neutral, 'music', 'Музыка'),
            ('smart', 'auto', mixed, 'general', ''),
            ('fast', 'music', legacy_it, 'general', 'Программирование'),
        ]
        cases = [(mode, requested, phrases, resolved, topic, None)
                 for mode, requested, phrases, resolved, topic in cases]
        cases += [('smart', None, neutral, 'general', '', consent)
                  for consent in (True, False, "true", 1)]
        for mode, requested, phrases, resolved, topic, consent in cases:
            with self.subTest(mode=mode, requested=requested, phrases=phrases), tempfile.TemporaryDirectory() as directory, ExitStack() as stack:
                root = Path(directory)
                source, target = root / 'source.mp4', root / 'out.mp4'
                checkpoint = root / 'translations.json'
                source.write_bytes(b'synthetic source')
                raw = [
                    {'start': 0.0, 'end': 2.0, 'text': phrases[0]},
                    {'start': 2.2, 'end': 4.2, 'text': 'Wait for the signal.'},
                    {'start': 4.4, 'end': 6.4, 'text': phrases[1]},
                ]
                expected = [phrases[2], 'Ждите сигнала.', phrases[3]]
                stack.enter_context(patch('videotranslator.tts.cache.get_tts_cache_dir', return_value=root / 'cache'))
                stack.enter_context(patch('videotranslator.pipeline.process.get_translation_checkpoints_dir', return_value=root / 'stages'))
                stack.enter_context(patch('videotranslator.pipeline.process.get_translation_glossary_path', return_value=root / 'glossary.json'))
                stack.enter_context(patch('videotranslator.pipeline.process.is_cuda_available', return_value=False))
                stack.enter_context(patch('videotranslator.pipeline.process.select_audio_stream', return_value=1))
                subtitles = stack.enter_context(patch('videotranslator.pipeline.process.write_subtitle_files', return_value={}))
                stack.enter_context(patch('videotranslator.pipeline.process.write_translation_report'))
                stack.enter_context(patch('videotranslator.pipeline.process.write_translated_text_file'))
                model = types.SimpleNamespace(transcribe=lambda *a, **k: {
                    'language': 'en', 'text': ' '.join(s['text'] for s in raw),
                    'segments': [dict(s) for s in raw],
                })
                mocks = {}
                for name, value in {
                    'find_ffmpeg': 'ffmpeg', 'find_ffprobe': 'ffprobe',
                    'get_media_duration': 6.4, 'extract_audio_for_whisper': True,
                    'get_whisper_model': model, 'translation_checkpoint_path': checkpoint,
                }.items():
                    mocks[name] = stack.enter_context(patch.object(vt, name, return_value=value))
                vt.save_translation_checkpoint(checkpoint, str(source), 'en', 'ru', [
                    {'start': 2.2, 'end': 4.2, 'source': raw[1]['text'],
                     'translated': expected[1], 'manual': True, 'skip_tts': True},
                ])
                logs, plans, profiles = [], [], []
                def on_problem(event, **details):
                    if event == 'translation_profile_selected':
                        profiles.append((details['requested_profile'], details['resolved_profile']))
                    if event == 'translation_batch_plan':
                        plans.append((details['pending_segments'], details['checkpoint_hits'], details['batches']))
                def make_translator():
                    t = vt.VideoTranslator(logs.append, cancel_event=threading.Event(), problem_cb=on_problem)
                    t._get_local_translation_manager = Mock(return_value=Mock(has_local_route=Mock(return_value=False)))
                    t._sleep_or_cancel = Mock()
                    t.translate_records_batch = Mock(wraps=t.translate_records_batch)
                    return t
                def check_rows(rows, translations):
                    self.assertEqual([(r['start'], r['end'], r['source']) for r in rows],
                                     [(s['start'], s['end'], s['text']) for s in raw])
                    self.assertEqual([r['translated'] for r in rows], translations)
                    self.assertTrue(rows[1]['manual'])
                    self.assertTrue(rows[1]['skip_tts'])
                args = (str(source), str(target), 'ru-RU-DmitryNeural', 'small', False, 0)
                settings = {'translation_quality': mode, 'hybrid_local_first': True,
                            'auto_install_argos_pairs': False}
                if requested is not None:
                    settings['translation_profile'] = requested
                if consent is not None:
                    settings['translation_context_online_consent'] = consent
                first = make_translator()
                first.build_timeline = Mock(side_effect=AssertionError('TTS before complete translation'))
                def initial_online(payload, *args, **kwargs):
                    self.assertNotIn(raw[1]['text'], payload)
                    if mode == 'fast':
                        # Fast may use its old non-contiguous marked batch; the
                        # existing final integrity gate must still block bad output.
                        return payload.replace(raw[0]['text'], expected[0]).replace(raw[2]['text'], '500 server error')
                    return {raw[0]['text']: expected[0], raw[2]['text']: '500 server error'}[payload]
                first._translate_google_segment = Mock(side_effect=initial_online)
                with patch.object(vt, 'assemble_final_video') as assemble:
                    self.assertFalse(first.process(*args, audio_settings=settings), '\n'.join(logs))
                    assemble.assert_not_called()
                first.build_timeline.assert_not_called()
                self.assertTrue(first.translate_records_batch.call_args_list)
                self.assertEqual(
                    [c.kwargs.get('context_window', False) for c in first.translate_records_batch.call_args_list],
                    [mode == 'smart' and consent is True] * first.translate_records_batch.call_count)
                self.assertEqual((first.translation_profile, first.course_topic), (resolved, topic))
                subtitles.assert_not_called()
                self.assertEqual(plans, [(2, 1, 1 if mode == 'fast' else 2)])
                if mode == 'fast':
                    payload, _ = build_translation_batch([(1, raw[0]['text']), (3, raw[2]['text'])])
                    self.assertEqual([c.args[0] for c in first._translate_google_segment.call_args_list], [payload])
                else:
                    self.assertEqual([c.args[0] for c in first._translate_google_segment.call_args_list],
                                     [raw[0]['text'], raw[2]['text'], raw[2]['text']])
                check_rows(json.loads(checkpoint.read_text(encoding='utf-8-sig'))['segments'],
                           [expected[0], expected[1], ''])
                self.assertFalse(target.exists())
                second = make_translator()
                second._translate_google_segment = Mock(return_value=expected[2])
                def build(rows, duration, voice):
                    check_rows(rows, expected)
                    self.assertAlmostEqual(duration, 6.4)
                    voice_path = Path(second.temp_dir) / 'voice.wav'
                    with wave.open(str(voice_path), 'wb') as w:
                        w.setparams((1, 2, 8000, 0, 'NONE', 'not compressed'))
                        w.writeframes(b'\x00\x01' * 51200)
                    return str(voice_path), [], 6.4
                second.build_timeline = Mock(side_effect=build)
                def assemble(*args, **kwargs):
                    self.assertTrue(Path(args[3]).is_file())
                    target.write_bytes(b'fixture published by mocked assembler')
                    return str(target)
                with patch.object(vt, 'assemble_final_video', side_effect=assemble):
                    self.assertTrue(second.process(*args, audio_settings=settings), '\n'.join(logs))
                self.assertEqual(plans[-1], (1, 2, 1))
                self.assertEqual([c.args[0] for c in second._translate_google_segment.call_args_list], [raw[2]['text']])
                second.build_timeline.assert_called_once()
                self.assertEqual([c.kwargs.get('context_window', False) for c in second.translate_records_batch.call_args_list],
                                 [mode == 'smart' and consent is True])
                self.assertEqual((second.translation_profile, second.course_topic), (resolved, topic))
                self.assertEqual(profiles, [] if mode == 'fast' else [(requested or 'auto', resolved)] * 2)
                self.assertEqual(mocks['get_whisper_model'].call_count, 1)
                self.assertEqual(mocks['extract_audio_for_whisper'].call_count, 1)
                subtitles.assert_called_once()
                check_rows(subtitles.call_args.args[1], expected)
                self.assertEqual(source.read_bytes(), b'synthetic source')

    def test_automatic_profile_snapshot_survives_queue_roundtrip(self):
        from types import SimpleNamespace
        from videotranslator.config import MODELS_MAP, normalize_audio_settings
        from videotranslator.ui.batch_start import UIBatchStartMixin
        from videotranslator.recovery.batch import create_batch_recovery_state
        from videotranslator.recovery.tasks import (
            create_task_queue_state, create_translation_task,
            save_task_queue_state, load_task_queue_state,
        )

        def var(value):
            return SimpleNamespace(get=lambda: value)

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / 'source.mp4'
            source.write_bytes(b'synthetic source')
            state = create_task_queue_state()
            for mode, profile in [('smart', 'music'), ('max', 'general'),
                                  ('offline', 'it'), ('smart', None), ('fast', 'music')]:
                with self.subTest(mode=mode, profile=profile):
                    chosen = {'translation_quality': mode, 'translation_context_online_consent': True}
                    if profile is not None:
                        chosen['translation_profile'] = profile
                    form = SimpleNamespace(
                        var_auto_ru=var(True), combo_voice=var(''),
                        combo_model=var(next(iter(MODELS_MAP))),
                        var_keep=var(True), var_volume=var(30), var_review=var(True),
                        _get_audio_settings=lambda: normalize_audio_settings(chosen),
                    )
                    settings, runtime = UIBatchStartMixin._snapshot_batch_settings(form)
                    self.assertEqual(settings['audio'], runtime['audio_settings'])
                    self.assertEqual(settings['model'], 'auto')
                    self.assertEqual(settings['audio'].get('translation_quality'), None if mode == 'fast' else mode)
                    self.assertEqual(settings['audio'].get('translation_context_online_consent'), True if mode == 'smart' else None)
                    self.assertEqual(settings['audio'].get('translation_profile'), None if mode == 'fast' else profile)
                    batch = create_batch_recovery_state([str(source)], str(root), settings)
                    task = create_translation_task(batch)
                    state['tasks'].append(task)
                    settings['audio']['translation_profile'] = 'education'
                    chosen['translation_profile'] = 'business'
                    chosen['translation_context_online_consent'] = False
            path = root / 'queue.json'
            save_task_queue_state(state, path)
            restored = load_task_queue_state(path)
            self.assertEqual(len(restored['tasks']), 5)
            self.assertEqual([normalize_audio_settings(task['batch_state']['settings']['audio']).get('translation_context_online_consent')
                              for task in restored['tasks']], [True, None, None, True, None])
            self.assertEqual(
                [(audio.get('translation_quality'), audio.get('translation_profile'))
                 for task in restored['tasks']
                 for audio in [normalize_audio_settings(task['batch_state']['settings']['audio'])]],
                [('smart', 'music'), ('max', 'general'), ('offline', 'it'), ('smart', None), (None, None)],
            )
            self.assertEqual(source.read_bytes(), b'synthetic source')

    def test_legacy_subtitle_projection_preserves_windows_and_words(self):
        from videotranslator.translation.context import subtitle_segments
        rows = [{'start': 0.0, 'end': 4.2, 'source': 'Wait here until I return.',
                 'translated': 'Ждите здесь пока я вернусь.'}]
        groups = {(0.0, 4.2): [(0.0, 2.0, 'Wait here'), (2.2, 4.2, 'until I return.')]}
        before = [dict(r) for r in rows]
        projected = subtitle_segments(rows, groups)
        self.assertEqual([(r['start'], r['end'], r['source']) for r in projected], groups[(0.0, 4.2)])
        self.assertEqual(' '.join(r['translated'] for r in projected), rows[0]['translated'])
        self.assertEqual(rows, before)


class ProgressWatchdogTests(unittest.TestCase):
    def test_stalled_process_is_terminated(self):
        import subprocess
        from unittest.mock import Mock
        from videotranslator.media.process import run_subprocess
        proc = Mock()
        proc.communicate.side_effect = [subprocess.TimeoutExpired("ffmpeg", 1), ("", "")]
        for duration in ("100", "1"):
            with self.subTest(duration=duration):
                proc.reset_mock()
                proc.communicate.side_effect = [subprocess.TimeoutExpired("ffmpeg", 1), ("", "")]
                with patch("videotranslator.media.process.subprocess.Popen", return_value=proc), \
                     patch("videotranslator.media.process.time.monotonic", side_effect=[0, 0, 1, 601, 602]), \
                     patch("videotranslator.media.process.read_encode_progress", return_value={}), \
                     patch("videotranslator.media.process.os.path.getsize", return_value=0):
                    with self.assertRaises(subprocess.TimeoutExpired) as caught:
                        run_subprocess(["ffmpeg", "-progress", "progress.txt", "-t", duration, "out.mp4"], 1000)
                self.assertEqual(caught.exception.timeout, 600)
                proc.kill.assert_called_once()


    @unittest.skipUnless(__import__("os").environ.get("VT_RUN_MEDIA_TESTS") == "1", "Opt-in FFmpeg")
    def test_real_ffmpeg_progress(self):
        import shutil
        from videotranslator.media.process import run_subprocess
        ffmpeg = shutil.which("ffmpeg")
        self.assertTrue(ffmpeg)
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            path = root / "progress.txt"
            output = root / "test.mp4"
            observed = []
            result = run_subprocess([ffmpeg, "-y", "-nostats", "-progress", str(path),
                "-re", "-f", "lavfi", "-i", "color=c=blue:s=64x64:r=10:d=7",
                "-c:v", "libx264", "-threads", "1", "-t", "7", str(output)],
                timeout=20, heartbeat_cb=lambda event, **details: observed.append((event, details)))
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertTrue(output.is_file())
            self.assertEqual(read_encode_progress(path)["progress"], "end")
            seconds = [d["encoded_seconds"] for event, d in observed
                       if event == "video_encode_progress"]
            self.assertTrue(any(0 < value < 6 for value in seconds), seconds)
            self.assertGreater(max(seconds), 6, seconds)
            self.assertEqual(seconds, sorted(seconds), seconds)
