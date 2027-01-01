import tempfile
import unittest
from pathlib import Path

from videotranslator.core.storage_locks import QueueMigrationLocks, StorageLockError, queue_lock_path
from videotranslator.core.storage_migration import discover_legacy_storage


class LockedDiscoveryTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.base = Path(temp.name).resolve()
        self.old = self.base / 'old'
        self.new = self.base / 'new'
        self.fallback = self.base / 'fallback'
        self.home = self.base / 'home'

    def discover(self, **kwargs):
        return discover_legacy_storage(destination=self.new, program_dir=self.old,
                                       fallback_dir=self.fallback, home_dir=self.home, **kwargs)

    def test_only_owned_lock_scaffolds_are_empty(self):
        with QueueMigrationLocks([self.old, self.new, self.fallback]) as locks:
            self.assertEqual((), self.discover(queue_locks=locks))
            self.assertEqual(2, len(self.discover()))
            task = queue_lock_path(self.old).parent / 'translation_tasks.json'
            task.write_text('[]', encoding='utf-8')
            entries = self.discover(queue_locks=locks)
            self.assertEqual(1, len(entries))
            self.assertEqual('present', entries[0].source_state)
            self.assertEqual('empty', entries[0].destination_state)
            self.assertEqual('[]', task.read_text(encoding='utf-8'))

    def test_all_known_roots_must_be_owned(self):
        with QueueMigrationLocks([self.old, self.new]) as locks:
            with self.assertRaises(StorageLockError):
                self.discover(queue_locks=locks)
        self.assertFalse(self.fallback.exists())

    def test_unheld_override_and_expired_scope_are_rejected(self):
        with QueueMigrationLocks([self.old, self.new, self.fallback]) as locks:
            with self.assertRaises(StorageLockError):
                self.discover(queue_locks=locks, runtime_override=self.base / 'other')
        with self.assertRaises(StorageLockError):
            self.discover(queue_locks=locks)

    def test_additional_destination_data_is_not_ignored(self):
        with QueueMigrationLocks([self.old, self.new, self.fallback]) as locks:
            (queue_lock_path(self.old).parent / 'translation_tasks.json').write_text('[]', encoding='utf-8')
            (queue_lock_path(self.new).parent / 'foreign.json').write_text('keep', encoding='utf-8')
            entries = self.discover(queue_locks=locks)
            self.assertEqual(1, len(entries))
            self.assertEqual('present', entries[0].destination_state)
