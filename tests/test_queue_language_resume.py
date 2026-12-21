import tempfile
import unittest
from unittest.mock import patch
from videotranslator.config import get_target_language, get_target_language_by_code
from videotranslator.ui.batch_start import UIBatchStartMixin
from videotranslator.recovery.batch import create_batch_recovery_state
from videotranslator.recovery.tasks import create_translation_task

class QueueLanguageResumeTests(unittest.TestCase):
    def test_code_only_saved_task_launches_with_target_metadata(self):
        class Harness(UIBatchStartMixin):
            def _open_batch_logger(self,*a,**k): pass
            def _emit_batch_started(self,*a,**k): pass
            def _worker(self,*a): pass
            def _start_batch_worker(self,*a): return True
            last_log_path=""
        for code in ("ru","en"):
            with self.subTest(code=code), tempfile.TemporaryDirectory() as root:
                task=create_translation_task(create_batch_recovery_state(
                    ["C:/fixture.mp4"],root,dict(target_language=code,voice="fixture",model="small")))
                with patch("videotranslator.ui.batch_start.save_batch_recovery_state"), patch("videotranslator.ui.batch_start.threading.Thread") as thread:
                    self.assertTrue(Harness()._launch_queued_task(task))
                    target=thread.call_args.kwargs["args"][6]
                    self.assertIsInstance(target,dict)
                    self.assertEqual(target,get_target_language(get_target_language_by_code(code)))
