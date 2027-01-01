import hashlib
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from videotranslator.core.storage_staging import stage_directory, stage_sqlite_database, StagingError


class StorageStagingTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.source = self.root / "старые данные"
        self.source.mkdir()
        self.staging = self.root / "staging"
        self.staging.mkdir()

    def test_verified_copy_and_empty_directory(self):
        data = b"abc" * 400000
        (self.source / "file.wav").write_bytes(data)
        (self.source / "empty").mkdir()
        snapshot = stage_directory(self.source, self.staging, reserve_bytes=0)
        self.assertEqual(data, (snapshot.directory / "file.wav").read_bytes())
        self.assertTrue((snapshot.directory / "empty").is_dir())
        self.assertEqual(hashlib.sha256(data).hexdigest(), snapshot.files[0].sha256)
        self.assertEqual(len(data), snapshot.files[0].size)
        self.assertEqual(data, (self.source / "file.wav").read_bytes())

    def test_nested_target_rejected(self):
        with self.assertRaises(StagingError):
            stage_directory(self.source, self.source, reserve_bytes=0)
        self.assertEqual([], list(self.source.iterdir()))

    def test_sqlite_and_sidecar_rejected_without_copy(self):
        for name, data in (("external.data", b"SQLite format 3\x00"), ("job-wal", b"wal")):
            with self.subTest(name=name):
                path = self.source / name
                path.write_bytes(data)
                with self.assertRaises(StagingError):
                    stage_directory(self.source, self.staging, reserve_bytes=0)
                self.assertEqual([], list(self.staging.iterdir()))
                self.assertEqual(data, path.read_bytes())
                path.unlink()

    def test_nested_alias_rejected(self):
        outside = self.root / "outside"
        outside.mkdir()
        try:
            (self.source / "alias").symlink_to(outside, target_is_directory=True)
        except OSError as exc:
            self.skipTest(str(exc))
        with self.assertRaises(StagingError):
            stage_directory(self.source, self.staging, reserve_bytes=0)
        self.assertEqual([], list(self.staging.iterdir()))

    def test_low_space_preserves_existing_staging_and_source(self):
        (self.source / "file").write_bytes(b"abc")
        existing = self.staging / "other"
        existing.write_bytes(b"keep")
        with patch("videotranslator.core.storage_staging.shutil.disk_usage") as usage:
            usage.return_value.free = 2
            with self.assertRaises(StagingError):
                stage_directory(self.source, self.staging, reserve_bytes=0)
        self.assertEqual([existing], list(self.staging.iterdir()))
        self.assertEqual(b"abc", (self.source / "file").read_bytes())

    def test_failed_copy_removes_only_owned_stage(self):
        (self.source / "file").write_bytes(b"abc")
        existing = self.staging / "other"
        existing.write_bytes(b"keep")
        with patch("videotranslator.core.storage_staging._copy_verified", side_effect=OSError("injected")):
            with self.assertRaises(OSError):
                stage_directory(self.source, self.staging, reserve_bytes=0)
        self.assertEqual([existing], list(self.staging.iterdir()))
        self.assertEqual(b"abc", (self.source / "file").read_bytes())


    def test_sqlite_backup_retains_committed_wal_rows(self):
        db = self.source / "задачи.sqlite3"
        # A committed WAL left by an abruptly exited writer is a quiescent
        # source. An open SQLite writer in this process is not: on Windows
        # last-write metadata may differ between its open handle and the path.
        script = """
import os
import sqlite3
import sys
connection = sqlite3.connect(sys.argv[1])
connection.execute("PRAGMA journal_mode=WAL")
connection.execute("PRAGMA wal_autocheckpoint=0")
connection.execute("CREATE TABLE tasks (id INTEGER PRIMARY KEY, status TEXT)")
connection.execute("INSERT INTO tasks VALUES (7, 'interrupted')")
connection.execute("PRAGMA user_version=48")
connection.commit()
os._exit(0)
"""
        subprocess.run([sys.executable, "-c", script, str(db)], check=True, timeout=30)
        wal = Path(str(db) + "-wal")
        self.assertGreater(wal.stat().st_size, 32)
        original = (db.read_bytes(), wal.read_bytes())
        result = stage_sqlite_database(db, self.staging, reserve_bytes=0)
        self.assertEqual(original, (db.read_bytes(), wal.read_bytes()))
        copy = result.directory / db.name
        with sqlite3.connect(copy) as restored:
            self.assertEqual([(7, "interrupted")], restored.execute("SELECT * FROM tasks").fetchall())
            self.assertEqual((48,), restored.execute("PRAGMA user_version").fetchone())
            self.assertEqual(("ok",), restored.execute("PRAGMA quick_check").fetchone())
        restored.close()
        self.assertEqual(hashlib.sha256(copy.read_bytes()).hexdigest(), result.files[0].sha256)
        self.assertEqual([copy], list(result.directory.iterdir()))

    def test_windows_path_and_handle_ctime_are_separate(self):
        from videotranslator.core.storage_staging import _require_open_signature, _require_signature
        # Same identity, size, mtime and birthtime; Windows APIs can expose
        # different ctime semantics (CPython issue #157671).
        path_signature = (1, 2, 0o100644, 10, 100, 90, 90)
        handle_signature = (1, 2, 0o100644, 10, 100, 110, 90)
        _require_open_signature(handle_signature, path_signature, windows=True)
        for index in (0, 1, 2, 3, 4, 6):
            with self.subTest(field=index):
                changed = list(handle_signature)
                changed[index] += 1
                with self.assertRaises(StagingError):
                    _require_open_signature(tuple(changed), path_signature, windows=True)
        with self.assertRaises(StagingError):
            _require_open_signature(handle_signature, path_signature, windows=False)
        # Within each observation API ctime must still be stable.
        with self.assertRaisesRegex(StagingError, "ctime_ns"):
            _require_signature(handle_signature, path_signature, "Same API change")
        with self.assertRaises(StagingError):
            _require_open_signature((1, 0, *handle_signature[2:]),
                                    (1, 0, *path_signature[2:]), windows=True)

    def test_queue_stage_excludes_only_held_exact_lock(self):
        from videotranslator.core.storage_locks import QueueMigrationLocks
        root = self.root / "runtime"
        queue = root / "translated_texts"
        with QueueMigrationLocks([root]) as scope:
            lock = scope.owned_lock_path(root)
            payload = lock.parent / "translation_tasks.json"
            payload.write_bytes(b'{"tasks":[]}')
            with self.assertRaises(StagingError):
                stage_directory(queue, self.staging, reserve_bytes=0)
            result = stage_directory(queue, self.staging, reserve_bytes=0, queue_locks=scope)
            self.assertEqual(payload.read_bytes(),
                             (result.directory / payload.relative_to(queue)).read_bytes())
            self.assertFalse((result.directory / lock.relative_to(queue)).exists())
            self.assertEqual(lock, scope.owned_lock_path(root))
            foreign = queue / ".application.lock"
            foreign.write_bytes(b"foreign")
            with self.assertRaises(StagingError):
                stage_directory(queue, self.staging, reserve_bytes=0, queue_locks=scope)
            foreign.unlink()
        with self.assertRaises(StagingError):
            stage_directory(queue, self.staging, reserve_bytes=0, queue_locks=scope)
        self.assertTrue(lock.exists())

    def test_queue_stage_rejects_nonqueue_source_and_unheld_root(self):
        from videotranslator.core.storage_locks import QueueMigrationLocks
        with QueueMigrationLocks([self.root / "runtime"]) as scope:
            with self.assertRaises(StagingError):
                stage_directory(self.source, self.staging, reserve_bytes=0, queue_locks=scope)
            other = self.root / "other" / "translated_texts"
            other.mkdir(parents=True)
            with self.assertRaises(StagingError):
                stage_directory(other, self.staging, reserve_bytes=0, queue_locks=scope)
        self.assertEqual([], list(self.staging.iterdir()))

    def test_mutated_source_after_copy_is_rejected(self):
        from videotranslator.core import storage_staging
        path = self.source / "file"
        path.write_bytes(b"abc")
        original = storage_staging._copy_verified
        def mutate(*args, **kwargs):
            result = original(*args, **kwargs)
            path.write_bytes(b"changed")
            return result
        with patch.object(storage_staging, "_copy_verified", side_effect=mutate):
            with self.assertRaises(StagingError):
                stage_directory(self.source, self.staging, reserve_bytes=0)
        self.assertEqual([], list(self.staging.iterdir()))
        self.assertEqual(b"changed", path.read_bytes())

    def test_stage_rejects_actual_corruption_after_flush(self):
        import os
        from videotranslator.core import storage_staging
        path = self.source / "file"
        path.write_bytes(b"abc")
        sync = os.fsync
        def corrupt(fd):
            sync(fd)
            os.lseek(fd, 0, os.SEEK_SET)
            os.write(fd, b"xyz")
            sync(fd)
        with patch.object(storage_staging.os, "fsync", side_effect=corrupt):
            with self.assertRaisesRegex(StagingError, "integrity mismatch"):
                stage_directory(self.source, self.staging, reserve_bytes=0)
        self.assertEqual([], list(self.staging.iterdir()))
        self.assertEqual(b"abc", path.read_bytes())

    def test_cleanup_failure_keeps_original_error(self):
        from videotranslator.core import storage_staging
        (self.source / "file").write_bytes(b"abc")
        with patch.object(storage_staging, "_copy_verified", side_effect=StagingError("copy failed")):
            with patch.object(storage_staging.shutil, "rmtree", side_effect=PermissionError("cleanup failed")):
                with self.assertRaisesRegex(StagingError, "copy failed") as raised:
                    stage_directory(self.source, self.staging, reserve_bytes=0)
        self.assertTrue(any("Private stage cleanup failed" in note
                            for note in raised.exception.__notes__))
        self.assertEqual(b"abc", (self.source / "file").read_bytes())

    def test_queue_stage_rejects_scope_lost_during_copy(self):
        from videotranslator.core import storage_staging
        from videotranslator.core.storage_locks import QueueMigrationLocks
        root = self.root / "runtime"
        queue = root / "translated_texts"
        with QueueMigrationLocks([root]) as scope:
            lock = scope.owned_lock_path(root)
            payload = lock.parent / "translation_tasks.json"
            payload.write_bytes(b"original")
            original = storage_staging._copy_verified
            def expire(*args, **kwargs):
                result = original(*args, **kwargs)
                scope.__exit__(None, None, None)
                return result
            with patch.object(storage_staging, "_copy_verified", side_effect=expire):
                with self.assertRaises(StagingError):
                    stage_directory(queue, self.staging, reserve_bytes=0, queue_locks=scope)
            self.assertEqual([], list(self.staging.iterdir()))
            self.assertEqual(b"original", payload.read_bytes())
            self.assertTrue(lock.exists())

    def test_invalid_sqlite_does_not_leave_stage(self):
        db = self.source / "broken.db"
        original = b"not a database"
        db.write_bytes(original)
        with self.assertRaises((sqlite3.DatabaseError, StagingError)):
            stage_sqlite_database(db, self.staging, reserve_bytes=0)
        self.assertEqual(original, db.read_bytes())
        self.assertEqual([], list(self.staging.iterdir()))

    def test_sqlite_rollback_journal_requires_review(self):
        db = self.source / "job.db"
        db.write_bytes(b"data")
        journal = Path(str(db) + "-journal")
        journal.write_bytes(b"journal")
        with self.assertRaises(StagingError):
            stage_sqlite_database(db, self.staging, reserve_bytes=0)
        self.assertEqual(b"journal", journal.read_bytes())
        self.assertEqual([], list(self.staging.iterdir()))



    def test_stage_single_settings_file_verified(self):
        from videotranslator.core.storage_staging import stage_file
        payload = self.source / "настройки.json"
        payload.write_bytes(b'{"voice":"local"}')
        result = stage_file(payload, self.staging, reserve_bytes=0)
        self.assertEqual(payload.read_bytes(), (result.directory / payload.name).read_bytes())
        self.assertEqual(result.files[0].sha256, hashlib.sha256(payload.read_bytes()).hexdigest())
        self.assertEqual(result.files[0].relative_path, payload.name)
        self.assertEqual(result.files[0].size, payload.stat().st_size)

    def test_stage_file_rejects_special_names_and_sqlite_header(self):
        from videotranslator.core.storage_staging import stage_file
        for name, data in ((".application.lock", b"lock"), ("jobs.db", b"db"),
                           ("jobs-wal", b"wal"), ("settings.json", b"SQLite format 3\x00")):
            with self.subTest(name=name):
                path = self.source / name
                path.write_bytes(data)
                with self.assertRaises(StagingError):
                    stage_file(path, self.staging, reserve_bytes=0)
                self.assertEqual(path.read_bytes(), data)
                self.assertEqual([], list(self.staging.iterdir()))

    def test_stage_file_rejects_mutation_and_low_space(self):
        from videotranslator.core import storage_staging
        path = self.source / "settings.json"
        path.write_bytes(b"old")
        with patch.object(storage_staging.shutil, "disk_usage") as usage:
            usage.return_value.free = 2
            with self.assertRaises(StagingError):
                storage_staging.stage_file(path, self.staging, reserve_bytes=0)
        original = storage_staging._copy_verified
        def mutate(*args, **kwargs):
            result = original(*args, **kwargs)
            path.write_bytes(b"new content")
            return result
        with patch.object(storage_staging, "_copy_verified", side_effect=mutate):
            with self.assertRaises(StagingError):
                storage_staging.stage_file(path, self.staging, reserve_bytes=0)
        self.assertEqual([], list(self.staging.iterdir()))
        self.assertEqual(b"new content", path.read_bytes())

    def test_stage_file_rejects_directory_and_overlapping_parent(self):
        from videotranslator.core.storage_staging import stage_file
        path = self.source / "settings.json"
        path.write_bytes(b"settings")
        with self.assertRaises(StagingError):
            stage_file(self.source, self.staging, reserve_bytes=0)
        with self.assertRaises(StagingError):
            stage_file(path, self.source, reserve_bytes=0)
        self.assertEqual([path], list(self.source.iterdir()))



    def test_mixed_directory_retains_wal_and_ordinary_files(self):
        from videotranslator.core.storage_staging import stage_mixed_directory
        nested = self.source / "данные"
        nested.mkdir()
        (nested / "empty").mkdir()
        (nested / "settings.json").write_bytes(b'{"voice":"local"}')
        db = nested / "jobs.db"
        script = """
import os, sqlite3, sys
c = sqlite3.connect(sys.argv[1])
c.execute("PRAGMA journal_mode=WAL")
c.execute("PRAGMA wal_autocheckpoint=0")
c.execute("CREATE TABLE jobs (id INTEGER)")
c.execute("INSERT INTO jobs VALUES (48)")
c.commit()
os._exit(0)
"""
        subprocess.run([sys.executable, "-c", script, str(db)], check=True, timeout=30)
        wal = Path(str(db) + "-wal")
        before = (db.read_bytes(), wal.read_bytes())
        relative = db.relative_to(self.source)
        result = stage_mixed_directory(self.source, self.staging,
                                       databases=[relative], reserve_bytes=0)
        self.assertEqual(before, (db.read_bytes(), wal.read_bytes()))
        copied = result.directory / relative
        connection = sqlite3.connect(copied)
        try:
            self.assertEqual([(48,)], connection.execute("SELECT id FROM jobs").fetchall())
        finally:
            connection.close()
        self.assertFalse(Path(str(copied) + "-wal").exists())
        self.assertFalse(Path(str(copied) + "-shm").exists())
        self.assertTrue((result.directory / "данные" / "empty").is_dir())
        self.assertEqual(b'{"voice":"local"}',
                         (result.directory / "данные" / "settings.json").read_bytes())
        self.assertEqual({relative.as_posix(), "данные/settings.json"},
                         {entry.relative_path for entry in result.files})
        for entry in result.files:
            payload = (result.directory / entry.relative_path).read_bytes()
            self.assertEqual(entry.sha256, hashlib.sha256(payload).hexdigest())
            self.assertEqual(entry.size, len(payload))

    def test_mixed_directory_rejects_unknown_sidecar_and_invalid_paths(self):
        from videotranslator.core.storage_staging import stage_mixed_directory
        db = self.source / "jobs.db"
        connection = sqlite3.connect(db)
        connection.execute("CREATE TABLE jobs (id INTEGER)")
        connection.close()
        foreign = self.source / "other-wal"
        foreign.write_bytes(b"foreign")
        for paths in ([Path("jobs.db")], [Path("../jobs.db")], [db], [Path("missing.db")]):
            with self.subTest(paths=paths), self.assertRaises(StagingError):
                stage_mixed_directory(self.source, self.staging,
                                      databases=paths, reserve_bytes=0)
            self.assertEqual([], list(self.staging.iterdir()))
        self.assertEqual(b"foreign", foreign.read_bytes())
        foreign.unlink()
        for paths in ([], [Path("missing.db")], [Path("jobs.db"), Path("jobs.db")]):
            with self.subTest(paths=paths), self.assertRaises(StagingError):
                stage_mixed_directory(self.source, self.staging,
                                      databases=paths, reserve_bytes=0)
        self.assertEqual([], list(self.staging.iterdir()))

    def test_mixed_directory_checks_total_space_and_source_mutation(self):
        from videotranslator.core import storage_staging
        db = self.source / "jobs.db"
        connection = sqlite3.connect(db)
        connection.execute("CREATE TABLE jobs (id INTEGER)")
        connection.close()
        ordinary = self.source / "settings.json"
        ordinary.write_bytes(b"old")
        before = db.read_bytes()
        with patch.object(storage_staging.shutil, "disk_usage") as usage:
            usage.return_value.free = 2 * len(before) + 2
            with self.assertRaises(StagingError):
                storage_staging.stage_mixed_directory(self.source, self.staging,
                                                      databases=["jobs.db"], reserve_bytes=0)
        original = storage_staging.stage_sqlite_database
        def mutate(*args, **kwargs):
            result = original(*args, **kwargs)
            ordinary.write_bytes(b"modified")
            return result
        with patch.object(storage_staging, "stage_sqlite_database", side_effect=mutate):
            with self.assertRaises(StagingError):
                storage_staging.stage_mixed_directory(self.source, self.staging,
                                                      databases=["jobs.db"], reserve_bytes=0)
        self.assertEqual(before, db.read_bytes())
        self.assertEqual([], list(self.staging.iterdir()))

    def test_mixed_queue_rejects_expired_scope_during_database_backup(self):
        from videotranslator.core import storage_staging
        from videotranslator.core.storage_locks import QueueMigrationLocks
        root = self.root / "runtime"
        queue = root / "translated_texts"
        with QueueMigrationLocks([root]) as scope:
            lock = scope.owned_lock_path(root)
            db = queue / "jobs.db"
            connection = sqlite3.connect(db)
            connection.execute("CREATE TABLE jobs (id INTEGER)")
            connection.close()
            before = db.read_bytes()
            original = storage_staging.stage_sqlite_database
            def expire(*args, **kwargs):
                result = original(*args, **kwargs)
                scope.__exit__(None, None, None)
                return result
            with patch.object(storage_staging, "stage_sqlite_database", side_effect=expire):
                with self.assertRaises(StagingError):
                    storage_staging.stage_mixed_directory(queue, self.staging,
                        databases=["jobs.db"], reserve_bytes=0, queue_locks=scope)
            self.assertEqual(before, db.read_bytes())
            self.assertEqual([], list(self.staging.iterdir()))
            self.assertTrue(lock.exists())



    def test_mixed_directory_rejects_unlisted_magic_and_rollback(self):
        from videotranslator.core.storage_staging import stage_mixed_directory
        db = self.source / "jobs.db"
        connection = sqlite3.connect(db)
        connection.execute("CREATE TABLE jobs (id INTEGER)")
        connection.close()
        for name, data in (("other.data", b"SQLite format 3\x00"),
                           ("jobs.db-journal", b"rollback")):
            path = self.source / name
            path.write_bytes(data)
            with self.subTest(name=name), self.assertRaises(StagingError):
                stage_mixed_directory(self.source, self.staging,
                                      databases=["jobs.db"], reserve_bytes=0)
            self.assertEqual(data, path.read_bytes())
            self.assertEqual([], list(self.staging.iterdir()))
            path.unlink()

    def test_mixed_queue_rejects_lock_hardlink_during_backup(self):
        import os
        from videotranslator.core import storage_staging
        from videotranslator.core.storage_locks import QueueMigrationLocks
        root = self.root / "runtime"
        queue = root / "translated_texts"
        alias = self.root / "lock-alias"
        with QueueMigrationLocks([root]) as scope:
            lock = scope.owned_lock_path(root)
            db = queue / "jobs.db"
            connection = sqlite3.connect(db)
            connection.execute("CREATE TABLE jobs (id INTEGER)")
            connection.close()
            # Some Windows/filesystem configurations disallow linking held files.
            try:
                os.link(lock, alias)
            except OSError as exc:
                self.skipTest(str(exc))
            alias.unlink()
            original = storage_staging.stage_sqlite_database
            def alias_lock(*args, **kwargs):
                result = original(*args, **kwargs)
                os.link(lock, alias)
                return result
            with patch.object(storage_staging, "stage_sqlite_database", side_effect=alias_lock):
                with self.assertRaises(StagingError):
                    storage_staging.stage_mixed_directory(queue, self.staging,
                        databases=["jobs.db"], reserve_bytes=0, queue_locks=scope)
            self.assertEqual([], list(self.staging.iterdir()))
            self.assertTrue(lock.exists())
            self.assertTrue(alias.exists())
            alias.unlink()
            self.assertEqual(lock, scope.owned_lock_path(root))

    def test_mixed_directory_rechecks_earlier_staged_file(self):
        from videotranslator.core import storage_staging
        db = self.source / "z-jobs.db"
        connection = sqlite3.connect(db)
        connection.execute("CREATE TABLE jobs (id INTEGER)")
        connection.close()
        ordinary = self.source / "a-settings.json"
        ordinary.write_bytes(b"old")
        original = storage_staging.stage_sqlite_database
        def corrupt(source, staging_parent, **kwargs):
            result = original(source, staging_parent, **kwargs)
            (staging_parent / ordinary.name).write_bytes(b"bad")
            return result
        with patch.object(storage_staging, "stage_sqlite_database", side_effect=corrupt):
            with self.assertRaisesRegex(StagingError, "Mixed stage integrity mismatch"):
                storage_staging.stage_mixed_directory(self.source, self.staging,
                                                      databases=[db.name], reserve_bytes=0)
        self.assertEqual(b"old", ordinary.read_bytes())
        self.assertEqual([], list(self.staging.iterdir()))


if __name__ == "__main__":
    unittest.main()
