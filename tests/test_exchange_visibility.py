from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest

from videotranslator.ui.exchange_visibility import Visibility, job_states, hidden_jobs


class ExchangeVisibilityTests(unittest.TestCase):
    def test_persistent_archive_and_restore_do_not_touch_files(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            video = root / "source.mp4"
            translation = root / "translation.sqlite"
            video.write_bytes(b"video")
            translation.write_bytes(b"translation")
            Visibility(root).archive(["a", "b"])
            self.assertEqual(Visibility(root).read()[0], {"a", "b"})
            Visibility(root).restore(["a"])
            self.assertEqual(Visibility(root).read()[0], {"b"})
            self.assertEqual(video.read_bytes(), b"video")
            self.assertEqual(translation.read_bytes(), b"translation")

    def test_completed_only_and_history_survives_queue_cleanup(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            rows = {k: (None, None, SimpleNamespace(confirmed=c), None)
                    for k, c in [("done", True), ("waiting", True), ("active", True), ("incomplete", False)]}
            states = {"done": "succeeded", "active": "processing", "incomplete": "succeeded"}
            v = Visibility(root)
            v.completed(["done"])
            self.assertEqual(hidden_jobs(rows, states, *v.read()), {"done"})
            self.assertEqual(hidden_jobs(rows, {}, *Visibility(root).read()), {"done"})
            self.assertEqual(hidden_jobs(rows, {"done": "processing"}, *v.read()), set())
            v.archive(["waiting"])
            self.assertEqual(hidden_jobs(rows, states, *v.read()), {"done", "waiting"})

    def test_latest_state_wins_and_missing_ids_ignored(self):
        tasks = [{"batch_state": {"files": [{"external_job": "a", "status": "succeeded"}, {"status": "failed"}]}},
                 {"batch_state": {"files": [{"external_job": "a", "status": "processing"}]}}]
        self.assertEqual(job_states(tasks), {"a": "processing"})

    def test_completion_receipt_persistence_hook(self):
        from unittest.mock import patch
        from videotranslator.ui.exchange_visibility import remember_completion
        with TemporaryDirectory() as tmp, patch(
                "videotranslator.core.paths.get_translation_checkpoints_dir", return_value=Path(tmp)):
            remember_completion([{"batch_state": {"files": [
                {"external_job": "a", "status": "succeeded"},
                {"external_job": "b", "status": "failed"}]}}])
            self.assertEqual(Visibility(tmp).read(), (set(), {"a"}))


import os
import threading
import time
from unittest.mock import patch


@unittest.skipUnless(os.environ.get("CP76_GUI") == "1", "isolated GUI opt-in")
class ExchangeVisibilityGuiTests(unittest.TestCase):
    def test_archive_restart_restore_and_auto_hide(self):
        import tkinter as tk
        from videotranslator.translation.workflow import Job
        from videotranslator.ui.qwen import Panel

        with TemporaryDirectory() as tmp:
            base = Path(tmp)
            jobs = []
            for name in ("done", "waiting", "working"):
                video = base / (name + ".mp4")
                video.write_bytes(b"synthetic " + name.encode())
                job = Job(base, video, "ru", 0, threading.Event().is_set)
                s = job.capture("en", [dict(start=0, end=1, text="word")], 1, base / "none")
                s = job.store.edit_translations({s.manifest.segments[0].id: "Слово"}, video, s.generation)
                s = job.store.confirm(video, s.generation)
                jobs.append((job, s.manifest.job_id))
            done, waiting, working = [key for job, key in jobs]
            root = tk.Tk()
            root.withdraw()
            try:
                app = SimpleNamespace(root=root, _task_queue_state={"tasks": [
                    {"batch_state": {"files": [
                        {"external_job": done, "status": "succeeded"},
                        {"external_job": working, "status": "processing"}]}}]})
                def settle(p):
                    end = time.monotonic() + 8
                    while p.busy and time.monotonic() < end:
                        root.update()
                        time.sleep(.01)
                    root.update()
                    self.assertFalse(p.busy)
                p = Panel(app, base)
                settle(p)
                self.assertEqual(set(p.rows), {waiting, working})
                p.table.selection_set(working)
                p.selection()
                self.assertTrue(p.buttons["Удалить выбранные"].instate(["disabled"]))
                p.table.selection_set(waiting)
                p.selection()
                self.assertTrue(p.buttons["Удалить выбранные"].instate(["!disabled"]))
                with patch("videotranslator.ui.qwen.messagebox.askyesno", return_value=True):
                    p.buttons["Удалить выбранные"].invoke()
                    settle(p)
                self.assertEqual(set(p.rows), {working})
                p.close()
                app._task_queue_state = {"tasks": []}
                p = Panel(app, base)
                settle(p)
                self.assertEqual(set(p.rows), {working})
                p.buttons["Показать завершённые"].invoke()
                settle(p)
                self.assertEqual(set(p.rows), {done, waiting})
                p.table.selection_set(waiting)
                p.selection()
                p.buttons["Вернуть в список"].invoke()
                settle(p)
                self.assertEqual(set(p.rows), {done})
                p.buttons["Очистить завершённые"].invoke()
                settle(p)
                self.assertEqual(set(p.rows), {working, waiting})
                app._task_queue_state["tasks"] = [{"batch_state": {"files": [
                    {"external_job": working, "status": "succeeded"}]}}]
                p.win.after_cancel(p.watch_timer)
                p.watch()
                settle(p)
                self.assertEqual(set(p.rows), {waiting})
                self.assertTrue(all(j.store.read().confirmed for j, _ in jobs))
                self.assertTrue(all(j.video.exists() for j, _ in jobs))
                p.close()
            finally:
                root.destroy()
