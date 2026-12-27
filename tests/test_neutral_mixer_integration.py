"""Package A RED: real VT5 reuse, strict opt-in, export gain and fragment recovery.

No provider/network or owner runtime is used. Media checks require real FFmpeg.
"""
import array
from contextlib import ExitStack, nullcontext
import json
import math
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import threading
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch
import wave

from videotranslator.config import normalize_audio_settings
from videotranslator.media import final_video
from videotranslator.pipeline import process, timeline_build, tts_prepare


class NeutralMixerRoutingTests(unittest.TestCase):
    def test_strict_version_opt_in_preserves_legacy(self):
        self.assertNotIn("voice_artifact_version", normalize_audio_settings({}))
        self.assertEqual(normalize_audio_settings({"voice_artifact_version": 1})["voice_artifact_version"], 1)
        for marker in (True, False, None, "1", 1.0, 0, 2):
            with self.subTest(marker=marker), self.assertRaises(ValueError):
                normalize_audio_settings({"voice_artifact_version": marker})

    def test_legacy_and_neutral_facade_kwargs(self):
        with patch.object(process, "assemble_final_video") as assemble:
            process._assemble_with_mixer_settings({"voice_volume_pct": 150}, "ffmpeg")
            self.assertEqual(assemble.call_args.kwargs, {})
            process._assemble_with_mixer_settings(
                {"voice_artifact_version": 1, "voice_volume_pct": 75, "duck_original": False}, "ffmpeg")
            self.assertEqual(assemble.call_args.kwargs, {
                "voice_artifact_version": 1, "voice_volume_pct": 75, "duck_original": False})
            for marker in (True, None, 2):
                assemble.reset_mock()
                with self.subTest(marker=marker), self.assertRaises(ValueError):
                    process._assemble_with_mixer_settings({"voice_artifact_version": marker}, "ffmpeg")
                assemble.assert_not_called()

    def test_master_dispatch_separate_paths_no_legacy_fallback(self):
        with tempfile.TemporaryDirectory() as directory:
            task = SimpleNamespace(temp_dir=directory, ffmpeg="ffmpeg", log=Mock(),
                                   cancel=threading.Event(), audio_settings={"voice_artifact_version": 1})
            method = timeline_build.TimelineBuildMixin._master_timeline_voice
            with patch.object(timeline_build, "master_neutral_voice_audio", return_value="neutral.wav") as neutral, \
                    patch.object(timeline_build, "master_voice_audio", return_value="legacy.wav") as legacy:
                self.assertEqual(method(task, "mixed.wav", 2.0), "neutral.wav")
                self.assertEqual(Path(neutral.call_args.args[2]).name, "final_voice_neutral_v1.wav")
                legacy.assert_not_called()
                neutral.side_effect = RuntimeError("no filter")
                with self.assertRaisesRegex(RuntimeError, "no filter"):
                    method(task, "mixed.wav", 2.0)
                legacy.assert_not_called()
                task.audio_settings = {}
                self.assertEqual(method(task, "mixed.wav", 2.0), "legacy.wav")
                self.assertEqual(Path(legacy.call_args.args[2]).name, "final_voice_master.wav")

    def test_prepared_cache_both_lookups_ignore_only_mix_controls_in_v1(self):
        def keys(settings):
            cache = Mock()
            cache.key_lock.side_effect = lambda _: nullcontext()
            cache.restore.side_effect = [False, True]
            task = SimpleNamespace(
                target_info={"code": "ru"}, temp_dir="unused", audio_settings=settings,
                hybrid_translation_settings={"local_piper_fallback": False},
                _tts_allow_gtts_fallback=False, tts_cache=cache,
                _increment_tts_stat=Mock(), generate_tts=Mock(return_value="edge_tts"))
            path, provider = tts_prepare.TTSPrepareMixin._get_prepared_tts_audio(
                task, "hello", "voice", 5, 0, "test")
            # Positional order is text, voice, segment index, rate, tag.
            self.assertEqual(provider, "edge_tts")
            self.assertTrue(path.endswith(".wav"))
            self.assertEqual(cache.make_key.call_count, 2)
            result = [call.kwargs["extra"] for call in cache.make_key.call_args_list]
            self.assertEqual(result[0], result[1])
            return result
        base = {"voice_artifact_version": 1, "voice_volume_pct": 50,
                "duck_original": False, "future_unknown": "keep"}
        changed = dict(base, voice_volume_pct=150, duck_original=True)
        self.assertEqual(keys(base), keys(changed))
        self.assertNotEqual(keys(base), keys(dict(changed, future_unknown="changed")))
        legacy = {key: value for key, value in base.items() if key != "voice_artifact_version"}
        self.assertNotEqual(keys(legacy), keys(dict(legacy, voice_volume_pct=150)))
        self.assertNotEqual(keys(legacy), keys(base))

    def test_pipeline_resume_after_mix_change_reuses_neutral_vt5(self):
        import video_translator as vt
        with tempfile.TemporaryDirectory() as directory, ExitStack() as stack:
            root = Path(directory)
            source, target = root / "source.mp4", root / "out.mp4"
            source.write_bytes(b"synthetic source")
            checkpoint = root / "translations.json"
            for name, value in {
                "videotranslator.tts.cache.get_tts_cache_dir": root / "cache",
                "videotranslator.pipeline.process.get_translation_checkpoints_dir": root / "stages",
                "videotranslator.pipeline.process.get_translation_glossary_path": root / "glossary.json",
                "videotranslator.pipeline.process.is_cuda_available": False,
                "videotranslator.pipeline.process.select_audio_stream": 1,
                "videotranslator.pipeline.process.write_subtitle_files": {},
                "videotranslator.pipeline.process.write_translation_report": None,
                "videotranslator.pipeline.process.write_translated_text_file": None,
            }.items():
                stack.enter_context(patch(name, return_value=value))
            model = SimpleNamespace(transcribe=lambda *a, **k: {
                "language": "en", "text": "hello world",
                "segments": [{"start": 0.0, "end": 2.0, "text": "hello world"}]})
            mocks = {}
            for name, value in {
                "find_ffmpeg": "ffmpeg", "find_ffprobe": "ffprobe",
                "get_media_duration": 2.0, "extract_audio_for_whisper": True,
                "get_whisper_model": model, "translation_checkpoint_path": checkpoint,
            }.items():
                mocks[name] = stack.enter_context(patch.object(vt, name, return_value=value))
            vt.save_translation_checkpoint(checkpoint, str(source), "en", "ru", [
                {"start": 0.0, "end": 2.0, "source": "hello world", "translated": "Привет мир"}])
            events = []
            def translator():
                t = vt.VideoTranslator(lambda _: None, cancel_event=threading.Event(),
                                       problem_cb=lambda event, **details: events.append(event))
                t._get_local_translation_manager = Mock(side_effect=AssertionError("unnecessary route probe"))
                return t
            first = translator()
            def build(*args):
                voice = Path(first.temp_dir) / "final_voice_neutral_v1.wav"
                with wave.open(str(voice), "wb") as w:
                    w.setparams((2, 4, 44100, 0, "NONE", "not compressed"))
                    w.writeframes(bytes(2 * 44100 * 8))
                return str(voice), [], 2.0
            first.build_timeline = Mock(side_effect=build)
            args = (str(source), str(target), "ru-RU-DmitryNeural", "small", True, 20)
            settings = {"voice_artifact_version": 1, "voice_volume_pct": 50, "duck_original": False,
                        "hybrid_local_first": True, "auto_install_argos_pairs": False}
            with patch.object(vt, "assemble_final_video", side_effect=vt.CancelledError()) as initial:
                self.assertFalse(first.process(*args, audio_settings=settings))
                initial.assert_called_once()
            first.build_timeline.assert_called_once()
            second = translator()
            second.build_timeline = Mock(side_effect=AssertionError("repeated TTS"))
            def assemble(*args, **kwargs):
                with wave.open(args[3], "rb") as w:
                    self.assertEqual((w.getsampwidth(), w.getnchannels(), w.getframerate()), (4, 2, 44100))
                self.assertEqual(kwargs["voice_artifact_version"], 1)
                self.assertEqual(kwargs["voice_volume_pct"], 150)
                self.assertIs(kwargs["duck_original"], True)
                target.write_bytes(b"fixture publication")
                return str(target)
            with patch.object(vt, "assemble_final_video", side_effect=assemble):
                self.assertTrue(second.process(*args, audio_settings=dict(settings, voice_volume_pct=150, duck_original=True)))
            second.build_timeline.assert_not_called()
            self.assertEqual(mocks["get_whisper_model"].call_count, 1)
            self.assertEqual(mocks["extract_audio_for_whisper"].call_count, 1)
            self.assertIn("voice_checkpoint_restored", events)

    def test_pipeline_preview_cancel_then_accept_reuses_vt5_and_exact_plan(self):
        import video_translator as vt
        with tempfile.TemporaryDirectory() as directory, ExitStack() as stack:
            root = Path(directory)
            source, target = root / "source.mp4", root / "out.mp4"
            source.write_bytes(b"synthetic source")
            checkpoint = root / "translations.json"
            for name, value in {
                "videotranslator.tts.cache.get_tts_cache_dir": root / "cache",
                "videotranslator.pipeline.process.get_translation_checkpoints_dir": root / "stages",
                "videotranslator.pipeline.process.get_translation_glossary_path": root / "glossary.json",
                "videotranslator.pipeline.process.is_cuda_available": False,
                "videotranslator.pipeline.process.select_audio_stream": 1,
                "videotranslator.pipeline.process.write_subtitle_files": {},
                "videotranslator.pipeline.process.write_translation_report": None,
                "videotranslator.pipeline.process.write_translated_text_file": None,
            }.items():
                stack.enter_context(patch(name, return_value=value))
            model = SimpleNamespace(transcribe=lambda *a, **k: {
                "language": "en", "text": "hello world",
                "segments": [{"start": 0.0, "end": 2.0, "text": "hello world"}]})
            mocks = {}
            for name, value in {
                "find_ffmpeg": "ffmpeg", "find_ffprobe": "ffprobe",
                "get_media_duration": 2.0, "extract_audio_for_whisper": True,
                "get_whisper_model": model, "translation_checkpoint_path": checkpoint,
            }.items():
                mocks[name] = stack.enter_context(patch.object(vt, name, return_value=value))
            vt.save_translation_checkpoint(checkpoint, str(source), "en", "ru", [
                {"start": 0.0, "end": 2.0, "source": "hello world", "translated": "Привет мир"}])
            events = []
            def translator():
                t = vt.VideoTranslator(lambda _: None, cancel_event=threading.Event(),
                                       problem_cb=lambda event, **details: events.append(event))
                t._get_local_translation_manager = Mock(side_effect=AssertionError("unnecessary route probe"))
                return t
            first = translator()
            def build(*args):
                voice = Path(first.temp_dir) / "final_voice_neutral_v1.wav"
                with wave.open(str(voice), "wb") as w:
                    w.setparams((2, 4, 44100, 0, "NONE", "not compressed"))
                    w.writeframes(bytes(2 * 44100 * 8))
                return str(voice), [], 2.0
            first.build_timeline = Mock(side_effect=build)
            args = (str(source), str(target), "ru-RU-DmitryNeural", "small", True, 20)
            settings = {"voice_artifact_version": 1, "voice_volume_pct": 50, "duck_original": False,
                        "hybrid_local_first": True, "auto_install_argos_pairs": False}
            timing = {"format_start_time": 0.0, "video": {"fps": 25.0, "duration": 2.0},
                      "audio": {"index": 1, "start_time": 0.0, "duration": 2.0}}
            stack.enter_context(patch.object(final_video, "probe_media_timing", return_value=timing))
            stack.enter_context(patch.object(final_video, "ffmpeg_has_filter", return_value=True))
            from videotranslator.media.mix_preview import MixTaskSnapshot
            entry = {}
            persist = Mock(return_value=True)
            state = MixTaskSnapshot("durable-task", 1, entry, persist)
            cancelled_review = Mock(return_value=None)
            with patch.object(vt, "assemble_final_video") as initial:
                self.assertFalse(first.process(*args, audio_settings=settings, mix_preview=cancelled_review,
                                               mix_preview_state=state))
                cancelled_review.assert_called_once()
                initial.assert_not_called()
            self.assertNotIn("accepted_mix", entry)
            persist.assert_not_called()
            first.build_timeline.assert_called_once()
            second = translator()
            second.build_timeline = Mock(side_effect=AssertionError("repeated TTS"))
            accepted = []
            def review(session):
                session.revise(session.task_id, voice_volume_pct=150, original_volume_pct=60)
                generation, _, _ = session.snapshot(session.task_id)
                plan = session.accept(session.task_id, generation)
                accepted.append(plan)
                return plan
            def assemble(*args, **kwargs):
                self.assertIs(kwargs["accepted_mix_plan"], accepted[-1])
                self.assertEqual(accepted[-1].voice_volume_pct, 150)
                self.assertEqual(accepted[-1].original_volume_pct, 60)
                accepted[-1].assert_current(args[2], args[3])
                self.assertIn("accepted_mix", entry)
                self.assertEqual(persist.call_count, len(accepted))
                if len(accepted) == 1:
                    raise vt.CancelledError()
                target.write_bytes(b"fixture publication")
                return str(target)
            with patch.object(vt, "assemble_final_video", side_effect=assemble):
                self.assertFalse(second.process(*args, audio_settings=settings, mix_preview=review,
                                                mix_preview_state=state))
            second.build_timeline.assert_not_called()
            self.assertFalse(target.exists())
            # JSON round trip models a new process and durable task reload.
            restored_entry = json.loads(json.dumps(entry))
            third = translator()
            third.build_timeline = Mock(side_effect=AssertionError("repeated TTS on accepted-mix recovery"))
            def restored_review(session):
                generation, plan, _ = session.snapshot(session.task_id)
                self.assertEqual((plan.original_volume_pct, plan.voice_volume_pct), (60, 150))
                accepted.append(session.accept(session.task_id, generation))
                return accepted[-1]
            restored_state = MixTaskSnapshot("durable-task", 1, restored_entry, persist)
            with patch.object(vt, "assemble_final_video", side_effect=assemble):
                self.assertTrue(third.process(*args, audio_settings=settings, mix_preview=restored_review,
                                              mix_preview_state=restored_state))
            third.build_timeline.assert_not_called()
            self.assertEqual(mocks["get_whisper_model"].call_count, 1)
            self.assertEqual(mocks["extract_audio_for_whisper"].call_count, 1)
            self.assertIn("voice_checkpoint_restored", events)

    def test_invalid_export_marker_fails_before_probe(self):
        with patch.object(final_video, "probe_media_timing") as probe:
            for marker in (True, "1", 2):
                with self.subTest(marker=marker), self.assertRaises(ValueError):
                    final_video.assemble_final_video("ffmpeg", "ffprobe", "in", "voice", "out", ".",
                                                     2.0, False, 0, voice_artifact_version=marker)
            probe.assert_not_called()


@unittest.skipUnless(os.environ.get("VT_RUN_MEDIA_TESTS") == "1", "native opt-in")
class NeutralMixerMediaTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="vt-neutral-mix-")
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.ffmpeg, self.ffprobe = shutil.which("ffmpeg"), shutil.which("ffprobe")
        self.assertTrue(self.ffmpeg and self.ffprobe)
        self.source = self.root / "source.mp4"
        self.ff("-f", "lavfi", "-i", "testsrc2=size=256x144:rate=25:duration=2.4",
                "-f", "lavfi", "-i", "sine=frequency=440:sample_rate=48000:duration=2.4",
                "-c:v", "libx264", "-pix_fmt", "yuv420p", "-g", "15", "-bf", "2",
                "-threads", "1", "-c:a", "aac", "-t", "2.4", self.source)
        self.encoders = [("fixture", ["-c:v", "libx264", "-preset", "veryfast",
                                     "-crf", "20", "-pix_fmt", "yuv420p", "-threads", "1"])]

    def ff(self, *args):
        return subprocess.run([self.ffmpeg, "-v", "error", "-nostdin", "-y", *map(str, args)],
                              check=True, capture_output=True, timeout=60).stdout

    def voice(self, duration, *, peak=0.06, active=None):
        path = self.root / "neutral.wav"
        # PCM32, storage scale 0.5. Expected output peak at 100% is 0.12.
        data = array.array("i")
        for i in range(round(44100 * duration)):
            enabled = active is None or active[0] <= i / 44100 < active[1]
            sample = round(peak * (2**31 - 1) * math.sin(2 * math.pi * 660 * i / 44100)) if enabled else 0
            data.extend((sample, sample))
        with wave.open(str(path), "wb") as w:
            w.setparams((2, 4, 44100, 0, "NONE", "not compressed"))
            w.writeframes(data.tobytes())
        return path

    def stereo_samples(self, output, start, duration):
        # Keep the actual stereo channels. FFmpeg's implicit -ac 1 downmix
        # adds 3 dB to correlated dual-mono signals; it is not a channel peak.
        pcm = self.ff("-i", output, "-ss", str(start), "-t", str(duration),
                      "-map", "0:a:0", "-ar", "44100", "-ac", "2", "-f", "f32le", "-")
        samples = array.array("f", pcm)
        self.assertEqual(len(samples) % 2, 0)
        self.assertGreaterEqual(len(samples) // 2, round(44100 * duration) - 32)
        return samples[::2], samples[1::2]

    def amplitudes(self, output, start, duration=0.16, *, background_freq=440):
        left, right = self.stereo_samples(output, start, duration)
        def amplitude(samples, freq):
            return 2 * abs(sum(s * complex(math.cos(2*math.pi*freq*i/44100),
                                           math.sin(2*math.pi*freq*i/44100))
                               for i, s in enumerate(samples))) / len(samples)
        result = []
        for freq in (background_freq, 660):
            l, r = amplitude(left, freq), amplitude(right, freq)
            # All fixtures are centered mono or dual mono. Check both channels,
            # rather than permitting a missing or amplified channel to pass.
            self.assertAlmostEqual(l, r, delta=0.004)
            result.append((l + r) / 2)
        return tuple(result)

    def render(self, name, voice, gain, *, pauses=None, keep=False, reencode=False,
               fragment=False, stream=1, duck=False, original_volume=50, accepted_mix_plan=None):
        output = self.root / (name + ".mp4")
        events = []
        real_run = final_video.run_subprocess
        def controlled(cmd, **kwargs):
            if reencode and Path(cmd[-1]).name == "final_build_copy.mp4":
                return subprocess.CompletedProcess(cmd, 1, "", "forced copy rejection")
            return real_run(cmd, **kwargs)
        with patch.object(final_video, "run_subprocess", side_effect=controlled), \
             patch.object(final_video, "final_video_encoder_attempts", return_value=self.encoders), \
             patch.object(final_video, "HEAVY_PAUSE_SYNC_COUNT", 1 if fragment else 10000), \
             patch("videotranslator.media.fragment_assembly.FRAGMENT_SECONDS", 1), \
             patch("videotranslator.media.fragment_assembly.get_translation_checkpoints_dir",
                   return_value=self.root / "checkpoints"):
            final_video.assemble_final_video(
                self.ffmpeg, self.ffprobe, str(self.source), str(voice), str(output), str(self.root),
                2.4, keep, original_volume, pause_plan=pauses, final_dur=2.4 + sum(p["duration"] for p in (pauses or [])),
                audio_stream_index=stream, duck_original=duck, voice_artifact_version=1,
                voice_volume_pct=gain, diagnostic=lambda event, **details: events.append(event),
                **({"accepted_mix_plan": accepted_mix_plan} if accepted_mix_plan is not None else {}))
        self.assertTrue(output.is_file())
        streams = json.loads(subprocess.run([self.ffprobe, "-v", "error", "-show_streams", "-of", "json", str(output)],
                             check=True, capture_output=True, timeout=30).stdout)["streams"]
        expected = 2.4 + sum(p["duration"] for p in (pauses or []))
        for kind in ("video", "audio"):
            selected = next(s for s in streams if s["codec_type"] == kind)
            self.assertAlmostEqual(float(selected["duration"]), expected, delta=0.07)
            if kind == "audio":
                self.assertEqual(selected["channels"], 2)
        if fragment:
            self.assertIn("fragment_path_selected", events)
            self.assertNotIn("fragment_fallback", events)
        return output, events

    def test_ordinary_voice_gain_is_applied_once_copy_and_reencode(self):
        voice = self.voice(2.4)
        for reencode in (False, True):
            for gain in (50, 100, 150):
                with self.subTest(reencode=reencode, gain=gain):
                    out, _ = self.render(f"ordinary-{reencode}-{gain}", voice, gain, reencode=reencode)
                    bg, signal = self.amplitudes(out, 1.0)
                    self.assertLess(bg, 0.008)
                    self.assertAlmostEqual(signal, 0.12 * gain / 100, delta=0.015)

    def test_ordinary_mix_preserves_background_and_gain_ratio(self):
        voice = self.voice(2.4)
        low, _ = self.render("low", voice, 50, keep=True)
        high, _ = self.render("high", voice, 150, keep=True)
        bg1, v1 = self.amplitudes(low, 1.0)
        bg2, v2 = self.amplitudes(high, 1.0)
        self.assertGreater(bg1, 0.025)
        self.assertAlmostEqual(bg2 / bg1, 1.0, delta=0.12)
        self.assertAlmostEqual(v2 / v1, 3.0, delta=0.25)


    def test_original_volume_zero_and_full_preserve_voice(self):
        voice = self.voice(2.4)
        outputs = [self.render("orig-" + str(level), voice, 100, keep=True,
                               original_volume=level)[0] for level in (0, 100)]
        muted, full = [self.amplitudes(out, 1.0) for out in outputs]
        self.assertLess(muted[0], 0.008)
        self.assertGreater(full[0], 0.06)
        self.assertAlmostEqual(muted[1], 0.12, delta=0.015)
        self.assertAlmostEqual(full[1], muted[1], delta=0.015)

    def test_pcm_preview_disk_guard_preserves_existing_file(self):
        from videotranslator.media.mix_preview import render_audio_preview
        from videotranslator.media.mix_plan import build_neutral_mix_plan
        voice = self.voice(2.4)
        timing = final_video.probe_media_timing(
            self.ffprobe, str(self.source), audio_stream_index=1, first_audio=True)
        plan = build_neutral_mix_plan(
            self.source, voice, timing=timing, audio_stream_index=1,
            video_duration=2.4, final_duration=2.4, pauses=[],
            keep_original=True, original_volume_pct=50, voice_volume_pct=100,
            requested_ducking=False, effective_ducking=False)
        output = self.root / "existing.wav"
        output.write_bytes(b"existing preview")
        with patch("videotranslator.media.mix_preview.shutil.disk_usage",
                   return_value=SimpleNamespace(free=0)), \
                patch("videotranslator.media.mix_preview.run_subprocess") as render:
            with self.assertRaisesRegex(OSError, "free disk space"):
                render_audio_preview(self.ffmpeg, self.ffprobe, self.source, voice,
                                     output, self.root, plan)
            render.assert_not_called()
        self.assertEqual(output.read_bytes(), b"existing preview")
        self.assertEqual(list(self.root.glob(".mix-preview-*")), [])

    def test_minute_preview_stereo_resample_and_tail(self):
        from videotranslator.media.mix_preview import render_audio_preview
        from videotranslator.media.mix_plan import build_neutral_mix_plan
        duration = 60
        source = self.root / "minute.mp4"
        self.ff("-f", "lavfi", "-i", "color=size=128x72:rate=25:duration=60",
                "-f", "lavfi", "-i", "sine=frequency=440:sample_rate=32000:duration=60",
                "-c:v", "libx264", "-preset", "ultrafast", "-threads", "1",
                "-c:a", "aac", "-ac", "2", "-t", "60", source)
        voice = self.root / "minute-neutral.wav"
        block = array.array("i")
        for i in range(44100):
            sample = round(0.06 * (2**31 - 1) * math.sin(2 * math.pi * 660 * i / 44100))
            block.extend((sample, sample))
        with wave.open(str(voice), "wb") as w:
            w.setparams((2, 4, 44100, 0, "NONE", "not compressed"))
            for _ in range(duration):
                w.writeframesraw(block.tobytes())
        timing = final_video.probe_media_timing(
            self.ffprobe, str(source), audio_stream_index=1, first_audio=True)
        plan = build_neutral_mix_plan(
            source, voice, timing=timing, audio_stream_index=1,
            video_duration=duration, final_duration=duration, pauses=[],
            keep_original=True, original_volume_pct=50, voice_volume_pct=100,
            requested_ducking=False, effective_ducking=False)
        output = self.root / "minute-preview.wav"
        render_audio_preview(self.ffmpeg, self.ffprobe, source, voice, output, self.root, plan)
        with wave.open(str(output), "rb") as w:
            self.assertEqual((w.getnchannels(), w.getsampwidth(), w.getframerate()), (2, 2, 44100))
            self.assertAlmostEqual(w.getnframes() / 44100, duration, delta=0.04)
        for start in (0.25, 30.0, 59.6):
            bg, translated = self.amplitudes(output, start)
            self.assertGreater(bg, 0.02)
            self.assertAlmostEqual(translated, 0.12, delta=0.015)
        self.assertEqual(list(self.root.glob(".mix-preview-*")), [])

    def test_pause_sync_and_fragment_have_same_gain_and_pause_silence(self):
        pauses = [{"at": 0.4, "duration": 0.2}, {"at": 1.6, "duration": 0.2}]
        voice = self.voice(2.8)
        ordinary, _ = self.render("pause", voice, 100, pauses=pauses, keep=True)
        fragments, first = self.render("fragment", voice, 100, pauses=pauses, keep=True, fragment=True)
        repeated, second = self.render("fragment-repeat", voice, 100, pauses=pauses, keep=True, fragment=True)
        self.assertIn("fragment_encoded", first)
        self.assertIn("fragment_reused", second)
        self.assertNotIn("fragment_encoded", second)
        for start in (0.12, 0.42, 0.72, 1.82, 2.12):
            with self.subTest(start=start):
                a, b = self.amplitudes(ordinary, start)
                c, d = self.amplitudes(fragments, start)
                e, f = self.amplitudes(repeated, start)
                self.assertAlmostEqual(c, a, delta=0.012)
                self.assertAlmostEqual(d, b, delta=0.015)
                self.assertAlmostEqual(e, c, delta=0.004)
                self.assertAlmostEqual(f, d, delta=0.004)
                self.assertGreater(b, 0.09)
                if start in (0.42, 1.82):
                    self.assertLess(a, 0.012)
                else:
                    self.assertGreater(a, 0.025)
        changed, changed_events = self.render("fragment-gain", voice, 150, pauses=pauses, keep=True, fragment=True)
        self.assertIn("fragment_encoded", changed_events)
        self.assertNotIn("fragment_reused", changed_events)
        self.assertAlmostEqual(self.amplitudes(changed, 0.72)[1] /
                               self.amplitudes(fragments, 0.72)[1], 1.5, delta=0.15)

    def test_stereo_meter_calibrated_against_known_pcm(self):
        voice = self.voice(2.4)
        bg, level = self.amplitudes(voice, 1.0)
        self.assertLess(bg, 0.002)
        self.assertAlmostEqual(level, 0.06, delta=0.001)

    def test_selected_delayed_stream_in_all_neutral_mux_paths(self):
        self.source = self.root / "multi-offset.mp4"
        self.ff("-f", "lavfi", "-i", "testsrc2=size=256x144:rate=25:duration=2.4",
                "-f", "lavfi", "-i", "sine=frequency=440:sample_rate=48000:duration=2.4",
                "-itsoffset", "0.6", "-f", "lavfi", "-i",
                "sine=frequency=880:sample_rate=48000:duration=1.8",
                "-map", "0:v:0", "-map", "1:a:0", "-map", "2:a:0",
                "-disposition:a:0", "default", "-disposition:a:1", "0",
                "-c:v", "libx264", "-pix_fmt", "yuv420p", "-g", "15", "-bf", "2",
                "-threads", "1", "-c:a", "aac", "-t", "2.4", self.source)
        timing = final_video.probe_media_timing(
            self.ffprobe, str(self.source), audio_stream_index=2, first_audio=True)
        self.assertEqual(timing["audio"]["index"], 2)
        self.assertAlmostEqual(timing["audio"]["start_time"] -
                               timing["format_start_time"], 0.6, delta=0.04)
        pauses = [{"at": 0.4, "duration": 0.2}, {"at": 1.6, "duration": 0.2}]
        for name, reencode, inserted, fragment in (
            ("copy", False, [], False), ("reencode", True, [], False),
            ("pause", False, pauses, False), ("fragment", False, pauses, True),
        ):
            with self.subTest(path=name):
                voice = self.voice(2.4 + sum(p["duration"] for p in inserted))
                out, _ = self.render(name, voice, 100, keep=True, stream=2,
                                     reencode=reencode, pauses=inserted, fragment=fragment)
                from videotranslator.media.mix_plan import build_neutral_mix_plan
                from videotranslator.media.mix_preview import render_audio_preview
                plan = build_neutral_mix_plan(
                    self.source, voice, timing=timing, audio_stream_index=2,
                    video_duration=2.4, final_duration=2.4 + sum(p["duration"] for p in inserted),
                    pauses=inserted, keep_original=True, original_volume_pct=50,
                    voice_volume_pct=100, requested_ducking=False, effective_ducking=False)
                preview = self.root / (name + "-preview.m4a")
                render_audio_preview(self.ffmpeg, self.ffprobe, self.source, voice, preview,
                                     self.root, plan)
                for at in (0.12, 0.65, 1.1, 1.82):
                    for actual, expected in zip(self.amplitudes(preview, at, 0.10, background_freq=880),
                                                self.amplitudes(out, at, 0.10, background_freq=880)):
                        self.assertAlmostEqual(actual, expected, delta=0.012)
                early = self.amplitudes(out, 0.12, background_freq=880)
                later = self.amplitudes(out, 1.1, background_freq=880)
                self.assertLess(early[0], 0.008)
                self.assertGreater(later[0], 0.025)
                self.assertLess(self.amplitudes(out, 1.1)[0], 0.008)
                self.assertGreater(early[1], 0.09)
                self.assertGreater(later[1], 0.09)
                if inserted:
                    self.assertLess(self.amplitudes(out, 0.65, 0.10, background_freq=880)[0], 0.008)
                    self.assertLess(self.amplitudes(out, 1.82, background_freq=880)[0], 0.012)

    def test_neutral_ducking_reduces_background_and_recovers(self):
        voice = self.voice(2.4, peak=0.25, active=(0.6, 1.4))
        fixed, _ = self.render("duck-off", voice, 100, keep=True, duck=False)
        ducked, _ = self.render("duck-on", voice, 100, keep=True, duck=True)
        before = self.amplitudes(fixed, 0.2)
        during = self.amplitudes(fixed, 1.0)
        after = self.amplitudes(fixed, 2.05)
        actual_before = self.amplitudes(ducked, 0.2)
        actual_during = self.amplitudes(ducked, 1.0)
        actual_after = self.amplitudes(ducked, 2.05)
        self.assertGreater(during[0], 0.025)
        self.assertAlmostEqual(actual_before[0], before[0], delta=0.008)
        self.assertLess(actual_during[0], during[0] * 0.7)
        self.assertAlmostEqual(actual_during[1], during[1], delta=0.035)
        self.assertGreater(actual_after[0], after[0] * 0.8)

    def test_neutral_limiter_and_incomplete_master(self):
        voice = self.voice(2.4, peak=0.48)
        out, _ = self.render("limited", voice, 150)
        for channel in self.stereo_samples(out, 0.4, 1.5):
            peak = max(map(abs, channel))
            # AAC may overshoot slightly; a hard-clipped flat signal is not
            # acceptable either. Check preserved dynamics as well as peak.
            self.assertLess(peak, 1.04)
            self.assertGreater(peak, 0.8)
            self.assertLess(sum(abs(x) >= 0.995 for x in channel) / len(channel), 0.01)
        incomplete = self.voice(2.2)
        with self.assertRaises(ValueError):
            self.render("incomplete", incomplete, 100)
        self.assertFalse((self.root / "incomplete.mp4").exists())

    def test_wrong_pcm_format_cannot_publish_neutral_output(self):
        path = self.root / "wrong.wav"
        self.ff("-f", "lavfi", "-i", "sine=frequency=660:sample_rate=44100:duration=2.4",
                "-ac", "2", "-c:a", "pcm_s16le", path)
        with self.assertRaises(ValueError):
            self.render("wrong", path, 100)
        self.assertFalse((self.root / "wrong.mp4").exists())


    def test_preview_mix_matches_actual_export_all_paths(self):
        from videotranslator.media.mix_preview import render_audio_preview
        from videotranslator.media.mix_plan import build_neutral_mix_plan
        for pauses, fragment, reencode in (
                ([], False, False), ([], False, True),
                ([{"at": 0.4, "duration": 0.2}, {"at": 1.6, "duration": 0.2}], False, False),
                ([{"at": 0.4, "duration": 0.2}, {"at": 1.6, "duration": 0.2}], True, False)):
            with self.subTest(pauses=bool(pauses), fragment=fragment, reencode=reencode):
                duration = 2.4 + sum(p["duration"] for p in pauses)
                voice = self.voice(duration, peak=0.25, active=(0.8, 1.5))
                timing = final_video.probe_media_timing(
                    self.ffprobe, str(self.source), audio_stream_index=1, first_audio=True)
                plan = build_neutral_mix_plan(
                    self.source, voice, timing=timing, audio_stream_index=1,
                    video_duration=2.4, final_duration=duration, pauses=pauses,
                    keep_original=True, original_volume_pct=50, voice_volume_pct=120,
                    requested_ducking=True, effective_ducking=True)
                before = plan.contract()
                preview = self.root / "preview.m4a"
                render_audio_preview(self.ffmpeg, self.ffprobe, str(self.source), str(voice),
                                     str(preview), str(self.root), plan, mode="mix")
                # The real export must use the exact accepted plan, not build a replacement.
                with patch.object(final_video, "build_neutral_mix_plan",
                                  side_effect=AssertionError("accepted plan recomputed")):
                    out, _ = self.render(f"preview-export-{bool(pauses)}-{fragment}-{reencode}",
                                         voice, 120, pauses=pauses, keep=True, duck=True,
                                         fragment=fragment, reencode=reencode, accepted_mix_plan=plan)
                self.assertEqual(before, plan.contract())
                stream = json.loads(subprocess.run(
                    [self.ffprobe, "-v", "error", "-show_streams", "-of", "json", str(preview)],
                    check=True, capture_output=True, timeout=30).stdout)["streams"]
                self.assertEqual(len(stream), 1)
                self.assertEqual(stream[0]["codec_type"], "audio")
                self.assertEqual(stream[0]["channels"], 2)
                self.assertAlmostEqual(float(stream[0]["duration"]), duration, delta=0.04)
                # Seek inside the already rendered timeline, including the duck envelope
                # and both inserted pauses. No independent fragment-start compressor.
                for start in (0.12, 0.42, 0.92, 1.28, 1.82, 2.12):
                    actual = self.amplitudes(preview, start)
                    expected = self.amplitudes(out, start)
                    for a, b in zip(actual, expected):
                        self.assertAlmostEqual(a, b, delta=0.012)
                self.assertGreater(self.amplitudes(preview, 0.12)[0], 0.025)
                self.assertGreater(self.amplitudes(preview, 0.92)[1], 0.3)

    def test_preview_source_without_original_audio(self):
        from videotranslator.media.mix_preview import render_audio_preview
        from videotranslator.media.mix_plan import build_neutral_mix_plan
        silent_source = self.root / "no-original.mp4"
        self.ff("-i", self.source, "-map", "0:v:0", "-c:v", "copy", "-an", silent_source)
        self.source = silent_source
        voice = self.voice(2.4)
        timing = final_video.probe_media_timing(
            self.ffprobe, str(self.source), first_audio=True)
        self.assertFalse(timing.get("audio"))
        kwargs = dict(timing=timing, audio_stream_index=None,
                      video_duration=2.4, final_duration=2.4, pauses=[],
                      original_volume_pct=50, voice_volume_pct=100,
                      requested_ducking=False, effective_ducking=False)
        with self.assertRaises(ValueError):
            build_neutral_mix_plan(self.source, voice, keep_original=True, **kwargs)
        plan = build_neutral_mix_plan(self.source, voice, keep_original=False, **kwargs)
        self.assertIsNone(plan.audio_stream_index)
        preview = self.root / "no-original-preview.m4a"
        render_audio_preview(self.ffmpeg, self.ffprobe, str(self.source), str(voice),
                             str(preview), str(self.root), plan, mode="mix")
        out, _ = self.render("no-original-export", voice, 100, stream=None,
                             keep=False, accepted_mix_plan=plan)
        for actual, expected in zip(self.amplitudes(preview, 1.0), self.amplitudes(out, 1.0)):
            self.assertAlmostEqual(actual, expected, delta=0.012)
        self.assertGreater(self.amplitudes(preview, 1.0)[1], 0.08)
        solo = self.root / "no-original-solo.m4a"
        render_audio_preview(self.ffmpeg, self.ffprobe, str(self.source), str(voice),
                             str(solo), str(self.root), plan, mode="original")
        for channel in self.stereo_samples(solo, 1.0, 0.16):
            self.assertLess(max(map(abs, channel)), 0.002)

    def test_preview_monitor_modes_do_not_modify_plan_or_publish_cancelled_output(self):
        from videotranslator.media.mix_preview import render_audio_preview
        from videotranslator.media.mix_plan import build_neutral_mix_plan
        from videotranslator.core.cancel import CancelledError
        voice = self.voice(2.4)
        plan = build_neutral_mix_plan(
            self.source, voice, timing=final_video.probe_media_timing(
                self.ffprobe, str(self.source), audio_stream_index=1, first_audio=True),
            audio_stream_index=1, video_duration=2.4, final_duration=2.4, pauses=[],
            keep_original=True, original_volume_pct=50, voice_volume_pct=120,
            requested_ducking=False, effective_ducking=False)
        before = plan.contract()
        for mode, wanted, unwanted in (("original", 0, 1), ("voice", 1, 0)):
            with self.subTest(mode=mode):
                output = self.root / f"{mode}.m4a"
                render_audio_preview(self.ffmpeg, self.ffprobe, str(self.source), str(voice),
                                     str(output), str(self.root), plan, mode=mode)
                levels = self.amplitudes(output, 1.0)
                self.assertGreater(levels[wanted], 0.025)
                self.assertLess(levels[unwanted], 0.008)
                self.assertEqual(plan.contract(), before)
        cancelled = threading.Event()
        cancelled.set()
        output = self.root / "cancelled.m4a"
        with self.assertRaises(CancelledError):
            render_audio_preview(self.ffmpeg, self.ffprobe, str(self.source), str(voice),
                                 str(output), str(self.root), plan, mode="mix",
                                 cancel_event=cancelled)
        self.assertFalse(output.exists())
        # A changed master must not produce an apparently valid preview.
        with voice.open("ab") as file:
            file.write(b"changed")
        with self.assertRaises(ValueError):
            render_audio_preview(self.ffmpeg, self.ffprobe, str(self.source), str(voice),
                                 str(output), str(self.root), plan, mode="mix")
        self.assertFalse(output.exists())


    def test_preview_pcm_parity_and_cancellation_during_publication(self):
        from videotranslator.media import mix_preview
        from videotranslator.media.mix_plan import build_neutral_mix_plan
        from videotranslator.core.cancel import CancelledError
        voice = self.voice(2.4)
        plan = build_neutral_mix_plan(
            self.source, voice, timing=final_video.probe_media_timing(
                self.ffprobe, str(self.source), audio_stream_index=1, first_audio=True),
            audio_stream_index=1, video_duration=2.4, final_duration=2.4, pauses=[],
            keep_original=True, original_volume_pct=50, voice_volume_pct=100,
            requested_ducking=False, effective_ducking=False)
        wav = self.root / "classic.wav"
        mix_preview.render_audio_preview(self.ffmpeg, self.ffprobe, self.source, voice, wav, self.root, plan)
        with wave.open(str(wav), "rb") as audio:
            self.assertEqual((audio.getnchannels(), audio.getsampwidth(), audio.getframerate()), (2, 2, 44100))
            self.assertAlmostEqual(audio.getnframes() / audio.getframerate(), 2.4, delta=0.002)
        out, _ = self.render("classic-compare", voice, 100, keep=True)
        for actual, expected in zip(self.amplitudes(wav, 1.0), self.amplitudes(out, 1.0)):
            self.assertAlmostEqual(actual, expected, delta=0.012)
        cancel = threading.Event()
        output = self.root / "cancel-rename.m4a"
        real_replace = os.replace
        def replace_and_cancel(src, dst):
            real_replace(src, dst)
            if Path(dst) == output:
                cancel.set()
        with patch.object(mix_preview.os, "replace", side_effect=replace_and_cancel):
            with self.assertRaises(CancelledError):
                mix_preview.render_audio_preview(self.ffmpeg, self.ffprobe, self.source, voice,
                                                 output, self.root, plan, cancel_event=cancel)
        self.assertFalse(output.exists())
        self.assertFalse(list(self.root.glob(".mix-preview-*")))

    def test_preview_cancels_running_ffmpeg_and_cleans_candidate(self):
        from videotranslator.media import mix_preview
        from videotranslator.media.mix_plan import build_neutral_mix_plan
        from videotranslator.core.cancel import CancelledError
        voice = self.voice(2.4)
        plan = build_neutral_mix_plan(
            self.source, voice, timing=final_video.probe_media_timing(
                self.ffprobe, str(self.source), audio_stream_index=1, first_audio=True),
            audio_stream_index=1, video_duration=2.4, final_duration=2.4, pauses=[],
            keep_original=True, original_volume_pct=50, voice_volume_pct=100,
            requested_ducking=False, effective_ducking=False)
        cancel = threading.Event()
        output = self.root / "cancel-running.m4a"
        real_run = mix_preview.run_subprocess
        real_popen = subprocess.Popen
        started = []
        timers = []
        def slow(cmd, **kwargs):
            if "-filter_complex" in cmd:
                cmd = list(cmd)
                cmd.insert(cmd.index("-i"), "-re")
            return real_run(cmd, **kwargs)
        def popen(cmd, *args, **kwargs):
            child = real_popen(cmd, *args, **kwargs)
            if "-re" in cmd:
                def stop():
                    started.append(child.poll() is None)
                    cancel.set()
                timer = threading.Timer(0.35, stop)
                timers.append(timer)
                timer.start()
            return child
        try:
            with patch.object(mix_preview, "run_subprocess", side_effect=slow), patch.object(subprocess, "Popen", side_effect=popen):
                with self.assertRaises(CancelledError):
                    mix_preview.render_audio_preview(self.ffmpeg, self.ffprobe, self.source, voice,
                                                     output, self.root, plan, cancel_event=cancel)
        finally:
            for timer in timers:
                timer.join(5)
        self.assertEqual(started, [True])
        self.assertFalse(output.exists())
        self.assertFalse(list(self.root.glob(".mix-preview-*")))


class MixPreviewContractTests(unittest.TestCase):
    def plan(self):
        from videotranslator.media.mix_plan import NeutralMixPlan
        return NeutralMixPlan(
            source_identity=("source", 1, 2), voice_identity=("voice", 3, 4),
            audio_stream_index=1, audio_start=0.0, audio_offset=0.0,
            video_duration=2.0, final_duration=2.0, pauses=(), fps=25.0,
            pause_frames=(), keep_original=True, original_volume_pct=50,
            voice_volume_pct=100, requested_ducking=False, effective_ducking=False)

    def test_gate_is_explicit_and_never_implicit_for_auto(self):
        from videotranslator.media.mix_preview import should_review_mix
        callback = Mock()
        self.assertFalse(should_review_mix({}, callback))
        self.assertFalse(should_review_mix({"voice_artifact_version": 1}, None))
        self.assertFalse(should_review_mix({"voice_artifact_version": 1, "auto_ru": True}, callback))
        self.assertTrue(should_review_mix({"voice_artifact_version": 1}, callback))
        callback.assert_not_called()

    def test_generation_isolation_and_accepted_immutable_plan(self):
        from videotranslator.media.mix_preview import MixPreviewSession
        cancel = threading.Event()
        original = self.plan()
        session = MixPreviewSession("task-a", original, cancel_event=cancel)
        self.addCleanup(session.close)
        first, snapshot, previous_cancel = session.snapshot("task-a")
        self.assertEqual(snapshot, original)
        session.revise("task-a", voice_volume_pct=150, original_volume_pct=30)
        current, revised, current_cancel = session.snapshot("task-a")
        self.assertGreater(current, first)
        self.assertTrue(previous_cancel.is_set())
        self.assertFalse(current_cancel.is_set())
        self.assertEqual(original.voice_volume_pct, 100)
        self.assertEqual(revised.voice_volume_pct, 150)
        self.assertEqual(revised.original_volume_pct, 30)
        self.assertEqual(revised.source_identity, original.source_identity)
        self.assertEqual(revised.voice_identity, original.voice_identity)
        self.assertEqual(revised.pauses, original.pauses)
        for task, generation in (("task-b", current), ("task-a", first)):
            with self.subTest(task=task, generation=generation), self.assertRaises(ValueError):
                session.accept(task, generation)
        with self.assertRaises(ValueError):
            session.revise("task-b", voice_volume_pct=50)
        self.assertIs(session.accept("task-a", current), revised)
        with self.assertRaises(ValueError):
            session.revise("task-a", voice_volume_pct=50)

    def test_cancelled_task_cannot_accept_or_publish(self):
        from videotranslator.media.mix_preview import MixPreviewSession
        cancel = threading.Event()
        session = MixPreviewSession("task-a", self.plan(), cancel_event=cancel)
        self.addCleanup(session.close)
        generation, _, render_cancel = session.snapshot("task-a")
        cancel.set()
        with self.assertRaises(ValueError):
            session.accept("task-a", generation)
        session.close()
        self.assertTrue(render_cancel.is_set())

    def test_latest_only_worker_discards_cancelled_completion_and_pending_request(self):
        import time
        from videotranslator.media.mix_preview import MixPreviewSession, LatestOnlyPreviewWorker
        with tempfile.TemporaryDirectory() as directory:
            started = threading.Event()
            allow_finish = threading.Event()
            calls = []
            observed_cancel = []
            active = 0
            maximum = 0
            lock = threading.Lock()

            def render(ffmpeg, ffprobe, source, voice, output, folder, plan, *, mode, cancel_event):
                nonlocal active, maximum
                with lock:
                    active += 1
                    maximum = max(maximum, active)
                    calls.append(mode)
                try:
                    if mode == "mix":
                        started.set()
                        if not allow_finish.wait(5):
                            raise RuntimeError("fixture render wait timed out")
                        observed_cancel.append(cancel_event.is_set())
                    # Deliberately simulate a native render that completes after cancellation.
                    Path(output).write_bytes(mode.encode())
                finally:
                    with lock:
                        active -= 1

            session = MixPreviewSession("task-a", self.plan(),
                        render_context=("ffmpeg", "ffprobe", "source", "voice", directory))
            worker = LatestOnlyPreviewWorker(session, renderer=render)
            try:
                first = worker.request("task-a", "mix")
                self.assertTrue(started.wait(5))
                session.revise("task-a", voice_volume_pct=150)
                second = worker.request("task-a", "voice")
                third = worker.request("task-a", "original")
                allow_finish.set()
                deadline = time.monotonic() + 5
                result = None
                while result is None and time.monotonic() < deadline:
                    result = worker.poll("task-a", third)
                    if result is None:
                        time.sleep(0.01)
                self.assertIsNotNone(result)
                self.assertIsNone(result.error)
                self.assertEqual(Path(result.path).read_bytes(), b"original")
                self.assertEqual(calls, ["mix", "original"])
                self.assertEqual(observed_cancel, [True])
                self.assertEqual(maximum, 1)
                self.assertIsNone(worker.poll("task-a", first))
                self.assertIsNone(worker.poll("task-a", second))
                self.assertEqual(list(worker.directory.glob("*.m4a")), [Path(result.path)])
                with self.assertRaises(ValueError):
                    worker.poll("task-b", third)
                session.revise("task-a", original_volume_pct=10)
                self.assertIsNone(worker.poll("task-a", third))
            finally:
                allow_finish.set()
                session.close()
                worker.close()
                worker.close()
            self.assertFalse(worker.directory.exists())

    def test_durable_mix_snapshot_rejects_cross_task_file_and_changed_proof(self):
        from dataclasses import replace
        from videotranslator.media.mix_preview import MixTaskSnapshot
        from videotranslator.recovery.stages import _digest
        entry = {}
        save = Mock(return_value=True)
        state = MixTaskSnapshot("durable-task", 1, entry, save)
        plan = self.plan()
        proof = {"manifest": "a", "source_sha256": "b", "voice_sha256": "c"}
        accepted = replace(plan, original_volume_pct=77, voice_volume_pct=130)
        state.commit(accepted, proof)
        save.assert_called_once()
        loaded = json.loads(json.dumps(entry))
        fresh = MixTaskSnapshot("durable-task", 1, loaded, save)
        # A recovered voice can have a different inode, but must have the same digest.
        self.assertEqual(fresh.restore(replace(plan, voice_identity=("recovered", 5)), proof),
                         dict(keep_original=True, original_volume_pct=77, voice_volume_pct=130,
                              requested_ducking=False))
        for task, index in (("other", 1), ("durable-task", 2)):
            self.assertIsNone(MixTaskSnapshot(task, index, loaded, save).restore(plan, proof))
        for key in proof:
            self.assertIsNone(fresh.restore(plan, dict(proof, **{key: "changed"})))
        self.assertIsNone(fresh.restore(replace(plan, final_duration=3.0), proof))
        self.assertIsNone(fresh.restore(replace(plan, source_identity=("other",)), proof))
        loaded["accepted_mix"]["payload"]["choices"]["voice_volume_pct"] = 999
        self.assertIsNone(fresh.restore(plan, proof))
        loaded["accepted_mix"]["hash"] = _digest(loaded["accepted_mix"]["payload"])
        self.assertIsNone(fresh.restore(plan, proof))  # hash alone does not validate values
        previous = json.loads(json.dumps(entry))
        save.return_value = False
        with self.assertRaises(OSError):
            state.commit(replace(accepted, voice_volume_pct=100), proof)
        self.assertEqual(entry, previous)

    def test_controller_rejects_stale_solo_and_cross_task_acceptance(self):
        from videotranslator.media.mix_preview import MixPreviewSession, PreviewResult
        from videotranslator.ui.mix_review import MixReviewController
        app = SimpleNamespace(_active_task_id="task", _closing=False, _cancel_event=threading.Event())
        session = MixPreviewSession("capability", self.plan())
        self.addCleanup(session.close)
        worker = Mock()
        worker.request.side_effect = [1, 2, 3]
        session.worker = Mock(return_value=worker)
        controller = MixReviewController(app, session, threading.Event(), {}, "m4a")
        controller.request("mix")
        with self.assertRaises(ValueError):
            controller.accept(1)
        worker.poll.return_value = PreviewResult(1, 0, "mix", path="fixture.m4a")
        controller.poll()
        controller.request("voice", {"voice_volume_pct": 150})
        with self.assertRaises(ValueError):
            controller.accept(1)
        worker.poll.return_value = PreviewResult(2, 1, "voice", path="fixture.m4a")
        controller.poll()
        with self.assertRaises(ValueError):
            controller.accept(2)
        controller.request("mix")
        worker.poll.return_value = PreviewResult(3, 1, "mix", path="fixture.m4a")
        controller.poll()
        app._active_task_id = "other"
        with self.assertRaises(ValueError):
            controller.accept(3)
        app._active_task_id = "task"
        self.assertEqual(controller.accept(3).voice_volume_pct, 150)

    def test_monitor_keeps_legacy_ducking_and_unchanged_plan(self):
        from dataclasses import replace
        from videotranslator.media.mix_preview import MixPreviewSession
        from videotranslator.ui.mix_review import MixReviewController, TkMixReview
        from videotranslator.ui.mixer_settings import MIX_DUCK_LABELS
        app = SimpleNamespace(_active_task_id="task", _closing=False, _cancel_event=threading.Event())
        original = replace(self.plan(), requested_ducking=None, effective_ducking=True)
        session = MixPreviewSession("capability", original,
                                    resolve_ducking=lambda p: p.requested_ducking is not False)
        self.addCleanup(session.close)
        worker = Mock()
        worker.request.return_value = 1
        session.worker = Mock(return_value=worker)
        controller = MixReviewController(app, session, threading.Event(), {}, "wav")
        # Exercise the actual Tk request method without opening a GUI or player.
        view = object.__new__(TkMixReview)
        view.controller = controller
        for name, value in (("keep", True), ("original", 50), ("voice", 100),
                            ("duck", MIX_DUCK_LABELS["legacy"]), ("mode", "original")):
            setattr(view, name, Mock(get=Mock(return_value=value)))
        view.has_original = True
        for name in ("accept", "play", "player", "original_spin", "duck_combo", "status", "seekbar"):
            setattr(view, name, Mock())
        first = session.snapshot("capability")[0]
        view.request()
        current, plan, _ = session.snapshot("capability")
        self.assertEqual(current, first)
        self.assertIs(plan, original)
        worker.request.assert_called_once_with("capability", "original", playback_format="wav")
        self.assertIsNone(plan.requested_ducking)
        view.status.set.assert_called_once_with("Подготовка аудио…")
        # Explicit edits are allowed, including restoring legacy auto.
        session.revise("capability", requested_ducking=False)
        self.assertIs(session.snapshot("capability")[1].effective_ducking, False)
        session.revise("capability", requested_ducking=None)
        self.assertIsNone(session.snapshot("capability")[1].requested_ducking)
        self.assertIs(session.snapshot("capability")[1].effective_ducking, True)
        with self.assertRaises(ValueError):
            session.revise("capability", requested_ducking=1)

    def test_windows_wave_player_seek_and_pause_commands(self):
        from videotranslator.ui.mix_review import WavePlayer
        player = WavePlayer()
        player.opened = True
        player._command = Mock(side_effect=["playing", "2400", "", "", "playing", "", ""])
        player.seek(1200)
        player.toggle()
        player.close()
        commands = [item.args[0] for item in player._command.call_args_list]
        self.assertEqual(commands, [
            f"status {player.alias} mode", f"status {player.alias} length",
            f"seek {player.alias} to 1200", f"play {player.alias}",
            f"status {player.alias} mode", f"pause {player.alias}", f"close {player.alias}"])
        self.assertFalse(player.opened)

    def test_audio_registration_rejects_replaced_artifact(self):
        from videotranslator.ui.desktop.preview import Media, ORIGIN
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "preview.m4a"
            path.write_bytes(b"fixture")
            media = Media()
            self.addCleanup(media.close)
            media.begin_audio_task("task-a", directory)
            key = media.register_audio("task-a", path)
            path.write_bytes(b"replaced fixture")
            self.assertIsNone(media.response(None, SimpleNamespace(Uri=ORIGIN + key)))
            media.release_audio_task("task-a")
            self.assertNotIn(key, media.by_id)

    @unittest.skipUnless(os.name == "nt", "Windows WebView2 file handle contract")
    def test_windows_audio_range_checks_opened_handle(self):
        import clr  # Load actual .NET FileStream on the Windows runner.
        from videotranslator.ui.desktop.preview import Media, ORIGIN
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "preview.m4a"
            path.write_bytes(b"a" * (2 * 1024 * 1024))
            media = Media()
            self.addCleanup(media.close)
            media.begin_audio_task("task", directory)
            key = media.register_audio("task", path)
            headers = SimpleNamespace(Contains=lambda _: True, GetHeader=lambda _: "bytes=0-2097151")
            request = SimpleNamespace(Uri=ORIGIN + key, Headers=headers)
            env = SimpleNamespace(CreateWebResourceResponse=lambda stream, status, reason, headers:
                                  SimpleNamespace(stream=stream, status=status, headers=headers))
            response = media.response(env, request)
            self.assertIsNotNone(response)
            try:
                self.assertEqual(response.status, 206)
                self.assertIn("Content-Type: audio/mp4", response.headers)
                self.assertIn("Content-Range: bytes 0-1048575/2097152", response.headers)
                self.assertEqual(response.stream.Length, 1024 * 1024)
            finally:
                response.stream.Dispose()
            with patch.object(media, "_opened_audio_identity", return_value=(0, 0, 0, 0)):
                self.assertIsNone(media.response(env, request))
            media.release_audio_task("task")
            self.assertIsNone(media.response(env, request))

    def test_audio_handles_are_registered_revoked_and_task_scoped(self):
        from videotranslator.ui.desktop.preview import Media, ORIGIN
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            task = root / "task"
            task.mkdir()
            inside, outside = task / "preview.m4a", root / "outside.m4a"
            inside.write_bytes(b"fixture")
            outside.write_bytes(b"fixture")
            media = Media()
            self.addCleanup(media.close)
            media.begin_audio_task("task-a", task)
            unregistered = media.identify(str(inside))
            self.assertIsNone(media.response(None, SimpleNamespace(Uri=ORIGIN + unregistered)))
            with self.assertRaises(ValueError):
                media.register_audio("task-b", inside)
            with self.assertRaises(ValueError):
                media.register_audio("task-a", outside)
            key = media.register_audio("task-a", inside)
            self.assertTrue(key)
            self.assertNotEqual(key, str(inside))
            self.assertIn(key, media.by_id)
            media.begin_audio_task("task-b", task)
            self.assertIsNone(media.response(None, SimpleNamespace(Uri=ORIGIN + key)))
            with self.assertRaises(ValueError):
                media.register_audio("task-a", inside)
            current = media.register_audio("task-b", inside)
            self.assertNotEqual(current, key)
            media.release_audio_task("task-b")
            self.assertIsNone(media.response(None, SimpleNamespace(Uri=ORIGIN + current)))


if __name__ == "__main__":
    unittest.main()
