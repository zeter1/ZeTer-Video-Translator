"""Regression for a fresh model cache, no console and cancellation."""
import hashlib
import io
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock
from videotranslator.core.cancel import CancelledError
from videotranslator.speech import whisper as w


class Response(io.BytesIO):
    def __init__(self, data):
        super().__init__(data)
        self.headers = {"Content-Length": str(len(data))}


class WhisperDownloadTests(unittest.TestCase):
    def test_fresh_cache_without_stderr_and_verified_progress(self):
        data = b"checkpoint fixture" * 100
        sha = hashlib.sha256(data).hexdigest()
        events = []
        with tempfile.TemporaryDirectory() as folder, mock.patch("sys.stderr", None):
            with mock.patch.object(w.urllib.request, "urlopen", return_value=Response(data)) as get:
                path = w._ensure_model_checkpoint("https://example.invalid/" + sha + "/base.pt",
                    Path(folder), threading.Event(), lambda *a, **k: events.append((a, k)), time.monotonic()+10)
                self.assertEqual(path.read_bytes(), data)
                w._ensure_model_checkpoint("https://example.invalid/" + sha + "/base.pt",
                    Path(folder), threading.Event(), lambda *a, **k: None, time.monotonic()+10)
                self.assertEqual(get.call_count, 1)
            self.assertTrue(any(k.get("bytes_received") == len(data) for _, k in events))
            self.assertFalse(list(Path(folder).glob("*.part")))

    def test_cancel_during_read_preserves_old_checkpoint(self):
        data = b"fixture"
        sha = hashlib.sha256(data).hexdigest()
        cancel = threading.Event()
        class CancelResponse(Response):
            def read1(self, size):
                cancel.set()
                return super().read1(size)
        with tempfile.TemporaryDirectory() as folder:
            target = Path(folder)/"base.pt"
            target.write_bytes(b"old")
            with mock.patch.object(w.urllib.request, "urlopen", return_value=CancelResponse(data)):
                with self.assertRaises(CancelledError):
                    w._ensure_model_checkpoint("https://example.invalid/"+sha+"/base.pt",
                        Path(folder), cancel, lambda *a, **k: None, time.monotonic()+10)
            self.assertEqual(target.read_bytes(), b"old")
            self.assertFalse(list(Path(folder).glob("*.part")))

    def test_invalid_hash_does_not_publish(self):
        with tempfile.TemporaryDirectory() as folder:
            with mock.patch.object(w.urllib.request, "urlopen", side_effect=lambda *a, **k: Response(b"bad")), mock.patch.object(w, "WHISPER_DOWNLOAD_ATTEMPTS", 1):
                with self.assertRaisesRegex(w.WhisperModelError, "checksum"):
                    w._ensure_model_checkpoint("https://example.invalid/"+("0"*64)+"/base.pt",
                        Path(folder), threading.Event(), lambda *a, **k: None, time.monotonic()+10)
            self.assertFalse((Path(folder)/"base.pt").exists())

    def test_blocked_model_load_can_cancel(self):
        cancel = threading.Event()
        entered = threading.Event()
        release = threading.Event()
        def block(*args):
            entered.set()
            release.wait(5)
            return object()
        def trigger():
            entered.wait(3)
            cancel.set()
        timer = threading.Thread(target=trigger, daemon=True)
        timer.start()
        try:
            with mock.patch.object(w, "_load_model_worker", side_effect=block), mock.patch.object(w, "is_cuda_available", return_value=False):
                start = time.monotonic()
                with self.assertRaises(CancelledError):
                    w.get_whisper_model("synthetic-cancel", cancel_event=cancel)
                self.assertLess(time.monotonic()-start, 3)
        finally:
            release.set()
            self.assertTrue(w._whisper_lock.acquire(timeout=3))
            w._whisper_lock.release()
            timer.join(3)
        self.assertNotIn(("synthetic-cancel", "cpu"), w._whisper_cache)

    def test_summary_preserves_failure_evidence_and_recovers(self):
        import json
        import video_translator as vt
        with tempfile.TemporaryDirectory() as folder, mock.patch.object(vt, "get_problem_logs_dir", return_value=Path(folder)):
            logger = vt.ProblemLogger()
            try:
                logger.event("whisper_model_preparation_started", model="base")
                logger.event("whisper_model_download_failed", level="warning", model="base", attempt=1,
                    failure_kind="whisper_model_io_timeout", bytes_received=123, will_retry=True)
                logger.event("whisper_model_download_started", model="base", attempt=2)
                logger.event("whisper_model_download_verified", model="base", bytes_received=456, integrity="sha256_verified")
                logger.event("whisper_model_ready", model="base", device="cpu")
            finally:
                logger.close()
            summary = json.loads(logger.summary_path.read_text(encoding="utf-8"))
            self.assertEqual(summary["whisper_model"]["last_event"], "whisper_model_ready")
            self.assertEqual(summary["whisper_model"]["integrity"], "sha256_verified")
            self.assertNotIn("failure_kind", summary["whisper_model"])
            self.assertIn("whisper_model_io_timeout", logger.problem_path.read_text(encoding="utf-8"))
            self.assertIn("Whisper:", logger.report_path.read_text(encoding="utf-8"))
