"""Verify the journal as read back from disk, including real callback wiring and disk errors."""
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch
from zipfile import ZipFile

import video_translator as vt
from videotranslator.diagnostics.evidence import export_diagnostics


class AssemblyLogs(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        with patch.object(vt, "get_problem_logs_dir", return_value=self.root):
            self.log = vt.ProblemLogger()
        self.addCleanup(self.log.close)
        self.tx = object.__new__(vt.VideoTranslator)
        self.tx.problem_cb = self.log.event
        self.tx.current_input_path = "private-example.mp4"
        self.tx.current_stage = "test"

    def test_validation_failure_after_full_encode_survives_next_files_and_export(self):
        emit = self.tx._problem
        emit("batch_file_started", file_index=2)
        emit("file_pipeline_started", settings=dict(result_mode="both", subtitle_format="burn",
                                                   audio=dict(speech_speed_limit=1.15)))
        emit("whisper_quality_summary", stage="asr", engine="whisper")
        self.assertEqual(self.log._summary["asr_quality"]["stage"], "asr")
        emit("tts_phrase_quality", stage="tts", speed=1.13, tts_segment_index=1)
        emit("tts_phrase_quality", stage="tts", speed=1.0, tts_segment_index=2)
        emit("stage_finished", stage_number=4, elapsed_sec=205)
        emit("stage_started", stage_number=5)
        emit("final_video_timing_expectation", expected_video_duration_sec=6420, expected_audio_duration_sec=6420,
             pause_count=34, effective_video_pause_sec=7.1)
        emit("video_encoder_attempt_started", encoder_name="libx264", attempt=1, timeout_sec=10000)
        for i in range(35):
            emit("video_encode_progress", encoded_seconds=6386+i, speed="25.7x", frame=i, processing_percent=99)
        emit("video_output_validation_started", return_code=0)
        emit("video_output_validation_failed", level="warning", return_code=0, validation={
             "reason": "video_duration_mismatch", "checks": [dict(stream="video", actual_duration=6419.5)],
             "timing": {"video": dict(start_time=0, duration=6419.5), "audio": dict(start_time=.1, duration=6419.9)}})
        emit("file_pipeline_failed", level="error", exception={"type":"RuntimeError"})
        # The session is still open. No manual export or shutdown has run.
        immediate = json.loads(self.log.summary_path.read_text(encoding="utf-8"))
        self.assertEqual(immediate["last_failed_assembly"]["phase"], "validate")
        self.assertIn("Последний сбой", self.log.report_path.read_text(encoding="utf-8"))
        self.assertIn("file_pipeline_failed", self.log.problem_path.read_text(encoding="utf-8"))
        for _ in range(10):
            emit("file_pipeline_started")
            emit("file_pipeline_waiting")
        self.log.close()
        import videotranslator
        self.assertEqual(videotranslator.__version__, vt.APP_DIAGNOSTIC_VERSION)
        self.assertIn(vt.APP_DIAGNOSTIC_VERSION, self.log.report_path.read_text(encoding="utf-8"))
        saved = json.loads(self.log.summary_path.read_text(encoding="utf-8"))
        self.assertEqual(len(saved["assemblies"]), 8)
        self.assertEqual(saved["assemblies"][-1]["status"], "waiting")
        failure = saved["last_failed_assembly"]
        self.assertEqual((failure["file_index"], failure["phase"], failure["max_speech_speed"]), (2, "validate", 1.13))
        self.assertNotIn("private-example", json.dumps(failure))
        attempt = failure["attempts"][0]
        self.assertEqual(attempt["progress"]["encode_speed_x"], 25.7)
        self.assertEqual(attempt["progress"]["encoded_seconds"], 6420)
        self.assertEqual(attempt["validation"]["measured"]["audio_minus_video_end_sec"], .5)
        self.assertEqual(attempt["return_code"], 0)
        self.assertIn("Последний сбой", self.log.report_path.read_text(encoding="utf-8"))
        dest = self.root / "logs.zip"
        export_diagnostics(self.root, self.log.session_id, dest)
        with ZipFile(dest) as z:
            data = json.loads(z.read(next(n for n in z.namelist() if n.endswith("/summary.json"))))
        self.assertEqual(data["last_failed_assembly"], failure)

    def test_failed_attempt_does_not_make_retry_a_failed_file(self):
        emit = self.tx._problem
        emit("file_pipeline_started")
        emit("video_encoder_attempt_started", attempt=1)
        emit("video_encoder_attempt_failed", level="warning", return_code=1)
        emit("video_encoder_attempt_started", attempt=2)
        emit("video_output_validation_passed", return_code=0, validation={"reason":"ok"})
        emit("video_publication", phase="saved", candidate_bytes=45000)
        emit("file_pipeline_finished")
        item = self.log._summary["assemblies"][-1]
        self.assertEqual(item["status"], "finished")
        self.assertEqual([a["return_code"] for a in item["attempts"]], [1, 0])
        self.assertNotIn("last_failed_assembly", self.log._summary)
        self.assertEqual(self.log._problem_family("fragment_timeout", {}), "external_process")

    def test_encode_timeout_preserves_reason_before_terminal_failure(self):
        import subprocess
        from videotranslator.media import process
        self.log.event("file_pipeline_started")
        self.log.event("video_encoder_attempt_started", encoder_name="test")
        fake = Mock()
        fake.communicate.return_value = ("", "encoding stopped")
        with patch.object(process.subprocess, "Popen", return_value=fake), self.assertRaises(subprocess.TimeoutExpired):
            process.run_subprocess(["ffmpeg", "-progress", str(self.root/"progress.txt"), "out.mp4"],
                                   timeout=0, heartbeat_cb=self.tx._problem)
        fake.kill.assert_called_once()
        self.log.event("file_pipeline_failed", level="error")
        attempt = self.log._summary["last_failed_assembly"]["attempts"][0]
        self.assertEqual(attempt["timeout"]["failure_kind"], "deadline")
        self.assertFalse(attempt["timeout"]["near_end"])
        self.assertEqual(self.log._problem_family("video_encode_timeout", {}), "external_process")
        self.assertEqual(self.log._problem_family("file_pipeline_failed", {
            "stage": "final_video_assembly", "exception": {"category":"timeout"}}), "external_process")
        self.assertEqual(self.log._problem_family("network_timeout", {}), "network")
        cards = self.log._summary["codex_analysis"]["issue_cards"]
        self.assertTrue(any(c["playbook"] == "video_assembly_timeout" for c in cards))

    def test_failed_task_exports_its_own_session_after_restart(self):
        from videotranslator.ui.app import App
        from videotranslator.ui.task_details import build_task_details_snapshot
        from videotranslator.recovery.tasks import create_translation_task, _normalize_task
        from videotranslator.ui.desktop import Desktop
        first = self.log
        first.event("file_pipeline_started")
        first.event("file_pipeline_failed", level="error")
        first.close()
        with patch.object(vt, "get_problem_logs_dir", return_value=self.root):
            second = vt.ProblemLogger()
        self.addCleanup(second.close)
        task = create_translation_task(dict(files=[], diagnostic_session_id=first.session_id))
        task["status"] = "failed"
        task = _normalize_task(json.loads(json.dumps(task)))
        self.assertTrue(build_task_details_snapshot(task)["task_diagnostics"])
        app = object.__new__(App)
        app._task_snapshot = Mock(return_value=task)
        app._diagnostic_export_running = False
        app.root = None
        app.problem_logger = second
        app._safe_after = lambda delay, f, *args: f(*args)
        desktop = object.__new__(Desktop)
        desktop.app = app
        dest = self.root / "failed.zip"
        with patch("videotranslator.ui.app.threading.Thread", side_effect=lambda **kw: Mock(start=kw["target"])), \
                patch("tkinter.messagebox.askyesno", return_value=True), patch("tkinter.messagebox.showinfo"), \
                patch("tkinter.filedialog.asksaveasfilename", return_value=str(dest)) as choose, \
                patch("videotranslator.ui.app.previous_diagnostic_session") as previous:
            desktop.on_command("exportDiagnostics", task["task_id"])
            previous.assert_not_called()
            self.assertFalse(app._diagnostic_export_running)
            with ZipFile(dest) as z:
                self.assertEqual(json.loads(z.read("export_manifest.json"))["session_id"], first.session_id)
            task["batch_state"]["diagnostic_session_id"] = "../invalid"
            desktop.on_command("exportDiagnostics", task["task_id"])
            choose.assert_called_once()

    def test_write_failures_visible_without_error_payload(self):
        broken = Mock(closed=False)
        broken.write.side_effect = OSError(28, "private-error")
        with patch.object(self.log, "file", broken):
            self.log.event("stage_started", stage_number=3)
        marker = self.log.session_dir / "diagnostic_health.json"
        self.assertEqual(json.loads(marker.read_text(encoding="utf-8"))["artifact"], "events.jsonl")
        with patch("videotranslator.diagnostics.summary_update.atomic_write_json", side_effect=OSError(28,"private-error")):
            self.log.event("stage_started", stage_number=4)
        self.assertEqual(json.loads(marker.read_text(encoding="utf-8"))["artifact"], "summary.json")
        self.log.event("stage_finished", stage_number=4)
        self.log.close()
        summary = self.log.summary_path.read_text(encoding="utf-8")
        self.assertNotIn("private-error", summary+marker.read_text(encoding="utf-8"))
        self.assertEqual(json.loads(summary)["diagnostics_quality"]["write_failures"], 2)
