"""Native Windows junction safety with only synthetic temp data."""
import os
from pathlib import Path
import subprocess
import tempfile
import threading
import unittest

from videotranslator.recovery.completion import checkpoint_cleanup_hook, register_checkpoint_cleanup
from videotranslator.recovery.fragments import FragmentStore


@unittest.skipUnless(os.name == "nt", "Windows junction")
class RecoveryJunctionTests(unittest.TestCase):
    def junction(self, link, target):
        result = subprocess.run(["cmd.exe", "/d", "/c", "mklink", "/J", str(link), str(target)],
                                capture_output=True, timeout=15)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.addCleanup(os.rmdir, link)
        self.assertTrue(link.is_junction())

    def test_junction_rejected_by_store_and_cleanup(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        base = Path(temp.name)
        foreign = base / "foreign"
        foreign.mkdir()
        sentinel = foreign / "asr.json"
        sentinel.write_bytes(b"untouched")
        root = base / "recovery"
        self.junction(root, foreign)
        src, master = base / "source.mp4", base / "master.wav"
        src.write_bytes(b"source")
        master.write_bytes(b"master")
        with self.assertRaises(OSError):
            store = FragmentStore(root, src, master, {"encoder": "test"}, [(0, 25)], threading.Event())
            with store.temporary(1024):
                pass
        callbacks = []
        token = checkpoint_cleanup_hook.set(callbacks)
        try:
            register_checkpoint_cleanup(root, [root / "asr.json"])
            self.assertEqual(callbacks, [])
            self.assertEqual(sentinel.read_bytes(), b"untouched")
        finally:
            checkpoint_cleanup_hook.reset(token)

    def test_replaced_directory_rejected_after_snapshot(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        base = Path(temp.name)
        root, foreign = base / "store", base / "foreign"
        root.mkdir()
        foreign.mkdir()
        owned, sentinel = root / "asr.json", foreign / "asr.json"
        owned.write_bytes(b"owned")
        sentinel.write_bytes(b"untouched")
        callbacks = []
        token = checkpoint_cleanup_hook.set(callbacks)
        try:
            register_checkpoint_cleanup(root, [owned])
            self.assertEqual(len(callbacks), 1)
            root.rename(base / "original")
            self.junction(root, foreign)
            with self.assertRaises(OSError):
                callbacks[0]()
            self.assertEqual(sentinel.read_bytes(), b"untouched")
            self.assertEqual((base / "original" / "asr.json").read_bytes(), b"owned")
        finally:
            checkpoint_cleanup_hook.reset(token)
