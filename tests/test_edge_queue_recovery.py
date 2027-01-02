import tempfile
import threading
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

import video_translator as vt
from videotranslator.pipeline.tts_generate import SelectedEdgeRecoveryBudget, TTSGenerateMixin
from videotranslator.network.guard import NetworkStormGuard
from videotranslator.recovery import tasks
from videotranslator.ui.task_details import build_task_details_snapshot
from videotranslator.ui.batch_worker import _confirm_edge


class EdgeQueueRecoveryTests(unittest.TestCase):
    def test_waiting_job_yields_to_other_job_and_survives_reload(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            first = tasks.create_translation_task(vt.create_batch_recovery_state(
                [str(root / "a.mp4")], str(root), {}))
            second = tasks.create_translation_task(vt.create_batch_recovery_state(
                [str(root / "b.mp4")], str(root), {}))
            first["status"] = tasks.WAITING_EDGE_TTS
            first["batch_state"]["status"] = tasks.WAITING_EDGE_TTS
            row = first["batch_state"]["files"][0]
            row["status"] = tasks.WAITING_EDGE_TTS
            row["edge_retry"] = dict(retry_at=1060, retry_round=2, ready=9, total=29)
            state = {"tasks": [first, second]}
            self.assertIs(tasks.next_runnable_task(state, now=1000), second)
            second["status"] = "completed"
            self.assertIsNone(tasks.next_runnable_task(state, now=1000))
            path = root / "queue.json"
            tasks.save_task_queue_state(state, path)
            loaded = tasks.load_task_queue_state(path)
            tasks.recover_interrupted_tasks(loaded)
            self.assertEqual(loaded["tasks"][0]["status"], tasks.WAITING_EDGE_TTS)
            self.assertIs(tasks.next_runnable_task(loaded, now=1061), loaded["tasks"][0])
            loaded["tasks"][0]["status"] = tasks.PAUSED_EDGE_TTS
            self.assertIsNone(tasks.next_runnable_task(loaded, now=1061))

    def test_waiting_snapshot_has_correct_status(self):
        with tempfile.TemporaryDirectory() as d:
            task = tasks.create_translation_task(vt.create_batch_recovery_state(
                [str(Path(d) / "a.mp4")], d, {}))
            task["status"] = tasks.WAITING_EDGE_TTS
            row = task["batch_state"]["files"][0]
            row["status"] = tasks.WAITING_EDGE_TTS
            row["edge_retry"] = dict(retry_at=1893456000, ready=9, total=29)
            snapshot = build_task_details_snapshot(task)
            self.assertEqual(snapshot["status"], tasks.WAITING_EDGE_TTS)
            self.assertIn("9/29", snapshot["status_text"])

    def test_scope_must_match_for_silent_retry(self):
        translator = SimpleNamespace(_edge_consent_scope="a"*64, _edge_resume_consent="a"*64)
        app = SimpleNamespace(_closing=False, _active_translator=translator,
                              _cancel_event=threading.Event(), root=None)
        app._safe_after = lambda delay, callback: (callback(), True)[1]
        with patch("videotranslator.ui.batch_worker.messagebox.askyesno", return_value=False) as ask:
            self.assertTrue(_confirm_edge(app, translator, "test.mp4", "ru-RU-DmitryNeural"))
            ask.assert_not_called()
            translator._edge_consent_scope = "b"*64
            self.assertFalse(_confirm_edge(app, translator, "test.mp4", "ru-RU-DmitryNeural"))
            ask.assert_called_once()

    def test_shared_budget_defers_two_actual_failures(self):
        now = [1000.0]
        budget = SelectedEdgeRecoveryBudget(clock=lambda: now[0], defer_enabled=True)
        budget.failure(schedule=True, can_defer=True, segment_index=8)
        self.assertIsNone(budget.deferral())
        now[0] += 5
        budget.failure(schedule=True, can_defer=True, segment_index=10)
        state = budget.deferral()
        self.assertIsNotNone(state)
        self.assertEqual(state["first_failed_segment"], 8)
        self.assertEqual(state["retry_round"], 2)


if __name__ == "__main__":
    unittest.main()
