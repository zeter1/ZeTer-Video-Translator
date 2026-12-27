"""Offline unit tests for opt-in quality modes; no real providers or user data."""
import unittest
from types import SimpleNamespace
from unittest.mock import Mock

from videotranslator.config import normalize_audio_settings
from videotranslator.pipeline.translation import TranslationMixin
from videotranslator.translation.context import (detect_topic, resolve_topic_profile,
                                                   legacy_topic_for_profile, polish_course)
from videotranslator.translation.semantic import inspect_contextual, prefer_contextual


class Harness(TranslationMixin):
    def __init__(self, mode, local="Играть ухом", online="Играть на слух"):
        self.hybrid_translation_settings = {"quality_mode": mode, "local_first": True}
        self.source_language = "en"
        self.target_info = {"code": "ru"}
        self.course_topic = "Музыка"
        self.audio_settings = {}
        self._local_translation_route_available = True
        self._local_backends = ()
        self.log = Mock()
        self._problem = Mock()
        self._check_cancel = Mock()
        result = SimpleNamespace(text=local, engine="marian")
        self.manager = Mock()
        self.manager.translate.return_value = result
        self.manager.translate_many.side_effect = lambda texts, *a, **k: [result for _ in texts]
        self._get_local_translation_manager = Mock(return_value=self.manager)
        self._translate_google_segment = Mock(return_value=online)


class ContextQualityTests(unittest.TestCase):
    def test_legacy_defaults_and_opt_in(self):
        self.assertNotIn("translation_quality", normalize_audio_settings())
        self.assertNotIn("translation_quality", normalize_audio_settings({"translation_quality": "bad"}))
        for mode in ("offline", "smart", "max"):
            self.assertEqual(normalize_audio_settings({"translation_quality": mode})["translation_quality"], mode)
        self.assertEqual(detect_topic("guitar chord fretboard", include_music=True), "Музыка")
        self.assertNotEqual(detect_topic("guitar chord fretboard"), "Музыка")

    def test_profile_evidence_is_distinct_and_neutral_on_conflict(self):
        for text, expected in (
            ("A note about bass and a lead pipe.", "general"),
            ("Guitar guitars guitar guitar.", "general"),
            ("Guitar chords with a metronome.", "music"),
            ("Review the pull request and run unit tests.", "it"),
            ("A randomized trial with confidence intervals.", "education"),
            ("Discuss quarterly earnings and gross margins.", "business"),
            ("Explore the skill tree and respawn points.", "video-games"),
            ("Guitar chords with a metronome; run unit tests on the pull request.", "general"),
        ):
            with self.subTest(text=text):
                self.assertEqual(resolve_topic_profile(text, "en"), expected)
        self.assertEqual(resolve_topic_profile("guitar chords and metronome", "de"), "general")

    def test_profile_manual_snapshot_and_pair_guard(self):
        for profile in ("general", "music", "it", "education", "business", "video-games"):
            with self.subTest(profile=profile):
                self.assertEqual(resolve_topic_profile("", "es", profile), profile)
                snapshot = normalize_audio_settings({"translation_quality": "smart", "translation_profile": profile})
                self.assertEqual(normalize_audio_settings(snapshot)["translation_profile"], profile)
                self.assertEqual(legacy_topic_for_profile(profile, "es", "ru"), "")
                self.assertEqual(legacy_topic_for_profile(profile, "en", "de"), "")
        for mode, value in (("fast", "music"), ("smart", "auto"), ("smart", "bad"), ("max", [])):
            self.assertNotIn("translation_profile", normalize_audio_settings(
                {"translation_quality": mode, "translation_profile": value}))
        self.assertNotIn("translation_profile", normalize_audio_settings())
        self.assertEqual(resolve_topic_profile("metronome and chords", "en", "general"), "general")
        self.assertEqual(legacy_topic_for_profile("music", "en", "ru"), "Музыка")

    def test_context_online_consent_requires_literal_true_and_smart(self):
        key = "translation_context_online_consent"
        self.assertNotIn(key, normalize_audio_settings())
        for mode in ("fast", "offline", "smart", "max", "bad"):
            for value in (True, False, None, 1, "true", [], {}):
                with self.subTest(mode=mode, value=value):
                    settings = normalize_audio_settings({"translation_quality": mode, key: value})
                    self.assertEqual(key in settings, mode == "smart" and value is True)
                    self.assertEqual(normalize_audio_settings(settings), settings)

    def test_smart_default_repair_does_not_send_accepted_neighbor(self):
        h = Harness("smart")
        h.manager.translate_many.side_effect = lambda texts, *a, **k: [
            SimpleNamespace(text="Медведь со мной" if text == "Bear with me" else "Мы готовы.", engine="marian")
            for text in texts]
        rows = [(1, {"source": "Bear with me", "start": 0, "end": 2}),
                (2, {"source": "We are ready.", "start": 2.1, "end": 4})]
        h._translate_google_segment.return_value = "Потерпите немного"
        results, failures = h.translate_records_batch(rows)
        self.assertEqual(results, {1: "Потерпите немного", 2: "Мы готовы."})
        self.assertFalse(failures)
        self.assertEqual([c.args[0] for c in h._translate_google_segment.call_args_list], ["Bear with me"])

    def test_strict_profile_preserves_style_and_ambiguous_terms(self):
        self.assertEqual(polish_course("You can watch traffic.", "Ты можешь наблюдать транспорт.",
                                       "Реклама", strict=True), "Ты можешь наблюдать транспорт.")
        self.assertEqual(polish_course("You can watch traffic.", "Ты можешь наблюдать транспорт.",
                                       "Реклама"), "Вы можете наблюдать трафик.")
        self.assertEqual(polish_course("Review source code.", "Проверь код источника.",
                                       "Программирование", strict=True), "Проверь исходный код.")
        self.assertEqual(polish_course("The variable quantity.", "Переменная величина.",
                                       "Программирование", strict=True), "Переменная величина.")

    def test_music_signal_and_factual_guard(self):
        args = dict(mode="smart", topic="Музыка")
        bad = inspect_contextual("Play by ear", "Играть ухом", "en", "ru", **args)
        good = inspect_contextual("Play by ear", "Играть на слух", "en", "ru", **args)
        self.assertIn("music_term:play_by_ear", bad["reasons"])
        self.assertTrue(prefer_contextual(bad, good, mode="smart"))
        added = inspect_contextual("Play by ear", "Играть на слух 5", "en", "ru", **args)
        self.assertFalse(prefer_contextual(bad, added, mode="smart"))
        self.assertNotIn("music_term:play_by_ear", inspect_contextual(
            "Play by ear", "Играть ухом", "en", "ru", mode="fast", topic="Музыка")["reasons"])

    def test_single_routes(self):
        for mode, expected, calls in (("fast", "Играть ухом", 0), ("offline", "Играть на слух", 0),
                                       ("smart", "Играть на слух", 1), ("max", "Играть на слух", 1)):
            with self.subTest(mode=mode):
                h = Harness(mode)
                self.assertEqual(h.translate_segment("Play by ear"), expected)
                self.assertEqual(h._translate_google_segment.call_count, calls)

    def test_batch_routes_and_fallback(self):
        for mode, expected, calls in (("fast", "Играть ухом", 0), ("offline", "Играть на слух", 0),
                                       ("smart", "Играть на слух", 1), ("max", "Играть на слух", 1)):
            with self.subTest(mode=mode):
                h = Harness(mode)
                row = {"source": "Play by ear", "start": 2.0, "end": 4.0}
                results, failures = h.translate_records_batch([(1, row)])
                self.assertEqual(results, {1: expected})
                self.assertEqual(failures, [])
                self.assertEqual((row["start"], row["end"]), (2.0, 4.0))
                self.assertEqual(h._translate_google_segment.call_count, calls)
        h = Harness("max")
        h._translate_google_segment.side_effect = TimeoutError("offline")
        row = {"source": "Play by ear"}
        self.assertEqual(h.translate_records_batch([(1, row)])[0], {1: "Играть на слух"})

    def test_idiom_and_music_calques(self):
        bad = inspect_contextual("Bear with me", "Медведь со мной", "en", "ru", mode="smart")
        good = inspect_contextual("Bear with me", "Потерпите немного", "en", "ru", mode="smart")
        self.assertIn("idiom:bear_with_me", bad["reasons"])
        self.assertTrue(prefer_contextual(bad, good, mode="smart"))
        for source, target, reason in (
            ("Palm muting", "Приглушение ладони", "music_term:palm_muting"),
            ("The strings ring out", "Струны звонят", "music_term:ring_out"),
        ):
            self.assertIn(reason, inspect_contextual(source, target, "en", "ru", mode="smart", topic="Музыка")["reasons"])

    def test_max_checks_clean_local_and_rejects_new_factual_error(self):
        h = Harness("max", local="Играть на слух", online="Играть на слух 5")
        row = {"source": "Play by ear"}
        self.assertEqual(h.translate_records_batch([(1, row)])[0], {1: "Играть на слух"})
        h._translate_google_segment.assert_called_once()

    def test_smart_context_neighbor_is_read_only(self):
        h = Harness("smart")
        h.manager.translate_many.side_effect = lambda texts, *a, **k: [
            SimpleNamespace(text="Медведь со мной" if text == "Bear with me" else "Мы готовы.", engine="marian")
            for text in texts]
        rows = [(1, {"source": "Bear with me", "start": 0, "end": 2}),
                (2, {"source": "We are ready.", "start": 2.1, "end": 4})]
        def translate(payload, *args, **kwargs):
            self.assertIn("Bear with me", payload)
            self.assertIn("We are ready.", payload)
            return payload.replace("Bear with me", "Потерпите немного").replace(
                "We are ready.", "Мы не готовы.")
        h._translate_google_segment.side_effect = translate
        results, failures = h.translate_records_batch(rows, context_window=True)
        self.assertEqual(results, {1: "Потерпите немного", 2: "Мы готовы."})
        self.assertFalse(failures)
        self.assertEqual(rows[1][1]["translated"], "Мы готовы.")
        h._translate_google_segment.assert_called_once()

    def test_smart_context_invalid_markers_fall_back_to_target_only(self):
        h = Harness("smart")
        h.manager.translate_many.side_effect = lambda texts, *a, **k: [
            SimpleNamespace(text="Медведь со мной" if text == "Bear with me" else "Мы готовы.", engine="marian")
            for text in texts]
        rows = [(1, {"source": "Bear with me", "start": 0, "end": 2}),
                (2, {"source": "We are ready.", "start": 2.1, "end": 4})]
        h._translate_google_segment.side_effect = ["Повреждённые маркеры", "Потерпите немного"]
        results, failures = h.translate_records_batch(rows, context_window=True)
        self.assertEqual(results, {1: "Потерпите немного", 2: "Мы готовы."})
        self.assertFalse(failures)
        self.assertEqual(h._translate_google_segment.call_args_list[1].args[0], "Bear with me")
        self.assertEqual(h._translate_google_segment.call_count, 2)

    def test_rejected_singleton_repair_does_not_pollute_checkpoint(self):
        for mode in ("smart", "max"):
            with self.subTest(mode=mode):
                h = Harness(mode)
                h.manager.translate_many.side_effect = RuntimeError("local unavailable")
                h.manager.translate.side_effect = RuntimeError("local unavailable")
                h._translate_google_segment.return_value = "<html>500 server error</html>"
                row = {"source": "We are ready.", "start": 2, "end": 4, "translated": ""}
                before = dict(row)
                results, failures = h.translate_records_batch([(1, row)], context_window=True)
                self.assertEqual(results, {})
                self.assertEqual([idx for idx, _, _ in failures], [1])
                self.assertIs(failures[0][1], row)
                self.assertEqual(row, before)

    def test_context_timeout_does_not_retry_neighbor_or_target(self):
        h = Harness("smart")
        h.manager.translate_many.side_effect = lambda texts, *a, **k: [
            SimpleNamespace(text="Медведь со мной" if text == "Bear with me" else "Мы готовы.", engine="marian")
            for text in texts]
        rows = [(1, {"source": "Bear with me", "translated": ""}),
                (2, {"source": "We are ready.", "translated": ""})]
        h._translate_google_segment.side_effect = TimeoutError("network timeout")
        h._is_temporary_provider_error = Mock(return_value=True)
        results, failures = h.translate_records_batch(rows, context_window=True)
        self.assertEqual(results, {1: "Медведь со мной", 2: "Мы готовы."})
        self.assertFalse(failures)
        h._translate_google_segment.assert_called_once()

    def test_context_cancellation_propagates_without_fallback(self):
        from videotranslator.core.cancel import CancelledError
        h = Harness("smart")
        h.manager.translate_many.side_effect = lambda texts, *a, **k: [
            SimpleNamespace(text="Медведь со мной" if text == "Bear with me" else "Мы готовы.", engine="marian")
            for text in texts]
        rows = [(1, {"source": "Bear with me", "translated": ""}),
                (2, {"source": "We are ready.", "translated": ""})]
        h._translate_google_segment.side_effect = CancelledError()
        with self.assertRaises(CancelledError):
            h.translate_records_batch(rows, context_window=True)
        self.assertEqual(rows[0][1]["translated"], "")
        self.assertEqual(rows[1][1]["translated"], "Мы готовы.")
        h._translate_google_segment.assert_called_once()

    def test_direct_online_without_local_route_rejects_invalid_singleton(self):
        for mode in ("smart", "max"):
            with self.subTest(mode=mode):
                h = Harness(mode, online="<html>500 server error</html>")
                h._local_translation_route_available = False
                row = {"source": "We are ready.", "start": 2, "end": 4, "translated": ""}
                before = dict(row)
                results, failures = h.translate_records_batch([(1, row)], context_window=True)
                self.assertEqual(results, {})
                self.assertEqual([idx for idx, _, _ in failures], [1])
                self.assertIs(failures[0][1], row)
                self.assertEqual(row, before)
                h.manager.translate.assert_not_called()
                h._translate_google_segment.assert_called_once()

    def test_direct_online_marked_batch_checks_each_row_without_fanout(self):
        for mode in ("smart", "max"):
            with self.subTest(mode=mode):
                h = Harness(mode)
                h._local_translation_route_available = False
                rows = [(1, {"source": "We are ready.", "start": 0, "end": 2, "translated": ""}),
                        (2, {"source": "Please continue.", "start": 2.1, "end": 4, "translated": ""})]
                before = dict(rows[1][1])
                def translate(payload, *args, **kwargs):
                    return payload.replace("We are ready.", "Мы готовы.").replace(
                        "Please continue.", "500 server error")
                h._translate_google_segment.side_effect = translate
                results, failures = h.translate_records_batch(rows, context_window=True)
                self.assertEqual(results, {1: "Мы готовы."})
                self.assertEqual([idx for idx, _, _ in failures], [2])
                self.assertIs(failures[0][1], rows[1][1])
                self.assertEqual(rows[1][1], before)
                self.assertEqual(rows[0][1]["translated"], "Мы готовы.")
                h.manager.translate.assert_not_called()
                h._translate_google_segment.assert_called_once()

    def test_direct_online_fast_keeps_legacy_route(self):
        h = Harness("fast", online="Мы готовы.")
        h._local_translation_route_available = False
        row = {"source": "We are ready.", "translated": ""}
        self.assertEqual(h.translate_records_batch([(1, row)]), ({1: "Мы готовы."}, []))
        self.assertEqual(row["translated"], "Мы готовы.")
        h._translate_google_segment.assert_called_once()

    def test_offline_missing_route_fails_without_online(self):
        h = Harness("offline")
        h._local_translation_route_available = False
        with self.assertRaises(RuntimeError):
            h.translate_segment("Play by ear")
        with self.assertRaises(RuntimeError):
            h.translate_records_batch([(1, {"source": "Play by ear"})])
        h._translate_google_segment.assert_not_called()


if __name__ == "__main__":
    unittest.main()
