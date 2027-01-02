import asyncio
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, Mock, patch
from videotranslator.recovery.tasks import apply_voice_switch, recover_interrupted_tasks
from videotranslator.pipeline.tts_generate import SelectedEdgeRecoveryBudget, TTSGenerateMixin, EdgeVoiceSwitchRequested
from videotranslator.pipeline.tts_prepare import TTSPrepareMixin


class VoiceSwitchTests(unittest.TestCase):
    def task(self):
        return {"status": "waiting_edge_tts", "batch_state": {
            "external": True, "status": "waiting_edge_tts",
            "settings": {"audio": {"voice_mode": "edge"}, "voice": "ru-RU-DmitryNeural"},
            "files": [{"file_index": 1, "status": "waiting_edge_tts", "external_job": "job",
                       "edge_retry": {"ready_indices": [1, 3], "consent_scope": "old"}},
                      {"file_index": 2, "status": "succeeded", "completion_receipt": {"proof": 1}}]}}

    def test_switch_preserves_translation_and_other_results(self):
        task = self.task()
        self.assertTrue(apply_voice_switch(task, {"file_index": 1, "voice": "piper-dmitri-ru", "mode": "remaining"}))
        row, completed = task["batch_state"]["files"]
        self.assertEqual(row["voice_override"]["mode"], "remaining")
        self.assertEqual(row["external_job"], "job")
        self.assertNotIn("edge_retry", row)
        self.assertEqual(task["status"], "queued")
        self.assertEqual(completed["completion_receipt"], {"proof": 1})
        self.assertEqual(task["batch_state"]["settings"]["audio"]["voice_mode"], "edge")

    def test_completed_file_cannot_change(self):
        task = self.task()
        self.assertFalse(apply_voice_switch(task, {"file_index": 2, "voice": "piper-dmitri-ru", "mode": "all"}))

    def test_stop_admission_and_preserve_switch_deferral(self):
        b = SelectedEdgeRecoveryBudget(clock=lambda: 1)
        self.assertTrue(b.try_enter())
        self.assertTrue(b.request_voice_switch())
        self.assertFalse(b.try_enter())
        b.recovered()
        b.leave()
        self.assertTrue(b.deferral()["voice_switch_requested"])
        b.close_voice_switch_window()
        self.assertFalse(b.request_voice_switch())

    def test_cache_only_reuse_is_explicit(self):
        h = MagicMock()
        h._voice_mode = "piper"
        h._voice_switch = {"mode": "remaining", "voice": "piper-dmitri-ru"}
        h.target_info = {"code": "ru"}
        h.temp_dir = "temp"
        h.tts_cache.restore.return_value = True
        with patch("videotranslator.pipeline.tts_prepare.polish_tts_audio", return_value=True), patch(
                "videotranslator.pipeline.tts_prepare.get_audio_duration", return_value=1.0):
            result = TTSPrepareMixin._restore_previous_edge_audio(h, "text", "ru-RU-DmitryNeural", 1, 0)
        self.assertTrue(result)
        h.tts_cache.make_key.assert_called_once_with("text", "ru-RU-DmitryNeural", 0, "edge_tts", "ru")
        h.generate_tts.assert_not_called()
        h._voice_switch["mode"] = "all"
        h.tts_cache.restore.reset_mock()
        self.assertIsNone(TTSPrepareMixin._restore_previous_edge_audio(h, "text", "ru-RU-DmitryNeural", 1, 0))
        h.tts_cache.restore.assert_not_called()

    def test_persisted_switch_after_restart_does_not_restore_edge(self):
        task = self.task()
        task["status"] = "running"
        task["batch_state"]["status"] = "running"
        task["batch_state"]["files"][0]["status"] = "processing"
        task["voice_switch_request"] = {"file_index": 1, "voice": "piper-dmitri-ru", "mode": "all"}
        self.assertTrue(recover_interrupted_tasks({"tasks": [task]}))
        self.assertEqual(task["status"], "queued")
        self.assertEqual(task["batch_state"]["files"][0]["voice_override"]["mode"], "all")
        self.assertNotIn("voice_switch_request", task)

    def test_cancel_intent_wins_over_saved_switch(self):
        task = self.task()
        task["status"] = "running"
        task["stop_intent"] = "cancel"
        task["voice_switch_request"] = {"file_index": 1, "voice": "piper-dmitri-ru", "mode": "all"}
        recover_interrupted_tasks({"tasks": [task]})
        self.assertEqual(task["status"], "cancelled")
        self.assertNotIn("voice_override", task["batch_state"]["files"][0])

    def test_cancel_inflight_edge_request_without_global_cancel(self):
        budget = SelectedEdgeRecoveryBudget()
        h = SimpleNamespace(_selected_edge_recovery_budget=budget, _voice_mode="edge")
        flags = []
        class FakeCommunicate:
            def __init__(self, *args, **kwargs):
                pass
            async def save(self, path):
                flags.append("started")
                budget.request_voice_switch()
                try:
                    await asyncio.sleep(30)
                finally:
                    flags.append("cancelled")
        with patch.dict(sys.modules, {"edge_tts": SimpleNamespace(Communicate=FakeCommunicate)}):
            with self.assertRaises(EdgeVoiceSwitchRequested):
                asyncio.run(TTSGenerateMixin._edge_tts_async(h, "text", "unused", "ru-RU-DmitryNeural"))
        self.assertEqual(flags, ["started", "cancelled"])

    def test_missing_cache_does_not_request_online_audio(self):
        h = MagicMock()
        h._voice_mode = "piper"
        h._voice_switch = {"mode": "remaining"}
        h.target_info = {"code": "ru"}
        h.temp_dir = "temp"
        h.tts_cache.restore.return_value = False
        with patch("videotranslator.pipeline.tts_prepare.polish_tts_audio") as polish:
            self.assertIsNone(TTSPrepareMixin._restore_previous_edge_audio(h, "text", "ru-RU-DmitryNeural", 1, 0))
            polish.assert_not_called()
        h.generate_tts.assert_not_called()

    def test_active_switch_is_persisted_before_network_admission_stops(self):
        from videotranslator.ui.tasks import UITasksMixin
        task = self.task()
        task["task_id"] = "task"
        task["status"] = "running"
        task["batch_state"]["files"][0]["status"] = "processing"
        budget = SelectedEdgeRecoveryBudget()
        tr = SimpleNamespace(_queue_task_id="task", _queue_file_index=1,
                             current_stage="tts_and_timeline", _voice_mode="edge",
                             _selected_edge_recovery_budget=budget)
        app = Mock(_closing=False, _task_queue_lock=threading.RLock(),
                   _task_queue_state={"tasks": [task]}, _task_queue_dirty=False,
                   _active_translator=tr)
        app._local_switch_choices.return_value = {"piper-dmitri-ru": "Дмитрий"}
        app._persist_task_queue_safely.return_value = False
        self.assertFalse(UITasksMixin._switch_task_voice(app, "task", 1, "piper-dmitri-ru", "remaining"))
        self.assertNotIn("voice_switch_request", task)
        self.assertFalse(budget.voice_switch_requested())
        app._persist_task_queue_safely.return_value = True
        self.assertTrue(UITasksMixin._switch_task_voice(app, "task", 1, "piper-dmitri-ru", "remaining"))
        self.assertTrue(budget.voice_switch_requested())
        self.assertEqual(task["voice_switch_request"]["voice"], "piper-dmitri-ru")
