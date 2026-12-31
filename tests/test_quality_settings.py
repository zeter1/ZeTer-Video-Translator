"""R4 headless settings, desktop bindings and Tk variable trace; no App or network."""
import gc
import json
import threading
import tempfile
import tkinter as tk
import unittest
from pathlib import Path
from unittest.mock import Mock

from videotranslator.config import DEFAULT_TARGET_LANGUAGE
from videotranslator.ui.controls import UIControlsMixin
from videotranslator.ui.settings import UISettingsMixin
from videotranslator.ui.desktop.options import read_form, set_option
from videotranslator.ui.models_tab import _bind_translation_quality_controls


class Value:
    def __init__(self, value):
        self.value = value

    def get(self):
        return self.value

    def set(self, value):
        self.value = value

    def current(self, index=None):
        return 0


class QualitySettingsHarness(UISettingsMixin, UIControlsMixin):
    def __init__(self, path, *, modern=True):
        self.config_file = path
        self._suspend_save = False
        self._settings_failed = False
        self._problem = Mock()
        self._refresh_voice_list = Mock()
        self._preferred_piper_voice_id = lambda: "piper-dmitri-ru"
        self.light_theme = False
        self.show_notifications = True
        self.voice_mode = "auto"
        for name, value in {
            "var_auto_ru": True, "var_keep": False, "var_review": True,
            "var_denoise": False, "var_hybrid_local_first": True,
            "var_local_piper_fallback": True, "var_auto_install_argos": True,
            "var_auto_update_local_ai": True, "var_volume": 15,
            "var_voice_volume": 100, "var_highpass": 55, "var_lowpass": 0,
            "var_loudness": -16, "var_output_dir": "",
            "combo_language": DEFAULT_TARGET_LANGUAGE, "combo_model": "",
            "combo_speed": "1.20", "combo_voice": "",
        }.items():
            setattr(self, name, Value(value))
        for name in ("lbl_vol", "lbl_voice_vol", "lbl_highpass", "lbl_lowpass", "lbl_loudness"):
            setattr(self, name, Mock())
        if modern:
            # Tcl variables and production trace, no display, widgets or App construction.
            self.tcl = tk.Tcl()
            self.var_translation_quality = tk.StringVar(self.tcl, value="fast")
            self.var_translation_profile = tk.StringVar(self.tcl, value="auto")
            self.var_translation_context_online_consent = tk.BooleanVar(self.tcl, value=False)
            self.profile_button, self.consent_button = Mock(), Mock()
            _bind_translation_quality_controls(self, self.profile_button, self.consent_button)

    def close(self):
        # Explicitly release all Tcl variables and the interpreter on its
        # creating thread. Removing the trace alone leaves the interpreter
        # reachable through variables until arbitrary cyclic GC runs.
        if hasattr(self, "tcl"):
            if threading.current_thread() is not threading.main_thread():
                raise RuntimeError("Tcl test teardown must run on its owner thread")
            for attr in ("var_translation_quality", "var_translation_profile",
                         "var_translation_context_online_consent"):
                variable = getattr(self, attr)
                for mode, name in variable.trace_info():
                    variable.trace_remove(mode, name)
                delattr(self, attr)
                del variable
            del self.tcl
            gc.collect()


class QualitySettingsTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.path = Path(temp.name) / "settings.json"

    def harness(self, **kwargs):
        app = QualitySettingsHarness(self.path, **kwargs)
        self.addCleanup(app.close)
        return app

    def test_explicit_tcl_teardown_before_worker_gc(self):
        app = self.harness()
        app.close()
        self.assertFalse(hasattr(app, "tcl"))
        for attr in ("var_translation_quality", "var_translation_profile",
                     "var_translation_context_online_consent"):
            self.assertFalse(hasattr(app, attr))
        worker = threading.Thread(target=gc.collect)
        worker.start()
        worker.join(timeout=5)
        self.assertFalse(worker.is_alive())

    def test_desktop_settings_and_task_snapshot_roundtrip(self):
        app = self.harness()
        self.assertEqual(read_form(app)["translationQuality"], "fast")
        self.assertFalse(read_form(app)["contextOnlineConsent"])
        set_option(app, ["translationQuality", "smart"])
        set_option(app, ["translationProfile", "video-games"])
        set_option(app, ["contextOnlineConsent", True])
        snapshot = app._get_audio_settings()
        self.assertEqual(snapshot["translation_profile"], "video-games")
        self.assertIs(snapshot["translation_context_online_consent"], True)
        self.assertEqual(read_form(app)["translationProfile"], "video-games")
        self.assertIs(read_form(app)["contextOnlineConsent"], True)
        self.assertFalse(app._settings_failed)
        app._problem.assert_not_called()
        saved = json.loads(self.path.read_text(encoding="utf-8-sig"))
        self.assertIs(saved["translation_context_online_consent"], True)
        restored = self.harness()
        restored.load_settings()
        restored._problem.assert_not_called()
        self.assertEqual(restored._get_audio_settings(), snapshot)
        self.assertIs(read_form(restored)["contextOnlineConsent"], True)
        set_option(restored, ["translationProfile", "general"])
        self.assertEqual(snapshot["translation_profile"], "video-games")

    def test_mode_trace_revokes_consent_and_disables_controls(self):
        app = self.harness()
        app.profile_button.configure.assert_called_with(state="disabled")
        app.consent_button.configure.assert_called_with(state="disabled")
        for mode in ("fast", "offline", "max"):
            with self.subTest(mode=mode):
                set_option(app, ["translationQuality", "smart"])
                app.profile_button.configure.assert_called_with(state="normal")
                app.consent_button.configure.assert_called_with(state="normal")
                set_option(app, ["translationProfile", "music"])
                set_option(app, ["contextOnlineConsent", True])
                set_option(app, ["translationQuality", mode])
                self.assertIs(app.var_translation_context_online_consent.get(), False)
                app.consent_button.configure.assert_called_with(state="disabled")
                app.profile_button.configure.assert_called_with(state="disabled" if mode == "fast" else "normal")
                self.assertNotIn("translation_context_online_consent", app._get_audio_settings())
                self.assertFalse(read_form(app)["contextOnlineConsent"])
                with self.assertRaises(ValueError):
                    set_option(app, ["contextOnlineConsent", True])
                set_option(app, ["translationQuality", "smart"])
                self.assertFalse(read_form(app)["contextOnlineConsent"])
                self.assertNotIn("translation_context_online_consent", app._get_audio_settings())

    def test_strict_desktop_and_persisted_consent(self):
        app = self.harness()
        set_option(app, ["translationQuality", "smart"])
        for bad in (1, "true", None, [], {}):
            with self.subTest(bad=bad):
                with self.assertRaises(ValueError):
                    set_option(app, ["contextOnlineConsent", bad])
                self.path.write_text(json.dumps({
                    "translation_quality": "smart", "translation_profile": "unknown",
                    "translation_context_online_consent": bad}), encoding="utf-8")
                app.load_settings()
                self.assertFalse(read_form(app)["contextOnlineConsent"])
                self.assertEqual(read_form(app)["translationProfile"], "auto")
                self.assertNotIn("translation_context_online_consent", app._get_audio_settings())
        for bad in ("Music", "unknown", [], 1):
            with self.assertRaises(ValueError):
                set_option(app, ["translationProfile", bad])
        self.path.write_text(json.dumps({"translation_quality": "max",
            "translation_context_online_consent": True}), encoding="utf-8")
        app.load_settings()
        self.assertFalse(read_form(app)["contextOnlineConsent"])
        app._problem.assert_not_called()

    def test_legacy_harness_and_legacy_settings_defaults(self):
        legacy = self.harness(modern=False)
        legacy.save_settings()
        legacy.load_settings()
        legacy._problem.assert_not_called()
        self.assertFalse(legacy._settings_failed)
        self.assertEqual(read_form(legacy)["translationQuality"], "fast")
        self.assertEqual(read_form(legacy)["translationProfile"], "auto")
        self.assertFalse(read_form(legacy)["contextOnlineConsent"])
        self.assertNotIn("translation_profile", legacy._get_audio_settings())
        self.assertNotIn("translation_context_online_consent", legacy._get_audio_settings())
        self.path.write_text("{}", encoding="utf-8")
        app = self.harness()
        set_option(app, ["translationQuality", "smart"])
        set_option(app, ["contextOnlineConsent", True])
        self.path.write_text("{}", encoding="utf-8")
        app.load_settings()
        self.assertEqual(read_form(app)["translationQuality"], "fast")
        self.assertEqual(read_form(app)["translationProfile"], "auto")
        self.assertFalse(read_form(app)["contextOnlineConsent"])
        app._problem.assert_not_called()


if __name__ == "__main__":
    unittest.main()
