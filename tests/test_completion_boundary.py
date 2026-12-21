import tempfile
import unittest
from pathlib import Path
from unittest import mock

import test_task_queue_pass12 as base
from videotranslator.ui import batch_worker as bw
from videotranslator.recovery.batch import create_batch_recovery_state, load_batch_recovery_state, save_batch_recovery_state
from videotranslator.media.final_video import publish_video_candidate

class CompletionBoundaryTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.source = self.root / "source.mp4"
        self.source.write_bytes(b"input video")
        self.output = self.root / "source_TR.mp4"
        self.state_path = self.root / "batch.json"
        self.batch = create_batch_recovery_state([str(self.source)], str(self.root), {"model":"small"})
        self.entry = self.batch["files"][0]
        self.entry.update(status="processing", output_path=str(self.output))
        self.calls = []

    def run_worker(self, batch, process, save=None):
        calls = self.calls
        class Translator:
            def __init__(self, *args, **kwargs):
                pass
            def process(self, source, output, *args, **kwargs):
                calls.append(output)
                return process(source, output)
        harness = base.BatchWorkerPass12Tests.Harness()
        with mock.patch.object(bw, "VideoTranslator", Translator), \
             mock.patch.object(bw, "save_batch_recovery_state", side_effect=save or (lambda state: save_batch_recovery_state(state, self.state_path))), \
             mock.patch.object(bw, "find_ffmpeg", return_value="ffmpeg"), \
             mock.patch.object(bw, "find_ffprobe", return_value="ffprobe"), \
             mock.patch.object(bw, "output_has_video_and_audio", return_value=True):
            harness._worker(batch, str(self.root), "voice", "small", False, 15, {"suffix":"_TR"}, False, {})
        return harness

    def publish(self, source, output):
        candidate = self.root / "candidate.mp4"
        candidate.write_bytes(b"validated output")
        publish_video_candidate(str(candidate), output, lambda _: True)
        return True

    def test_foreign_valid_output_is_not_adopted(self):
        self.output.write_bytes(b"foreign video")
        self.run_worker(self.batch, self.publish)
        self.assertEqual(len(self.calls), 1)
        self.assertNotEqual(self.calls[0], str(self.output))
        self.assertEqual(self.output.read_bytes(), b"foreign video")

    def test_publish_before_success_recovered_from_persisted_receipt(self):
        def interrupted(source, output):
            self.publish(source, output)
            # Snapshot before the worker returns; simulate process loss at this boundary.
            self.interrupted = load_batch_recovery_state(self.state_path)
            raise RuntimeError("interrupted")
        self.run_worker(self.batch, interrupted)
        self.assertEqual(self.interrupted["files"][0]["status"], "processing")
        self.assertIn("completion_receipt", self.interrupted["files"][0])
        self.calls.clear()
        self.run_worker(self.interrupted, lambda *_: self.fail("unexpected re-encode"))
        self.assertEqual(self.calls, [])
        self.assertEqual(self.interrupted["files"][0]["status"], "succeeded")

    def test_failed_intent_save_does_not_publish(self):
        def save(state):
            if state["files"][0].get("completion_receipt"):
                raise OSError("injected disk failure")
            save_batch_recovery_state(state, self.state_path)
        self.run_worker(self.batch, self.publish, save=save)
        self.assertFalse(self.output.exists())
        self.assertEqual(self.entry["status"], "failed")
        self.assertEqual((self.root / "candidate.mp4").read_bytes(), b"validated output")

    def test_changed_output_is_not_recovered(self):
        def interrupted(source, output):
            self.publish(source, output)
            self.interrupted = load_batch_recovery_state(self.state_path)
            raise RuntimeError("interrupted")
        self.run_worker(self.batch, interrupted)
        self.output.unlink()
        self.output.write_bytes(b"foreign video")
        self.calls.clear()
        self.run_worker(self.interrupted, self.publish)
        self.assertEqual(len(self.calls), 1)
        self.assertNotEqual(self.calls[0], str(self.output))
        self.assertEqual(self.output.read_bytes(), b"foreign video")

class PrimaryQueueBoundaryTests(CompletionBoundaryTests):
    def setUp(self):
        super().setUp()
        self.queue_path = self.root / "queue.json"
        self.checkpoint_dir = self.root / "owned-store"
        self.checkpoint_dir.mkdir()
        self.checkpoint = self.checkpoint_dir / "asr.json"
        self.checkpoint.write_bytes(b"checkpoint")
        self.sentinel = self.checkpoint_dir / "unrelated.txt"
        self.sentinel.write_bytes(b"keep")

    def run_queue(self, batch, process, fail=None, shared=False, stale=False):
        import threading
        from videotranslator.ui import tasks as ui_tasks
        from videotranslator.recovery import tasks as recovery
        from copy import deepcopy
        calls = self.calls
        class Translator:
            def __init__(self, *args, **kwargs):
                pass
            def process(self, source, output, *args, **kwargs):
                calls.append(output)
                return process(source, output)
        class Harness(base.BatchWorkerPass12Tests.Harness, ui_tasks.UITasksMixin):
            def _task_worker_file_started(self, *args):
                pass
        h = Harness()
        h._task_queue_lock = threading.RLock()
        h._task_queue_state = recovery.create_task_queue_state()
        task = recovery.create_translation_task(batch)
        task["status"] = "running"
        h._task_queue_state["tasks"].append(task)
        if shared:
            other = recovery.create_translation_task(create_batch_recovery_state([str(self.source)], str(self.root), {}))
            h._task_queue_state["tasks"].append(other)
        h._task_queue_dirty = False
        h._active_task_id = "newer-task" if stale else task["task_id"]
        h._closing = False
        def save(state):
            row = state["tasks"][0]["batch_state"]["files"][0]
            if fail and fail(row):
                raise OSError("primary queue failure")
            recovery.save_task_queue_state(state, self.queue_path)
        with mock.patch.object(bw, "VideoTranslator", Translator), \
             mock.patch.object(bw, "save_batch_recovery_state", side_effect=lambda state: save_batch_recovery_state(state, self.state_path)), \
             mock.patch.object(ui_tasks, "save_task_queue_state", side_effect=save), \
             mock.patch.object(bw, "find_ffmpeg", return_value="ffmpeg"), \
             mock.patch.object(bw, "find_ffprobe", return_value="ffprobe"), \
             mock.patch.object(bw, "output_has_video_and_audio", return_value=True):
            h._worker(batch, str(self.root), "voice", "small", False, 15, {"suffix":"_TR"}, False, {})
        return h

    def publish_and_register(self, source, output):
        from videotranslator.recovery.completion import register_checkpoint_cleanup
        self.publish(source, output)
        register_checkpoint_cleanup(self.checkpoint_dir, [self.checkpoint])
        return True

    def test_primary_intent_failure_does_not_publish(self):
        self.run_queue(self.batch, self.publish_and_register, fail=lambda row: bool(row.get("completion_receipt")))
        self.assertFalse(self.output.exists())
        self.assertTrue(self.checkpoint.exists())

    def test_primary_success_commit_failure_keeps_checkpoint_and_receipt(self):
        from videotranslator.recovery import tasks as recovery
        self.run_queue(self.batch, self.publish_and_register, fail=lambda row: row["status"] == "succeeded")
        self.assertTrue(self.output.exists())
        self.assertTrue(self.checkpoint.exists())
        saved = recovery.load_task_queue_state(self.queue_path)["tasks"][0]["batch_state"]
        self.assertEqual(saved["files"][0]["status"], "processing")
        self.assertIn("completion_receipt", saved["files"][0])
        self.assertNotEqual(saved["status"], "completed")
        self.calls.clear()
        self.run_queue(saved, lambda *_: self.fail("unexpected re-encode"))
        self.assertEqual(self.calls, [])
        self.assertEqual(saved["files"][0]["status"], "succeeded")

    def test_cleanup_after_durable_commit_preserves_sentinel(self):
        self.run_queue(self.batch, self.publish_and_register)
        self.assertEqual(self.entry["status"], "succeeded")
        self.assertFalse(self.checkpoint.exists())
        self.assertEqual(self.sentinel.read_bytes(), b"keep")

    def test_shared_pending_checkpoint_is_retained(self):
        self.run_queue(self.batch, self.publish_and_register, shared=True)
        self.assertEqual(self.entry["status"], "succeeded")
        self.assertTrue(self.checkpoint.exists())

    def test_late_worker_cannot_publish(self):
        self.run_queue(self.batch, self.publish_and_register, stale=True)
        self.assertFalse(self.output.exists())
        self.assertTrue(self.checkpoint.exists())

    def test_changed_checkpoint_after_snapshot_is_retained(self):
        def changed(source, output):
            self.publish_and_register(source, output)
            self.checkpoint.write_bytes(b"changed by another owner")
            return True
        self.run_queue(self.batch, changed)
        self.assertEqual(self.checkpoint.read_bytes(), b"changed by another owner")

    def test_passthrough_receipt_survives_missing_source(self):
        from videotranslator.recovery.completion import prepare_publication
        alternate = self.root / "moved.mkv"
        def interrupted(source, output):
            prepare_publication(source, str(alternate), "passthrough")
            Path(source).rename(alternate)
            self.interrupted = load_batch_recovery_state(self.state_path)
            raise RuntimeError("interrupted")
        self.run_worker(self.batch, interrupted)
        self.assertFalse(self.source.exists())
        self.calls.clear()
        self.run_worker(self.interrupted, lambda *_: self.fail("unexpected re-encode"))
        self.assertEqual(self.calls, [])
        self.assertEqual(self.interrupted["files"][0]["output_path"], str(alternate))
        self.assertEqual(self.interrupted["files"][0]["status"], "succeeded")

    def test_settings_change_rejects_receipt(self):
        def interrupted(source, output):
            self.publish(source, output)
            self.interrupted = load_batch_recovery_state(self.state_path)
            raise RuntimeError("interrupted")
        self.run_worker(self.batch, interrupted)
        self.interrupted["settings"]["model"] = "large"
        self.calls.clear()
        self.run_worker(self.interrupted, self.publish)
        self.assertEqual(len(self.calls), 1)
        self.assertNotEqual(self.calls[0], str(self.output))
