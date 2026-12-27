"""M4 opt-in, preset, settings and snapshot contract (headless)."""
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock

from test_quality_settings import QualitySettingsHarness, Value
from videotranslator.config import normalize_audio_settings, MODELS_MAP
from videotranslator.ui.batch_start import UIBatchStartMixin
from videotranslator.ui.desktop.options import read_form, set_option


class MixerSettingsTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.path = Path(temp.name) / "settings.json"

    def app(self):
        app = QualitySettingsHarness(self.path, modern=False)
        self.addCleanup(app.close)
        app.var_auto_ru.set(False)
        app.combo_model.set(next(iter(MODELS_MAP)))
        app.var_mix_preview = Value(False)
        app.var_mix_duck = Value("legacy")
        app.var_mix_preset = Value("custom")
        app._apply_keep_state = Mock()
        app._schedule_settings_save = Mock()
        app._show_translation_mode = Mock()
        return app

    def test_strict_preview_requires_neutral_marker(self):
        for v in (None, False, 0, 1, "true", [], {}):
            with self.subTest(v=v):
                self.assertNotIn("mix_preview", normalize_audio_settings(
                    {"voice_artifact_version": 1, "mix_preview": v}))
        self.assertNotIn("mix_preview", normalize_audio_settings({"mix_preview": True}))
        self.assertIs(normalize_audio_settings(
            {"voice_artifact_version": 1, "mix_preview": True})["mix_preview"], True)

    def test_preset_levels_and_manual_edit(self):
        app = self.app()
        for key, keep, bg, dub in (
            ("translation", False, 0, 100), ("interview", True, 20, 110),
            ("music", True, 60, 120), ("film", True, 30, 110),
            ("balanced", True, 50, 100)):
            with self.subTest(key=key):
                set_option(app, ["mixPreset", key])
                form = read_form(app)
                self.assertEqual((form["keep"], form["bg"], form["dub"]),
                                 (keep, bg, dub))
                self.assertEqual(form["mixPreset"], key)
        set_option(app, ["bg", 42])
        self.assertEqual(read_form(app)["mixPreset"], "custom")
        with self.assertRaises(ValueError):
            set_option(app, ["mixPreset", "unknown"])

    def test_explicit_preview_and_duck_roundtrip(self):
        app = self.app()
        self.assertNotIn("voice_artifact_version", app._get_audio_settings())
        set_option(app, ["mixPreset", "music"])
        set_option(app, ["mixPreview", True])
        set_option(app, ["mixDuck", "off"])
        before = app._get_audio_settings()
        self.assertEqual(before["voice_artifact_version"], 1)
        self.assertIs(before["mix_preview"], True)
        self.assertIs(before["duck_original"], False)
        restored = self.app()
        restored.load_settings()
        self.assertEqual(restored._get_audio_settings(), before)
        self.assertEqual(read_form(restored)["mixPreset"], "music")
        for value in (1, "true", None):
            with self.assertRaises(ValueError):
                set_option(restored, ["mixPreview", value])
        self.path.write_text(json.dumps({"mix_preview": "true", "mix_duck": "invalid",
                                        "mix_preset": "unknown"}), encoding="utf-8")
        restored.load_settings()
        self.assertNotIn("mix_preview", restored._get_audio_settings())
        self.assertNotIn("duck_original", restored._get_audio_settings())

    def test_auto_snapshot_keeps_legacy_and_manual_snapshot_is_independent(self):
        app = self.app()
        set_option(app, ["mixPreview", True])
        set_option(app, ["mixPreset", "music"])
        task, _ = UIBatchStartMixin._snapshot_batch_settings(app)
        self.assertIs(task["audio"]["mix_preview"], True)
        self.assertEqual(task["original_volume_pct"], 60)
        set_option(app, ["bg", 33])
        self.assertEqual(task["original_volume_pct"], 60)
        app.var_auto_ru.set(True)
        auto, _ = UIBatchStartMixin._snapshot_batch_settings(app)
        self.assertNotIn("mix_preview", auto["audio"])
        self.assertNotIn("voice_artifact_version", auto["audio"])
        self.assertEqual((auto["keep_original_audio"], auto["original_volume_pct"],
                          auto["review_before_tts"], auto["model"]), (False, 15, False, "auto"))
