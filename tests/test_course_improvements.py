"""Regression checks for Russian narration and resumable video. No user state."""
from concurrent.futures import ThreadPoolExecutor
from fractions import Fraction
from pathlib import Path
import math
import os
import shutil
import struct
import tempfile
import threading
import unittest
from unittest.mock import Mock, patch
import wave

from videotranslator.config import normalize_audio_settings
from videotranslator.media.audio import master_voice_audio
from videotranslator.media.fragment_render import _FrameStream
from videotranslator.pipeline.translator import VideoTranslator
from videotranslator.pipeline.timeline_mix import TimelineMixMixin
from videotranslator.recovery.translation import (load_translation_checkpoint,
    save_translation_checkpoint, translation_segment_key)
from videotranslator.speech import whisper
from videotranslator.sync.pause import pause_frame_counts, merge_short_segments
from videotranslator.translation.context import (detect_topic, join_sentences,
    polish_course, subtitle_segments)
from videotranslator.translation.quality_checker import inspect, prefer_repair
from videotranslator.tts.pronunciation import russian_speech
from videotranslator.ui.voice_preview import render_sample


class CourseTests(unittest.TestCase):
    def test_sentences_and_subtitles_preserve_origins_and_manual_rows(self):
        rows = [dict(start=0, end=2, text="Increase"),
                dict(start=2, end=4, text="your traffic."),
                dict(start=4, end=6, text="and review.")]
        groups = join_sentences(rows, translation_segment_key, {})
        self.assertEqual([g["text"] for g in groups], ["Increase your traffic.", "and review."])
        sentence = "Увеличьте объём вашего трафика."
        translated = [dict(start=0, end=4, translated=sentence)]
        projected = subtitle_segments(translated, {(0, 4): groups[0]["_pieces"]})
        self.assertEqual([p["source"] for p in projected], ["Increase", "your traffic."])
        self.assertEqual(" ".join(p["translated"] for p in projected), sentence)
        self.assertEqual([p["end"] for p in projected], [2, 4])
        cached = {translation_segment_key(2, 4, "your traffic."): "Ваши переходы."}
        self.assertEqual(join_sentences(rows, translation_segment_key, cached), rows)

    def test_terms_need_topic_and_matching_source(self):
        topic = detect_topic("Facebook ads campaign funnel")
        self.assertEqual(topic, "Реклама")
        text = polish_course("You can get traffic, leads and clicks.",
                             "Ты можешь получить транспорт, зацепки и щелчки.", topic)
        self.assertEqual(text, "Вы можете получить трафик, заявки и клики.")
        self.assertEqual(polish_course("Transport leads to the station",
                         "Транспорт и зацепки", topic), "Транспорт и зацепки")
        self.assertEqual(polish_course("traffic", "транспорт", ""), "транспорт")

    def test_repair_cannot_trade_address_for_number(self):
        original = "You cannot set the budget to 3.14%."
        local = inspect(original, "Ты не можешь задать бюджет 3,14%.", "en")
        bad = inspect(original, "Вы можете задать бюджет 314.", "en")
        good = inspect(original, "Нельзя задать бюджет 3,14%.", "en")
        self.assertTrue({"numeric_token_changed", "percent_changed", "negation_missing"} <= set(bad["reasons"]))
        self.assertFalse(prefer_repair(local, bad))
        self.assertTrue(prefer_repair(local, good))
        missing = inspect("Social issues, elections or politics: 20–30 dollars",
                          "Социальные вопросы, 20 и 30", "en")
        self.assertTrue({"unit_missing", "list_incomplete"} <= set(missing["reasons"]))

    def test_diction_is_separate_and_optional(self):
        self.assertEqual(russian_speech("KPI 20–30%, CRM $21", "CRM = си эр эм"),
                         "кей пи ай от двадцати до тридцати процентов, си эр эм 21 доллар")
        self.assertEqual(russian_speech("$20–$30"), "от двадцати до тридцати долларов")
        self.assertEqual(russian_speech("2026-12-21"), "2026-12-21")
        self.assertEqual(russian_speech("12 ₽, 22%, 1%"), "12 рублей, 22 процента, 1 процент")
        self.assertEqual(normalize_audio_settings(), normalize_audio_settings(
            dict(pronunciation="", voice_mode="auto")))
        with self.assertRaises(ValueError):
            normalize_audio_settings(dict(pronunciation="invalid"))

    def test_review_and_skip_survive_restart_without_changing_legacy_keys(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "фразы.json"
            rows = [dict(start=0, end=2, source="a", translated="отредактировано", manual=True, skip_tts=True),
                    dict(start=2, end=4, source="b", translated="исходное")]
            save_translation_checkpoint(path, str(Path(folder)/"in.mp4"), "en", "ru", rows)
            notes = {}
            cache = load_translation_checkpoint(path, annotations=notes)
            self.assertEqual(cache, load_translation_checkpoint(path))
            self.assertEqual(notes[translation_segment_key(0, 2, "a")], {"manual": True, "skip_tts": True})
            self.assertEqual(notes[translation_segment_key(2, 4, "b")], {})

    def test_independent_language_checks_do_not_duplicate_audio(self):
        model = Mock()
        def fake(audio, **opts):
            self.assertIsNone(opts["language"])
            code, text = ("ru", "Вступительное слово") if audio.start == 0 else ("en", "Course material")
            return dict(text=text, language=code, segments=[dict(start=0, end=1, text=text)])
        model.transcribe.side_effect = fake
        samples = range(whisper.WHISPER_SAMPLE_RATE * 90)
        with patch.object(whisper, "_load_whisper_audio", return_value=samples):
            result, features = whisper.transcribe_video(model, __file__, use_cuda=False,
                cancel_event=threading.Event(), chunk_seconds=30, stop_after_detected_languages={"ru"})
        # No word timestamps in this fixture: one context decode and one core-only fallback per chunk.
        self.assertEqual(model.transcribe.call_count, 6)
        self.assertEqual(features["word_time_fallback_chunks"], 3)
        self.assertEqual(result["language"], "en")
        self.assertFalse(features["early_language_stop"])
        self.assertEqual([s["start"] for s in result["segments"]], [0, 30, 60])
        self.assertEqual([s["_language"] for s in result["segments"]], ["ru", "en", "en"])
        self.assertEqual(len(merge_short_segments(result["segments"], max_gap=31, max_merged_dur=100)), 2)


class SpeechTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        with patch("videotranslator.tts.cache.get_tts_cache_dir", return_value=self.root / "cache"):
            self.t = VideoTranslator(lambda _: None)
        self.t.temp_dir = str(self.root)
        self.t.target_info = dict(code="ru")

    def test_measured_overshoot_is_corrected_from_original(self):
        self.t.speech_speed_limit = 1.25
        self.t._get_prepared_tts_audio = Mock(return_value=("source.wav", "piper"))
        with patch("videotranslator.pipeline.tts_prepare.get_audio_duration", side_effect=[1., .88, .90]), \
             patch("videotranslator.pipeline.tts_prepare.time_stretch_audio", return_value=(True, "rubberband")) as stretch:
            path, duration, stats = self.t._prepare_tts_segment("пример", "ru-RU", 1, .6, .6)
        self.assertEqual(duration, .90)
        self.assertLessEqual(stats["total_speed"], 1.12)
        self.assertEqual([c.args[1] for c in stretch.call_args_list], ["source.wav"]*2)
        self.assertEqual(self.t._get_prepared_tts_audio.call_count, 1)

    def test_failed_cap_correction_keeps_unmodified_speech(self):
        self.t.speech_speed_limit = 1.25
        self.t._get_prepared_tts_audio = Mock(return_value=("source.wav", "piper"))
        with patch("videotranslator.pipeline.tts_prepare.get_audio_duration", side_effect=[1., .88, .885]), \
             patch("videotranslator.pipeline.tts_prepare.time_stretch_audio", return_value=(True, "rubberband")):
            path, duration, stats = self.t._prepare_tts_segment("пример", "ru-RU", 1, .6, .6)
        self.assertEqual((path, duration), ("source.wav", 1.))
        self.assertTrue(stats["video_pause_needed"])

    def test_local_voice_identity_is_per_request_thread(self):
        barrier = threading.Barrier(2)
        def resolve(identity):
            self.t._last_piper_provider_identity = identity
            barrier.wait(timeout=5)
            return self.t._last_piper_provider_identity
        with ThreadPoolExecutor(max_workers=2) as pool:
            self.assertEqual(list(pool.map(resolve, ["a", "b"])), ["a", "b"])

    def test_fixed_piper_never_uses_network(self):
        self.t._voice_mode = "piper"
        self.t._locked_piper = "required"
        self.t._run_edge_tts = Mock(side_effect=AssertionError("edge"))
        with patch("videotranslator.pipeline.tts_generate.RuntimeModelManager") as models:
            models.return_value.installed_piper_voices.return_value = []
            self.assertIsNone(self.t.generate_tts("пример", str(self.root/"x.wav"), "ru-RU", allow_gtts=True))
        self.t._run_edge_tts.assert_not_called()

    def test_preview_cannot_substitute_another_local_model(self):
        with patch("videotranslator.models.manager_v8.RuntimeModelManager") as manager:
            manager.return_value.installed_piper_voices.return_value = [("other", "example")]
            with self.assertRaises(FileNotFoundError):
                render_sample(self.root, "Тест", "piper", "requested", {}, 1, threading.Event())

    def test_auto_fallback_locked_before_parallel_and_skips_marked_rows(self):
        voices = []
        def prepare(text, voice, i, *args):
            voices.append((i, self.t._voice_mode))
            return "track.wav", .4, {"source_provider":"piper", "actual_voice":"dmitri"}
        self.t._prepare_tts_segment = prepare
        self.t._mix_in_batches = Mock(return_value="mixed.wav")
        rows = [dict(start=i, end=i+1, translated="Фраза", skip_tts=i==1) for i in range(3)]
        with patch("videotranslator.pipeline.timeline_build.master_voice_audio", return_value="master.wav"):
            self.t.build_timeline(rows, 3., "ru-RU-DmitryNeural")
        self.assertEqual(voices, [(1, "auto"), (3, "piper")])
        self.assertEqual(self.t.tts_stats["piper_segments"], 2)
        self.assertEqual(self.t.tts_stats["voice_consistency"], "piper_only")
        self.assertEqual(self.t.tts_stats["skipped"], 1)


class TimelineTests(unittest.TestCase):
    def test_cumulative_rounding_bounded_at_each_pause(self):
        rate = Fraction(30000, 1001)
        plan = [dict(duration=.137+i%8*.05) for i in range(732)]
        frames = total = 0
        for item, n in zip(plan, pause_frame_counts(plan, rate)):
            total += item["duration"]
            frames += n
            self.assertLessEqual(abs(float(frames/rate)-total), .5/float(rate)+1e-8)

    def test_compact_stream_split_at_arbitrary_bytes_checks_every_pts(self):
        fmt = dict(width=32, height=18, pix_fmt="yuv420p")
        first = (b"frame|key_frame=1|pts=0|interlaced_frame=0|repeat_pict=0|width=32|height=18"
                 b"|pix_fmt=yuv420p|sample_aspect_ratio=N/A\r\n")
        second = first.replace(b"pts=0", b"pts=1001").replace(b"key_frame=1", b"key_frame=0")
        checker = _FrameStream(fmt, 2, 1001)
        for part in (first[:9], first[9:]+second[:30], second[30:]):
            checker(part)
        self.assertEqual(checker.finish(), (0,))
        for bad in (first+first, first+second.replace(b"N/A",b"4:3"), first, first+second+second):
            with self.assertRaises(ValueError):
                check = _FrameStream(fmt, 2, 1001)
                check(bad)
                check.finish()

    def test_direct_voice_markers_preserve_every_sample_and_gap(self):
        self.check_track(False)

    @unittest.skipUnless(os.environ.get("VT_RUN_MEDIA_TESTS")=="1","FFmpeg opt-in")
    def test_master_keeps_stereo_phrase_boundaries_and_tail(self):
        self.check_track(True)

    def check_track(self, master):
        with tempfile.TemporaryDirectory() as folder:
            mixer = TimelineMixMixin()
            mixer.temp_dir = folder
            mixer.log = lambda _: None
            mixer._check_cancel = lambda: None
            phrase = Path(folder)/"фраза.wav"
            rate = 44100
            samples = [round(5600 * math.sin(2*math.pi*400*i/rate)) for i in range(4410)]
            body = b"".join(struct.pack("<hh", x, x//2) for x in samples)
            with wave.open(str(phrase),"wb") as w:
                w.setparams((2,2,rate,0,"NONE","PCM"))
                w.writeframes(body)
            positions = [50+200*i for i in range(24)]
            output = mixer._mix_in_batches([(ms,str(phrase)) for ms in positions], 4.8)
            if master:
                dst = str(Path(folder)/"master.wav")
                output = master_voice_audio(shutil.which("ffmpeg"), output, dst)
                self.assertEqual(output, dst)
            with wave.open(output, "rb") as w:
                self.assertEqual(w.getnframes(), 211680)
                for ms in positions:
                    start = ms*rate//1000
                    w.setpos(start)
                    if master:
                        for offset in (500, 3700):
                            w.setpos(start+offset)
                            frames = list(struct.iter_unpack("<hh", w.readframes(400)))
                            self.assertGreater(max(abs(l) for l,r in frames), 800)
                            self.assertGreater(max(abs(r) for l,r in frames), 400)
                        w.setpos(start+5600)
                        gap = list(struct.iter_unpack("<hh", w.readframes(400)))
                        self.assertLess(max(abs(l) for l,r in gap), 100)
                    else:
                        self.assertEqual(w.readframes(len(samples)), body)
                        self.assertEqual(w.readframes(1800), bytes(7200))


class AutomaticTranslationTests(unittest.TestCase):
    def test_auto_choice_prefers_available_model(self):
        with patch.object(whisper.Path, "stat", return_value=Mock(st_size=500_000_000)):
            self.assertEqual(whisper.automatic_whisper_model(False), "base")
            with patch.dict("sys.modules", {"torch":Mock(cuda=Mock(mem_get_info=lambda: (4*1024**3,0)))}):
                self.assertEqual(whisper.automatic_whisper_model(True), "small")

    def test_automatic_russian_passthrough_keeps_source(self):
        from videotranslator.pipeline.process import _move_source_video
        with tempfile.TemporaryDirectory() as folder:
            source, out = Path(folder)/"урок.mp4", Path(folder)/"готов.mp4"
            source.write_bytes(b"fixture")
            _move_source_video(str(source), str(out), keep_source=True)
            self.assertEqual(source.read_bytes(), out.read_bytes())
            with self.assertRaises(FileExistsError):
                _move_source_video(str(source), str(out), keep_source=True)

    def test_second_local_model_fixes_only_doubtful_rows(self):
        from videotranslator.translation.local.manager import LocalResult
        with tempfile.TemporaryDirectory() as folder, patch(
                "videotranslator.tts.cache.get_tts_cache_dir", return_value=Path(folder)):
            translator = VideoTranslator(lambda _: None)
            translator.source_language = "en"
            translator.target_info = dict(code="ru")
            translator.audio_settings = {"auto_ru": True}
            translator._local_backends = ("argos", "marian")
            manager = Mock()
            manager.translate_many.side_effect = [
                [LocalResult("Привет, мир!", "marian", .9), LocalResult("Выберите 10 файлов.", "marian", .9)],
                [LocalResult("Выберите 20 файлов.", "argos", .9)]]
            translator.local_translation_manager = manager
            translator._translate_google_records_batch = Mock(side_effect=AssertionError("network"))
            results, failures = translator.translate_records_batch(
                [(1, dict(source="Hello world!")), (2, dict(source="Select 20 files."))])
            self.assertEqual(results, {1:"Привет, мир!", 2:"Выберите 20 файлов."})
            self.assertFalse(failures)
            self.assertEqual(manager.translate_many.call_args.args[0], ["Select 20 files."])
            self.assertEqual(manager.translate_many.call_args.kwargs["exclude"], "marian")

    def test_approved_install_thread_failure_releases_fifo_without_dialog(self):
        from videotranslator.ui.models_tab import UIModelsMixin
        app = UIModelsMixin()
        app._closing = app._processing = False
        app._requested_model_installs = [("marian-en-ru", "")]
        app.root, app.lbl_model_action, app._problem = Mock(), Mock(), Mock()
        app._schedule_task_dispatch = Mock()
        with patch("videotranslator.ui.models_tab.threading.Thread", side_effect=RuntimeError("thread quota")), \
             patch("videotranslator.ui.models_tab.show_topmost_notification") as notice, \
             patch("videotranslator.ui.models_tab.messagebox.showerror") as modal:
            self.assertTrue(app._start_requested_install())
            self.assertFalse(app._model_action_running)
            self.assertFalse(app._requested_model_installs)
            app._schedule_task_dispatch.assert_called_once()
            notice.assert_called_once()
            modal.assert_not_called()

    def test_only_accepted_catalog_offers_are_run_after_processing(self):
        from videotranslator.ui.models_tab import UIModelsMixin
        app = UIModelsMixin()
        app._closing, app._processing = False, True
        app.root, app.lbl_model_action = Mock(), Mock()
        app._log = Mock()
        app._model_action = Mock()
        with patch("videotranslator.ui.models_tab.show_topmost_notification") as show:
            app._suggest_model("foreign")
            app._suggest_model("argos-route", "../untrusted")
            show.assert_not_called()
            for _ in range(3):
                app._suggest_model("marian-en-ru")
            show.assert_called_once()
            self.assertIn("315", show.call_args.args[2])
            self.assertFalse(app._start_requested_install())
            show.call_args.kwargs["action"][1]()
            self.assertFalse(app._start_requested_install())
            app._model_action.assert_not_called()
            app._processing = False
            self.assertTrue(app._start_requested_install())
            self.assertFalse(app._start_requested_install())
            app._model_action.assert_called_once_with("install", approved=("marian-en-ru",""))


@unittest.skipUnless(os.name=="nt","Windows Tk")
class AutomaticWindowTests(unittest.TestCase):
    def setUp(self):
        import tkinter as tk
        from videotranslator.ui.app import App
        self.root = tk.Tk()
        self.addCleanup(self.root.destroy)
        self.root.geometry("820x735")
        self.errors = []
        self.root.report_callback_exception = lambda typ,*_: self.errors.append(typ)
        app = self.app = object.__new__(App)  # No bootstrap, live settings, locks or queue.
        app.root, app.video_files = self.root, []
        app._processing = app._closing = False
        app._suspend_save = True
        app._cancel_event = threading.Event()
        app._task_queue_state = {"tasks":[]}
        app._resume_batch_state = None
        app._active_translator = None
        app._enqueue_batch_task = Mock(return_value={"task_id":"test"})
        app._log = Mock()
        app._problem = Mock()
        with patch("videotranslator.ui.models_tab.RuntimeModelManager") as manager:
            manager.return_value.get_status.return_value = []
            app._build_ui()
        self.root.update()

    def test_video_folder_translate_three_actions(self):
        app = self.app
        app.combo_language.set("Английский (США)")
        app.var_review.set(True)
        self.assertTrue(app.var_auto_ru.get())
        self.assertFalse(app.manual_options.winfo_ismapped())
        for size in ("690x540","820x735"):
            self.root.geometry(size)
            self.root.update()
            for btn in (app.btn_add, app.btn_output_dir, app.btn_start):
                self.assertTrue(btn.winfo_viewable())
                self.assertGreaterEqual(btn.winfo_width(), btn.winfo_reqwidth()-2)
        with tempfile.TemporaryDirectory() as directory:
            video = Path(directory)/"видео.mp4"
            video.write_bytes(b"only a fixture")
            with patch("tkinter.filedialog.askopenfilenames", return_value=[str(video)]), \
                 patch("tkinter.filedialog.askdirectory", return_value=directory) as folder:
                app.btn_add.invoke()
                app.btn_output_dir.invoke()
                app.btn_start.invoke()
                folder.assert_called_once()
            job = app._enqueue_batch_task.call_args.args[0]
            self.assertEqual(job["output_dir"], directory)
            self.assertEqual(job["files"][0]["input"]["path"], str(video))
            opts = job["settings"]
            self.assertEqual(opts["target_language"], "ru")
            self.assertFalse(opts["review_before_tts"])
            self.assertEqual(opts["model"], "auto")
            self.assertTrue(opts["audio"]["auto_ru"])
            self.assertFalse(opts["audio"]["auto_install_argos_pairs"])
            self.assertFalse(self.errors)
        app.var_auto_ru.set(False)
        app._show_translation_mode()
        self.root.update()
        self.assertTrue(app.manual_options.winfo_viewable())
        self.assertTrue(app.chk_review.winfo_viewable())
        self.assertTrue(app._snapshot_batch_settings()[0]["review_before_tts"])

    def test_nonmodal_action_without_install_during_translation(self):
        from tkinter import ttk
        app = self.app
        app._processing = True
        app._suggest_model("piper-dmitri-ru")
        self.root.update()
        cards = self.root._translation_notifications
        self.assertIsNone(self.root.grab_current())
        self.assertEqual(len(cards.cards), 1)
        next(w for w in cards.cards[0][0].winfo_children() if isinstance(w, ttk.Button)).invoke()
        self.assertIsNone(self.root._translation_notifications)
        app.runtime_model_manager.install.assert_not_called()
        self.assertEqual(app._requested_model_installs, [("piper-dmitri-ru","")])
        self.assertFalse(self.errors)

    def test_import_shutdown_stops_scheduled_dispatch_before_releasing_lock(self):
        import tkinter as tk
        from videotranslator.ui.app import App
        app = self.app
        app._storage_import_request = {"source": "fixture"}
        app._closing = True
        app.problem_logger = Mock()
        app.file_logger = None
        app._close_vpn_notice = Mock()
        app._task_dispatch_after_id = None
        app._ui_pump = None
        app._settings_save_after_id = None
        app._diagnostic_observer = None
        app.desktop = None
        popup = tk.Toplevel(self.root)
        called = Mock()
        self.root.after(0, called)
        App._finalize_close(app)
        self.root.update()
        called.assert_not_called()
        self.assertEqual(popup.state(), "withdrawn")
        app.problem_logger.close.assert_not_called()

    def test_exchange_editor_keeps_edits_across_segments_and_themes(self):
        import tkinter as tk
        from tkinter import ttk
        from types import SimpleNamespace as NS
        from videotranslator.ui.qwen import Panel
        from videotranslator.ui.surfaces import palette

        def walk(w):
            for child in w.winfo_children():
                yield child
                yield from walk(child)

        panel = object.__new__(Panel)
        panel.app, panel.owner = self.app, self.root
        panel.busy = panel.history = False
        panel.table, panel.work = Mock(), Mock()
        rows = [NS(id=i, start_ms=i*1000, end_ms=i*1000+900, source="Hello") for i in (1, 2)]
        snapshot = NS(manifest=NS(segments=rows), generation=7, translations={1:"Раз", 2:"Два"})
        store, video = Mock(), NS(name="Пример.mp4")
        panel.current = lambda: (store, video, snapshot, None)
        for light in (True, False):
            self.app.light_theme = light
            self.root._vt_desktop = NS(app=self.app)
            panel.edit()
            win = next(w for w in self.root.winfo_children() if isinstance(w, tk.Toplevel))
            win.geometry("570x430")
            self.root.update()
            boxes = [w for w in walk(win) if isinstance(w, tk.Text)]
            buttons = {w.cget("text"):w for w in walk(win) if isinstance(w, ttk.Button)}
            self.assertEqual(len(boxes), 2)
            self.assertEqual(str(boxes[1].cget("insertbackground")), palette(self.root).fg)
            self.assertEqual(str(buttons["Сохранить"].cget("style")), "ZMain.TButton")
            for widget in [*boxes, *buttons.values()]:
                self.assertTrue(widget.winfo_ismapped())
                self.assertLessEqual(widget.winfo_rootx()+widget.winfo_width(),
                                     win.winfo_rootx()+win.winfo_width())
            boxes[1].insert("end", "!")
            buttons["Далее"].invoke()
            self.assertEqual(boxes[1].get("1.0", "end-1c"), "Два")
            buttons["Назад"].invoke()
            buttons["Сохранить"].invoke()
            self.assertEqual(panel.work.call_args.args[:2],
                             (store.edit_translations, ({1:"Раз!", 2:"Два"}, video, 7)))
            panel.work.reset_mock()
        self.assertFalse(self.errors)

    def test_priority_review_rejects_empty_and_saves_explicit_skip(self):
        import tkinter as tk
        from tkinter import ttk
        from videotranslator.ui.voice_preview import voice_dialog
        def walk(w):
            for child in w.winfo_children():
                yield child
                yield from walk(child)
        def button(w, caption):
            return next(child for child in walk(w) if isinstance(child, ttk.Button)
                        and child.cget("text") == caption)
        voice_dialog(self.app)
        self.root.update()
        dialog = next(w for w in self.root.winfo_children() if isinstance(w, tk.Toplevel))
        self.assertTrue(button(dialog, "Слушать локально").winfo_ismapped())
        button(dialog, "Отмена").invoke()
        done, result = threading.Event(), {}
        rows = [dict(start=0, end=2, source="Welcome.", translated="Добро пожаловать."),
                dict(start=2, end=4, source="Do not spend 30 dollars.",translated="Потратьте 10 долларов.")]
        self.app._open_translation_review_window(rows, "test.mp4", "en", dict(code="ru"), done, result)
        self.root.update()
        win = next(w for w in self.root.winfo_children() if isinstance(w, tk.Toplevel))
        self.assertEqual(next(w for w in walk(win) if isinstance(w,tk.Listbox)).curselection(), (1,))
        text = next(w for w in walk(win) if isinstance(w, tk.Text) and w.cget("state")=="normal")
        text.delete("1.0", "end")
        finish = button(win, "Применить и продолжить")
        with patch("tkinter.messagebox.showwarning") as warn:
            finish.invoke()
            warn.assert_called_once()
            self.assertFalse(done.is_set())
        text.insert("1.0", "Не тратьте 30 долларов.")
        next(w for w in walk(win) if isinstance(w, ttk.Checkbutton)).invoke()
        finish.invoke()
        self.assertTrue(done.is_set())
        self.assertTrue(result["segments"][1]["skip_tts"])
        self.assertTrue(result["segments"][1]["manual"])
        self.assertEqual(result["segments"][0], rows[0])
        self.assertFalse(self.errors)
