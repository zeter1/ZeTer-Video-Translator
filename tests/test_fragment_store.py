"""R7.2 storage contract tests; no GUI, models or real media."""
import hashlib
import json
import os
import shutil
from dataclasses import replace
from pathlib import Path
import tempfile
import threading
import unittest
from unittest.mock import patch

from videotranslator.core.cancel import CancelledError
from videotranslator.recovery.fragments import FragmentStore
from videotranslator.recovery.stages import _identity
from videotranslator.media.mix_plan import NeutralMixPlan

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
    def neutral_plan(self):
        # Synthetic bytes: actual WAV/MP4 validity remains the native media gate.
        return NeutralMixPlan(
            source_identity=tuple(_identity(self.source)),
            voice_identity=tuple(_identity(self.master)),
            audio_stream_index=None, audio_start=None, audio_offset=None,
            video_duration=2.0, final_duration=2.0, pauses=(), fps=25.0,
            pause_frames=(), keep_original=False, original_volume_pct=20,
            voice_volume_pct=100, requested_ducking=None, effective_ducking=False)

    def neutral_store(self, plan, *, root=None, master=None, source=None):
        return FragmentStore(root or self.root, source or self.source,
                             master or self.master,
                             dict(self.contract, neutral_mix_plan=plan.fragment_contract()),
                             self.intervals, self.cancel,
                             legacy_contract=dict(self.contract, neutral_mix_plan=plan.contract()))

    def test_neutral_fragment_reuses_after_runtime_and_master_relocation(self):
        plan = self.neutral_plan()
        self.store = self.neutral_store(plan)
        first = self.save()
        old_receipt = first.with_suffix(".json").read_bytes()
        new_root = self.base / "Перенос хранилища"
        shutil.copytree(self.root, new_root)
        new_master = self.base / "Перенос озвучки.wav"
        shutil.copy2(self.master, new_master)
        new_plan = replace(plan, voice_identity=tuple(_identity(new_master)))
        with self.assertRaises(ValueError):
            plan.assert_current(self.source, new_master)
        new_plan.assert_current(self.source, new_master)
        moved = self.neutral_store(new_plan, root=new_root, master=new_master)
        self.assertEqual(moved.contract_hash, self.store.contract_hash)
        self.assertEqual(moved.load(0), new_root / first.relative_to(self.root))
        self.assertEqual(moved.load(0).with_suffix(".json").read_bytes(), old_receipt)
        self.assertEqual(first.with_suffix(".json").read_bytes(), old_receipt)
        self.assertIsNone(moved.load(1))
        # Same-size different content must not reuse a receipt.
        new_master.write_bytes(b"MASTER")
        changed = replace(new_plan, voice_identity=tuple(_identity(new_master)))
        self.assertIsNone(self.neutral_store(changed, root=new_root, master=new_master).load(0))
        self.assertEqual(first.read_bytes(), b"valid-fragment")

    def test_neutral_legacy_checkpoint_kept_at_original_identity(self):
        plan = self.neutral_plan()
        self.store = FragmentStore(self.root, self.source, self.master,
                                   dict(self.contract, neutral_mix_plan=plan.contract()),
                                   self.intervals, self.cancel)
        first = self.save()
        original = first.with_suffix(".json").read_bytes()
        resumed = self.neutral_store(plan)
        self.assertEqual(resumed.load(0), first)
        self.assertEqual(resumed.contract_hash, self.store.contract_hash)
        self.assertEqual(first.with_suffix(".json").read_bytes(), original)
        # A portable checkpoint always wins when both keys exist.
        portable = FragmentStore(self.root, self.source, self.master,
                                 dict(self.contract, neutral_mix_plan=plan.fragment_contract()),
                                 self.intervals, self.cancel)
        self.store = portable
        new_first = self.save()
        self.assertNotEqual(first, new_first)
        self.assertEqual(self.neutral_store(plan).load(0), new_first)
        self.assertEqual(first.with_suffix(".json").read_bytes(), original)

    def test_neutral_relocation_does_not_relink_external_source(self):
        plan = self.neutral_plan()
        self.store = self.neutral_store(plan)
        first = self.save()
        other_source = self.base / "other.mp4"
        shutil.copy2(self.source, other_source)
        other_plan = replace(plan, source_identity=tuple(_identity(other_source)))
        self.assertIsNone(self.neutral_store(other_plan, source=other_source).load(0))
        self.source.unlink()
        with self.assertRaises(OSError):
            self.neutral_store(plan)
        self.assertEqual(first.read_bytes(), b"valid-fragment")

    def test_existing_fragment_not_overwritten(self):
        first = self.save()
        before = first.stat().st_mtime_ns
        self.assertEqual(self.save(), first)
        self.assertEqual(first.stat().st_mtime_ns,before)

if __name__ == "__main__":
    unittest.main()
