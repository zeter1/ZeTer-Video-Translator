"""Read-only storage inspection; fixtures never use real runtime state."""
import os
from pathlib import Path
import tempfile
import threading
import unittest
from unittest import mock

from videotranslator.core.storage_inspection import (
    StorageLocation, storage_locations, measure_location, folder_for_location)
from videotranslator.core import paths


class StorageInspectionTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()

    def test_inventory_lists_observed_paths_without_creation_or_arbitrary_scan(self):
        app, fallback, old = (self.root / name for name in ("app", "fallback", "старые данные"))
        lock = app / "translated_texts" / "Контрольные точки" / ".application.lock"
        rows = storage_locations(program_dir=app, known_roots=[app, fallback],
            config_file=self.root / "settings.json", models_root=self.root / "models",
            queue_lock_path=lock, whisper_cache=self.root / "whisper",
            tinyasr_dir=self.root / "tinyasr", selected_old_dir=old)
        self.assertEqual([], list(self.root.iterdir()))
        self.assertEqual("Блокировка очереди при запуске",
                         next(row.role for row in rows if row.path == lock.parent))
        self.assertEqual(1, sum(row.path == lock.parent for row in rows))
        self.assertEqual("Фактическая очередь",
                         next(row.role for row in rows if row.path == lock.parent.parent))
        self.assertTrue(any(row.path == old / "translated_texts" and "просмотр" in row.role for row in rows))
        self.assertFalse(any(row.path == old for row in rows))
        self.assertFalse(next(row.measure for row in rows if row.path == app))
        self.assertEqual("missing", measure_location(rows[0]).state)
        self.assertEqual([], list(self.root.iterdir()))

    def test_bounded_measurement_and_folder_open_path_do_not_modify_data(self):
        base = self.root / "папка с пробелами"
        base.mkdir()
        (base / "a").write_bytes(b"abc")
        child = base / "child"
        child.mkdir()
        (child / "b").write_bytes(b"12345")
        loc = StorageLocation("test", base, "test")
        measurement = measure_location(loc)
        self.assertEqual(("present", 8), (measurement.state, measurement.size))
        self.assertEqual("partial", measure_location(loc, max_entries=1).state)
        stop = threading.Event()
        stop.set()
        self.assertEqual("cancelled", measure_location(loc, stop).state)
        file_loc = StorageLocation("file", base / "a", "test", directory=False)
        self.assertEqual(3, measure_location(file_loc).size)
        self.assertEqual(base, folder_for_location(file_loc))
        self.assertEqual(b"abc", (base / "a").read_bytes())
        self.assertEqual(b"12345", (child / "b").read_bytes())

    def test_redirected_root_and_child_are_not_traversed(self):
        foreign = self.root / "foreign"
        foreign.mkdir()
        sentinel = foreign / "keep"
        sentinel.write_bytes(b"untouched")
        base = self.root / "base"
        base.mkdir()
        alias = base / "alias"
        try:
            alias.symlink_to(foreign, target_is_directory=True)
        except OSError as exc:
            self.skipTest(f"symlink unavailable: {exc}")
        loc = StorageLocation("alias", alias, "test")
        self.assertEqual("blocked", measure_location(loc).state)
        with self.assertRaises(OSError):
            folder_for_location(loc)
        measured = measure_location(StorageLocation("base", base, "test"))
        self.assertEqual(("partial", 0), (measured.state, measured.size))
        self.assertEqual(b"untouched", sentinel.read_bytes())

    def test_asr_owner_paths_preserve_historical_env_and_default(self):
        from videotranslator.speech import local_asr, node_runtime
        with mock.patch.object(Path, "home", return_value=self.root), mock.patch.dict(
                os.environ, {"XDG_CACHE_HOME": "", "VIDEO_TRANSLATOR_MODELS_DIR": ""}):
            self.assertEqual(self.root / ".cache" / "whisper", paths.legacy_whisper_cache_dir())
            self.assertEqual(paths.legacy_whisper_cache_dir(), next(local_asr.files("base"))[0].parent)
            self.assertEqual(self.root / ".video_translator_models" / "tinyasr", local_asr.tiny_dir())
        with mock.patch.dict(os.environ, {"XDG_CACHE_HOME": "relative cache",
                                        "VIDEO_TRANSLATOR_MODELS_DIR": "relative models"}):
            self.assertEqual(Path("relative cache/whisper"), paths.legacy_whisper_cache_dir())
            self.assertEqual(Path("relative models/tinyasr"), local_asr.tiny_dir())
            self.assertEqual(Path("relative models/nodejs"), node_runtime.folder())
            self.assertEqual("blocked", measure_location(StorageLocation(
                "relative", local_asr.tiny_dir(), "test")).state)
        self.assertEqual([], list(self.root.iterdir()))

    def test_desktop_storage_action_accepts_no_renderer_path(self):
        from types import SimpleNamespace
        from videotranslator.ui.desktop import Desktop
        app = SimpleNamespace()
        desktop = SimpleNamespace(app=app)
        with mock.patch("videotranslator.ui.storage_info.show") as show:
            Desktop.on_command(desktop, "storageInfo", None)
            show.assert_called_once_with(app)
            with self.assertRaises(ValueError):
                Desktop.on_command(desktop, "storageInfo", str(self.root))
            show.assert_called_once()
