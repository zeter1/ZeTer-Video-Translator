"""Fail-closed pre-App startup barrier, using only synthetic temporary data."""
from pathlib import Path
import os
import tempfile
import unittest
from unittest import mock

from videotranslator.core.storage_startup import (
    find_startup_transaction_blockers, StorageStartupBlocker,
    select_startup_queue, verify_startup_queue, LegacyQueueSelection, LegacyQueueSelectionError)
from videotranslator.core import paths
from videotranslator.core.instance_lock import ApplicationInstanceLock


class StorageStartupTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()

    def test_clean_scan_does_not_create_directories(self):
        missing = self.root / "missing"
        self.assertEqual((), find_startup_transaction_blockers([self.root, missing]))
        self.assertFalse(missing.exists())
        self.assertFalse((self.root / "backups").exists())

    def test_unrelated_backup_is_ignored(self):
        backup = self.root / "backups"
        backup.mkdir()
        (backup / "ordinary.json").write_text("{}", encoding="utf-8")
        self.assertEqual((), find_startup_transaction_blockers([self.root]))

    def test_all_transaction_states_block_without_reading_manifest_or_creating_queue(self):
        backup = self.root / "backups"
        backup.mkdir()
        committed = backup / ".vt-transaction-committed"
        committed.mkdir()
        manifest = committed / "manifest.json"
        manifest.write_text('{"state":"committed"}', encoding="utf-8")
        malformed = backup / ".vt-transaction-invalid"
        malformed.write_bytes(b"broken")
        blockers = find_startup_transaction_blockers([self.root, self.root])
        self.assertEqual({committed, malformed}, {item.path for item in blockers})
        self.assertEqual('{"state":"committed"}', manifest.read_text(encoding="utf-8"))
        self.assertEqual(b"broken", malformed.read_bytes())
        self.assertFalse((self.root / "translated_texts").exists())

    def test_non_directory_backup_blocks(self):
        backup = self.root / "backups"
        backup.write_bytes(b"keep")
        self.assertEqual([backup], [b.path for b in find_startup_transaction_blockers([self.root])])
        self.assertEqual(b"keep", backup.read_bytes())

    def test_known_roots_include_explicit_and_default_without_mkdir(self):
        from videotranslator.core import paths
        program, fallback, override = (self.root / name for name in ("app", "fallback", "override"))
        with mock.patch.object(paths, "get_program_dir", return_value=program), \
                mock.patch.object(paths, "_default_runtime_root", return_value=fallback), \
                mock.patch.dict("os.environ", {"VIDEO_TRANSLATOR_RUNTIME_DIR": str(override)}):
            self.assertEqual((program, fallback, override), paths.known_runtime_roots())
        self.assertEqual([], list(self.root.iterdir()))

    def test_bootstrap_blocks_before_instance_lock_and_app(self):
        from videotranslator import bootstrap
        with mock.patch.object(bootstrap, "find_startup_transaction_blockers",
                               return_value=(StorageStartupBlocker(self.root, "pending"),)), \
                mock.patch.object(bootstrap.tk, "Tk"), \
                mock.patch.object(bootstrap.messagebox, "showerror") as warning, \
                mock.patch.object(bootstrap, "ApplicationInstanceLock") as lock, \
                mock.patch.object(bootstrap, "App") as app:
            bootstrap.main()
        warning.assert_called_once()
        lock.assert_not_called()
        app.assert_not_called()

    def test_bootstrap_rechecks_after_lock_and_releases_without_app(self):
        from videotranslator import bootstrap
        blocker = StorageStartupBlocker(self.root, "pending")
        with mock.patch.object(bootstrap, "find_startup_transaction_blockers",
                               side_effect=[(), (blocker,)]), \
                mock.patch.object(bootstrap, "select_startup_queue",
                                  return_value=LegacyQueueSelection(self.root, "portable_queue", (self.root,), None)), \
                mock.patch.object(bootstrap.tk, "Tk"), \
                mock.patch.object(bootstrap.messagebox, "showerror") as warning, \
                mock.patch.object(bootstrap, "ApplicationInstanceLock") as lock, \
                mock.patch.object(bootstrap, "App") as app:
            bootstrap.main()
        warning.assert_called_once()
        lock.return_value.acquire.assert_called_once()
        lock.return_value.release.assert_called_once()
        app.assert_not_called()


    def test_traversal_root_blocks_even_without_backups(self):
        candidate = self.root / "missing" / ".." / "other"
        blockers = find_startup_transaction_blockers([candidate])
        self.assertEqual(1, len(blockers))
        self.assertEqual([], list(self.root.iterdir()))

    def test_redirected_root_blocks_even_without_backups(self):
        outside = self.root / "outside"
        outside.mkdir()
        alias = self.root / "alias"
        try:
            alias.symlink_to(outside, target_is_directory=True)
        except OSError as exc:
            self.skipTest(f"symlink unavailable: {exc}")
        blockers = find_startup_transaction_blockers([alias])
        self.assertEqual(1, len(blockers))
        self.assertEqual(alias / "backups", blockers[0].path)
        self.assertEqual([], list(outside.iterdir()))

    def test_non_directory_root_blocks_even_without_backups(self):
        candidate = self.root / "file"
        candidate.write_bytes(b"keep")
        self.assertEqual(1, len(find_startup_transaction_blockers([candidate])))
        self.assertEqual(b"keep", candidate.read_bytes())

class LegacyQueueStartupTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.program = self.root / "Программа"
        self.fallback = self.root / "fallback"
        self.override = self.root / "override"
        self.enterContext(mock.patch.object(paths, "get_program_dir", return_value=self.program))
        self.enterContext(mock.patch.object(paths, "_default_runtime_root", return_value=self.fallback))
        self.enterContext(mock.patch.dict(os.environ, {"VIDEO_TRANSLATOR_RUNTIME_DIR": ""}))

    def queue_data(self, root, contents=b"old task"):
        path = root / "translated_texts" / "Контрольные точки" / "translation_tasks.json"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(contents)
        return path

    def test_existing_fallback_selected_and_bound_without_silent_switch(self):
        task = self.queue_data(self.fallback)
        selection = select_startup_queue()
        self.assertEqual(self.fallback, selection.root)
        self.assertEqual("existing_legacy_queue", selection.reason)
        self.assertFalse(self.program.exists())
        with ApplicationInstanceLock(selection.lock_path) as lock:
            verify_startup_queue(selection, lock)
            binding = paths.pin_legacy_queue(selection.translated)
            try:
                with mock.patch.dict(os.environ, {"VIDEO_TRANSLATOR_RUNTIME_DIR": str(self.override)}), \
                        mock.patch.object(paths, "_directory_is_writable", side_effect=AssertionError("re-probe")):
                    self.assertEqual(task.parent, paths.get_translation_checkpoints_dir())
                    self.assertEqual(task.parent.parent, paths.get_translated_texts_dir())
            finally:
                paths.release_legacy_queue(binding)
        self.assertEqual(b"old task", task.read_bytes())
        self.assertFalse(self.program.exists())
        self.assertFalse(self.override.exists())

    def test_conflict_requires_existing_explicit_choice_not_empty_override(self):
        first = self.queue_data(self.program, b"one")
        second = self.queue_data(self.fallback, b"two")
        with self.assertRaises(LegacyQueueSelectionError):
            select_startup_queue()
        with mock.patch.dict(os.environ, {"VIDEO_TRANSLATOR_RUNTIME_DIR": str(self.override)}):
            with self.assertRaises(LegacyQueueSelectionError):
                select_startup_queue()
        self.assertFalse(self.override.exists())
        with mock.patch.dict(os.environ, {"VIDEO_TRANSLATOR_RUNTIME_DIR": str(self.fallback)}):
            choice = select_startup_queue()
            self.assertEqual((self.fallback, "explicit_override"), (choice.root, choice.reason))
            with ApplicationInstanceLock(choice.lock_path) as lock:
                verify_startup_queue(choice, lock)
        self.assertEqual(b"one", first.read_bytes())
        self.assertEqual(b"two", second.read_bytes())

    def test_existing_unwritable_queue_does_not_create_new_queue(self):
        task = self.queue_data(self.fallback)
        with mock.patch.object(paths, "_directory_is_writable", return_value=False):
            with self.assertRaises(LegacyQueueSelectionError):
                select_startup_queue()
        self.assertEqual(b"old task", task.read_bytes())
        self.assertFalse(self.program.exists())

    def test_clean_fallback_and_new_alternate_state_detected_after_lock(self):
        probe = paths._directory_is_writable
        with mock.patch.object(paths, "_directory_is_writable",
                               side_effect=lambda p: False if p.is_relative_to(self.program) else probe(p)):
            choice = select_startup_queue()
        self.assertEqual((self.fallback, "fallback_queue"), (choice.root, choice.reason))
        with ApplicationInstanceLock(choice.lock_path) as lock:
            verify_startup_queue(choice, lock)
            task = self.queue_data(self.program)
            with self.assertRaises(LegacyQueueSelectionError):
                verify_startup_queue(choice, lock)
        self.assertEqual(b"old task", task.read_bytes())
        self.assertFalse((choice.lock_path.parent / "translation_tasks.json").exists())

    def test_lost_bound_directory_is_not_recreated_or_redirected(self):
        translated = self.program / "translated_texts"
        checkpoints = translated / "Контрольные точки"
        checkpoints.mkdir(parents=True)
        binding = paths.pin_legacy_queue(translated)
        try:
            checkpoints.rename(translated / "retained")
            with self.assertRaises(OSError):
                paths.get_translation_checkpoints_dir()
            self.assertFalse(checkpoints.exists())
            self.assertFalse(self.fallback.exists())
        finally:
            paths.release_legacy_queue(binding)

    def test_bootstrap_pins_before_app_and_releases_after_mainloop(self):
        from videotranslator import bootstrap
        task = self.queue_data(self.fallback)
        app = mock.Mock()
        app._worker_thread = None
        def construct(root):
            self.assertEqual(task.parent, paths.get_translation_checkpoints_dir())
            return app
        with mock.patch.object(bootstrap, "find_startup_transaction_blockers", return_value=()), \
                mock.patch.object(bootstrap.tk, "Tk"), \
                mock.patch.object(bootstrap, "App", side_effect=construct) as factory:
            bootstrap.main()
        factory.assert_called_once()
        self.assertEqual("existing_legacy_queue", app._storage_queue_selection_reason)
        self.assertEqual(task.parent / ".application.lock", app._storage_queue_lock_path)
        self.assertIsNone(paths._legacy_queue_binding)
        with ApplicationInstanceLock(app._storage_queue_lock_path):
            pass
        self.assertFalse(self.program.exists())


if __name__ == "__main__":
    unittest.main()
