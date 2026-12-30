from pathlib import Path
from types import SimpleNamespace
import hashlib
import io
import tempfile
import threading
import unittest
from unittest.mock import patch, Mock

from videotranslator.ui import speech_models as models
from videotranslator.ui.models_tab import UIModelsMixin
from videotranslator.ui.desktop.options import read_catalog, model_action


class ModelWorkflow(unittest.TestCase):
    def test_notice_decline_and_catalog_update(self):
        app = UIModelsMixin()
        app._external_only = app.var_auto_ru = Mock()
        app._closing = app._processing = False
        app.root = app.lbl_model_action = app.runtime_model_manager = Mock()
        app.refresh_ai_models = app._set_model_buttons_busy = Mock()
        app.ai_models_tree = Mock()
        app.ai_models_tree.item.return_value = ["", "", "", "", "", "Есть обновление"]
        app._model_action = Mock()
        actions = [dict(model_id=k, name=k, action="update_available", size_download_mb=60)
                   for k in ("piper-dmitri-ru", "marian-en-ru", "argos-en-ru")]
        with patch("videotranslator.ui.models_tab.show_topmost_notification") as notify, patch(
                "videotranslator.ui.models_tab.messagebox.askyesno", return_value=False) as prompt:
            app._suggest_model("marian-en-ru")
            app._suggest_model("argos-route", "de")
            notify.assert_not_called()
            app._finish_startup_model_scan(dict(items=actions, asr={"tiny":"update"}))
            notify.assert_called_once()
            self.assertIn("TinyASR", notify.call_args.args[2])
            self.assertNotIn("marian", prompt.call_args.args[1])
            app.runtime_model_manager.update.assert_not_called()
        with patch.object(models.node, "find", return_value=None):
            result = read_catalog(app)
        self.assertTrue(all(i["kind"]!="translation" and i["quality"] for i in result["items"]))
        self.assertEqual([i["id"] for i in result["items"] if i["update"]], ["piper-dmitri-ru"])
        self.assertEqual([i["id"] for i in result["speech"] if i["update"]], ["tiny"])
        with self.assertRaises(ValueError):
            model_action(app, ["install","argos-en-ru"])
        model_action(app, ["update","piper-dmitri-ru"])
        app._model_action.assert_called_once_with("update")

    def test_update_verified_before_change_and_backup(self):
        stop = threading.Event()
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            f = root/"test.pt"
            f.write_bytes(b"old")
            assets = [(f, "https://example.invalid", 3, hashlib.sha256(b"new").hexdigest())]
            with patch.object(models.asr, "files", return_value=assets), patch.dict(
                    models.MODELS, {"base":("Base","test")}, clear=True):
                self.assertIn("base", models.check_updates(stop))
                with patch("urllib.request.urlopen", return_value=io.BytesIO(b"bad")), self.assertRaises(ValueError):
                    models.upgrade("base",stop,lambda *_:None)
                self.assertEqual(f.read_bytes(),b"old")
                with patch("urllib.request.urlopen", return_value=io.BytesIO(b"new")):
                    models.upgrade("base",stop,lambda *_:None)
                self.assertFalse(models.check_updates(stop))
                self.assertEqual(f.read_bytes(),b"new")
                self.assertEqual(next(root.glob("base-previous-*/test.pt")).read_bytes(),b"old")
