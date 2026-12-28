"""Private UI vertical integration; synthetic fixtures, no native inference."""
import threading
import unittest
from unittest.mock import patch
import test_qwen_bridge as fixture
from videotranslator.tts.local_contract import LocalTTSError
from videotranslator.ui.qwen_private import PrivateQwenUIAdapter


class QwenUIAdapterTests(unittest.TestCase):
    setUp = fixture.QwenBridgeTests.setUp
    install = fixture.QwenBridgeTests.install
    def test_install_select_preview_and_queue_rebind(self):
        adapter = PrivateQwenUIAdapter(self.service)
        stop = threading.Event()
        progress = []
        args = (self.root / 'runtime.zip', self.root / 'source.zip', self.model)
        with self.assertRaises(LocalTTSError):
            adapter.install('qwen_custom', *args, confirmed=False, stop=stop, progress=progress.append)
        self.assertEqual(self.service.status('qwen_custom')['model_files'], 'missing')
        self.assertFalse(progress)
        state = adapter.install('qwen_custom', *args, confirmed=True, stop=stop, progress=progress.append)
        self.assertEqual(state['model_files'], 'verified')
        self.assertFalse(state['ready'])
        self.assertTrue(progress)
        adapter.select_custom('vivian', stop)
        with patch.object(self.service, 'preview', return_value='sample.wav') as preview:
            self.assertEqual(adapter.preview(self.root, 'Привет', {}, 1, stop), 'sample.wav')
            self.assertEqual(preview.call_args.args[0]['voice'], 'vivian')
        settings = {'target_language': 'ru', 'voice': 'legacy', 'audio': {'voice_mode': 'piper'}}
        batch = adapter.new_batch([], str(self.root), settings)
        self.assertEqual(settings['voice'], 'legacy')
        self.assertEqual(batch['settings']['voice'], 'vivian')
        dispatch = adapter.controller.take(batch, stop)
        adapter.controller.resolve(dispatch, batch)
        adapter.controller.release(dispatch)
        reopened = PrivateQwenUIAdapter(self.service)
        reopened.rebind(batch, stop=stop)
        dispatch = reopened.controller.take(batch, stop)
        reopened.controller.resolve(dispatch, batch)
        reopened.controller.release(dispatch)

    def test_explicit_install_repairs_runtime_without_opening_public_gate(self):
        from videotranslator.tts.qwen_bridge import _RUNTIME_PIN
        from videotranslator.tts.qwen_runtime import _private_runtime_target
        self.install()
        runtime = _private_runtime_target(self.manager, _RUNTIME_PIN)
        (runtime / 'python.exe').write_bytes(b'corrupt')
        (self.service._source() / 'videotranslator/tts/qwen_runtime.py').write_bytes(b'corrupt')
        adapter = PrivateQwenUIAdapter(self.service)
        self.assertEqual(self.service.status('qwen_custom')['runtime'], 'invalid')
        args = (self.root/'runtime.zip', self.root/'source.zip', self.model)
        state = adapter.install('qwen_custom', *args, confirmed=True, stop=threading.Event(), progress=lambda _: None)
        self.assertEqual(state['runtime'], 'verified')
        self.assertEqual(state['source'], 'verified')
        self.assertFalse(state['ready'])
        adapter.select_custom('vivian', threading.Event())

    def test_base_consent_cancel_and_exact_rebind(self):
        self.install('qwen_base')
        adapter = PrivateQwenUIAdapter(self.service)
        stop = threading.Event()
        with self.assertRaises(LocalTTSError):
            adapter.select_base(self.ref, 'Текст', confirmed=False, stop=stop)
        self.assertIsNone(adapter.selection)
        adapter.select_base(self.ref, 'Текст', confirmed=True, stop=stop)
        batch = adapter.new_batch([], str(self.root), {'target_language': 'ru', 'voice': 'legacy', 'audio': {}})
        self.assertNotIn(str(self.ref), str(batch)); self.assertNotIn('Текст', str(batch))
        reopened = PrivateQwenUIAdapter(self.service)
        with self.assertRaises(LocalTTSError):
            reopened.rebind(batch, reference=self.ref, transcript='Другой текст', stop=stop)
        reopened.rebind(batch, reference=self.ref, transcript='Текст', stop=stop)
        dispatch = reopened.controller.take(batch, stop)
        reopened.controller.resolve(dispatch, batch)
        reopened.controller.release(dispatch)
        stop.set()
        with self.assertRaises(LocalTTSError):
            adapter.install('qwen_base', self.root/'runtime.zip', self.root/'source.zip', self.model,
                            confirmed=True, stop=stop, progress=lambda _: None)
        self.assertEqual(self.service.status('qwen_base')['model_files'], 'verified')

    def test_both_ui_routes_gate_install_select_and_keep_private_inputs_native(self):
        from types import SimpleNamespace
        from unittest.mock import Mock
        from videotranslator.ui.models_tab import UIModelsMixin
        from videotranslator.ui.desktop.options import model_action, read_catalog
        a = UIModelsMixin()
        a.root = Mock(); a.runtime_model_manager = self.manager
        a.ai_models_tree = Mock(); a.ai_models_tree.exists.return_value = True
        a.ai_models_tree.item.return_value = ('', '', '', '', '', '')
        a.ai_models_tree.selection.return_value = ('local-tts-qwen_custom',)
        a.lbl_model_action = Mock(); a.refresh_ai_models = Mock()
        a._set_model_buttons_busy = lambda busy: setattr(a, '_model_action_running', busy)
        a._safe_after = lambda delay, fn, *args: fn(*args)
        a._get_audio_settings = lambda: {}
        a._private_qwen_ui = PrivateQwenUIAdapter(self.service)
        adapter = a._private_qwen_ui
        with patch('videotranslator.ui.qwen_private.threading.Thread', side_effect=lambda *, target, **kw: SimpleNamespace(start=target)), \
             patch('videotranslator.ui.dialogs.askyesno', return_value=False) as confirm, \
             patch('tkinter.filedialog.askopenfilename', side_effect=[str(self.root/'runtime.zip'), str(self.root/'source.zip')]) as archive, \
             patch('tkinter.filedialog.askdirectory', return_value=str(self.model)), \
             patch('tkinter.simpledialog.askstring', return_value='vivian') as text:
            a._model_action('install')
            archive.assert_not_called()
            self.assertEqual(self.service.status('qwen_custom')['model_files'], 'missing')
            confirm.return_value = True
            model_action(a, ['install', 'local-tts-qwen_custom'])
            self.assertEqual(self.service.status('qwen_custom')['model_files'], 'verified')
            a._model_action('select')
            self.assertEqual(adapter.selection['voice'], 'vivian')
            text.return_value = 'Синтетический текст'
            with patch.object(adapter, 'play_preview') as play:
                model_action(a, ['preview', 'local-tts-qwen_custom'])
                self.assertEqual(play.call_args.args[0], 'Синтетический текст')
            catalog = read_catalog(a)['items']
            row = next(r for r in catalog if r['engine'] == 'qwen_custom')
            self.assertTrue(row['privateQwen']); self.assertTrue(row['privateSelected']); self.assertFalse(row['available'])
            self.assertNotIn('Синтетический текст', str(catalog)); self.assertNotIn('generation', str(row))
            model_action(a, ['clear', 'local-tts-qwen_custom'])
            self.assertIsNone(adapter.selection)
            self.assertFalse(a._model_action_running)
            self.assertIsNone(a._private_qwen_stop)
        del a._private_qwen_ui
        with self.assertRaises(ValueError):
            model_action(a, ['select', 'local-tts-qwen_custom'])

    def test_corrupt_model_repair_and_cancel_token(self):
        from types import SimpleNamespace
        from unittest.mock import Mock
        from videotranslator.ui.desktop.options import model_action
        from videotranslator.models.local_packages import _paths, _item
        self.install()
        item, records = _item('qwen_custom', self.service.select('qwen_custom', 'vivian')['model_version'])
        target, _, _ = _paths(self.manager, item, records)
        (target/'model.safetensors').write_bytes(b'bad')
        adapter = PrivateQwenUIAdapter(self.service)
        stop = threading.Event()
        with self.assertRaises(LocalTTSError):
            adapter.select_custom('vivian', stop)
        adapter.install('qwen_custom', self.root/'runtime.zip', self.root/'source.zip', self.model,
                        confirmed=True, stop=stop, progress=lambda _: None)
        self.assertEqual(self.service.status('qwen_custom')['model_files'], 'verified')
        a = SimpleNamespace(runtime_model_manager=self.manager, _private_qwen_ui=adapter,
                            _private_qwen_stop=stop, _private_qwen_operation='current', lbl_model_action=Mock())
        with self.assertRaises(ValueError):
            model_action(a, ['cancel', 'stale'])
        self.assertFalse(stop.is_set())
        model_action(a, ['cancel', 'current'])
        self.assertTrue(stop.is_set())

    def test_actual_start_and_retry_use_exact_private_queue(self):
        from types import SimpleNamespace
        from unittest.mock import Mock
        from videotranslator.ui.batch_start import UIBatchStartMixin
        from videotranslator.ui.tasks import UITasksMixin
        from videotranslator.recovery.tasks import create_task_queue_state, create_translation_task, save_task_queue_state, load_task_queue_state
        self.install('qwen_base')
        adapter = PrivateQwenUIAdapter(self.service)
        adapter.select_base(self.ref, 'Точный текст', confirmed=True, stop=threading.Event())
        class Owner(UIBatchStartMixin, UITasksMixin):
            pass
        a = Owner(); a.runtime_model_manager = self.manager; a._private_qwen_ui = adapter
        a._task_queue_state = create_task_queue_state(); a._task_queue_lock = threading.RLock()
        a._processing = False; a._resume_batch_state = None; a._closing = False
        a._model_action_running = False; a._task_queue_dirty = False
        a.video_files = [str(self.root/'one.mp4')]; (self.root/'one.mp4').write_bytes(b'fixture')
        a.var_output_dir = Mock(); a.var_output_dir.get.return_value = str(self.root)
        a._snapshot_batch_settings = lambda: ({'target_language':'ru','voice':'legacy','model':'small','audio':{}}, {})
        a._refresh_tasks_view = Mock(); a._select_tasks_tab = Mock(); a._set_progress = Mock()
        a._schedule_task_dispatch = Mock(); a._problem = Mock(); a._show_queue_save_error = Mock()
        path = self.root/'queue.json'
        a._persist_task_queue_safely = lambda: (save_task_queue_state(a._task_queue_state, path) or True)
        # Actual enqueue through the normal owner start path, no synthetic MP4 claim.
        a.start()
        task = a._task_queue_state['tasks'][0]; batch = task['batch_state']
        self.assertEqual(batch['settings']['audio']['voice_mode'], 'qwen_base')
        self.assertNotIn('Точный текст', path.read_text()); self.assertNotIn(str(self.ref), path.read_text())
        dispatch = adapter.controller.take(batch, threading.Event())
        adapter.controller.resolve(dispatch, batch); adapter.controller.release(dispatch)
        # Reopen the persisted queue: an exact reference is required again.
        a._task_queue_state = load_task_queue_state(path)
        task = a._task_queue_state['tasks'][0]; task['status'] = 'failed'
        a._private_qwen_ui = PrivateQwenUIAdapter(self.service); a._private_qwen_queue = a._private_qwen_ui.controller
        a.root = Mock(); a.lbl_model_action = Mock(); a.refresh_ai_models = Mock()
        a._set_model_buttons_busy = lambda busy: setattr(a, '_model_action_running', busy)
        a._safe_after = lambda delay, fn, *args: fn(*args)
        a._selected_task_id = lambda: task['task_id']
        with patch('videotranslator.ui.qwen_private.threading.Thread', side_effect=lambda *, target, **kw: SimpleNamespace(start=target)), \
             patch('videotranslator.ui.qwen_private._reference_inputs', return_value=(self.ref, 'Неверный текст')) as reference, \
             patch('videotranslator.ui.dialogs.showerror'):
            a._retry_selected_task()
            self.assertEqual(task['status'], 'failed')
            reference.return_value = (self.ref, 'Точный текст')
            a._retry_selected_task()
            self.assertEqual(task['status'], 'queued')
            dispatch = a._private_qwen_queue.take(task['batch_state'], threading.Event())
            a._private_qwen_queue.resolve(dispatch, task['batch_state']); a._private_qwen_queue.release(dispatch)
