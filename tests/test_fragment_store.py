"""R7.2 storage contract tests; no GUI, models or real media."""
import hashlib
import json
import os
from pathlib import Path
import tempfile
import threading
import unittest
from unittest.mock import patch

from videotranslator.core.cancel import CancelledError
from videotranslator.recovery.fragments import FragmentStore

class FragmentStoreTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.base = Path(self.temp.name)
        self.source = self.base / "source.mp4"
        self.source.write_bytes(b"source")
        self.master = self.base / "voice.wav"
        self.master.write_bytes(b"master")
        self.root = self.base / "recovery"
        self.cancel = threading.Event()
        self.contract = {"encoder": ["libx264", "-preset", "fast"], "pause_plan": [[20, 7]], "fps": [25, 1]}
        self.intervals = [(0, 25), (25, 50)]
        self.store = self.make()
    def make(self, contract=None):
        return FragmentStore(self.root, self.source, self.master, contract or self.contract,
                             self.intervals, self.cancel)
    def validate(self, path, interval):
        if path.read_bytes() != b"valid-fragment":
            raise ValueError("invalid test media")
        return {"codec": "h264", "frames": interval[1]-interval[0]}
    def save(self, index=0, contents=b"valid-fragment"):
        with self.store.temporary(1024) as path:
            path.write_bytes(contents)
            return self.store.commit(index, path, self.validate)
    def test_resume_hash_and_mtime_unchanged(self):
        first = self.save()
        stat = first.stat()
        loaded = self.make().load(0)
        self.assertEqual(loaded, first)
        self.assertEqual(loaded.stat().st_mtime_ns, stat.st_mtime_ns)
        self.assertEqual(hashlib.sha256(loaded.read_bytes()).digest(), hashlib.sha256(b"valid-fragment").digest())
        self.assertIsNone(self.make().load(1))
    def test_corruption_and_manifest_missing(self):
        first = self.save()
        first.write_bytes(b"invalid")
        self.assertIsNone(self.make().load(0))
        first = self.save()
        first.with_suffix(".json").unlink()
        self.assertIsNone(self.make().load(0))
    def test_invalid_manifest(self):
        first = self.save()
        first.with_suffix(".json").write_text("{")
        self.assertIsNone(self.make().load(0))
        first = self.save()
        receipt = first.with_suffix(".json")
        payload = json.loads(receipt.read_text())
        payload["payload"]["interval"] = [5, 30]
        receipt.write_text(json.dumps(payload))
        self.assertIsNone(self.make().load(0))
    def test_settings_encoder_master_source_invalidations(self):
        self.save()
        self.assertIsNone(self.make({**self.contract, "encoder": ["h264_nvenc"]}).load(0))
        self.assertIsNone(self.make({**self.contract, "pause_plan": [[21, 7]]}).load(0))
        self.master.write_bytes(b"changed")
        self.assertIsNone(self.store.load(0))
        self.assertIsNone(self.make().load(0))
        self.source.write_bytes(b"changed")
        self.assertIsNone(self.store.load(0))
    def test_cancel_does_not_publish(self):
        self.cancel.set()
        with self.assertRaises(CancelledError):
            self.save()
        self.cancel.clear()
        self.assertIsNone(self.make().load(0))
    def test_capacity_preserves_existing_and_foreign(self):
        first = self.save()
        foreign = self.root / "foreign.txt"
        foreign.write_bytes(b"untouched")
        with patch("videotranslator.recovery.stages.MAX_STAGE_RECOVERY_BYTES", 1):
            with self.assertRaises(OSError):
                self.save(1)
        self.assertEqual(self.make().load(0), first)
        self.assertEqual(foreign.read_bytes(), b"untouched")
    def test_manifest_failure_and_recovery(self):
        with patch("videotranslator.recovery.fragments.atomic_write_json", side_effect=OSError("injected")):
            with self.assertRaises(OSError):
                self.save()
        self.assertIsNone(self.make().load(0))
        self.assertEqual(self.save(), self.make().load(0))
    def test_validation_failure_and_unowned_temp(self):
        with self.assertRaises(ValueError):
            self.save(contents=b"bad")
        self.assertIsNone(self.make().load(0))
        foreign = self.base / "other.mp4"
        foreign.write_bytes(b"valid-fragment")
        with self.assertRaises(ValueError):
            self.store.commit(0, foreign, self.validate)
        self.assertEqual(foreign.read_bytes(), b"valid-fragment")
    def test_index_and_interval_validation(self):
        with self.assertRaises(ValueError):
            self.store.load(-1)
        with self.assertRaises(ValueError):
            FragmentStore(self.root,self.source,self.master,self.contract,[(0,25),(24,50)])
    def test_hardlinked_fragment_and_receipt_rejected(self):
        first = self.save()
        foreign = self.base / "foreign.mp4"
        os.link(first, foreign)
        self.assertIsNone(self.make().load(0))
        with self.assertRaises(OSError):
            self.save()
        self.assertEqual(foreign.read_bytes(), b"valid-fragment")
        foreign.unlink()
        receipt = first.with_suffix(".json")
        other = self.base / "foreign.json"
        os.link(receipt, other)
        self.assertIsNone(self.make().load(0))
        with self.assertRaises(OSError):
            self.save()
        self.assertEqual(other.read_bytes(), receipt.read_bytes())
    def test_source_change_during_validation(self):
        def change(path, interval):
            self.source.write_bytes(b"source changed")
            return self.validate(path, interval)
        with self.store.temporary(1024) as path:
            path.write_bytes(b"valid-fragment")
            with self.assertRaises(OSError):
                self.store.commit(0, path, change)
        self.assertIsNone(self.store.load(0))
    def test_cancel_during_validation(self):
        def cancel(path, interval):
            self.cancel.set()
            return self.validate(path, interval)
        with self.store.temporary(1024) as path:
            path.write_bytes(b"valid-fragment")
            with self.assertRaises(CancelledError):
                self.store.commit(0, path, cancel)
        self.cancel.clear()
        self.assertIsNone(self.store.load(0))
    def test_capacity_checked_after_encoding(self):
        with self.store.temporary(1) as path:
            path.write_bytes(b"valid-fragment")
            with patch("videotranslator.recovery.stages.MAX_STAGE_RECOVERY_BYTES", 1):
                with self.assertRaises(OSError):
                    self.store.commit(0, path, self.validate)
        self.assertIsNone(self.store.load(0))
    def test_existing_fragment_not_overwritten(self):
        first = self.save()
        before = first.stat().st_mtime_ns
        self.assertEqual(self.save(), first)
        self.assertEqual(first.stat().st_mtime_ns,before)

if __name__ == "__main__":
    unittest.main()
