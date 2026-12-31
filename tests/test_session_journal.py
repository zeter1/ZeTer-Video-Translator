"""Read the actual diagnostic artifacts back from synthetic, private directories."""
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch, Mock
from zipfile import ZipFile

from videotranslator.diagnostics.problem_logger import ProblemLogger
from videotranslator.diagnostics.evidence import export_diagnostics, DiagnosticObserver


def read(path):
    return json.loads(path.read_text(encoding="utf-8"))


def rows(path):
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]


class SessionJournal(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix="Журнал тест ")
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        for name, value in (("get_problem_logs_dir", self.root), ("installed_package_versions", {}),
                            ("system_snapshot", {})):
            stub = patch("videotranslator.diagnostics.problem_logger." + name, return_value=value)
            stub.start()
            self.addCleanup(stub.stop)
        self.log = self.start()
        self.emit = self.log.event
        self.folder = self.log.session_dir

    def start(self):
        logger = ProblemLogger()
        self.addCleanup(logger.close)
        return logger

    def begin(self, name, task="job"):
        self.emit("batch_started", task_id=task, files_count=1, files=[name])
        self.emit("batch_file_started", file_index=1, input_path=name)
        self.emit("file_pipeline_started", input_path=name)

    def finish(self, name):
        self.emit("video_output_validation_passed", validation={"reason":"ok"})
        self.emit("video_publication", phase="saved")
        self.emit("file_pipeline_finished", final_path="out.mp4")
        self.emit("batch_file_finished", file_index=1, input_path=name, success=True)
        self.emit("batch_finished", successful=1, total=1)

    def test_isolate_files_and_repeated_attempts(self):
        for i, name in enumerate(("one.mp4", "two.mp4", "one.mp4")):
            self.begin(name, str(i))
            self.emit("fragment_fallback", "warning", "fallback", input_path=name)
            if not i:
                self.emit("pause_sync_quality_summary", pause_count=1, total_pause_sec=7.5, pause_ratio=.1)
            self.finish(name)
        self.log.close()
        s = read(self.log.summary_path)
        self.assertFalse(s["pause_sync"])
        cards = s["codex_analysis"]["issue_cards"]
        self.assertEqual(len(cards), 3)
        for card in cards:
            ev = card["confirmed_evidence"]
            self.assertEqual(ev["input_path"], ev["context"]["explicit_input_path"])
        f = read(self.folder / "files_summary.json")
        self.assertEqual(f["totals"]["succeeded"], 2)
        self.assertEqual(len({r["run_id"] for r in f["runs"]}), 3)
        self.assertEqual([r["attempt"] for r in f["runs"]], [1, 1, 2])
        self.assertEqual(len({e["run_id"] for e in rows(self.log.problem_path)}), 3)
        report = self.log.report_path.read_text(encoding="utf-8")
        self.assertNotIn("7.50с", report)
        self.assertIn("Итоги за сеанс", report)

    def test_first_failure_survives_noise_and_failed_write_is_zero(self):
        self.begin("one.mp4")
        broken = Mock()
        broken.write.side_effect = OSError(28, "private")
        with patch.object(self.log, "problem_file", broken):
            self.emit("file_pipeline_failed", "error", "failed")
        s = read(self.log.summary_path)
        self.assertEqual(s["codex_analysis"]["issue_cards"][0]["stored_samples"], 0)
        self.assertEqual(s["diagnostics_quality"]["integrity"], "degraded")
        self.assertEqual(read(self.folder / "diagnostic_health.json")["artifact"], "problems.jsonl")
        for i in range(25):
            self.emit("runtime_warning_log", "warning", "different " + chr(65+i))
        self.log.close()
        s = read(self.log.summary_path)
        self.assertEqual(s["codex_analysis"]["issue_cards"][0]["event"], "file_pipeline_failed")
        self.assertEqual(s["codex_analysis"]["issue_cards_omitted"], 16)
        self.assertEqual(read(self.root / "latest_error_session.json")["session_id"], self.log.session_id)

    def test_segment_recovery_needs_same_segment_and_run(self):
        self.begin("one.mp4")
        self.emit("translation_retry", "warning", segment_index=7, attempt=1)
        self.emit("translation_retry_recovered", segment_index=8, attempt=2)
        self.emit("translation_retry_recovered", segment_index=7, attempt=3)
        recovered_sequence = self.log.sequence
        self.finish("one.mp4")
        self.begin("two.mp4")
        self.emit("translation_retry", "warning", segment_index=7)
        self.emit("file_pipeline_cancelled", "warning")
        self.log.close()
        incidents = rows(self.folder / "incidents.jsonl")
        recovered = [r for r in incidents if r["outcome"] == "recovered"]
        self.assertEqual(len(recovered), 1)
        self.assertEqual(recovered[0]["sequence"], recovered_sequence)
        self.assertEqual(recovered[0]["segment_index"], 7)
        self.assertTrue(recovered[0]["history"])
        self.assertEqual(read(self.folder / "files_summary.json")["totals"]["cancelled"], 1)
        self.assertEqual(read(self.root / "latest_success_session.json")["session_id"], self.log.session_id)
        self.assertFalse((self.root / "latest_error_session.json").exists())

    def test_quality_timing_and_performance(self):
        from videotranslator.diagnostics.quality import translation_flags
        from videotranslator.speech.whisper import summarize_transcription_quality
        self.begin("one.mp4")
        self.emit("whisper_quality_summary", **summarize_transcription_quality([
            dict(text="PRIVATE", start=1.5, end=2, avg_logprob=-1.3)]))
        self.emit("translation_quality", **translation_flags([
            dict(source="PRIVATE", translated=text, start=i, end=i+1)
            for i, text in enumerate(["", "Same", "Same", "PRIVATE"])]))
        self.emit("tts_phrase_quality", tts_segment_index=1, original_start_sec=8, original_end_sec=9,
                  speed=1.28, effective_speed_limit=1.2, voice="A", pause_extra_sec=2.5)
        self.emit("tts_phrase_quality", tts_segment_index=2, voice="B")
        self.emit("tts_phrase_missing", "warning", tts_segment_index=3)
        self.emit("stage_finished", stage_number=4, elapsed_sec=12.4)
        self.emit("video_output_validation_failed", "warning", validation={"timing":{
            "video":{"start_time":0,"duration":13}, "audio":{"start_time":.3,"duration":14}}})
        self.emit("file_pipeline_failed", "error")
        self.log.close()
        q = rows(self.folder / "quality.jsonl")
        self.assertNotIn("PRIVATE", json.dumps(q))
        self.assertEqual([x["kind"] for x in q[:4]], ["asr_low_confidence", "translation_missing",
                         "adjacent_translation_repeat", "unchanged_translation"])
        self.assertEqual(q[0]["start"], 1.5)
        self.assertEqual(q[4]["flags"], ["speech_speed_over_limit", "long_pause"])
        self.assertEqual(q[5]["flags"], ["voice_changed"])
        self.assertEqual(q[6]["flags"], ["speech_missing"])
        self.assertEqual(q[7]["audio_minus_video_end_sec"], 1.3)
        self.assertEqual(read(self.folder / "files_summary.json")["slowest"][0]["seconds"], 12.4)

    def test_progress_snapshot_does_not_count_heartbeats_as_advances(self):
        self.begin("one.mp4")
        observer = DiagnosticObserver(self.log)
        actual = []
        with patch("videotranslator.diagnostics.evidence.gpu_snapshot", return_value={}), \
                patch("videotranslator.diagnostics.evidence.resource_snapshot", return_value={}), \
                patch.object(observer, "_write", side_effect=actual.append), \
                patch("videotranslator.diagnostics.progress.time.monotonic", return_value=100) as clock:
            self.emit("video_encoder_attempt_started")
            self.emit("video_encode_progress", frame=100, output_size=500)
            observer.sample()
            clock.return_value = 140
            self.emit("activity_heartbeat", operation="ffmpeg")
            self.emit("video_encode_progress", frame=100, output_size=500)
            observer.sample()
            self.emit("video_encode_progress", frame=101, output_size=525)
            observer.sample()
            self.emit("file_pipeline_cancelled", "warning")
            observer.sample()
        self.assertEqual(actual[1]["processing"]["seconds_without_observed_progress"], 40)
        self.assertEqual(actual[1]["processing"]["output_growth_bytes"], 0)
        self.assertEqual(actual[2]["processing"]["output_growth_bytes"], 25)
        self.assertEqual(actual[2]["processing"]["seconds_without_observed_progress"], 0)
        self.assertNotIn("processing", actual[3])

    def test_zip_cross_day_paths_and_pseudonyms(self):
        a = r"G:\Личные видео\sample-secret.mp4"
        b = r"\\server\privatefiles\sample-secret.mp4"
        self.begin(a)
        self.emit("file_pipeline_waiting")
        with patch("videotranslator.diagnostics.problem_logger.diagnostic_day", return_value="2099-12-30"):
            self.begin(b)
            self.emit("external_problem", "error", "ошибка sample-secret.mp4", command=["ffmpeg", "-i", a.lower().replace("\\","/")],
                      stream={b: {"source_text":"PRIVATE", "cookie":"PRIVATE"}}, input_path=b,
                      exception={"traceback": "File " + b + "\nRuntimeError"})
            self.log.close()
        (self.folder / "fatal_python.log").write_text("Aborted\n" + a, encoding="utf-8")
        target = self.root / "test.zip"
        export_diagnostics(self.root, self.log.session_id, target)
        with ZipFile(target) as z:
            blob = b"".join(z.read(n) for n in z.namelist()).decode()
            for word in ("sample-secret", "privatefiles", "Личные видео", "PRIVATE"):
                self.assertNotIn(word, blob)
            self.assertIn("Aborted", blob)
            error = json.loads(z.read("2099-12-30/problems.jsonl"))
            self.assertEqual(error["details"]["command"][-1], "VIDEO_001")
            self.assertEqual(error["details"]["input_path"], "VIDEO_002")
        self.assertEqual(rows(self.log.problem_path)[0]["details"]["input_path"], b)

    def test_interrupted_session_and_clean_restart(self):
        self.begin("one.mp4")
        self.emit("stage_started", stage_number=2)
        sid = self.log.session_id
        self.log.file.close()
        self.log.problem_file.close()
        with patch("videotranslator.diagnostics.problem_logger.interruption_evidence",
                   return_value={"process_presence":"absent"}):
            second = self.start()
        second.close()
        self.assertEqual(read(self.root / "latest_interrupted_session.json")["session_id"], sid)
        self.assertEqual(read(self.root / "latest_session.json")["session_id"], second.session_id)
        self.assertFalse((self.root / "latest_success_session.json").exists())

    def test_verified_fallback_then_idle_and_pointer_failure(self):
        self.begin("one.mp4")
        self.emit("video_encoder_attempt_failed", "warning", return_code=1)
        self.emit("video_encoder_attempt_started", attempt=2)
        self.finish("one.mp4")
        self.log.close()
        sid = self.log.session_id
        previous = read(self.root / "latest_success_session.json")
        self.assertEqual(previous["session_id"], sid)
        self.assertEqual(read(self.folder / "files_summary.json")["runs"][0]["recovered"], 1)
        self.assertEqual(read(self.log.summary_path)["codex_analysis"]["issue_cards"][0]["outcome"], "recovered")
        second = self.start()
        second.event("file_pipeline_started", input_path="other.mp4")
        second.event("video_output_validation_passed")
        second.event("video_publication", phase="saved")
        import os
        replace = os.replace
        def fail(src, dest):
            if Path(dest).name == "latest_success_session.json":
                raise OSError(28, "disk full")
            replace(src, dest)
        with patch("videotranslator.core.io.os.replace", side_effect=fail):
            second.event("file_pipeline_finished")
            self.assertEqual(read(self.root / "latest_success_session.json"), previous)
            self.assertEqual(read(second.session_dir / "diagnostic_health.json")["artifact"],
                             "latest_success_session.json")
        second.close()
        self.assertEqual(read(self.root / "latest_success_session.json")["session_id"], second.session_id)
        self.assertEqual(read(second.summary_path)["diagnostics_quality"]["integrity"], "degraded")

    def test_same_retry_on_two_phrases_keeps_changed_voice(self):
        self.begin("one.mp4")
        for idx in (1, 2):
            self.emit("tts_retry", "warning", tts_segment_index=idx)
        self.emit("tts_phrase_quality", tts_segment_index=1, provider="piper")
        self.emit("tts_phrase_quality", tts_segment_index=2, provider="edge_tts")
        self.finish("one.mp4")
        card = read(self.log.summary_path)["codex_analysis"]["issue_cards"][0]
        self.assertEqual(card["outcome"], "impact")
        self.assertEqual(card["outcome_segment"], 1)
        self.assertEqual(card["occurrences_total"], 2)

    def test_missing_and_verified_existing_do_not_inherit_the_previous_output(self):
        self.begin("one.mp4")
        self.emit("translation_segment_deferred", "warning", segment_index=8)
        self.emit("translation_deferred_recovered", segment_index=8)
        self.finish("one.mp4")
        self.emit("batch_started", task_id="other", files=["two.mp4", "three.mp4"])
        self.emit("batch_file_finished", "warning", input_path="two.mp4", file_index=1,
                  file_status="missing", success=False, missing=True)
        s = read(self.log.summary_path)
        self.assertEqual(s["current_file"]["status"], "missing")
        self.assertEqual(s["current_file"]["output_path"], "")
        self.emit("batch_file_finished", input_path="three.mp4", output_path="ok.mp4",
                  file_index=2, success=True, resumed_verified_output=True)
        self.log.close()
        runs = read(self.folder / "files_summary.json")["runs"]
        self.assertEqual([r["status"] for r in runs], ["succeeded", "missing", "succeeded"])
        self.assertEqual(runs[0]["recovered"], 1)
        self.assertEqual(read(self.log.summary_path)["current_file"]["output_path"], "ok.mp4")

    def test_concurrent_recording_chain_sampling_and_limits(self):
        from concurrent.futures import ThreadPoolExecutor
        from videotranslator.diagnostics.problem_logger import STREAM_LIMITS
        self.begin("one.mp4")
        with ThreadPoolExecutor(4) as pool:
            list(pool.map(lambda i: self.emit("translation_progress", processed=i), range(30)))
        try:
            try:
                raise ValueError("inner")
            except ValueError as exc:
                raise RuntimeError("outer") from exc
        except RuntimeError as exc:
            self.log.write_exception("file_pipeline_failed", exc)
        self.emit("large_record", samples=["x"*5000]*150)
        with patch.dict(STREAM_LIMITS, {"events.jsonl": 1}):
            self.emit("stage_started", stage_number=5)
        self.log.close()
        events = rows(self.log.path)
        self.assertTrue(next(e for e in events if e["event"] == "large_record")["truncated"])
        seq = [e["sequence"] for e in events]
        self.assertEqual(seq, sorted(set(seq)))
        err = rows(self.log.problem_path)[0]["details"]["exception"]
        self.assertEqual([c["type"] for c in err["chain"]], ["RuntimeError", "ValueError"])
        self.assertIn("ValueError", err["traceback"])
        s = read(self.log.summary_path)
        self.assertEqual(s["diagnostics_quality"]["dropped_by_stream"]["events.jsonl"], 1)
        self.assertEqual(s["diagnostics_quality"]["integrity"], "degraded")
        self.assertEqual(s["file_results"]["totals"], {"failed":1})
        self.assertEqual(s["event_counts_by_event"]["translation_progress"], 30)

    def test_health_failure_does_not_turn_into_clean_success(self):
        self.begin("one.mp4")
        with patch("videotranslator.diagnostics.problem_analysis.atomic_write_json", side_effect=OSError(28, "failure")), \
                patch.object(self.log, "_room_for_details", 1):
            self.emit("tts_phrase_missing", "warning", tts_segment_index=1)
        self.emit("file_pipeline_finished")
        self.log.close()
        s = read(self.log.summary_path)
        self.assertTrue(s["diagnostics_quality"]["health_marker_failed"])
        self.assertEqual(s["diagnostics_quality"]["integrity"], "degraded")
        self.assertNotIn("latest_success_session.json", [p.name for p in self.root.iterdir()])
