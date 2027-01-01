"""Read-only validation of real queue/external DB owner contracts."""
import hashlib
import json
import os
from pathlib import Path
import sqlite3
import tempfile
from types import SimpleNamespace
import unittest

from videotranslator.config import TASK_QUEUE_SCHEMA_VERSION
from videotranslator.core.storage_schema import (
    database_owner, validate_known_stage_formats,
)
from videotranslator.core.storage_staging import StagedDirectory, StagedFile, StagingError
from videotranslator.translation.external_store import ExternalStore, build_manifest

BASE = "Контрольные точки"


class StorageSchemaTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name).resolve()
        self.stage = self.root / "stage"
        self.stage.mkdir()

    def path(self, rel):
        path = self.stage / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        return path

    def validate(self, dbs=(), category="translated_texts"):
        paths = sorted(self.stage.rglob("*"))
        files = tuple(StagedFile(p.relative_to(self.stage).as_posix(), p.stat().st_size,
                                 hashlib.sha256(p.read_bytes()).hexdigest())
                      for p in paths if p.is_file())
        dirs = (".",) + tuple(p.relative_to(self.stage).as_posix() for p in paths if p.is_dir())
        item = SimpleNamespace(entry=SimpleNamespace(category=category), directories=dirs, databases=dbs)
        before = {p: p.read_bytes() for p in paths if p.is_file()}
        try:
            return validate_known_stage_formats(item, StagedDirectory(self.stage, files))
        finally:
            self.assertEqual(before, {p: p.read_bytes() for p in self.stage.rglob("*") if p.is_file()})

    def test_owner_mapping_exact(self):
        self.assertEqual(database_owner(BASE + "/exchange_visibility.sqlite"), "visibility")
        self.assertEqual(database_owner(BASE + "/external-v1/" + "a"*64 + ".sqlite"), "external")
        for name in ("elsewhere.sqlite", BASE + "/external-v1/unknown.sqlite",
                     BASE + "/external-v1/../exchange_visibility.sqlite"):
            self.assertIsNone(database_owner(name))

    def test_queue_and_unknown_checkpoint(self):
        rel = BASE + "/translation_tasks.json"
        task = {"task_id": "one", "status": "queued",
                "batch_state": {"batch_id": "one", "files": [{"input": {"path": "video.mp4"}}]}}
        self.path(rel).write_text(json.dumps({"schema_version": TASK_QUEUE_SCHEMA_VERSION,
                                             "tasks": [task]}), encoding="utf-8")
        self.path(BASE + "/other.json").write_text("{}", encoding="utf-8")
        self.assertEqual(self.validate(), (rel,))
        self.path(rel).write_text(json.dumps({"schema_version": TASK_QUEUE_SCHEMA_VERSION,
                                             "tasks": [task, task]}), encoding="utf-8")
        with self.assertRaises(StagingError):
            self.validate()

    def test_ambiguous_queue_json(self):
        self.path(BASE + "/translation_tasks.json").write_text(
            '{"schema_version":1,"tasks":[],"tasks":[]}', encoding="utf-8")
        with self.assertRaises(StagingError):
            self.validate()

    def test_visibility_valid_and_invalid(self):
        rel = BASE + "/exchange_visibility.sqlite"
        path = self.path(rel)
        from videotranslator.ui.exchange_visibility import Visibility
        Visibility(path.parent).archive(["j1"])
        self.assertEqual(self.validate((rel,)), (rel,))
        from contextlib import closing
        with closing(sqlite3.connect(path)) as db, db:
            db.execute("UPDATE visibility SET archived=2")
        with self.assertRaises(StagingError):
            self.validate((rel,))

    def test_external_real_snapshot_and_metadata_mismatch(self):
        video = self.root / "video.mp4"
        video.write_bytes(b"synthetic identity")
        key = json.dumps([os.path.normcase(str(video)), "ru", 0])
        rel = BASE + "/external-v1/" + hashlib.sha256(key.encode()).hexdigest() + ".sqlite"
        path = self.path(rel)
        manifest = build_manifest(video, "en", "ru", [(0, 1000, "Hello")])
        ExternalStore(path).create(manifest, video, metadata={
            "video": str(video), "duration": 1, "stream": 0, "flags": {}, "notice": ""})
        self.assertEqual(self.validate((rel,)), (rel,))
        from contextlib import closing
        with closing(sqlite3.connect(path)) as db, db:
            db.execute("UPDATE job SET id='other'")
        with self.assertRaises(StagingError):
            self.validate((rel,))

    def test_unknown_database_and_glossary(self):
        rel = "other.sqlite"
        self.path(rel).write_bytes(b"not a database")
        with self.assertRaises(StagingError):
            self.validate((rel,))
        self.path(rel).unlink()
        self.path("translation_glossary.json").write_text('{"term":"translation"}', encoding="utf-8")
        self.assertEqual(self.validate(category="glossary"), ("translation_glossary.json",))
        self.path("translation_glossary.json").write_text('{"term":null}', encoding="utf-8")
        with self.assertRaises(StagingError):
            self.validate(category="glossary")
