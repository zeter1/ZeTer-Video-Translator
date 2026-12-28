import tempfile
import unittest
from unittest.mock import patch, Mock
from videotranslator.config import get_target_language, get_target_language_by_code
from videotranslator.ui.batch_start import UIBatchStartMixin
from videotranslator.recovery.batch import create_batch_recovery_state
from videotranslator.recovery.tasks import create_translation_task

class QueueLanguageResumeTests(unittest.TestCase):
    def test_retired_chatterbox_task_does_not_start_worker(self):
        with tempfile.TemporaryDirectory() as root:
            task = create_translation_task(create_batch_recovery_state(
                ['C:/fixture.mp4'], root, dict(target_language='ru', voice='reference',
                model='small', audio={'voice_mode': 'chatterbox'})))
            app = UIBatchStartMixin()
            app._problem = Mock()
            app._set_busy = Mock()
            app._task_start_failed = Mock()
            app._open_batch_logger = Mock()
            app._emit_batch_started = Mock()
            app._worker = Mock()
            app._start_batch_worker = Mock(return_value=True)
            app.last_log_path = ""
            with patch('videotranslator.ui.batch_start.messagebox.showerror') as error, \
                    patch('videotranslator.ui.batch_start.threading.Thread') as thread, \
                    patch('videotranslator.ui.batch_start.save_batch_recovery_state'):
                self.assertFalse(app._launch_queued_task(task))
                thread.assert_not_called()
                app._task_start_failed.assert_called_once()
                self.assertIn('Chatterbox', str(error.call_args))
            self.assertEqual(task['batch_state']['settings']['audio']['voice_mode'], 'chatterbox')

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
