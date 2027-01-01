"""Native Windows junction safety with only synthetic temp data."""
import os
from pathlib import Path
import subprocess
import tempfile
import threading
import unittest

from videotranslator.recovery.completion import checkpoint_cleanup_hook, register_checkpoint_cleanup
from videotranslator.recovery.fragments import FragmentStore
from videotranslator.recovery.stages import StageRecovery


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


    def test_stage_recovery_rejects_junction_without_touching_foreign_checkpoints(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        base = Path(temp.name).resolve()
        source = base / "source.mp4"
        source.write_bytes(b"source")
        foreign = base / "foreign"
        store = StageRecovery(foreign, source, {})
        result = {"text": "hello", "language": "en", "segments": [
            {"start": 0.0, "end": 1.0, "text": "hello"}]}
        store.save_asr(result, {})
        manifest = store.root / "asr.json"
        before = manifest.read_bytes()
        alias = base / "alias"
        self.junction(alias, foreign)
        redirected = StageRecovery(alias, source, {})
        self.assertIsNone(redirected.load_asr())
        with self.assertRaises(OSError):
            redirected.save_asr(result, {"different": True})
        with self.assertRaises(OSError):
            redirected.discard()
        self.assertEqual(manifest.read_bytes(), before)
        self.assertEqual(store.load_asr()[0], result)

    def test_portable_storage_rejects_native_junction_roots(self):
        from videotranslator.core.paths import select_runtime_storage
        from videotranslator.core.storage_migration import discover_legacy_storage
        from videotranslator.core.storage_startup import find_startup_transaction_blockers
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        base = Path(temp.name).resolve()
        foreign = base / "foreign"
        foreign.mkdir()
        sentinel = foreign / "sentinel.txt"
        sentinel.write_bytes(b"untouched")
        alias = base / "alias"
        self.junction(alias, foreign)
        fallback = base / "fallback"
        selected = select_runtime_storage(alias, fallback)
        self.assertEqual(selected.root, fallback)
        self.assertEqual(selected.mode, "fallback")
        with self.assertRaises(OSError):
            select_runtime_storage(base / "app", fallback, alias)
        with self.assertRaises(OSError):
            discover_legacy_storage(destination=fallback, program_dir=alias,
                                    fallback_dir=fallback, home_dir=base)
        self.assertTrue(find_startup_transaction_blockers([alias]))
        self.assertEqual(list(foreign.iterdir()), [sentinel])
        self.assertEqual(sentinel.read_bytes(), b"untouched")
