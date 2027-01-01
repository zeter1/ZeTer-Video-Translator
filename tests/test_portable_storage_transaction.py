import json
from pathlib import Path
import tempfile
import unittest
from unittest import mock

from videotranslator.core.storage_migration import discover_legacy_storage
from videotranslator.core.storage_transaction import (
    inspect_transaction, prepare_migration, revalidate_prepared_migration,
)
from videotranslator.core.storage_staging import StagingError


class StorageTransactionTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.base = Path(temp.name).resolve()
        self.old = self.base / "old"
        self.dest = self.base / "new"
        self.backups = self.dest / "backups"
        self.backups.mkdir(parents=True)
        self.source = self.old / "work" / "тест.wav"
        self.source.parent.mkdir(parents=True)
        self.source.write_bytes(b"synthetic data")
        (self.source.parent / "empty").mkdir()

    def entries(self):
        return discover_legacy_storage(destination=self.dest, program_dir=self.old,
                                       fallback_dir=self.base / "fallback", home_dir=self.base / "home")

    def options(self):
        # Synthetic, isolated owner/schema contracts; not production proof.
        return dict(destination=self.dest, staging_parent=self.backups,
                    owner_guard=lambda entry: True,
                    schema_validator=lambda item, stage: True)

    def prepare(self, **kw):
        options = self.options()
        options.update(kw)
        return prepare_migration(self.entries(), reserve_bytes=0, **options)

    def test_prepare_and_restart_reuse_never_publish(self):
        prepared = self.prepare()
        result = inspect_transaction(prepared.directory, staging_parent=self.backups)
        self.assertEqual("prepared", result.state)
        self.assertEqual(1, result.staged_categories)
        self.assertFalse(result.may_activate)
        reused = revalidate_prepared_migration(prepared.directory, self.entries(), **self.options())
        self.assertEqual(prepared.directory, reused.directory)
        self.assertEqual(b"synthetic data", self.source.read_bytes())
        self.assertFalse((self.dest / "work").exists())
        self.assertEqual([prepared.directory], list(self.backups.iterdir()))

    def test_missing_writer_proof_blocks_before_copy(self):
        with self.assertRaises(StagingError):
            self.prepare(owner_guard=lambda entry: False)
        self.assertEqual([], list(self.backups.iterdir()))
        self.assertEqual(b"synthetic data", self.source.read_bytes())

    def test_failed_schema_records_blocked_and_preserves_source(self):
        with self.assertRaises(StagingError):
            self.prepare(schema_validator=lambda item, stage: False)
        root, = self.backups.iterdir()
        self.assertEqual("blocked", inspect_transaction(root, staging_parent=self.backups).state)
        self.assertFalse((self.dest / "work").exists())
        self.assertEqual(b"synthetic data", self.source.read_bytes())

    def test_interruption_after_stage_does_not_authorize_publication(self):
        from videotranslator.core import storage_transaction
        with mock.patch.object(storage_transaction, "_validate_copy", side_effect=KeyboardInterrupt):
            with self.assertRaises(KeyboardInterrupt):
                self.prepare()
        root, = self.backups.iterdir()
        self.assertEqual("blocked", inspect_transaction(root, staging_parent=self.backups).state)
        self.assertFalse((self.dest / "work").exists())

    def test_missing_or_preparing_journal_is_not_ready(self):
        root = self.backups / ".vt-transaction-interrupted"
        root.mkdir()
        self.assertEqual("invalid", inspect_transaction(root, staging_parent=self.backups).state)
        (root / "manifest.json").write_text(json.dumps({
            "version": 1, "id": root.name, "state": "preparing", "planned": [], "stages": [],
        }), encoding="utf-8")
        self.assertEqual("preparing", inspect_transaction(root, staging_parent=self.backups).state)
        self.assertFalse(inspect_transaction(root, staging_parent=self.backups).may_activate)

    def test_corrupted_stage_and_forged_path_block_restart(self):
        prepared = self.prepare()
        journal = prepared.directory / "manifest.json"
        data = json.loads(journal.read_text(encoding="utf-8"))
        stage = prepared.directory / data["stages"][0]["directory"]
        staged = stage / self.source.name
        staged.write_bytes(b"corruption")
        self.assertEqual("invalid", inspect_transaction(prepared.directory, staging_parent=self.backups).state)
        staged.write_bytes(self.source.read_bytes())
        data["stages"][0]["directory"] = "../outside"
        journal.write_text(json.dumps(data), encoding="utf-8")
        self.assertEqual("invalid", inspect_transaction(prepared.directory, staging_parent=self.backups).state)
        self.assertEqual(b"synthetic data", self.source.read_bytes())

    def test_restart_requires_fresh_source_and_owner_proof(self):
        prepared = self.prepare()
        options = self.options()
        options["owner_guard"] = lambda entry: False
        with self.assertRaises(StagingError):
            revalidate_prepared_migration(prepared.directory, self.entries(), **options)
        self.source.write_bytes(b"new source")
        with self.assertRaises(StagingError):
            revalidate_prepared_migration(prepared.directory, self.entries(), **self.options())
        self.assertEqual("prepared", inspect_transaction(prepared.directory, staging_parent=self.backups).state)
        self.assertFalse((self.dest / "work").exists())

    def test_conflict_after_discovery_blocks_transaction(self):
        entries = self.entries()
        target = self.dest / "work" / "existing"
        target.parent.mkdir()
        target.write_bytes(b"new data")
        with self.assertRaises(StagingError):
            prepare_migration(entries, reserve_bytes=0, **self.options())
        self.assertEqual(b"new data", target.read_bytes())
        self.assertEqual([], list(self.backups.iterdir()))


if __name__ == "__main__":
    unittest.main()
