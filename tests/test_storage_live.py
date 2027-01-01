"""Production storage lifecycle, entirely synthetic."""
import os
from pathlib import Path
import tempfile
import unittest
from unittest import mock

from videotranslator.core import paths
from videotranslator.core.storage_startup import select_startup_queue


class LiveStorageTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        base = Path(temp.name).resolve()
        self.app, self.other, self.home = (base / n for n in ("Моя программа", "резерв", "профиль"))
        self.home.mkdir()
        self.enterContext(mock.patch.object(paths, "get_program_dir", return_value=self.app))
        self.enterContext(mock.patch.object(paths, "_default_runtime_root", return_value=self.other))
        self.enterContext(mock.patch.object(Path, "home", return_value=self.home))
        self.enterContext(mock.patch.dict(os.environ, dict(VIDEO_TRANSLATOR_RUNTIME_DIR="",
                         VIDEO_TRANSLATOR_MODELS_DIR="", XDG_CACHE_HOME="")))

    def bind(self):
        selected = select_startup_queue()
        binding = paths.pin_legacy_queue(selected.translated)
        self.addCleanup(paths.release_legacy_queue, binding)
        return selected

    def test_pinned_cache_never_switches_after_environment_change(self):
        self.bind()
        os.environ["VIDEO_TRANSLATOR_RUNTIME_DIR"] = str(self.other)
        self.assertEqual(self.app / "tts_cache", paths.get_tts_cache_dir())
        self.assertEqual(self.app / "Логи проблем", paths.get_problem_logs_dir())
        self.assertEqual(self.app / "settings/translation_glossary.json", paths.get_translation_glossary_path())

    def test_clean_model_and_asr_paths(self):
        self.bind()
        self.assertEqual(self.app / "models", paths.legacy_models_dir())
        self.assertEqual(self.app / "models/tinyasr", paths.legacy_tinyasr_dir())
        self.assertEqual(self.app / "models/whisper", paths.legacy_whisper_cache_dir())
        self.assertEqual(self.app / "settings" / paths.legacy_settings_path().name, paths.settings_path())
        self.assertEqual(self.app / "work", paths.work_directory())

    def test_inaccessible_category_routes_whole_clean_installation_to_fallback(self):
        probe = paths._directory_is_writable
        with mock.patch.object(paths, "_directory_is_writable",
                               side_effect=lambda p: p != self.app / "work" and probe(p)):
            self.assertEqual(self.other, self.bind().root)
        self.assertEqual(self.other / "tts_cache", paths.get_tts_cache_dir())

    def test_existing_settings_models_and_glossary_retained(self):
        legacy = paths.legacy_settings_path()
        legacy.write_text("{}", encoding="utf-8")
        models = paths.legacy_default_models_dir()
        models.mkdir()
        (models / "voice").write_bytes(b"old")
        self.other.mkdir()
        glossary = self.other / "translation_glossary.json"
        glossary.write_text("{}", encoding="utf-8")
        self.bind()
        self.assertEqual(legacy, paths.settings_path())
        self.assertEqual(models, paths.legacy_models_dir())
        self.assertEqual(glossary, paths.get_translation_glossary_path())
        self.assertEqual(b"old", (models / "voice").read_bytes())

    def test_explicit_overrides_frozen(self):
        models = self.home / "voices"
        os.environ.update(VIDEO_TRANSLATOR_RUNTIME_DIR=str(self.other),
                          VIDEO_TRANSLATOR_MODELS_DIR=str(models), XDG_CACHE_HOME=str(self.home))
        self.bind()
        os.environ.update(VIDEO_TRANSLATOR_RUNTIME_DIR="", VIDEO_TRANSLATOR_MODELS_DIR="", XDG_CACHE_HOME="")
        self.assertEqual(self.other / "work", paths.work_directory())
        self.assertEqual(models, paths.legacy_models_dir())
        self.assertEqual(self.home / "whisper", paths.legacy_whisper_cache_dir())
        self.assertEqual(self.home, paths.legacy_models_dir(self.home))


    def test_conflict_requires_fresh_known_choice(self):
        from videotranslator.core.storage_startup import QueueConflict, verify_startup_queue
        from videotranslator.core.instance_lock import ApplicationInstanceLock
        from videotranslator.core.storage_locks import queue_lock_path
        for location in (self.app, self.other):
            cp = queue_lock_path(location).parent
            cp.mkdir(parents=True)
            (cp / "translation_tasks.json").write_bytes(b"fixture")
        with self.assertRaises(QueueConflict):
            select_startup_queue()
        with self.assertRaises(RuntimeError):
            select_startup_queue(manual=self.home)
        choice = select_startup_queue(manual=self.other)
        with ApplicationInstanceLock(choice.lock_path) as lock:
            verify_startup_queue(choice, lock)
            (choice.lock_path.parent / "translation_tasks.json").unlink()
            with self.assertRaises(RuntimeError):
                verify_startup_queue(choice, lock)
