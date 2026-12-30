import json
import tempfile
import unittest
from pathlib import Path
from videotranslator.translation.external_contract import ContractError, export_task
from videotranslator.translation.external_store import ExternalStore, build_manifest

class RevisionTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        root = Path(temp.name)
        self.video = root / "video"
        self.video.write_bytes(b"test")
        self.m = build_manifest(self.video, "en", "ru", [(0,1000,"One"), (1100,2000,"Two")])
        self.store = ExternalStore(root / "db")
        self.store.create(self.m, self.video)

    def raw(self, m):
        return json.dumps(dict(schema_version=1, job_id=m.job_id,
            transcript_revision=m.transcript_revision, batch_id=m.batches[0].id,
            target_language=m.target_language,
            segments=[dict(id=s.id, translation="translated "+s.source) for s in m.segments])).encode()

    def test_revision_and_rollback(self):
        a,b = self.m.segments
        s = self.store.merge(self.raw(self.m), self.video, 0)
        s = self.store.confirm(self.video, s.generation)
        edited = self.store.revise({a.id: "Corrected"}, self.video, s.generation)
        self.assertNotEqual(edited.manifest.transcript_revision, self.m.transcript_revision)
        self.assertEqual(edited.manifest.job_id, self.m.job_id)
        self.assertEqual(edited.manifest.segments[0].id, a.id)
        self.assertEqual(edited.manifest.segments[0].start_ms, a.start_ms)
        self.assertEqual(dict(edited.translations), {b.id: "translated Two"})
        self.assertFalse(edited.confirmed)
        with self.assertRaises(ContractError):
            self.store.merge(self.raw(self.m), self.video, edited.generation)
        rolled = self.store.rollback(s.generation, self.video, edited.generation)
        self.assertEqual(rolled.manifest.segments, self.m.segments)
        self.assertEqual(rolled.translations, s.translations)
        self.assertFalse(rolled.confirmed)
        self.assertNotIn(rolled.manifest.transcript_revision,
            (self.m.transcript_revision, edited.manifest.transcript_revision))
        with self.assertRaises(ContractError):
            self.store.merge(self.raw(self.m), self.video, rolled.generation)

    def test_invalid_edit_is_atomic(self):
        for edits in ({}, {"foreign":"x"}, {self.m.segments[0].id:" "}, []):
            with self.assertRaises(ContractError):
                self.store.revise(edits, self.video, 0)
        self.assertEqual(self.store.read().generation, 0)

    def test_structured_missing_export(self):
        a,b = self.m.segments
        task = export_task(self.m, self.m.batches[0].id, active_ids=[b.id])
        data = json.loads(task.split("## Source data\n\n```json\n")[1].split("\n```")[0])
        self.assertEqual([(r["id"], r["context_only"]) for r in data["segments"]],
            [(a.id, True), (b.id, False)])
        for ids in ([], [b.id,b.id], ["foreign"], "bad"):
            with self.assertRaises(ContractError):
                export_task(self.m, self.m.batches[0].id, active_ids=ids)
    def test_export_budget(self):
        from unittest.mock import patch
        with patch("videotranslator.translation.external_contract.MAX_TASK_BYTES", 100):
            with self.assertRaises(ContractError):
                export_task(self.m, self.m.batches[0].id)

    def test_history_budget_is_atomic(self):
        from unittest.mock import patch
        with patch("videotranslator.translation.external_store.MAX_HISTORY_BYTES", 1):
            with self.assertRaises(ContractError):
                self.store.merge(self.raw(self.m), self.video, 0)
        self.assertEqual(self.store.read().generation, 0)

    def test_revision_invalidated_by_budget(self):
        from unittest.mock import patch
        with patch("videotranslator.translation.external_contract.MAX_TASK_BYTES", 100):
            with self.assertRaises(ContractError):
                self.store.revise({self.m.segments[0].id:"Changed"}, self.video, 0)
        self.assertEqual(self.store.read().generation, 0)
    def test_asr_source_guard(self):
        from videotranslator.translation.external_store import fingerprint
        before = fingerprint(self.video)
        self.video.write_bytes(b"changed")
        with self.assertRaises(ContractError):
            build_manifest(self.video, "en", "ru", [(0,1000,"One")],
                           expected_fingerprint=before)

    def test_confirmed_downstream_rows(self):
        with self.assertRaises(ContractError):
            self.store.confirmed_rows(self.video, 0)
        s = self.store.merge(self.raw(self.m), self.video, 0)
        with self.assertRaises(ContractError):
            self.store.confirmed_rows(self.video, s.generation)
        s = self.store.confirm(self.video, s.generation)
        self.assertEqual(self.store.confirmed_rows(self.video, s.generation), [
            dict(start=0.0, end=1.0, source="One", translated="translated One"),
            dict(start=1.1, end=2.0, source="Two", translated="translated Two")])
        with self.assertRaises(ContractError):
            self.store.confirmed_rows(self.video, s.generation-1)
        self.video.write_bytes(b"changed")
        with self.assertRaises(ContractError):
            self.store.confirmed_rows(self.video, s.generation)
