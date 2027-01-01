import hashlib
import os
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest import mock

from videotranslator.core.paths import select_runtime_storage
from videotranslator.core.storage_migration import discover_legacy_storage
from videotranslator.core.storage_review import review_legacy_storage
from videotranslator.core.storage_staging import (
    StagedFile, StagingError, stage_directory, stage_file, verify_staged_directory,
)


class StorageReviewTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.base = Path(temp.name).resolve()
        self.old = self.base / "old"
        self.dest = self.base / "new"
        self.fallback = self.base / "fallback"
        self.home = self.base / "home"

    def write(self, path, data=b"test"):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
        return path

    def discover(self, **kw):
        return discover_legacy_storage(destination=self.dest, program_dir=self.old,
                                       fallback_dir=self.fallback, home_dir=self.home, **kw)

    def review(self, entries=None, **kw):
        return review_legacy_storage(self.discover() if entries is None else entries,
                                     destination=self.dest, reserve_bytes=0, **kw)

    def test_inventory_hash_size_empty_directory_and_no_writes(self):
        source = self.write(self.old / "work" / "тест.wav", b"abc")
        (source.parent / "empty").mkdir()
        result = self.review()
        item, = result.items
        file, = item.files
        self.assertEqual("тест.wav", file.relative_path)
        self.assertEqual(hashlib.sha256(b"abc").hexdigest(), file.sha256)
        self.assertEqual(3, result.required_bytes)
        self.assertIn("empty", item.directories)
        self.assertFalse(result.writer_exclusion_verified)
        self.assertIn("writer_exclusion_and_application_schema_unverified", result.issues)
        self.assertFalse(self.dest.exists())
        self.assertEqual(b"abc", source.read_bytes())

    def test_duplicate_queue_and_nested_settings_conflicts(self):
        self.write(self.old / "translated_texts" / "queue.json")
        self.write(self.fallback / "translated_texts" / "queue.json")
        self.write(self.old / "settings" / "settings.json")
        self.write(self.home / ".video_translator_max_quality_sync.json")
        result = self.review()
        self.assertEqual((), result.items)
        self.assertTrue(any("conflicting_sources_or_targets" in x for x in result.issues))

    def test_destination_rechecked_after_discovery(self):
        self.write(self.old / "tts_cache" / "old.wav")
        entries = self.discover()
        self.write(self.dest / "tts_cache" / "new.wav")
        result = self.review(entries)
        self.assertEqual((), result.items)
        self.assertIn("tts_cache:destination_occupied", result.issues)

    def test_explicit_database_inventory_and_unknown_magic(self):
        db = self.old / "work" / "external.data"
        db.parent.mkdir(parents=True)
        with sqlite3.connect(db) as connection:
            connection.execute("CREATE TABLE tasks(id INTEGER)")
        connection.close()
        self.assertEqual((), self.review().items)
        result = self.review(database_inventory={db.parent: [db.name]})
        item, = result.items
        self.assertEqual(("external.data",), item.databases)
        self.assertEqual("sqlite", item.files[0].kind)
        self.assertEqual(2 * db.stat().st_size, result.required_bytes)
        self.assertFalse(self.dest.exists())

    def test_unknown_sidecar_and_hardlink_fail_closed(self):
        source = self.write(self.old / "work" / "cache.wav")
        sidecar = self.write(source.parent / "missing-wal")
        self.assertEqual((), self.review().items)
        sidecar.unlink()
        try:
            os.link(source, source.parent / "alias.wav")
        except OSError as exc:
            self.skipTest(f"hardlink unavailable: {exc}")
        self.assertEqual((), self.review().items)
        self.dest.mkdir()
        with self.assertRaises(StagingError):
            stage_directory(source.parent, self.dest, reserve_bytes=0)
        with self.assertRaises(StagingError):
            stage_file(source, self.dest, reserve_bytes=0)

    def test_space_is_aggregate_and_retained_override_not_copied(self):
        self.write(self.old / "work" / "one", b"123")
        self.write(self.old / "tts_cache" / "two", b"456")
        models = self.base / "external models"
        self.write(models / "model", b"large")
        entries = self.discover(models_override=models)
        with mock.patch("videotranslator.core.storage_review.shutil.disk_usage",
                        return_value=mock.Mock(free=5)):
            result = self.review(entries)
        self.assertEqual(6, result.required_bytes)
        self.assertIn("insufficient_space", result.issues)
        self.assertEqual(("models_override",), tuple(e.category for e in result.retained))

    def test_complete_stage_rejects_extra_missing_and_corrupt_entries(self):
        stage = self.base / "stage"
        target = self.write(stage / "a", b"abc")
        (stage / "empty").mkdir()
        manifest = (StagedFile("a", 3, hashlib.sha256(b"abc").hexdigest()),)
        verify_staged_directory(stage, manifest, ["empty"])
        extra = self.write(stage / "extra")
        with self.assertRaises(StagingError):
            verify_staged_directory(stage, manifest, ["empty"])
        extra.unlink()
        (stage / "unknown").mkdir()
        with self.assertRaises(StagingError):
            verify_staged_directory(stage, manifest, ["empty"])
        (stage / "unknown").rmdir()
        (stage / "empty").rmdir()
        with self.assertRaises(StagingError):
            verify_staged_directory(stage, manifest, ["empty"])
        target.write_bytes(b"bad")
        with self.assertRaises(StagingError):
            verify_staged_directory(stage, manifest)

    def test_ordinary_staging_rechecks_earlier_copy(self):
        self.write(self.old / "work" / "a", b"abc")
        self.write(self.old / "work" / "b", b"def")
        self.dest.mkdir()
        from videotranslator.core import storage_staging
        original = storage_staging._copy_verified

        def corrupt_earlier(source, target, signature, **kw):
            result = original(source, target, signature, **kw)
            if source.name == "b":
                (target.parent / "a").write_bytes(b"bad")
            return result

        with mock.patch.object(storage_staging, "_copy_verified", side_effect=corrupt_earlier):
            with self.assertRaises(StagingError):
                stage_directory(self.old / "work", self.dest, reserve_bytes=0)
        self.assertEqual([], list(self.dest.iterdir()))

    def test_explicit_models_does_not_require_portable_models_directory(self):
        self.write(self.old / "models", b"blocked")
        external = self.base / "external models"
        selected = select_runtime_storage(self.old, self.fallback, models_override=external)
        self.assertEqual("portable", selected.mode)
        self.assertEqual(external, selected.directory("models"))
        self.assertEqual(b"blocked", (self.old / "models").read_bytes())
        self.assertFalse(self.fallback.exists())

    def test_invalid_explicit_models_does_not_fall_back(self):
        invalid = self.write(self.base / "invalid")
        with self.assertRaises(OSError):
            select_runtime_storage(self.old, self.fallback, models_override=invalid)
        self.assertFalse(self.old.exists())
        self.assertFalse(self.fallback.exists())


if __name__ == "__main__":
    unittest.main()
