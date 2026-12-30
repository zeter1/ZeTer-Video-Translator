from pathlib import Path
import hashlib
import io
import tempfile
import threading
import unittest
from unittest.mock import patch

from videotranslator.speech import local_asr as asr
from videotranslator.core.cancel import CancelledError


class LocalSpeechTests(unittest.TestCase):
    def test_quality_gate(self):
        word = dict(text="Hello", start=0, end=1)
        data = dict(lang="en", prob=.8, groups=[[word]])
        self.assertEqual(asr.convert(data, 2)[0]["text"], "Hello")
        for diff in (dict(lang="fr"), dict(prob=.1), dict(groups=[]),
                     dict(groups=[[dict(word, end=4)]]), dict(groups=[[word],[word]])):
            with self.assertRaises(ValueError):
                asr.convert(dict(data, **diff), 2)

    def test_local_install(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            stop = threading.Event()
            val = b"data"
            dest = root/"a"
            def fetch(data):
                with patch.object(asr.urllib.request, "urlopen", return_value=io.BytesIO(data)):
                    asr.download(dest, "https://example.invalid/a", 4, hashlib.sha256(val).hexdigest(),
                                 stop, lambda *_:None)
            for bad in (b"da", b"wrong", b"xxxx"):
                with self.assertRaises(ValueError):
                    fetch(bad)
                self.assertEqual(list(root.iterdir()), [])
            stop.set()
            with self.assertRaises(CancelledError):
                fetch(val)
            stop.clear()
            fetch(val)
            self.assertEqual(dest.read_bytes(), val)
            dest.write_bytes(b"keep")
            with self.assertRaises(ValueError):
                fetch(val)
            self.assertEqual(dest.read_bytes(), b"keep")

    def test_no_download_on_auto(self):
        with tempfile.TemporaryDirectory() as d, patch.object(asr, "tiny_dir", return_value=Path(d)), patch.object(
                asr.urllib.request, "urlopen", side_effect=AssertionError):
            self.assertIsNone(asr.try_tiny("none.wav", threading.Event(), lambda msg:None))
