"""Local installation, selection, deletion and explicit online consent."""
import hashlib
import os
from pathlib import Path
import tempfile
import threading
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from videotranslator.models.catalog import SILERO_ID, get_catalog, get_model, voice_choices
from videotranslator.models.manager_v8 import RuntimeModelManager
from videotranslator.speech import whisper
from videotranslator.translation.workflow import Job
from videotranslator.tts import silero
from videotranslator.ui import speech_models
from videotranslator.ui.batch_worker import _confirm_edge


class VoiceSelectionTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        env = patch.dict(os.environ, VIDEO_TRANSLATOR_MODELS_DIR=directory.name, XDG_CACHE_HOME=directory.name)
        env.start()
        self.addCleanup(env.stop)
        self.manager = RuntimeModelManager(self.root)
        self.job = SimpleNamespace(target="ru", store=SimpleNamespace(cancel=None), video=self.root/"test.mp4")

    def test_all_twelve_speakers_and_wrong_file(self):
        voices = {key: item for item in get_catalog() for key in voice_choices(item)}
        self.assertEqual(len(voices), 12)
        for key, item in voices.items():
            tr = Mock(audio_settings={"preferred_piper_voice": key})
            tr._resolve_piper_cache_identity.return_value = {"resolved_voice_id": key, "model_path": "unused"}
            expected = ["sha256:" + item[k] for k in ("sha256","config_sha256") if k in item]
            with self.subTest(key=key), patch("videotranslator.translation.workflow.fingerprint", side_effect=expected):
                Job.require_voice(self.job, tr)
                self.assertEqual(tr._locked_piper, key)
                self.assertEqual(tr.audio_settings["external_voice_sha"], item["sha256"])
            with patch("videotranslator.translation.workflow.fingerprint", return_value="sha256:wrong"), self.assertRaises(ValueError):
                Job.require_voice(self.job, tr)

    def test_silero_hash_before_import_and_shared_removal(self):
        model = get_model(SILERO_ID)
        model.update(bytes=3, sha256=hashlib.sha256(b"abc").hexdigest())
        folder = self.manager._item_path(model)
        folder.mkdir(parents=True)
        path = folder / model["filename"]
        torch = Mock()
        with patch.object(silero, "get_model", return_value=model):
            for bad in (b"ab", b"abcd", b"abd"):
                path.write_bytes(bad)
                with self.assertRaises(ValueError):
                    silero._load(path, torch)
            torch.package.PackageImporter.assert_not_called()
            path.write_bytes(b"abc")
            silero._load(path, torch)
            self.assertEqual(torch.package.PackageImporter.call_args.args[0].getvalue(), b"abc")
        self.assertTrue(self.manager.remove(SILERO_ID))
        self.assertFalse(folder.exists())
        self.assertNotIn("silero-baya-ru", dict(self.manager.installed_local_voices()))

    def test_voice_remove_refuses_unrelated_files_and_runtime(self):
        item = get_model("piper-valya-ru")
        folder = self.manager._item_path(item)
        folder.mkdir(parents=True)
        (folder/item["filename"]).write_bytes(b"model")
        (folder/"mine.txt").write_bytes(b"mine")
        with self.assertRaises(ValueError):
            self.manager.remove(item["id"])
        self.assertEqual(len(list(folder.iterdir())), 2)
        with self.assertRaises(ValueError):
            self.manager.remove("piper-engine")

    def test_asr_partial_failure_rollback_and_unrelated_files(self):
        paths = [p for p, *_ in speech_models.asr.files("tiny")]
        root = paths[0].parent
        root.mkdir()
        (root/"mine").write_bytes(b"other")
        for path in paths:
            path.write_bytes(b"model")
        rename = os.rename
        def fail_second(src, dst):
            if src == paths[1]:
                raise PermissionError("locked")
            rename(src, dst)
        with patch.object(os, "rename", side_effect=fail_second), self.assertRaises(PermissionError):
            speech_models.remove("tiny")
        self.assertTrue(all(p.read_bytes()==b"model" for p in paths))
        self.assertTrue(speech_models.remove("tiny"))
        self.assertEqual(list(root.iterdir()), [root/"mine"])
        for key in ("node", "../base", ""):
            with self.assertRaises(ValueError):
                speech_models.remove(key)

    def test_whisper_only_selected_and_memory(self):
        folder = self.root/"whisper"
        folder.mkdir()
        for name in ("base.pt", "small.pt"):
            (folder/name).write_bytes(b"fixture")
        cache = {("base","cpu"):1, ("base","cuda"):2, ("small","cpu"):3}
        with patch.object(whisper, "_whisper_cache", cache):
            self.assertTrue(speech_models.remove("base"))
            self.assertEqual(cache, {("small","cpu"):3})
            self.assertEqual(list(folder.iterdir()), [folder/"small.pt"])

    def test_saved_online_selection_is_not_consent(self):
        tr = SimpleNamespace(audio_settings={"voice_mode":"edge"}, selected_voice="ru-RU-SvetlanaNeural")
        with self.assertRaises(ValueError):
            Job.require_voice(self.job, tr)
        tr.confirm_edge = Mock(return_value=False)
        with self.assertRaises(ValueError):
            Job.require_voice(self.job, tr)
        tr.confirm_edge.return_value = True
        Job.require_voice(self.job, tr)
        tr.confirm_edge.assert_called_with("test.mp4", tr.selected_voice)
        tr.selected_voice = "ru-RU-Unknown"
        with self.assertRaises(ValueError):
            Job.require_voice(self.job, tr)

    def test_stale_consent_is_discarded(self):
        tr = object()
        app = SimpleNamespace(_active_translator=tr, _cancel_event=threading.Event(), _closing=False, root=None)
        def stale(delay, callback):
            app._active_translator = object()
            callback()
            return True
        app._safe_after = stale
        with patch("videotranslator.ui.batch_worker.messagebox.askyesno") as ask:
            self.assertFalse(_confirm_edge(app, tr, "test.mp4", "ru-RU-DmitryNeural"))
            ask.assert_not_called()

    def test_numbers_and_long_sentences(self):
        text = " ".join(silero._chunks("В 2026 году 42 теста. CPU " + "слово " * 120))
        self.assertIn("две тысячи двадцать шесть", text)
        self.assertIn("сорок два", text)
        self.assertEqual(text.count("слово"), 120)
