"""Verify the structured diagnostic retention policy in isolated temporary folders."""
import json
from datetime import datetime, timezone
from unittest.mock import patch
import os
from pathlib import Path
import tempfile
import time
import unittest

from videotranslator.config import (
    PROBLEM_LOG_MAX_FILES, PROBLEM_LOG_RETENTION_DAYS, PROBLEM_MANIFEST_SCHEMA_VERSION,
)
from videotranslator.diagnostics.files import cleanup_old_problem_logs


class DiagnosticRetentionTests(unittest.TestCase):
    def test_limit_age_and_daily_session_grouping(self):
        self.assertEqual(PROBLEM_LOG_MAX_FILES, 300)
        self.assertEqual(PROBLEM_LOG_RETENTION_DAYS, 120)
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            now = int(time.time())

            def session(index, age, day="2026-12-31"):
                folder = root / day / f"session_20261231_120000_{index:06d}_123"
                folder.mkdir(parents=True)
                (folder / "manifest.json").write_text(json.dumps({
                    "artifact_type": "video_translator_problem_session",
                    "schema_version": PROBLEM_MANIFEST_SCHEMA_VERSION,
                    "session_id": folder.name.removeprefix("session_"),
                    "status": "closed",
                    "updated_at": datetime.fromtimestamp(now-age, timezone.utc).isoformat(),
                }), encoding="utf-8")
                os.utime(folder, (now - age, now - age))
                return folder

            expired = session(999, 121 * 86400)
            oldest = session(0, 120 * 86400 + 1)
            boundary = session(400, 120 * 86400)
            active = session(401, 121 * 86400)
            marker = active / "manifest.json"
            marker.write_text(marker.read_text().replace("closed", "running"))
            manual = session(402, 121 * 86400)
            (manual / "notes.md").write_text("keep")
            recent = [session(i, 600 - i) for i in range(1, 301)]
            same_session_other_day = session(300, 10, "2027-01-01")
            foreign = root / "2026-12-31" / "session_20261231_120000_999999_123"
            foreign.mkdir()
            (foreign / "user.txt").write_text("keep", encoding="utf-8")

            with patch("videotranslator.diagnostics.files.time.time", return_value=now):
                cleanup_old_problem_logs(root)

            self.assertFalse(expired.exists())
            self.assertFalse(oldest.exists())
            self.assertTrue(boundary.exists())
            self.assertTrue(active.exists())
            self.assertTrue((manual / "notes.md").is_file())
            self.assertTrue(all(path.is_dir() for path in recent))
            self.assertTrue(same_session_other_day.is_dir())
            self.assertTrue((foreign / "user.txt").is_file())


if __name__ == "__main__":
    unittest.main()
