"""Production import against real locks and isolated legacy data."""
import json
import os
from pathlib import Path
import tempfile
import threading
import unittest
from unittest import mock

from videotranslator.core.instance_lock import ApplicationInstanceLock
from videotranslator.core.storage_locks import queue_lock_path
from videotranslator.core.storage_startup import find_startup_transaction_blockers
from videotranslator.recovery.tasks import create_task_queue_state, create_translation_task
from videotranslator.recovery.batch import create_batch_recovery_state
from videotranslator.ui.exchange_visibility import Visibility


class ImportTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        base = Path(temp.name).resolve()
        self.root, self.target = base / "старые данные", base / "новая копия"
        self.cp = queue_lock_path(self.root).parent
        self.cp.mkdir(parents=True)
        self.queue = self.cp / "translation_tasks.json"
        state = create_task_queue_state()
        state["tasks"].append(create_translation_task(create_batch_recovery_state(
            [str(base / "movie.mp4")], str(base), {})))
        self.saved = json.dumps(state).encode()
        self.queue.write_bytes(self.saved)
        self.stop = threading.Event()

    def copy(self):
        from videotranslator.core.storage_import import import_queue
        return import_queue(self.root, self.target, stop=self.stop)

    @unittest.skipUnless(os.name == "nt", "Windows sharing guard")
    def test_external_translations_survive_offline_import(self):
        import hashlib
        from videotranslator.translation.external_store import ExternalStore, build_manifest
        video = self.root.parent / "lesson.mp4"
        video.write_bytes(b"synthetic identity")
        key = json.dumps([os.path.normcase(str(video)), "ru", 0])
        rel = Path("external-v1") / (hashlib.sha256(key.encode()).hexdigest() + ".sqlite")
        (self.cp / rel.parent).mkdir()
        manifest = build_manifest(video, "en", "ru", [(0, 1000, "Hello")])
        db = ExternalStore(self.cp / rel)
        original = db.create(manifest, video, initial={manifest.segments[0].id:"Привет"},
                             metadata={"video":str(video), "duration":1, "stream":0, "flags":{}, "notice":""})
        self.copy()
        copied = ExternalStore(queue_lock_path(self.target).parent / rel)
        self.assertEqual(original, copied.read())
        self.assertEqual(original, db.read())

    @unittest.skipUnless(os.name == "nt", "Windows sharing guard")
    def test_local_assets_guarded_snapshot(self):
        from videotranslator.core.storage_import import import_queue
        from videotranslator.config import TTS_CACHE_SCHEMA_VERSION
        models = self.root / "models"
        models.mkdir()
        lock = models / ".manager.lock"
        lock.write_bytes(b"\0")
        sample = models / "manager_state.json"
        sample.write_text("{}", encoding="utf-8")
        cache = self.root / "tts_cache"
        cache.mkdir()
        key = "a"*64
        (cache / (key+".json")).write_text(json.dumps({"schema_version":TTS_CACHE_SCHEMA_VERSION}))
        sound = cache / (key+".mp3")
        sound.write_bytes(b"synthetic cache entry")
        def copy():
            import_queue(self.root, self.target, stop=self.stop, models=models, cache=cache)
        with lock.open("r+b"):
            with self.assertRaises(OSError):
                copy()
        self.assertFalse(self.target.exists())
        copy()
        for source in (sample, sound):
            self.assertEqual(source.read_bytes(), (self.target / source.relative_to(self.root)).read_bytes())

    def test_import_verified_database_queue_and_no_overwrite(self):
        import sqlite3
        from contextlib import closing
        Visibility(self.cp).archive(["job-one"])
        self.copy()
        cp = queue_lock_path(self.target).parent
        self.assertEqual(self.saved, (cp / self.queue.name).read_bytes())
        self.assertFalse(find_startup_transaction_blockers([self.target]))
        with closing(sqlite3.connect((cp / "exchange_visibility.sqlite").as_uri()+"?mode=ro", uri=True)) as db:
            self.assertEqual([("job-one", 1)], db.execute("SELECT job_id,archived FROM visibility").fetchall())
        with self.assertRaises((OSError, RuntimeError)):
            self.copy()
        self.assertEqual(self.saved, self.queue.read_bytes())

    def test_active_source_and_cancellation(self):
        with ApplicationInstanceLock(queue_lock_path(self.root)):
            with self.assertRaises(RuntimeError):
                self.copy()
        self.stop.set()
        with self.assertRaises(RuntimeError):
            self.copy()
        self.assertFalse(self.target.exists())
        self.assertEqual(self.saved, self.queue.read_bytes())

    def test_reject_broken_queue_and_unknown_database(self):
        self.queue.write_bytes(b"{}")
        with self.assertRaises(RuntimeError):
            self.copy()
        self.queue.write_bytes(self.saved)
        (self.cp / "foreign.sqlite").write_bytes(b"unknown")
        with self.assertRaises(RuntimeError):
            self.copy()
        self.assertFalse(self.target.exists())

    def test_staged_failure_retry_and_no_recursive_destination(self):
        with mock.patch("videotranslator.core.storage_transaction._move_no_replace", side_effect=OSError("stop")):
            with self.assertRaises(OSError):
                self.copy()
        self.assertFalse(self.target.exists())
        self.copy()
        self.assertEqual(self.saved, self.queue.read_bytes())
        self.target = self.root / "nested"
        with self.assertRaises((RuntimeError, ValueError)):
            self.copy()
        self.assertFalse(self.target.exists())


    @unittest.skipUnless(os.name == "nt", "Windows sharing guard")
    def test_settings_glossary_and_open_writer(self):
        from videotranslator.core.storage_import import import_queue
        settings = self.root / ".video_translator_max_quality_sync.json"
        glossary = self.root / "translation_glossary.json"
        settings.write_text('{"voice_code":"fixture"}', encoding="utf-8")
        glossary.write_text('{"sample":"translation"}', encoding="utf-8")
        def copy():
            import_queue(self.root, self.target, stop=self.stop, settings=settings, glossary=glossary)
        with settings.open("r+b"):
            with self.assertRaises(OSError):
                copy()
        self.assertFalse(self.target.exists())
        copy()
        for original in (settings, glossary):
            self.assertEqual(original.read_bytes(), (self.target / "settings" / original.name).read_bytes())

    def test_real_asr_audio_and_rejected_corruption(self):
        import wave
        from videotranslator.recovery.stages import StageRecovery
        source = self.root / "видео.mp4"
        source.write_bytes(b"synthetic-video")
        voice = self.root / "master.wav"
        with wave.open(str(voice), "wb") as file:
            file.setparams((1, 2, 24000, 0, "NONE", "NONE"))
            file.writeframes(b"\x10\x00" * 24000)
        result = dict(text="test", language="en", segments=[dict(start=0, end=1, text="test")])
        stage = StageRecovery(self.cp / "stage-recovery-v1", source, ["test"])
        stage.save_asr(result, {})
        stage.save_audio({}, voice, [], 1.0, {})
        self.assertIsNotNone(stage.load_audio({}))
        self.copy()
        new = StageRecovery(queue_lock_path(self.target).parent / "stage-recovery-v1", source, ["test"])
        self.assertEqual(new.load_asr(), (result, {}))
        self.assertEqual(voice.read_bytes(), Path(new.load_audio({})[0]).read_bytes())
        self.target = self.target.with_name("corrupt")
        wav = next(stage.root.glob("*.wav"))
        wav.write_bytes(wav.read_bytes()[:-2] + b"xx")
        with self.assertRaises(RuntimeError):
            self.copy()
        self.assertFalse(self.target.exists())

    def test_cancel_during_hash_prevents_publication(self):
        from videotranslator.core.storage_import import import_queue
        def progress(message):
            if "Сверяем" in message:
                self.stop.set()
        with self.assertRaises(RuntimeError):
            import_queue(self.root, self.target, stop=self.stop, progress=progress)
        self.assertFalse(self.target.exists())
        self.assertEqual(self.saved, self.queue.read_bytes())
