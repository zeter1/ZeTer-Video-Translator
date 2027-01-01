"""Owner path parity and non-mutating inspection, isolated from real user data."""
from pathlib import Path
import tempfile
import unittest
from unittest import mock

from videotranslator.core import paths
from videotranslator.core.storage_migration import discover_legacy_storage


class OwnerPathTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.base = Path(temp.name).resolve()
        self.home = self.base / "home"
        self.override = self.base / "override"

    def test_legacy_defaults_are_read_only(self):
        with mock.patch.object(Path, "home", return_value=self.home), \
                mock.patch.dict("os.environ", {"VIDEO_TRANSLATOR_MODELS_DIR": ""}):
            self.assertEqual(self.home / ".video_translator_max_quality_sync.json",
                             paths.legacy_settings_path())
            self.assertEqual(self.home / ".video_translator_models", paths.legacy_models_dir())
        self.assertEqual([], list(self.base.iterdir()))

    def test_explicit_model_argument_keeps_priority_over_environment(self):
        with mock.patch.dict("os.environ", {"VIDEO_TRANSLATOR_MODELS_DIR": str(self.override)}):
            self.assertEqual(self.override, paths.legacy_models_dir())
            self.assertEqual(self.base / "explicit", paths.legacy_models_dir(self.base / "explicit"))
            self.assertEqual(Path("relative"), paths.legacy_models_dir("relative"))
        self.assertEqual([], list(self.base.iterdir()))

    def test_discovery_uses_actual_shared_owner_defaults(self):
        self.home.mkdir()
        settings = paths.legacy_settings_path(self.home)
        settings.write_text("{}", encoding="utf-8")
        models = paths.legacy_default_models_dir(self.home)
        models.mkdir()
        (models / "voice").write_bytes(b"synthetic")
        entries = discover_legacy_storage(destination=self.base / "new", program_dir=self.base / "old",
                    fallback_dir=self.base / "fallback", home_dir=self.home)
        self.assertEqual({"settings": settings, "models": models},
                         {e.category: e.source for e in entries})
        self.assertFalse((self.base / "new").exists())

    def test_discovery_preserves_explicit_model_store_and_legacy_default(self):
        self.override.mkdir()
        (self.override / "voice").write_bytes(b"override")
        model_dir = paths.legacy_default_models_dir(self.home)
        model_dir.mkdir(parents=True)
        (model_dir / "voice").write_bytes(b"old")
        entries = discover_legacy_storage(destination=self.base / "new", program_dir=self.base / "old",
                    fallback_dir=self.base / "fallback", home_dir=self.home, models_override=self.override)
        self.assertEqual({("models_override", self.override), ("legacy_models", model_dir)},
                         {(e.category, e.source) for e in entries})
        self.assertTrue(all(e.retained and e.source == e.destination for e in entries))
        self.assertFalse((self.base / "new").exists())

    def test_selected_path_inspection_does_not_create_categories(self):
        selected = paths.RuntimeStorageSelection(self.base / "new", "portable", "test", self.override)
        self.assertEqual(self.override, selected.path_for("models"))
        self.assertEqual(self.base / "new" / "settings", selected.path_for("settings"))
        with self.assertRaises(ValueError):
            selected.path_for("unknown")
        self.assertEqual([], list(self.base.iterdir()))
        self.assertEqual(self.base / "new" / "settings", selected.directory("settings"))
        self.assertTrue(selected.path_for("settings").is_dir())
        self.assertFalse(self.override.exists())

    def test_manager_uses_same_read_only_resolution(self):
        from videotranslator.models.manager_v8 import RuntimeModelManager
        with mock.patch.dict("os.environ", {"VIDEO_TRANSLATOR_MODELS_DIR": str(self.override)}), \
                mock.patch.object(RuntimeModelManager, "_recover_interrupted_transactions"):
            expected = paths.legacy_models_dir()
            self.assertFalse(expected.exists())
            manager = RuntimeModelManager()
            self.assertEqual(expected, manager.root)
        self.assertTrue(self.override.is_dir())
        self.assertFalse(self.home.exists())


if __name__ == "__main__":
    unittest.main()
