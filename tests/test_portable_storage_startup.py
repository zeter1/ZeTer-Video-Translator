"""Fail-closed pre-App startup barrier, using only synthetic temporary data."""
from pathlib import Path
import tempfile
import unittest
from unittest import mock

from videotranslator.core.storage_startup import find_startup_transaction_blockers, StorageStartupBlocker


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

if __name__ == "__main__":
    unittest.main()
