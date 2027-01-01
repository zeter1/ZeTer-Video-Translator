import tempfile
import unittest
from pathlib import Path
from unittest import mock

from videotranslator.core import paths


class PortableStorageSelectionTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.program = Path(temp.name) / "Программа с пробелами"
        self.fallback = Path(temp.name) / "fallback"

    def select(self, configured=None):
        return paths.select_runtime_storage(self.program, self.fallback, configured)

    def test_portable_root_and_categories(self):
        selection = self.select()
        self.assertEqual(self.program.resolve(), selection.root)
        self.assertEqual("portable", selection.mode)
        self.assertEqual(selection.root / "translated_texts" / "Контрольные точки", selection.directory("translated_texts/Контрольные точки"))
        self.assertEqual([], list(selection.root.rglob(".vt-write-probe-*.tmp")))

    def test_one_blocked_category_selects_one_fallback(self):
        self.program.mkdir()
        (self.program / "tts_cache").write_text("blocked", encoding="utf-8")
        selection = self.select()
        self.assertEqual(self.fallback.resolve(), selection.root)
        self.assertEqual("fallback", selection.mode)
        self.assertIn("tts_cache", selection.reason)
        self.assertEqual(selection.root / "translated_texts", selection.directory("translated_texts"))
        self.assertEqual("blocked", (self.program / "tts_cache").read_text(encoding="utf-8"))

    def test_explicit_override_and_invalid_override(self):
        configured = self.fallback / "custom"
        selection = self.select(configured)
        self.assertEqual(configured.resolve(), selection.root)
        self.assertEqual("configured", selection.mode)
        self.assertFalse(self.program.exists())
        invalid = configured / "blocked"
        invalid.write_text("file", encoding="utf-8")
        with self.assertRaises(OSError):
            self.select(invalid)
        self.assertFalse(self.program.exists())

    def test_both_roots_fail(self):
        with mock.patch.object(paths, "_directory_is_writable", return_value=False):
            with self.assertRaises(OSError):
                self.select()

    def test_selected_root_does_not_change_after_failure(self):
        selection = self.select()
        target = selection.directory("work")
        target.rmdir()
        target.write_text("blocked", encoding="utf-8")
        with self.assertRaises(OSError):
            selection.directory("work")
        self.assertEqual(self.program.resolve(), selection.root)
        self.assertFalse(self.fallback.exists())

    def test_unknown_category_is_rejected(self):
        selection = self.select()
        with self.assertRaises(ValueError):
            selection.directory("../outside")

    def test_aliased_category_is_not_used(self):
        self.program.mkdir()
        outside = self.program.parent / "outside"
        outside.mkdir()
        try:
            (self.program / "models").symlink_to(outside, target_is_directory=True)
        except OSError as exc:
            self.skipTest(f"symlink unavailable: {exc}")
        selection = self.select()
        self.assertEqual("fallback", selection.mode)
        self.assertEqual([], list(outside.iterdir()))


    def test_explicit_root_traversal_is_not_normalized(self):
        with self.assertRaises(OSError):
            self.select(self.program / ".." / "outside")
        self.assertFalse(self.program.exists())
        self.assertFalse((self.program.parent / "outside").exists())

    def test_aliased_explicit_root_and_model_override_do_not_probe_target(self):
        outside = self.program.parent / "outside"
        outside.mkdir()
        try:
            self.program.symlink_to(outside, target_is_directory=True)
        except OSError as exc:
            self.skipTest(f"symlink unavailable: {exc}")
        with self.assertRaises(OSError):
            self.select(self.program)
        with self.assertRaises(OSError):
            paths.select_runtime_storage(self.fallback, self.fallback,
                                         models_override=self.program)
        self.assertEqual([], list(outside.iterdir()))

    def test_aliased_primary_root_selects_fallback_without_writing_target(self):
        outside = self.program.parent / "outside"
        outside.mkdir()
        try:
            self.program.symlink_to(outside, target_is_directory=True)
        except OSError as exc:
            self.skipTest(f"symlink unavailable: {exc}")
        self.assertEqual("fallback", self.select().mode)
        self.assertEqual([], list(outside.iterdir()))

if __name__ == "__main__":
    unittest.main()
