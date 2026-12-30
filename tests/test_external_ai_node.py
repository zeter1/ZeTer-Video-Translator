import hashlib
import io
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import patch

from videotranslator.speech import node_runtime as node
from videotranslator.ui import speech_models as models
from videotranslator.core.cancel import CancelledError


class NodeRuntime(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.system = self.root/"system.exe"
        self.stop = threading.Event()
        self.data = b"example runtime"
        self.release = node.Release((24, 25, 0), len(self.data), hashlib.sha256(self.data).hexdigest())
        self.enterContext(patch.object(node, "folder", return_value=self.root/"local"))
        self.enterContext(patch.object(node, "system_paths", return_value=[self.system]))
        self.enterContext(patch.object(node, "version", side_effect=lambda p:
            (24, 13, 0) if p == self.system else self.release.version))
        self.verify = self.enterContext(patch.object(node, "check_signature"))

    def install(self, data=None):
        with patch("urllib.request.urlopen", return_value=io.BytesIO(self.data if data is None else data)):
            node.install(self.release, self.stop, lambda *_:None)

    def test_existing_offline_and_update(self):
        self.system.write_bytes(b"system")
        with patch("urllib.request.urlopen", side_effect=AssertionError):
            self.assertEqual(node.executable(), self.system)
            self.assertIn("24.13.0", models.catalog()[-1]["status"])
        self.install()
        self.assertEqual(node.executable().read_bytes(), self.data)
        self.assertEqual(self.system.read_bytes(), b"system")
        self.assertIn("24.25.0", models.catalog()[-1]["status"])
        self.assertGreaterEqual(self.verify.call_count, 1)

    def test_missing_and_invalid_download(self):
        self.assertIsNone(node.find())
        self.assertFalse(models.catalog()[-1]["available"])
        with self.assertRaises(ValueError):
            self.install(b"z"*len(self.data))
        self.verify.side_effect = ValueError("untrusted")
        with self.assertRaises(ValueError):
            self.install()
        self.assertIsNone(node.find())
        self.stop.set()
        with self.assertRaises(CancelledError):
            self.install()
        self.assertIsNone(node.find())

    def test_metadata_strict(self):
        digest = self.release.sha
        text = f"{digest}  node-v24.25.0-win-x64.zip\n{digest}  win-x64/node.exe\n"
        self.assertEqual(node.parse(text), (self.release.version, digest))
        for bad in (text+text, text.replace("24.", "25."), text.replace("win-x64/node", "../node"),
                    text.replace("24.25.", "24.1."), text.replace(digest, "xx")):
            with self.assertRaises(ValueError):
                node.parse(bad)
