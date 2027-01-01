import tempfile
import unittest
from pathlib import Path

from videotranslator.core.storage_migration import discover_legacy_storage


class PortableStorageDiscoveryTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.base = Path(temp.name)
        self.dest = self.base / "new"
        self.program = self.base / "old"
        self.fallback = self.base / "fallback"
        self.home = self.base / "home"

    def discover(self, **kwargs):
        return discover_legacy_storage(destination=self.dest, program_dir=self.program,
                                       fallback_dir=self.fallback, home_dir=self.home, **kwargs)

    def write(self, path, text="test"):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
        return path

    def test_empty_discovery_does_not_create_directories(self):
        self.assertEqual((), self.discover())
        self.assertEqual([], list(self.base.iterdir()))

    def test_detects_legacy_queue_settings_and_models(self):
        queue = self.write(self.fallback / "translated_texts" / "Контрольные точки" / "translation_tasks.json")
        settings = self.write(self.home / ".video_translator_max_quality_sync.json")
        model = self.write(self.home / ".video_translator_models" / "model.bin")
        entries = self.discover()
        self.assertEqual({"translated_texts", "settings", "models"}, {e.category for e in entries})
        self.assertTrue(all(e.source_state == "present" and e.destination_state == "missing" for e in entries))
        self.assertFalse(self.dest.exists())
        self.assertTrue(all(p.read_text() == "test" for p in (queue, settings, model)))

    def test_multiple_sources_are_not_collapsed_or_overwritten(self):
        for root, data in ((self.program, "a"), (self.fallback, "b"), (self.dest, "c")):
            self.write(root / "translated_texts" / "Контрольные точки" / "translation_tasks.json", data)
        entries = self.discover()
        self.assertEqual(2, len(entries))
        self.assertEqual({"present"}, {e.destination_state for e in entries})
        self.assertEqual("c", (self.dest / "translated_texts" / "Контрольные точки" / "translation_tasks.json").read_text())

    def test_empty_destination_scaffold_is_not_occupied(self):
        self.write(self.fallback / "translated_texts" / "Контрольные точки" / "translation_tasks.json")
        (self.dest / "translated_texts" / "Контрольные точки").mkdir(parents=True)
        self.assertEqual("empty", self.discover()[0].destination_state)

    def test_explicit_model_override_is_retained(self):
        override = self.base / "explicit models"
        self.write(override / "model.bin")
        self.write(self.home / ".video_translator_models" / "old.bin")
        self.write(self.program / "models" / "other.bin")
        entries = self.discover(models_override=override)
        self.assertEqual({"models_override", "legacy_models"}, {e.category for e in entries})
        self.assertEqual(3, len(entries))
        self.assertTrue(all(e.retained and e.source == e.destination for e in entries))

    def test_invalid_category_is_visible(self):
        self.write(self.program / "tts_cache")
        entries = self.discover()
        self.assertEqual(1, len(entries))
        self.assertEqual("blocked", entries[0].source_state)

    def test_selected_old_directory_and_duplicate_root(self):
        self.write(self.program / "tts_cache" / "cache.wav")
        entries = self.discover(runtime_override=self.program, selected_old_dir=self.program)
        self.assertEqual(1, len(entries))

    def test_alias_is_not_traversed(self):
        self.program.mkdir()
        outside = self.base / "outside"
        self.write(outside / "test.txt")
        try:
            (self.program / "models").symlink_to(outside, target_is_directory=True)
        except OSError as exc:
            self.skipTest(f"symlink unavailable: {exc}")
        self.assertEqual("blocked", self.discover()[0].source_state)


    def test_root_traversal_is_rejected_before_inventory(self):
        with self.assertRaises(OSError):
            self.discover(selected_old_dir=self.program / ".." / "other")
        self.assertEqual([], list(self.base.iterdir()))

    def test_aliased_roots_are_not_normalized_into_valid_sources(self):
        outside = self.base / "outside"
        source = self.write(outside / "tts_cache" / "cache.wav")
        try:
            self.program.symlink_to(outside, target_is_directory=True)
        except OSError as exc:
            self.skipTest(f"symlink unavailable: {exc}")
        with self.assertRaises(OSError):
            self.discover()
        self.assertEqual("test", source.read_text(encoding="utf-8"))
        self.assertFalse(self.dest.exists())

    def test_aliased_model_override_is_not_traversed(self):
        outside = self.base / "outside"
        self.write(outside / "model.bin")
        override = self.base / "alias"
        try:
            override.symlink_to(outside, target_is_directory=True)
        except OSError as exc:
            self.skipTest(f"symlink unavailable: {exc}")
        with self.assertRaises(OSError):
            self.discover(models_override=override)
        self.assertFalse(self.dest.exists())

if __name__ == "__main__":
    unittest.main()
