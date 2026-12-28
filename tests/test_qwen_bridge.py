"""Private UI/queue bridge tests. Synthetic bytes, no inference or owner consent."""
from dataclasses import replace
import hashlib
from pathlib import Path
import tempfile
import threading
import unittest
from unittest.mock import patch
import wave
import zipfile

from videotranslator.models.local_manifest import ModelFile
from videotranslator.models.local_packages import _item
from videotranslator.models.manager_v8 import RuntimeModelManager
from videotranslator.models.runtime_archive import RuntimeArchivePin, runtime_tree_digest
from videotranslator.tts.local_contract import LocalTTSError
from videotranslator.tts import qwen_bridge as bridge


class QwenRuntimeProbeTests(unittest.TestCase):
    def test_cancel_during_runtime_selftest_stops_job_tree(self):
        from unittest.mock import Mock
        with tempfile.TemporaryDirectory() as tmp:
            stop = threading.Event()
            child = Mock()
            child.poll.return_value = None
            with patch('videotranslator.tts.windows_job.start_job_process', return_value=child), \
                    patch.object(bridge.time, 'sleep', side_effect=lambda delay: stop.set()):
                with self.assertRaises(InterruptedError):
                    bridge._runtime_probe(Path(tmp), cancelled=stop.is_set)
            child.finish.assert_called_once_with()

    def test_runtime_selftest_nonzero_exit_fails_closed(self):
        from unittest.mock import Mock
        with tempfile.TemporaryDirectory() as tmp:
            child = Mock()
            child.poll.return_value = 1
            child.returncode = 1
            with patch('videotranslator.tts.windows_job.start_job_process', return_value=child):
                with self.assertRaises(ValueError):
                    bridge._runtime_probe(Path(tmp))
            child.finish.assert_called_once_with()

    def test_runtime_selftest_cannot_accept_unverified_job_stop(self):
        from unittest.mock import Mock
        with tempfile.TemporaryDirectory() as tmp:
            child = Mock(returncode=0)
            child.poll.return_value = 0
            child.finish.side_effect = OSError('job still active')
            with patch('videotranslator.tts.windows_job.start_job_process', return_value=child):
                with self.assertRaises(OSError):
                    bridge._runtime_probe(Path(tmp))


class QwenBridgeTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(); self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.manager = RuntimeModelManager(self.root / 'store')
        self.service = bridge.PrivateQwenBridge(self.manager)
        self.model = self.root / 'model'; self.model.mkdir()
        weight = b'fixture weight'; (self.model / 'model.safetensors').write_bytes(weight)
        record = ModelFile('model.safetensors', 'https://example.invalid/model', len(weight), hashlib.sha256(weight).hexdigest())
        p = patch('videotranslator.models.local_packages.package_records', return_value=(record,)); p.start(); self.addCleanup(p.stop)
        self.ref = self.root / 'ref.wav'
        with wave.open(str(self.ref), 'wb') as stream:
            stream.setparams((1, 2, 24000, 0, 'NONE', '')); stream.writeframes(b'\x11\x01'*24000)
        for name, file in (('runtime', 'python.exe'), ('source', 'videotranslator/tts/qwen_runtime.py')):
            directory = self.root / name; directory.mkdir()
            path = directory / file; path.parent.mkdir(parents=True, exist_ok=True); path.write_bytes(b'fixture only')
            archive = self.root / (name + '.zip')
            with zipfile.ZipFile(archive, 'w') as z: z.write(path, file)
            pin = RuntimeArchivePin(hashlib.sha256(archive.read_bytes()).hexdigest(), runtime_tree_digest(directory))
            p = patch.object(bridge, '_' + name.upper() + '_PIN', pin); p.start(); self.addCleanup(p.stop)
        p = patch.object(bridge, '_runtime_probe'); p.start(); self.addCleanup(p.stop)

    def install(self, engine='qwen_custom'):
        self.service.install_model(engine, source_dir=self.model, confirmed=True)
        self.service.install_source(self.root / 'source.zip')
        self.service.install_runtime(self.root / 'runtime.zip')

    def test_explicit_install_and_verified_status(self):
        with self.assertRaises(LocalTTSError): self.service.install_model('qwen_custom', source_dir=self.model, confirmed=1)
        self.assertEqual(self.service.status('qwen_custom')['model_files'], 'missing')
        self.install()
        state = self.service.status('qwen_custom')
        self.assertEqual((state['model_files'], state['runtime'], state['source']), ('verified', 'verified', 'verified'))
        self.assertFalse(state['ready'])
        with self.assertRaises(LocalTTSError): self.service.remove_model('qwen_custom', confirmed=False)
        self.assertTrue(self.service.remove_model('qwen_custom', confirmed=True))
        self.assertEqual(self.service.status('qwen_custom')['model_files'], 'missing')

    def test_queue_selection_uses_catalog_pins_not_supplied_paths(self):
        self.install()
        selection = self.service.select('qwen_custom', 'vivian')
        self.assertNotIn('source_root', selection)
        job = self.service.job(selection, 'Привет')
        self.assertEqual(job.runtime_pin, bridge._RUNTIME_PIN)
        self.assertEqual(job.request.model_sha256, _item('qwen_custom', job.request.model_version)[0]['sha256'])
        for override in ({'runtime_root': '/tmp/evil'}, {'model_sha256': 'a'*64}, {'source_revision': 'a'*40}, {'runtime_tree': 'a'*64}, {'engine': 'xtts'}, {'voice': 'unknown'}):
            with self.assertRaises(LocalTTSError): self.service.job(dict(selection, **override), 'Привет')
        self.assertEqual(self.service.job(selection, 'Мир').request.normalized_text, 'Мир')

    def test_reopen_reference_requires_exact_generation_and_transcript(self):
        self.install('qwen_base')
        with self.assertRaises(LocalTTSError): self.service.grant_reference(self.ref, 'Текст', confirmed=False)
        selection = self.service.grant_reference(self.ref, 'Текст', confirmed=True)
        self.assertNotIn('Текст', str(selection)); self.assertNotIn(str(self.ref), str(selection))
        reopened = bridge.PrivateQwenBridge(RuntimeModelManager(self.manager.root))
        job = reopened.job(selection, 'Привет', reference=self.ref, transcript='Текст')
        self.assertEqual(job.reference_rights_current.generation, selection['generation'])
        for ref, transcript in ((None, 'Текст'), (self.ref, 'Подмена')):
            with self.assertRaises(LocalTTSError): reopened.job(selection, 'Привет', reference=ref, transcript=transcript)
        new = reopened.grant_reference(self.ref, 'Текст', confirmed=True)
        with self.assertRaises(LocalTTSError): reopened.job(selection, 'Привет', reference=self.ref, transcript='Текст')
        self.assertFalse(reopened.revoke_reference(selection, confirmed=True))
        self.assertTrue(reopened.revoke_reference(new, confirmed=True))
        with self.assertRaises(LocalTTSError): reopened.job(new, 'Привет', reference=self.ref, transcript='Текст')

    def test_revoke_after_reference_deletion_model_removal_and_pin_change(self):
        self.install('qwen_base')
        selection = self.service.grant_reference(self.ref, 'Текст', confirmed=True)
        self.ref.unlink()
        self.service.remove_model('qwen_base', confirmed=True)
        reopened = bridge.PrivateQwenBridge(RuntimeModelManager(self.manager.root))
        listed = reopened.reference_grants()
        self.assertEqual(len(listed), 1)
        self.assertEqual(listed[0]['generation'], selection['generation'])
        self.assertNotIn('Текст', str(listed))
        self.assertNotIn(str(self.ref), str(listed))
        self.assertNotIn('runtime_tree', listed[0])
        with patch.object(bridge, '_SOURCE_PIN', RuntimeArchivePin('a'*64, 'b'*64)):
            with self.assertRaises(LocalTTSError):
                reopened.revoke_reference(selection, confirmed=False)
            self.assertFalse(reopened.revoke_reference(dict(selection, generation='0'*32), confirmed=True))
            self.assertTrue(reopened.revoke_reference(listed[0], confirmed=True))
            self.assertFalse(reopened.revoke_reference(selection, confirmed=True))
        self.assertEqual(reopened.reference_grants(), [])
        self.assertEqual(list((self.manager.root / '.reference-rights').glob('*.json')), [])

    def test_revocation_rejects_malformed_identifiers_without_deleting_receipt(self):
        self.install('qwen_base')
        selection = self.service.grant_reference(self.ref, 'Текст', confirmed=True)
        for override in ({'engine': 'qwen_custom'}, {'reference_sha256': '../escape'},
                         {'transcript_sha256': None}, {'model_version': '../bad'}, {'schema': True}):
            with self.assertRaises(LocalTTSError):
                self.service.revoke_reference(dict(selection, **override), confirmed=True)
        self.assertTrue(self.service.job(selection, 'Привет', reference=self.ref,
                                         transcript='Текст').reference_rights_current())

    def test_cancel_exact_active_job_then_revoke_after_store_unlock(self):
        self.install('qwen_base')
        selection = self.service.grant_reference(self.ref, 'Текст', confirmed=True)
        job = self.service.job(selection, 'Привет', reference=self.ref, transcript='Текст')
        stop = threading.Event()
        for snapshot, confirmed in ((selection, False), (dict(selection, generation='0'*32), True)):
            with self.assertRaises(LocalTTSError):
                self.service.cancel_and_revoke_reference(snapshot, confirmed=confirmed, active_job=job, stop=stop)
        self.assertFalse(stop.is_set())
        started = threading.Event()
        released = threading.Event()
        def worker():
            with self.manager._exclusive_model_operation():
                started.set()
                if stop.wait(3):
                    released.set()
        thread = threading.Thread(target=worker, daemon=True)
        thread.start()
        self.assertTrue(started.wait(2))
        try:
            self.assertTrue(self.service.cancel_and_revoke_reference(selection, confirmed=True, active_job=job, stop=stop))
            self.assertTrue(released.is_set())
            self.assertFalse(job.reference_rights_current())
        finally:
            stop.set(); thread.join(4)
        self.assertFalse(thread.is_alive())

    def test_source_and_runtime_corruption_and_license_fail_closed(self):
        self.install()
        selection = self.service.select('qwen_custom', 'vivian')
        job = self.service.job(selection, 'Привет')
        source = job.source_root / 'videotranslator/tts/qwen_runtime.py'
        source.write_bytes(b'evil')
        with self.assertRaises(LocalTTSError): self.service.job(selection, 'Привет')
        source.write_bytes(b'fixture only')
        runtime = job.segment_context(1, 'Привет', job.identity(((1, 'Привет'),)))['runtime_root']
        (runtime / 'python.exe').write_bytes(b'evil')
        with self.assertRaises(LocalTTSError): self.service.job(selection, 'Привет')
        (runtime / 'python.exe').write_bytes(b'fixture only')
        item, _ = _item('qwen_custom', job.request.model_version)
        (self.manager._item_path(item) / '.license-consent.json').unlink()
        with self.assertRaises(LocalTTSError): self.service.job(selection, 'Привет')

    def test_preview_uses_same_resolved_job(self):
        self.install('qwen_base')
        selection = self.service.grant_reference(self.ref, 'Текст', confirmed=True)
        with patch('videotranslator.ui.voice_preview.render_sample', return_value='sample.wav') as render:
            self.assertEqual(self.service.preview(selection, self.root, 'Привет', {}, 1, threading.Event(), reference=self.ref, transcript='Текст'), 'sample.wav')
            ctx = render.call_args.kwargs['_qwen_candidate']
            self.assertEqual(ctx['reference_grant'].generation, selection['generation'])
            self.assertEqual(ctx['source_revision'], bridge._SOURCE_REVISION)

    def test_blocked_engines_and_public_gate_stay_closed(self):
        from videotranslator.tts.local_contract import require_local_pipeline_ready
        for engine in ('chatterbox', 'xtts', 'silero', 'f5'):
            with self.assertRaises(LocalTTSError): self.service.install_model(engine, confirmed=True)
        with self.assertRaises(LocalTTSError): require_local_pipeline_ready('qwen_custom')

    def test_durable_queue_dispatch_requires_fresh_reference_and_exact_generation(self):
        from videotranslator.recovery.batch import create_batch_recovery_state
        from videotranslator.recovery.tasks import create_task_queue_state, create_translation_task, save_task_queue_state, load_task_queue_state
        self.install('qwen_base')
        transcript = 'Синтетический контрольный текст'
        selection = self.service.grant_reference(self.ref, transcript, confirmed=True)
        settings = {'voice': 'reference', 'target_language': 'ru', 'audio': {'voice_mode': 'qwen_base'}}
        batch = create_batch_recovery_state([], str(self.root), settings, _private_qwen_selection=selection)
        state = create_task_queue_state(); state['tasks'].append(create_translation_task(batch))
        path = self.root / 'queue.json'; save_task_queue_state(state, path)
        saved = path.read_text(encoding='utf-8'); self.assertNotIn(str(self.ref), saved); self.assertNotIn(transcript, saved)
        restored = load_task_queue_state(path)['tasks'][0]['batch_state']
        controller = bridge.PrivateQwenQueueController(self.service)
        stop = threading.Event()
        with self.assertRaises(LocalTTSError): controller.take(restored, stop)
        controller.bind(restored, reference=self.ref, transcript='Неверный текст')
        dispatch = controller.take(restored, stop)
        try:
            with self.assertRaises(LocalTTSError): controller.resolve(dispatch, restored)
        finally: controller.release(dispatch)
        controller.bind(restored, reference=self.ref, transcript=transcript)
        dispatch = controller.take(restored, stop)
        job = controller.resolve(dispatch, restored)
        self.assertEqual(job.reference_rights_current.generation, selection['generation'])
        with self.assertRaises(LocalTTSError): controller.cancel_and_revoke(dict(selection, generation='0'*32), confirmed=True, expected_dispatch=dispatch, record_cancel=lambda task_id: True)
        self.assertFalse(stop.is_set())
        with self.assertRaises(LocalTTSError):
            controller.cancel_and_revoke(selection, confirmed=True, expected_dispatch=object(), record_cancel=lambda _: True)
        self.assertFalse(stop.is_set())
        self.assertIs(controller.active_dispatch(restored['batch_id']), dispatch)
        recorded = []
        self.assertTrue(controller.cancel_and_revoke(selection, confirmed=True, expected_dispatch=dispatch, record_cancel=lambda task_id: recorded.append(task_id) or True))
        self.assertEqual(recorded, [restored['batch_id']]); self.assertTrue(stop.is_set()); self.assertFalse(job.reference_rights_current())
        controller.release(dispatch)
        controller.bind(restored, reference=self.ref, transcript=transcript)
        dispatch = controller.take(restored, threading.Event())
        try:
            with self.assertRaises(LocalTTSError): controller.resolve(dispatch, restored)
        finally: controller.release(dispatch)

    def test_both_model_interfaces_revoke_exact_active_base_task(self):
        from videotranslator.recovery.batch import create_batch_recovery_state
        from videotranslator.recovery.tasks import create_task_queue_state, create_translation_task, save_task_queue_state
        self.install('qwen_base')
        transcript = 'Тестовый текст'
        selection = self.service.grant_reference(self.ref, transcript, confirmed=True)
        settings = {'voice': 'reference', 'target_language': 'ru', 'audio': {'voice_mode': 'qwen_base'}}
        restored = create_batch_recovery_state([], str(self.root), settings, _private_qwen_selection=selection)
        state = create_task_queue_state(); state['tasks'].append(create_translation_task(restored))
        path = self.root / 'queue.json'
        controller = bridge.PrivateQwenQueueController(self.service)
        stop = threading.Event()
        controller.bind(restored, reference=self.ref, transcript=transcript)
        dispatch = controller.take(restored, stop)
        job = controller.resolve(dispatch, restored)
        from videotranslator.ui.models_tab import UIModelsMixin
        from videotranslator.ui.tasks import UITasksMixin
        from videotranslator.ui.desktop.options import model_action
        from unittest.mock import Mock
        from types import SimpleNamespace
        class Owner(UIModelsMixin, UITasksMixin):
            pass
        app = Owner()
        app.runtime_model_manager = self.manager
        app._private_qwen_queue = controller
        app._active_task_id = restored['batch_id']
        app._cancel_event = stop
        app._processing = True
        app._task_queue_lock = threading.RLock()
        app._task_queue_state = state
        state['tasks'][0]['status'] = 'running'
        app._resume_batch_state = restored
        app._persist_task_queue_safely = lambda: (save_task_queue_state(state, path) or True)
        app.ai_models_tree = Mock()
        app.ai_models_tree.exists.return_value = True
        app.ai_models_tree.selection.return_value = ('local-tts-qwen_base',)
        app.btn_model_rights = Mock()
        app.lbl_model_action = Mock()
        app._set_model_buttons_busy = Mock()
        app.refresh_ai_models = Mock()
        app._refresh_tasks_view = Mock()
        app._safe_after = lambda delay, fn, *args: fn(*args)
        app._refresh_model_selection_buttons()
        self.assertEqual(app.btn_model_rights.config.call_args.kwargs['state'], 'normal')
        binding = app._active_qwen_base_binding()
        self.assertIs(binding[0], dispatch)
        self.assertEqual(binding[1], selection)
        binding[1]['generation'] = '0'*32
        self.assertEqual(app._active_qwen_base_binding()[1], selection)
        app._active_task_id = 'stale'
        self.assertIsNone(app._active_qwen_base_binding())
        app._active_task_id = restored['batch_id']
        app._cancel_event = threading.Event()
        self.assertIsNone(app._active_qwen_base_binding())
        app._cancel_event = stop
        def synchronous_thread(*, target, **kw):
            return SimpleNamespace(start=target)
        with patch('videotranslator.ui.models_tab.threading.Thread', side_effect=synchronous_thread), \
             patch('videotranslator.ui.models_tab.messagebox.askyesno', return_value=False) as confirm, \
             patch('videotranslator.ui.models_tab.messagebox.showerror'), \
             patch('videotranslator.ui.models_tab._QwenRightsDialog') as dialog:
            app._model_action('rights')  # Tk button; denial does not stop or revoke.
            self.assertTrue(confirm.called)
            self.assertFalse(stop.is_set())
            dialog.assert_not_called()
            # A dialog can outlive its active job. Neither the old nor a new job
            # may be stopped by the stale captured dispatch.
            def switch_job(*args, **kwargs):
                controller.release(dispatch)
                controller.bind(restored, reference=self.ref, transcript=transcript)
                next_dispatch = controller.take(restored, stop)
                controller.resolve(next_dispatch, restored)
                return True
            confirm.side_effect = switch_job
            model_action(app, ['rights', 'local-tts-qwen_base'])
            self.assertFalse(stop.is_set())
            self.assertTrue(job.reference_rights_current())
            self.assertNotEqual(app._active_qwen_base_binding()[0], dispatch)
            self.assertIn('не выполнена', app.lbl_model_action.config.call_args.kwargs['text'])
            dispatch = app._active_qwen_base_binding()[0]
            confirm.side_effect = None
            confirm.return_value = True
            model_action(app, ['rights', 'local-tts-qwen_base'])
            self.assertTrue(stop.is_set())
            self.assertFalse(job.reference_rights_current())
            self.assertEqual(state['tasks'][0]['batch_state']['status'], 'cancellation_requested')
            import json
            self.assertEqual(json.loads(path.read_text(encoding='utf-8'))['tasks'][0]['batch_state']['status'], 'cancellation_requested')
            self.assertIn('отозвано', app.lbl_model_action.config.call_args.kwargs['text'])
        controller.release(dispatch)
        self.assertIsNone(app._active_qwen_base_binding())

    def test_durable_queue_rejects_raw_reference_and_mismatched_voice(self):
        from videotranslator.recovery.batch import create_batch_recovery_state, save_batch_recovery_state
        from videotranslator.recovery.tasks import create_task_queue_state, create_translation_task, save_task_queue_state
        self.install(); selection = self.service.select('qwen_custom', 'vivian')
        settings = {'voice': 'vivian', 'target_language': 'ru', 'audio': {'voice_mode': 'qwen_custom'}}
        with self.assertRaises(ValueError):
            create_batch_recovery_state([], str(self.root), settings, _private_qwen_selection=dict(selection, reference_path=str(self.ref)))
        with self.assertRaises(ValueError):
            create_batch_recovery_state([], str(self.root), dict(settings, voice='serena'), _private_qwen_selection=selection)
        with self.assertRaises(ValueError):
            create_batch_recovery_state([], str(self.root), dict(settings, audio=dict(settings['audio'], reference_path=str(self.ref))), _private_qwen_selection=selection)
        batch = create_batch_recovery_state([], str(self.root), settings, _private_qwen_selection=selection)
        state = create_task_queue_state(); state['tasks'].append(create_translation_task(batch))
        state['tasks'][0]['batch_state']['private_qwen_selection']['transcript'] = 'private text'
        path = self.root / 'queue.json'
        with self.assertRaises(ValueError): save_task_queue_state(state, path)
        self.assertFalse(path.exists())
        with self.assertRaises(ValueError): save_batch_recovery_state(state['tasks'][0]['batch_state'], path)
        self.assertFalse(path.exists())

    def test_existing_worker_publishes_private_job_with_durable_receipt(self):
        from test_task_queue_pass12 import BatchWorkerPass12Tests
        from videotranslator.ui.batch_start import UIBatchStartMixin
        from videotranslator.recovery.batch import create_batch_recovery_state, save_batch_recovery_state
        from videotranslator.recovery.tasks import create_translation_task, create_task_queue_state, save_task_queue_state
        from videotranslator.recovery.completion import publication_hook, private_qwen_publication
        from videotranslator.media.final_video import publish_video_candidate
        from unittest.mock import Mock
        from copy import deepcopy
        self.install(); selection = self.service.select('qwen_custom', 'vivian')
        source = self.root / 'input.mp4'; source.write_bytes(b'input')
        out = self.root / 'out'; out.mkdir()
        settings = {'model': 'small', 'voice': 'vivian', 'target_language': 'ru', 'audio': {'voice_mode': 'qwen_custom'}}
        batch = create_batch_recovery_state([str(source)], str(out), settings, _private_qwen_selection=selection)
        task = create_translation_task(batch); task['status'] = 'running'; batch = task['batch_state']
        state = create_task_queue_state(); state['tasks'].append(task)
        queue_path = self.root / 'queue.json'; mirror = self.root / 'mirror.json'
        controller = bridge.PrivateQwenQueueController(self.service)
        controller.bind(batch)
        test = self
        class Harness(UIBatchStartMixin, BatchWorkerPass12Tests.Harness):
            def __init__(self):
                super().__init__()
                self._private_qwen_queue = controller
                self._task_queue_lock = threading.RLock(); self._task_queue_state = state
                self._active_task_id = task['task_id']; self._closing = False
                self._on_task_batch_finished = Mock(); self._on_task_worker_crashed = Mock()
                self._task_start_failed = Mock(); self._open_batch_logger = Mock(); self._emit_batch_started = Mock()
            def _save_task_queue_state_from_worker(self, value):
                task['batch_state'] = deepcopy(value); save_task_queue_state(state, queue_path); return True
            def _persist_task_queue_safely(self):
                save_task_queue_state(state, queue_path); return True
            def _start_batch_worker(self, thread, value):
                thread.start(); thread.join(10); test.assertFalse(thread.is_alive()); return True
        h = Harness(); calls = []
        class Translator:
            def __init__(self, *_a, **_kw): self.completed_output_path = ''
            def process(self, _input, output, *_a, **kw):
                job = kw['_qwen_job']; calls.append(job)
                test.assertIs(private_qwen_publication.get()[0], job)
                test.assertIs(private_qwen_publication.get()[1], publication_hook.get())
                candidate = test.root / 'candidate.mp4'; candidate.write_bytes(b'encoded fixture')
                publish_video_candidate(str(candidate), output, lambda _: True,
                    _publication_guard=lambda: job.authorize(h._cancel_event))
                self.completed_output_path = output
                return True
        with patch('videotranslator.ui.batch_start.save_batch_recovery_state', side_effect=lambda state: save_batch_recovery_state(state, mirror)), \
             patch('videotranslator.ui.batch_worker.save_batch_recovery_state', side_effect=lambda state: save_batch_recovery_state(state, mirror)), \
             patch('videotranslator.ui.batch_worker.VideoTranslator', Translator):
            self.assertTrue(h._launch_queued_task(task))
        self.assertEqual(len(calls), 1)
        self.assertEqual(task['batch_state']['status'], 'completed', str(h.problems))
        result = task['batch_state']['files'][0]
        self.assertEqual(result['status'], 'succeeded')
        self.assertEqual(result['completion_receipt']['kind'], 'encoded')
        self.assertEqual(Path(result['output_path']).read_bytes(), b'encoded fixture')
        self.assertIsNone(controller._active)
        self.assertIsNone(private_qwen_publication.get()); self.assertIsNone(publication_hook.get())
        self.assertTrue(queue_path.exists()); self.assertTrue(mirror.exists())

    def test_unbound_private_queue_never_launches_worker(self):
        from test_task_queue_pass11 import InvalidSavedSettingsPass11Tests
        from videotranslator.recovery.batch import create_batch_recovery_state
        from videotranslator.recovery.tasks import create_translation_task
        self.install(); selection = self.service.select('qwen_custom', 'vivian')
        settings = {'model': 'small', 'voice': 'vivian', 'target_language': 'ru', 'audio': {'voice_mode': 'qwen_custom'}}
        task = create_translation_task(create_batch_recovery_state([], str(self.root), settings, _private_qwen_selection=selection))
        h = InvalidSavedSettingsPass11Tests.Harness()
        with patch('videotranslator.ui.batch_start.messagebox.showerror'), patch('videotranslator.ui.batch_start.threading.Thread') as thread:
            self.assertFalse(h._launch_queued_task(task)); thread.assert_not_called()
