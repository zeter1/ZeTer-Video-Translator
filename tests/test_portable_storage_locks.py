import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from videotranslator.core.instance_lock import ApplicationInstanceLock
from videotranslator.core.storage_locks import QueueMigrationLocks, StorageLockError, queue_lock_path


class PortableStorageLocksTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.base = Path(self.temp.name).resolve()
        self.a = self.base / 'a'
        self.b = self.base / 'b'

    def test_order_and_scaffold(self):
        with QueueMigrationLocks([self.b, self.a, self.a]) as locks:
            self.assertEqual(locks.roots, (self.a, self.b))
            self.assertEqual(locks.owned_lock_path(self.a), queue_lock_path(self.a))
            self.assertTrue(locks.is_empty_queue_scaffold(self.a))
            data = queue_lock_path(self.a).parent / 'translation_tasks.json'
            data.write_text('[]', encoding='utf-8')
            self.assertFalse(locks.is_empty_queue_scaffold(self.a))
        self.assertTrue(data.exists())
        with self.assertRaises(StorageLockError):
            locks.owned_lock_path(self.a)

    def test_active_old_process_releases_partial_acquisition(self):
        script = ('import sys; from videotranslator.core.instance_lock import ApplicationInstanceLock; '
                  'lock = ApplicationInstanceLock(sys.argv[1]); lock.acquire(); '
                  'print("ready", flush=True); sys.stdin.readline(); lock.release()')
        proc = subprocess.Popen([sys.executable, '-c', script, str(queue_lock_path(self.b))],
                                stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)
        try:
            self.assertEqual(proc.stdout.readline().strip(), 'ready')
            with self.assertRaises(StorageLockError):
                with QueueMigrationLocks([self.b, self.a]):
                    self.fail('An active old process was not excluded')
            with ApplicationInstanceLock(queue_lock_path(self.a)):
                pass
        finally:
            proc.communicate('\n', timeout=10)
        with QueueMigrationLocks([self.a, self.b]):
            pass

    def test_nested_root_rejected_before_creation(self):
        with self.assertRaises(StorageLockError):
            QueueMigrationLocks([self.a, self.a / 'nested'])
        self.assertFalse(self.a.exists())

    def test_redirected_root_rejected(self):
        self.a.mkdir()
        try:
            self.b.symlink_to(self.a, target_is_directory=True)
        except OSError as exc:
            self.skipTest(f'Symlink unavailable: {exc}')
        with self.assertRaises(StorageLockError):
            QueueMigrationLocks([self.b])
        self.assertFalse((self.a / 'translated_texts').exists())

    def test_foreign_lock_name_is_not_empty(self):
        with QueueMigrationLocks([self.a]) as locks:
            other = self.a / 'translated_texts' / '.application.lock'
            other.write_bytes(b'foreign')
            self.assertFalse(locks.is_empty_queue_scaffold(self.a))
            with self.assertRaises(StorageLockError):
                locks.owned_lock_path(self.b)

    def test_lock_path_is_not_directory(self):
        queue_lock_path(self.b).mkdir(parents=True)
        with self.assertRaises(StorageLockError):
            with QueueMigrationLocks([self.a, self.b]):
                self.fail('Invalid lock path accepted')
        with ApplicationInstanceLock(queue_lock_path(self.a)):
            pass

    def test_stale_lock_file_does_not_mean_active_process(self):
        path = queue_lock_path(self.a)
        path.parent.mkdir(parents=True)
        path.write_bytes(b'\0')
        with QueueMigrationLocks([self.a]) as locks:
            self.assertTrue(locks.is_empty_queue_scaffold(self.a))
        self.assertTrue(path.exists())

    def test_scope_is_single_use_even_after_successful_release(self):
        scope = QueueMigrationLocks([self.a])
        with scope:
            self.assertEqual(scope.owned_lock_path(self.a), queue_lock_path(self.a))
        with self.assertRaises(StorageLockError):
            with scope:
                self.fail('An expired scope was reactivated')
        with QueueMigrationLocks([self.a]):
            pass

    def test_scope_is_single_use_after_failed_acquisition(self):
        scope = QueueMigrationLocks([self.a])
        with ApplicationInstanceLock(queue_lock_path(self.a)):
            with self.assertRaises(StorageLockError):
                with scope:
                    self.fail('Active legacy owner was not excluded')
        with self.assertRaises(StorageLockError):
            with scope:
                self.fail('Failed scope was reactivated')
        with QueueMigrationLocks([self.a]):
            pass

    def test_hardlinked_lock_rejected(self):
        import os
        path = queue_lock_path(self.a)
        path.parent.mkdir(parents=True)
        path.write_bytes(b'original')
        alias = self.base / 'alias.lock'
        try:
            os.link(path, alias)
        except OSError as exc:
            self.skipTest(f'Hardlink unavailable: {exc}')
        with self.assertRaises(StorageLockError):
            with QueueMigrationLocks([self.a]):
                self.fail('Hardlinked lock accepted')
        self.assertEqual(alias.read_bytes(), b'original')

    def test_replaced_held_lock_rejected_when_filesystem_permits(self):
        with QueueMigrationLocks([self.a]) as scope:
            path = scope.owned_lock_path(self.a)
            try:
                path.unlink()
            except PermissionError as exc:
                self.skipTest(f'Filesystem prevents unlink of held lock: {exc}')
            path.write_bytes(b'replacement')
            with self.assertRaises(StorageLockError):
                scope.owned_lock_path(self.a)
            self.assertEqual(path.read_bytes(), b'replacement')
