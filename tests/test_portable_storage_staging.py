import hashlib
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from videotranslator.core.storage_staging import stage_directory, StagingError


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


if __name__ == "__main__":
    unittest.main()
