from contextlib import ExitStack
from pathlib import Path
import tempfile
import threading
import unittest
from unittest.mock import patch, Mock

import video_translator as vt
from videotranslator.pipeline import process
from videotranslator.recovery import tasks
from videotranslator.translation.workflow import WAITING, Job, registry
from videotranslator.ui import batch_worker


class WorkflowTests(unittest.TestCase):
    def setUp(self):
        stack = ExitStack()
        self.addCleanup(stack.close)
        self.root = r = Path(stack.enter_context(tempfile.TemporaryDirectory()))
        self.source = r / "Видео.mp4"
        self.source.write_bytes(b"video")
        self.old = r / "old.json"
        stack.enter_context(patch("videotranslator.tts.cache.get_tts_cache_dir", return_value=r/"cache"))
        for k, v in dict(get_translation_checkpoints_dir=r, get_translation_glossary_path=r/"terms",
                         translation_checkpoint_path=self.old, select_audio_stream=1,
                         is_cuda_available=False, get_media_duration=8, find_ffmpeg="ffmpeg",
                         find_ffprobe="ffprobe", extract_audio_for_whisper=True,
                         get_whisper_model=Mock(), transcribe_video=(
                             dict(language="ru", text="Раз два", segments=[
                                 dict(start=0, end=2, text="Раз"), dict(start=4, end=6, text="Два")]), {}),
                         write_translation_report=None, write_subtitle_files={},
                         _assemble_with_mixer_settings=str(r/"out.mp4")).items():
            setattr(self, k, stack.enter_context(patch.object(process, k, return_value=v)))
        self.args = (str(self.source), str(r/"out.mp4"), "ru-RU-Test", "base", False, 0)
        self.logs = []
        self.tr = vt.VideoTranslator(self.logs.append, cancel_event=threading.Event())
        self.tr.translate_records_batch = Mock(side_effect=AssertionError("MT"))
        self.tr.build_timeline = Mock(return_value=(str(r/"test.wav"), [], 8))

    def run_job(self):
        return self.tr.process(*self.args, external=True)

    def test_wait_resume(self):
        self.assertIs(self.run_job(), WAITING, self.logs[-5:])
        self.assertIs(self.run_job(), WAITING)
        self.assertTrue(self.source.exists())
        self.tr.translate_records_batch.assert_not_called()
        self.tr.build_timeline.assert_not_called()
        store, video = next(iter(registry(self.root).values()))
        s = store.read()
        store.edit_translations({x.id: "Слово" for x in s.manifest.segments}, video, 0)
        self.assertIs(self.run_job(), WAITING)
        store.confirm(video, 1)
        with patch.object(Job, "require_voice"):
            self.assertIs(self.run_job(), True, self.logs[-6:])
        self.assertEqual(self.transcribe_video.call_count, 1)
        self.assertEqual(self.tr.build_timeline.call_args.args[0][0]["translated"], "Слово")
        self._assemble_with_mixer_settings.assert_called_once()

    def test_edge_assembly_requires_fresh_consent_for_confirmed_text(self):
        args = (*self.args[:2], "ru-RU-SvetlanaNeural", *self.args[3:])
        def run():
            return self.tr.process(*args, external=True, audio_settings={"voice_mode": "edge"})
        self.tr.confirm_edge = Mock(return_value=False)
        self.assertIs(run(), WAITING)
        self.tr.confirm_edge.assert_not_called()
        store, video = next(iter(registry(self.root).values()))
        s = store.read()
        store.edit_translations({x.id: "Слово" for x in s.manifest.segments}, video, 0)
        store.confirm(video, 1)
        self.assertFalse(run())
        self.tr.confirm_edge.assert_called_once_with(video.name, args[2])
        self.tr.build_timeline.assert_not_called()
        self.tr.confirm_edge.return_value = True
        self.assertIs(run(), True, self.logs[-6:])
        self.assertEqual(self.tr.confirm_edge.call_count, 2)
        self.assertEqual(self.tr.audio_settings["voice_mode"], "edge")
        self.assertFalse(self.tr.hybrid_translation_settings["local_piper_fallback"])
        self.tr.build_timeline.assert_called_once()

    def test_explicit_tinyasr_bypasses_whisper(self):
        self.args = (*self.args[:3], "tinyasr", *self.args[4:])
        self.tr.set_progress = Mock()
        def recognized(*args, progress, event_cb=None):
            progress(16000*60, 16000*120, 15)
            return self.transcribe_video.return_value
        with patch("videotranslator.speech.local_asr.available", return_value=True), patch(
                "videotranslator.speech.local_asr.node_runtime.find", return_value=("24", "node")), patch(
                "videotranslator.speech.local_asr.recognize",
                side_effect=recognized) as tiny:
            self.assertIs(self.run_job(), WAITING, self.logs[-5:])
            tiny.assert_called_once()
            self.assertTrue(any(c.args[0] == 20 and "50%" in c.args[1]
                                for c in self.tr.set_progress.call_args_list))
            self.get_whisper_model.assert_not_called()
            self.transcribe_video.assert_not_called()

    def test_explicit_tinyasr_failure_uses_local_whisper(self):
        self.args = (*self.args[:3], "tinyasr", *self.args[4:])
        with patch("videotranslator.speech.local_asr.available", return_value=True), patch(
                "videotranslator.speech.local_asr.node_runtime.find", return_value=("24", "node")), patch(
                "videotranslator.speech.local_asr.recognize", side_effect=ValueError("language unknown")), patch(
                "videotranslator.speech.local_asr.select_automatic", return_value=(True, "base", "test selection")):
            self.assertIs(self.run_job(), WAITING, self.logs[-5:])
            self.assertEqual(self.get_whisper_model.call_args.args[0], "base")
            self.assertTrue(self.get_whisper_model.call_args.kwargs["local_only"])

    def test_automatic_tinyasr_fallback_uses_selected_whisper(self):
        self.args = (*self.args[:3], "auto", *self.args[4:])
        with patch("videotranslator.speech.local_asr.select_automatic",
                   return_value=(True, "base", "test selection")), patch(
                "videotranslator.speech.local_asr.try_tiny", return_value=None) as tiny:
            self.assertIs(self.run_job(), WAITING, self.logs[-5:])
            tiny.assert_called_once()
            self.assertEqual(self.get_whisper_model.call_args.args[0], "base")

    def test_legacy(self):
        vt.save_translation_checkpoint(self.old, str(self.source), "ru", "ru", [
            dict(start=0, end=2, source="Раз", translated="Один", manual=True, skip_tts=True)])
        original = self.old.read_bytes()
        self.assertIs(self.run_job(), WAITING)
        store, _ = next(iter(registry(self.root).values()))
        self.assertEqual(store.read().status, "PARTIAL")
        self.assertEqual(self.old.read_bytes(), original)
        self.tr.build_timeline.assert_not_called()

    def test_complete_legacy_preserves_flags_and_requires_confirmation(self):
        vt.save_translation_checkpoint(self.old, str(self.source), "ru", "ru", [
            dict(start=0, end=2, source="Раз", translated="Один", manual=True, skip_tts=True),
            dict(start=4, end=6, source="Два", translated="Второй")])
        original = self.old.read_bytes()
        self.assertIs(self.run_job(), WAITING)
        store, video = next(iter(registry(self.root).values()))
        first = store.read()
        self.assertEqual(first.status, "READY_FOR_REVIEW")
        store.confirm(video, first.generation)
        with patch.object(Job, "require_voice"):
            self.assertIs(self.run_job(), True)
        row = self.tr.build_timeline.call_args.args[0][0]
        self.assertTrue(row["manual"] and row["skip_tts"])
        self.assertEqual(self.old.read_bytes(), original)
        self.tr.translate_records_batch.assert_not_called()
        s = store.read()
        key = s.manifest.segments[0].id
        s = store.revise({key:"Другая строка"}, video, s.generation)
        s = store.edit_translations({key:"Новый текст"}, video, s.generation)
        store.confirm(video, s.generation)
        with patch.object(Job, "require_voice"):
            self.assertIs(self.run_job(), True)
        self.assertFalse(self.tr.build_timeline.call_args.args[0][0].get("skip_tts"))

    def test_corrupt_legacy_and_changed_source_on_resume(self):
        self.old.write_bytes(b"{broken")
        self.assertIs(self.run_job(), WAITING)
        self.assertEqual(self.old.read_bytes(), b"{broken")
        self.source.write_bytes(b"other")
        self.assertIs(self.run_job(), False)
        self.tr.build_timeline.assert_not_called()
        self.transcribe_video.assert_called_once()

    def test_changed_during_asr(self):
        answer = self.transcribe_video.return_value
        def changed(*args, **kw):
            self.source.write_bytes(b"other")
            return answer
        self.transcribe_video.side_effect = changed
        self.assertFalse(self.run_job())
        self.assertFalse(registry(self.root))

    def test_long_pause_is_advisory_and_preserves_confirmation(self):
        self.assertIs(self.run_job(), WAITING)
        store, video = next(iter(registry(self.root).values()))
        first = store.read()
        store.edit_translations({x.id:"Слова" for x in first.manifest.segments}, video, 0)
        store.confirm(video, 1)
        confirmed = store.read()
        self.tr.build_timeline.return_value = (str(self.root/"x.wav"), [dict(duration=1.513,segments=[2],at=5)],9.513)
        with patch.object(Job, "require_voice"):
            self.assertIs(self.run_job(), True, self.logs[-8:])
        s = store.read()
        self.assertTrue(s.confirmed)
        self.assertEqual(s.generation, confirmed.generation)
        self.assertEqual(s.plan, confirmed.plan)
        self._assemble_with_mixer_settings.assert_called_once()
        self.assertTrue(any("Адаптация необязательна" in line for line in self.logs))
        self.transcribe_video.assert_called_once()

    def test_worker(self):
        from test_task_queue_pass12 import BatchWorkerPass12Tests
        app = BatchWorkerPass12Tests.Harness()
        other = self.root/"b.mp4"
        other.write_bytes(b"second")
        batch = vt.create_batch_recovery_state([str(self.source), str(other)], str(self.root), {})
        batch["external"] = True
        with patch.object(batch_worker, "save_batch_recovery_state"), patch.object(
                batch_worker, "VideoTranslator", return_value=self.tr):
            app._worker(batch, str(self.root), "voice", "base", False, 15, {}, False, {})
        self.assertEqual(batch["status"], WAITING.value, app.problems[-2:])
        self.assertEqual(len(registry(self.root)), 2)
        task = tasks.create_translation_task(batch)
        task["status"] = WAITING.value
        q = dict(tasks=[task])
        self.assertIsNone(tasks.next_runnable_task(q))
        self.assertEqual(tasks._normalize_task(task)["status"], WAITING.value)
