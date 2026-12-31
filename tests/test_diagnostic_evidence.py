"""Offline diagnostics regressions; no GUI, media, model or network."""
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
import zipfile

from videotranslator.diagnostics.evidence import (
    DiagnosticObserver, build_identity, export_diagnostics, source_location, share_value,
)


class EvidenceTests(unittest.TestCase):
    def test_source_location_has_no_local_prefix(self):
        self.assertEqual(source_location(r"C:\Users\Name\repo\videotranslator\ui\app.py", "_problem", 42),
                         {"file": "videotranslator/ui/app.py", "function": "_problem", "line": 42})
        self.assertIsNone(source_location("C:/unrelated/example.py", "foo", 1))

    def test_embedded_build_and_source_head(self):
        with TemporaryDirectory() as root:
            directory = Path(root)
            sha = "a" * 40
            (directory / ".git").mkdir()
            (directory / ".git" / "HEAD").write_text(sha, encoding="utf-8")
            self.assertEqual(build_identity(directory, directory, "test")["git_sha"], sha)
            (directory / "zeter_build_info.json").write_text(json.dumps({"git_sha": sha, "dirty": False}), encoding="utf-8")
            with patch("sys.frozen", True, create=True):
                value = build_identity(directory, directory, "test")
            self.assertEqual(value["source"], "embedded_build_manifest")
            self.assertFalse(value["dirty"])

    def test_observer_reports_and_recovers_without_logger_lock(self):
        from types import SimpleNamespace
        with TemporaryDirectory() as root:
            clock = [0]
            logger = SimpleNamespace(root_dir=Path(root), session_id="20261231_100000_000001_123")
            observer = DiagnosticObserver(logger, hang_seconds=30, clock=lambda: clock[0])
            rows = []
            with patch.object(observer, "_write", side_effect=rows.append), patch(
                "videotranslator.diagnostics.evidence.resource_snapshot", return_value={}
            ), patch("videotranslator.diagnostics.evidence.gpu_snapshot", return_value={}):
                clock[0] = 31
                observer.sample()
                clock[0] = 50
                observer.sample()
                observer.pulse()
                observer.sample()
            self.assertEqual([x["event"] for x in rows],
                             ["ui_unresponsive", "resource_sample", "ui_responsive_again"])
            self.assertIn("stacks", rows[0])

    def test_observer_uses_detached_snapshot_and_preserves_capture_time(self):
        from types import SimpleNamespace
        from threading import Thread
        from videotranslator.diagnostics.evidence import queue_evidence
        with TemporaryDirectory() as root:
            directory = Path(root)
            logger = SimpleNamespace(root_dir=directory, session_id="20261231_100000_000001_123")
            observer = DiagnosticObserver(logger)
            snapshot = queue_evidence({"tasks": [{"id": "job1", "status": "running"}]})
            observer.offer_queue_snapshot(snapshot)
            snapshot["tasks"][0]["status"] = "mutated_after_publish"
            observer.offer_queue_snapshot({"status": "queue_lock_busy"})
            rows = []
            with patch.object(observer, "_write", side_effect=rows.append), patch(
                "videotranslator.diagnostics.evidence.resource_snapshot", return_value={}
            ), patch("videotranslator.diagnostics.evidence.gpu_snapshot", return_value={}):
                thread = Thread(target=observer.sample)
                thread.start()
                thread.join(timeout=5)
                self.assertFalse(thread.is_alive())
            files = list(directory.glob("*/session_*/tasks_state.json"))
            self.assertEqual(len(files), 1)
            saved = json.loads(files[0].read_text(encoding="utf-8"))
            self.assertEqual(saved["tasks"][0]["status"], "running")
            self.assertEqual(rows[0]["queue_snapshot_status"], "queue_lock_busy")
            self.assertEqual(rows[0]["queue_snapshot_timestamp"], saved["timestamp"])

    def test_export_multiday_allowlist_privacy_and_partial_line(self):
        with TemporaryDirectory() as root:
            directory = Path(root)
            session = "20261231_100000_000001_123"
            for day in ("2026-12-31", "2027-01-01"):
                folder = directory / day / ("session_" + session)
                folder.mkdir(parents=True)
                (folder / "summary.json").write_text(json.dumps({"source_preview": "PRIVATE", "api_key": "SECRET", "count": 2}), encoding="utf-8")
                (folder / "events.jsonl").write_text('{"event":"ok"}\n{"broken":', encoding="utf-8")
                (folder / "video.mp4").write_bytes(b"not included")
            target = directory / "test.zip"
            manifest = export_diagnostics(directory, session, target)
            self.assertEqual(manifest["incomplete_jsonl_lines"], 2)
            with zipfile.ZipFile(target) as archive:
                self.assertIn("2027-01-01/summary.json", archive.namelist())
                self.assertFalse(any(name.endswith(".mp4") for name in archive.namelist()))
                data = archive.read("2026-12-31/summary.json").decode()
                self.assertNotIn("PRIVATE", data)
                self.assertNotIn("SECRET", data)
                self.assertEqual(json.loads(data)["count"], 2)
            with self.assertRaises(FileExistsError):
                export_diagnostics(directory, session, target)

    def test_previous_session_uses_owned_marker(self):
        from videotranslator.diagnostics.evidence import previous_diagnostic_session
        with TemporaryDirectory() as root:
            directory = Path(root)
            previous = "20261231_100000_000001_123"
            current = "20261231_110000_000001_124"
            for session in (previous, current):
                folder = directory / "2026-12-31" / ("session_" + session)
                folder.mkdir(parents=True)
                (folder / "manifest.json").write_text(json.dumps({
                    "artifact_type": "video_translator_problem_session", "session_id": session
                }), encoding="utf-8")
            self.assertEqual(previous_diagnostic_session(directory, current), previous)

    def test_queue_snapshot_preserves_counts_without_content(self):
        from videotranslator.diagnostics.evidence import queue_evidence
        state = {"tasks": [{"id": "job1", "status": "running", "runtime": {"progress": 37},
                           "batch_state": {"files": [{"status": "succeeded", "source_text": "SECRET", "output_path": "private.mp4"},
                                                     {"status": "pending"}]}}]}
        result = queue_evidence(state, "job1", True)
        self.assertEqual(result["task_states"], {"running": 1})
        self.assertEqual(result["tasks"][0]["file_states"], {"succeeded": 1, "pending": 1})
        self.assertEqual(result["tasks"][0]["progress"], 37)
        self.assertNotIn("SECRET", json.dumps(result))
        self.assertNotIn("private.mp4", json.dumps(result))

    def test_export_detects_missing_artifacts_and_native_stack(self):
        with TemporaryDirectory() as root:
            directory = Path(root)
            session = "20261231_100000_000001_123"
            folder = directory / "2026-12-31" / ("session_" + session)
            folder.mkdir(parents=True)
            (folder / "fatal_python.log").write_text("Fatal Python error: Aborted", encoding="utf-8")
            target = directory / "test.zip"
            manifest = export_diagnostics(directory, session, target)
            self.assertIn("summary.json", manifest["diagnostic_coverage"]["required_missing"])
            with zipfile.ZipFile(target) as archive:
                self.assertIn(b"Aborted", archive.read("2026-12-31/fatal_python.log"))

    def test_fatal_python_handler_records_child_abort(self):
        import subprocess
        import sys
        with TemporaryDirectory() as root:
            log = Path(root) / "fatal.log"
            code = ("import faulthandler,os,sys; f=open(sys.argv[1],'wb'); "
                    "faulthandler.enable(file=f,all_threads=True); os.abort()")
            proc = subprocess.run([sys.executable, "-c", code, str(log)], cwd=root,
                                  capture_output=True, timeout=20)
            self.assertNotEqual(proc.returncode, 0)
            self.assertIn(b"Fatal Python error", log.read_bytes())

    def test_hard_termination_leaves_interruption_evidence(self):
        import subprocess
        import sys
        from videotranslator.diagnostics.evidence import interruption_evidence
        with TemporaryDirectory() as root:
            directory = Path(root)
            session = "20261231_100000_000001_123"
            marker = directory / "lifecycle.json"
            code = ("import json,os,sys,time; "
                    "open(sys.argv[1],'w').write(json.dumps({'session_id':sys.argv[2],"
                    "'pid':os.getpid(),'state':'observer_running'})); "
                    "print('ready',flush=True);time.sleep(60)")
            proc = subprocess.Popen([sys.executable, "-c", code, str(marker), session],
                                    stdout=subprocess.PIPE, stderr=subprocess.PIPE, cwd=root)
            try:
                self.assertEqual(proc.stdout.readline().strip(), b"ready")
                proc.kill()
                proc.communicate(timeout=10)
                evidence = interruption_evidence(directory, session)
                self.assertEqual(evidence["process_presence"], "absent")
                self.assertEqual(evidence["observer_state"], "observer_running")
                self.assertFalse(evidence["fatal_stack_present"])
            finally:
                if proc.poll() is None:
                    proc.kill()
                proc.communicate(timeout=10)

    def test_share_redacts_nested_fields(self):
        self.assertEqual(share_value({"a": [{"cookie": "private", "source_text": "private"}]}),
                         {"a": [{"cookie": "<omitted>", "source_text": "<omitted>"}]})


if __name__ == "__main__":
    unittest.main()
