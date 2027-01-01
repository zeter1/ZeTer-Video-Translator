"""Shutdown vs explicit cancellation, durable queue and worker generation."""
from copy import deepcopy
from pathlib import Path
import tempfile
import threading
import unittest
from unittest import mock

from videotranslator.recovery.tasks import (
    create_task_queue_state, create_translation_task, load_task_queue_state,
    save_task_queue_state, recover_interrupted_tasks, next_runnable_task,
)
from videotranslator.ui.controls import UIControlsMixin
from videotranslator.ui.settings import UISettingsMixin
from videotranslator.ui.tasks import UITasksMixin


class ShutdownIntentTests(unittest.TestCase):
    class Harness(UISettingsMixin, UIControlsMixin, UITasksMixin):
        def __init__(self, path):
            self.path = path
            self._task_queue_lock = threading.RLock()
            self._task_queue_state = create_task_queue_state()
            self.task = create_translation_task({
                "batch_id": "job", "status": "running", "run_id": "attempt-one",
                "files": [{"status": "pending", "input": {"path": "source.mp4"}}],
            })
            self.task["status"] = "running"
            self._task_queue_state["tasks"].append(self.task)
            self._active_task_id = "job"
            self._task_queue_dirty = False
            self._resume_batch_state = self.task["batch_state"]
            self._processing = True
            self._closing = False
            self._cancel_event = threading.Event()
            self._worker_thread = None
            self._model_action_running = False
            self.btn_cancel = mock.Mock()
            self.root = mock.Mock()
            self.errors = []
            self.signals_during_save = []

        def _persist_task_queue_safely(self):
            self.signals_during_save.append(self._cancel_event.is_set())
            save_task_queue_state(self._task_queue_state, self.path)
            self._task_queue_dirty = False
            return True

        def _show_queue_save_error(self, action):
            self.errors.append(action)

        def _refresh_tasks_view(self, **kw):
            pass

        def _problem(self, *args, **kw):
            pass

        def _log(self, *args):
            pass

        def save_settings(self):
            pass

        def _wait_for_worker_before_close(self):
            pass

        def _set_busy(self, value):
            self._processing = value

    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.path = Path(temp.name) / "translation_tasks.json"
        self.app = self.Harness(self.path)

    def close(self):
        with mock.patch("videotranslator.ui.settings.messagebox.askyesno", return_value=True):
            self.app._on_close()

    def reload(self):
        loaded = load_task_queue_state(self.path)
        recover_interrupted_tasks(loaded)
        return loaded

    def worker_write(self, worker_state):
        with mock.patch("videotranslator.ui.tasks.save_task_queue_state",
                        side_effect=lambda state: save_task_queue_state(state, self.path)):
            return self.app._save_task_queue_state_from_worker(worker_state)

    def test_close_is_durable_before_signal_and_resumes_after_worker_cancelled(self):
        worker = deepcopy(self.app.task["batch_state"])
        self.close()
        self.assertEqual([False], self.app.signals_during_save)
        self.assertTrue(self.app._cancel_event.is_set())
        self.assertTrue(self.app._closing)
        self.assertEqual("shutdown", self.app.task["stop_intent"])
        worker["status"] = "cancelled"
        worker["files"][0]["status"] = "cancelled"
        self.assertTrue(self.worker_write(worker))
        loaded = self.reload()
        resumed = next_runnable_task(loaded)
        self.assertEqual("job", resumed["task_id"])
        self.assertEqual("interrupted", resumed["status"])
        self.assertEqual("interrupted", resumed["batch_state"]["status"])
        self.assertEqual("source.mp4", resumed["batch_state"]["files"][0]["input"]["path"])

    def test_explicit_cancel_wins_over_close_and_late_worker_save(self):
        worker = deepcopy(self.app.task["batch_state"])
        self.app.cancel()
        self.assertEqual([False], self.app.signals_during_save)
        self.close()
        worker["status"] = "cancelled"
        self.worker_write(worker)
        loaded = self.reload()
        self.assertIsNone(next_runnable_task(loaded))
        self.assertEqual("cancelled", loaded["tasks"][0]["status"])
        self.assertEqual("cancelled", loaded["tasks"][0]["batch_state"]["status"])

    def test_disk_failure_prevents_close_signal_and_rolls_back(self):
        original = deepcopy(self.app.task)
        with mock.patch.object(self.app, "_persist_task_queue_safely", return_value=False):
            self.close()
        self.assertFalse(self.app._closing)
        self.assertFalse(self.app._cancel_event.is_set())
        self.assertEqual(original, self.app.task)
        self.assertEqual(["закрытие с сохранением задачи"], self.app.errors)

    def test_disk_failure_prevents_explicit_cancel_signal(self):
        original = deepcopy(self.app.task)
        with mock.patch.object(self.app, "_persist_task_queue_safely", return_value=False):
            self.app.cancel()
        self.assertFalse(self.app._cancel_event.is_set())
        self.assertEqual(original, self.app.task)
        self.assertEqual(["отмена задачи"], self.app.errors)

    def test_stale_same_id_attempt_cannot_write_or_finalize_new_attempt(self):
        worker = deepcopy(self.app.task["batch_state"])
        worker["status"] = "cancelled"
        self.app.task["batch_state"]["run_id"] = "attempt-two"
        self.assertFalse(self.worker_write(worker))
        self.app._on_task_batch_finished("job", worker, 0, 1, True)
        self.app._on_task_worker_crashed("job", worker, "late error")
        self.assertEqual("running", self.app.task["status"])
        self.assertEqual("attempt-two", self.app.task["batch_state"]["run_id"])
        self.assertEqual("job", self.app._active_task_id)
        self.assertFalse(self.path.exists())

    def test_stale_attempt_progress_and_file_start_do_not_touch_retried_task(self):
        callbacks = []
        self.app._safe_after = lambda delay, fn, *args: callbacks.append((fn, args))
        self.app._set_progress = mock.Mock()
        self.app._threadsafe_progress_for_attempt("job", "attempt-one", 73, "old")
        self.app.task["batch_state"]["run_id"] = "attempt-two"
        before = deepcopy(self.app.task["runtime"])
        for fn, args in callbacks:
            fn(*args)
        self.app._task_worker_file_started("job", 1, 2, "old.mp4", "attempt-one")
        self.assertEqual(before, self.app.task["runtime"])
        self.app._set_progress.assert_not_called()

    def test_current_attempt_progress_and_file_start_are_accepted(self):
        self.app._safe_after = lambda delay, fn, *args: fn(*args)
        self.app._set_progress = mock.Mock()
        self.app._task_worker_file_started("job", 1, 2, "new.mp4", "attempt-one")
        self.app._threadsafe_progress_for_attempt("job", "attempt-one", 42, "new")
        self.app._set_progress.assert_called_once_with(42, "new")
        self.assertEqual(42, self.app.task["runtime"]["progress"])
        self.assertEqual("new.mp4", self.app.task["runtime"]["current_file"])

    def test_terminal_attempt_delayed_progress_does_not_change_display(self):
        self.app._set_progress = mock.Mock()
        self.app.task["status"] = "completed"
        self.app._set_progress_for_task("job", 0, "late", "attempt-one")
        self.app._set_progress.assert_not_called()

    def test_cancelled_task_is_not_rewritten_to_interrupted_on_second_restart(self):
        self.app.cancel()
        first = self.reload()
        save_task_queue_state(first, self.path)
        second = self.reload()
        self.assertEqual("cancelled", second["tasks"][0]["status"])
        self.assertEqual("cancelled", second["tasks"][0]["batch_state"]["status"])


if __name__ == "__main__":
    unittest.main()
