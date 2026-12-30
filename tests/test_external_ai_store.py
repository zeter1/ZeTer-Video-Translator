import json
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import patch

from videotranslator.translation.external_contract import ContractError
from videotranslator.translation.external_store import (
    ExternalStore, ConflictError, build_manifest,
)


class StoreTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.video = self.root / "video.mp4"
        self.video.write_bytes(b"synthetic-video")
        self.db = self.root / "job.sqlite"
        self.m = build_manifest(self.video, "en", "ru", [
            (0, 1000, "One ```"), (1100, 2000, "Two"),
            (7000, 8000, "Three")], max_rows=2)
        self.store = ExternalStore(self.db)
        self.store.create(self.m, self.video)

    def raw(self, n=0, rows=None, **extra):
        batch = self.m.batches[n]
        if rows is None:
            rows = [(i, "translated " + i) for i in batch.segment_ids]
        return json.dumps(dict(schema_version=1, job_id=self.m.job_id,
            transcript_revision=self.m.transcript_revision,
            batch_id=batch.id, target_language="ru",
            segments=[dict(id=i, translation=t) for i, t in rows], **extra)).encode()

    def test_partial_restart_and_missing_export(self):
        a,b = self.m.batches[0].segment_ids
        s = self.store.merge(self.raw(rows=[(a, "\u041f\u0440\u0438\u0432\u0435\u0442")]), self.video, 0)
        self.assertEqual(s.status, "PARTIAL")
        reopened = ExternalStore(self.db)
        self.assertEqual(reopened.read(), s)
        task = reopened.export_missing(self.m.batches[0].id, self.video)
        data = json.loads(task.split("## Source data\n\n```json\n")[1].split("\n```")[0])
        self.assertEqual([x["id"] for x in data["segments"] if not x["context_only"]], [b])
        self.assertNotIn(self.m.source_fingerprint, task)
        self.assertNotIn(str(self.video), task)

    def test_idempotent_and_conflict(self):
        raw = self.raw()
        s = self.store.merge(raw, self.video, 0)
        self.assertEqual(self.store.merge(raw, self.video, s.generation), s)
        a = self.m.batches[0].segment_ids[0]
        changed = self.raw(rows=[(a, "different")])
        with self.assertRaises(ConflictError) as cm:
            self.store.merge(changed, self.video, s.generation)
        self.assertEqual(cm.exception.changes[a][1], "different")
        self.assertEqual(self.store.read(), s)
        updated = self.store.merge(changed, self.video, s.generation,
                                   accepted_conflicts=cm.exception.changes)
        self.assertEqual(dict(updated.translations)[a], "different")

    def test_complete_requires_explicit_confirmation(self):
        s = self.store.merge(self.raw(), self.video, 0)
        with self.assertRaises(ContractError):
            self.store.confirm(self.video, s.generation)
        s = self.store.merge(self.raw(1), self.video, s.generation)
        self.assertEqual(s.status, "READY_FOR_REVIEW")
        self.assertFalse(s.confirmed)
        s = self.store.confirm(self.video, s.generation)
        self.assertTrue(s.confirmed)
        self.assertEqual(s.status, "CONFIRMED")
        rolled = self.store.rollback(1, self.video, s.generation)
        self.assertEqual(rolled.status, "PARTIAL")
        self.assertFalse(rolled.confirmed)
        self.assertEqual(rolled.generation, s.generation + 1)

    def test_source_mismatch(self):
        self.video.write_bytes(b"changed")
        with self.assertRaises(ContractError):
            self.store.merge(self.raw(), self.video, 0)
        self.assertEqual(self.store.read().generation, 0)

    def test_wrong_job(self):
        data = json.loads(self.raw())
        data["job_id"] = "foreign"
        with self.assertRaises(ContractError):
            self.store.merge(json.dumps(data).encode(), self.video, 0)
        self.assertEqual(self.store.read().generation, 0)

    def test_parallel_stale_generation(self):
        def worker(n):
            try:
                self.store.merge(self.raw(n), self.video, 0)
                return "ok"
            except ConflictError:
                return "stale"
        with ThreadPoolExecutor(max_workers=2) as pool:
            self.assertCountEqual(list(pool.map(worker, [0,1])), ["ok", "stale"])
        self.assertEqual(self.store.read().generation, 1)

    def test_interrupted_transaction(self):
        original = self.store._append
        def fail(conn, snapshot):
            original(conn, snapshot)
            raise OSError("injected interruption")
        with patch.object(self.store, "_append", side_effect=fail):
            with self.assertRaises(OSError):
                self.store.merge(self.raw(), self.video, 0)
        self.assertEqual(ExternalStore(self.db).read().generation, 0)

    def test_create_does_not_replace(self):
        with self.assertRaises(ContractError):
            self.store.create(self.m, self.video)
        self.assertEqual(self.store.read().generation, 0)

    def test_process_exit_during_transaction(self):
        import subprocess
        import sys
        program = """
import os, sys
from pathlib import Path
from videotranslator.translation.external_store import ExternalStore
store = ExternalStore(sys.argv[1])
original = store._append
def crash(conn, snapshot):
    original(conn, snapshot)
    os._exit(73)
store._append = crash
store.merge(bytes.fromhex(sys.argv[3]), Path(sys.argv[2]), 0)
"""
        result = subprocess.run([sys.executable, "-c", program, str(self.db),
                                 str(self.video), self.raw().hex()],
                                capture_output=True, timeout=20)
        self.assertEqual(result.returncode, 73, result.stderr)
        self.assertEqual(ExternalStore(self.db).read().generation, 0)
        self.assertEqual(self.store.merge(self.raw(), self.video, 0).generation, 1)

    def test_same_size_and_mtime_changed_content(self):
        import os
        before = self.video.stat()
        self.video.write_bytes(b"X" * before.st_size)
        os.utime(self.video, ns=(before.st_atime_ns, before.st_mtime_ns))
        with self.assertRaises(ContractError):
            self.store.merge(self.raw(), self.video, 0)
        self.assertEqual(self.store.read().generation, 0)

    def test_manifest_batch_limits(self):
        self.assertEqual([len(x.segment_ids) for x in self.m.batches], [2,1])
        self.assertEqual(len({x.id for x in self.m.segments}), 3)
        with self.assertRaises(ContractError):
            build_manifest(self.video, "en", "ru", [(0,1000,"x"*101)], max_chars=100)

    def test_confirmation_invalidated_by_edit(self):
        s = self.store.merge(self.raw(), self.video, 0)
        s = self.store.merge(self.raw(1), self.video, s.generation)
        s = self.store.confirm(self.video, s.generation)
        a = self.m.batches[0].segment_ids[0]
        raw = self.raw(rows=[(a, "new")])
        with self.assertRaises(ConflictError) as cm:
            self.store.merge(raw, self.video, s.generation)
        s = self.store.merge(raw, self.video, s.generation,
                             accepted_conflicts=cm.exception.changes)
        self.assertFalse(s.confirmed)
        self.assertEqual(s.status, "READY_FOR_REVIEW")


if __name__ == "__main__":
    unittest.main()
