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

    def test_share_redacts_nested_fields(self):
        self.assertEqual(share_value({"a": [{"cookie": "private", "source_text": "private"}]}),
                         {"a": [{"cookie": "<omitted>", "source_text": "<omitted>"}]})


if __name__ == "__main__":
    unittest.main()
