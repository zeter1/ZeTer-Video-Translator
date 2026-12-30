"""Non-destructive, persistent visibility of external translation jobs."""
from contextlib import contextmanager
from pathlib import Path
import sqlite3


class Visibility:
    def __init__(self, base):
        self.path = Path(base) / "exchange_visibility.sqlite"

    @contextmanager
    def _db(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        db = sqlite3.connect(self.path, timeout=5)
        try:
            with db:
                db.execute("CREATE TABLE IF NOT EXISTS visibility ("
                           "job_id TEXT PRIMARY KEY, archived INTEGER NOT NULL DEFAULT 0, "
                           "completed INTEGER NOT NULL DEFAULT 0)")
                yield db
        finally:
            db.close()

    def read(self):
        if not self.path.exists():
            return set(), set()
        with self._db() as db:
            rows = db.execute("SELECT job_id, archived, completed FROM visibility").fetchall()
        return {k for k, a, c in rows if a}, {k for k, a, c in rows if c}

    def archive(self, keys):
        with self._db() as db:
            db.executemany("INSERT INTO visibility(job_id, archived) VALUES (?, 1) "
                           "ON CONFLICT(job_id) DO UPDATE SET archived=1", ((k,) for k in keys))

    def restore(self, keys):
        with self._db() as db:
            db.executemany("UPDATE visibility SET archived=0 WHERE job_id=?", ((k,) for k in keys))

    def completed(self, keys):
        with self._db() as db:
            db.executemany("INSERT INTO visibility(job_id, completed) VALUES (?, 1) "
                           "ON CONFLICT(job_id) DO UPDATE SET completed=1", ((k,) for k in keys))


def job_states(tasks):
    """Latest queue record wins; unrelated records never become external jobs."""
    return {entry["external_job"]: entry.get("status")
            for task in tasks for entry in (task.get("batch_state") or {}).get("files", [])
            if isinstance(entry, dict) and isinstance(entry.get("external_job"), str)
            and entry["external_job"]}


def finished_jobs(rows, states, completed):
    return {k for k, row in rows.items() if row[2].confirmed
            and (states.get(k) == "succeeded" or (k not in states and k in completed))}


def hidden_jobs(rows, states, archived, completed):
    return (set(rows) & archived) | finished_jobs(rows, states, completed)


def remember_completion(tasks):
    """Retain successful job identity even when the ordinary queue is cleared."""
    keys = [k for k, status in job_states(tasks).items() if status == "succeeded"]
    if keys:
        from videotranslator.core.paths import get_translation_checkpoints_dir
        Visibility(get_translation_checkpoints_dir()).completed(keys)
