"""Private startup contract and opt-in real Tk widget smoke, no real inference."""
import os
import json
import time
from pathlib import Path
import sys
import tempfile
import threading
import queue
import unittest
from unittest.mock import Mock, patch

from videotranslator.models.manager_v8 import RuntimeModelManager
from videotranslator.tts.qwen_bridge import PrivateQwenBridge
from videotranslator.ui.app import App
from videotranslator.ui.qwen_private import private_adapter


class QwenStartupTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.profile = Path(temporary.name).resolve()
        self.state = self.profile / 'app-state'; self.state.mkdir()
        self.home = self.profile / 'home'; self.home.mkdir()
        self.manager = RuntimeModelManager(self.profile / 'store')
        self.service = PrivateQwenBridge(self.manager)
        env = patch.dict(os.environ, {'VIDEO_TRANSLATOR_RUNTIME_DIR': str(self.state),
                                     'VIDEO_TRANSLATOR_MODELS_DIR': str(self.manager.root),
                                     'HOME': str(self.home), 'USERPROFILE': str(self.home),
                                     'LOCALAPPDATA': str(self.home / 'LocalAppData'),
                                     'APPDATA': str(self.home / 'RoamingAppData')})
        env.start(); self.addCleanup(env.stop)
        argv = patch.object(sys, 'argv', ['video_translator.py', '--classic'])
        argv.start(); self.addCleanup(argv.stop)

    def mocked_app(self, **kwargs):
        root = Mock(); root.winfo_screenheight.return_value = 900
        with patch.multiple(App, _build_ui=Mock(), load_settings=Mock(), _show_translation_mode=Mock(),
                            _load_task_queue=Mock(), _apply_keep_state=Mock()), \
             patch('videotranslator.ui.app.ProblemLogger'):
            return App(root, **kwargs)

    def test_explicit_startup_binds_exact_manager_and_fresh_controller(self):
        first = self.mocked_app(_private_qwen_service=self.service)
        adapter = private_adapter(first)
        self.assertIsNotNone(adapter)
        self.assertIs(first.runtime_model_manager, self.manager)
        self.assertIs(first._private_qwen_queue, adapter.controller)
        self.assertEqual(first.config_file, self.state / 'private-qwen-settings.json')
        second = self.mocked_app(_private_qwen_service=self.service)
        self.assertIsNot(private_adapter(second), adapter)
        self.assertIsNot(second._private_qwen_queue, first._private_qwen_queue)
        self.assertIsNone(private_adapter(second).selection)

    def test_environment_alone_never_attaches_adapter(self):
        normal = self.mocked_app()
        self.assertIsNone(private_adapter(normal))
        self.assertEqual(normal.config_file, self.home / '.video_translator_max_quality_sync.json')

    def test_invalid_service_or_mismatched_profile_fails_before_ui(self):
        root = Mock()
        with self.assertRaisesRegex(TypeError, 'trusted PrivateQwenBridge'):
            App(root, _private_qwen_service={'service': self.service})
        self.assertEqual(root.mock_calls, [])
        with patch.dict(os.environ, {'VIDEO_TRANSLATOR_RUNTIME_DIR': str(self.state / 'other')}):
            with self.assertRaisesRegex(ValueError, 'private runtime profile'):
                App(root, _private_qwen_service=self.service)
        self.assertEqual(root.mock_calls, [])

    def test_owned_tk_callbacks_are_removed_on_run_and_cancel(self):
        import tkinter as tk
        root = tk.Tcl()
        app = App.__new__(App)
        app.root, app._closing, app._safe_after_ids = root, False, set()
        app._ui_events = queue.SimpleQueue()
        calls = []
        self.assertTrue(app._safe_after(0, calls.append, 'ran'))
        root.update()
        self.assertEqual(calls, ['ran'])
        self.assertFalse(app._safe_after_ids)
        self.assertTrue(app._safe_after(60000, calls.append, 'late'))
        pending = set(root.tk.splitlist(root.tk.call('after', 'info')))
        self.assertTrue(pending)
        self.assertEqual(app._safe_after_ids, pending)
        worker = threading.Thread(target=lambda: app._safe_after(1, calls.append, 'worker'))
        worker.start(); worker.join()
        self.assertEqual(app._ui_events.get_nowait()[0], 1)
        app._closing = True
        app._cancel_safe_after_callbacks()
        self.assertFalse(app._safe_after_ids)
        self.assertFalse(root.tk.splitlist(root.tk.call('after', 'info')))
        self.assertEqual(calls, ['ran'])
        self.assertFalse(app._safe_after(0, calls.append, 'closed'))

    @unittest.skipUnless(os.environ.get('VT_RUN_PRIVATE_TK_TEST') == '1', 'opt-in actual Tk display')
    def test_real_tk_widget_startup_and_reopen(self):
        import tkinter as tk
        from videotranslator.core.instance_lock import ApplicationInstanceLock
        from videotranslator.ui.desktop.options import read_catalog
        first_controller = None
        for private in (False, True, True):
            with ApplicationInstanceLock():
                root = tk.Tk()
                app = None
                try:
                    app = App(root, _private_qwen_service=self.service if private else None)
                    root.update_idletasks()
                    self.assertNotIn('local-tts-chatterbox', app.ai_models_tree.get_children())
                    self.assertTrue(app.ai_models_tree.exists('local-tts-qwen_base'))
                    app.ai_models_tree.selection_set('local-tts-qwen_custom')
                    app._refresh_model_selection_buttons()
                    adapter = private_adapter(app)
                    self.assertEqual(adapter is not None, private)
                    self.assertEqual(str(app.btn_model_install['state']), 'normal' if private else 'disabled')
                    self.assertEqual(bool(app.btn_qwen_select.winfo_manager()), private)
                    if private:
                        self.assertEqual(str(app.btn_qwen_preview['state']), 'disabled')
                    catalog = read_catalog(app)
                    row = next(item for item in catalog['items'] if item['id'] == 'local-tts-qwen_custom')
                    self.assertEqual(row['privateQwen'], private)
                    self.assertFalse(row['available'])
                    self.assertNotIn('local-tts-chatterbox', {m['id'] for m in catalog['items']})
                    if private:
                        self.assertIs(app.runtime_model_manager, self.manager)
                        self.assertIsNot(adapter.controller, first_controller)
                        first_controller = adapter.controller
                        self.assertIsNone(adapter.selection)
                        # Native button dispatch, scripted decline, no downloads or consent.
                        with patch('videotranslator.ui.dialogs.askyesno', return_value=False) as confirm, \
                             patch('tkinter.filedialog.askopenfilename') as pick:
                            app.btn_model_install.invoke()
                            confirm.assert_called_once(); pick.assert_not_called()
                        self.assertFalse(app._model_action_running)
                        self.assertEqual(self.service.status('qwen_custom')['model_files'], 'missing')
                finally:
                    if app is not None:
                        pending = set(app._safe_after_ids)
                        app._on_close()
                        self.assertFalse(app._safe_after_ids)
                        self.assertFalse(pending.intersection(root.tk.splitlist(root.tk.call('after', 'info'))))
                    else:
                        root.destroy()
        self.assertTrue((self.state / 'private-qwen-settings.json').is_file())

    @unittest.skipUnless(os.name == 'nt' and os.environ.get('VT_RUN_PRIVATE_WEBVIEW2_TEST') == '1',
                         'opt-in actual Windows WebView2')
    def test_real_webview2_model_catalog_and_install_decline(self):
        import tkinter as tk
        from videotranslator.core.instance_lock import ApplicationInstanceLock

        def wait_until(root, predicate, label, timeout=25):
            deadline = time.monotonic() + timeout
            pending = None
            errors = []
            matched = False

            def poll():
                nonlocal pending, matched
                pending = None
                try:
                    matched = bool(predicate())
                    if matched or time.monotonic() >= deadline:
                        root.quit()
                        return
                    pending = root.after(25, poll)
                except BaseException as exc:
                    errors.append(exc)
                    root.quit()

            pending = root.after(0, poll)
            try:
                root.mainloop()
            finally:
                if pending is not None:
                    root.after_cancel(pending)
            if errors:
                raise errors[0]
            if not matched:
                self.fail(label)


        def close_and_verify_profile(app, desktop):
            # Production closes the controller but retains its persistent profile.
            # Only this test owns a disposable profile and must await SDK release.
            import ctypes
            import shutil

            env = getattr(desktop, 'env', None)
            core = getattr(desktop, 'core', None)
            if env is None or core is None or desktop.closed:
                app._on_close()
                return False
            exited = []
            subscribed = sta = False

            def on_exit(_, args):
                # Only copy event arguments; no Tk or reentrant SDK calls.
                exited.append((int(args.BrowserProcessId), str(args.BrowserProcessExitKind)))

            try:
                try:
                    profile = self.home / 'LocalAppData' / 'ZeTer Video Translator' / 'WebView2'
                    self.assertEqual(Path(str(env.UserDataFolder)).resolve(), profile.resolve())
                    self.assertTrue(profile.resolve().is_relative_to(self.profile))
                    self.assertTrue(profile.is_dir())
                    pid = int(core.BrowserProcessId)
                    self.assertGreater(pid, 0)
                    core = None
                    # Keep this STA alive independently of Window.close's balanced
                    # OleUninitialize until the environment event has been observed.
                    status = ctypes.windll.ole32.OleInitialize(None)
                    self.assertIn(status, (0, 1))
                    sta = True
                    env.BrowserProcessExited += on_exit
                    subscribed = True
                finally:
                    app._on_close()
                self.assertTrue(desktop.closed and not desktop.active)
                self.assertIsNone(desktop.controller)
                self.assertIsNone(desktop.core)
                self.assertIsNone(desktop.env)
                # The application's root is gone. Pump the same owner thread using
                # a separate hidden Tk root, not a blocking sleep or a process kill.
                pump = tk.Tk()
                try:
                    pump.withdraw()
                    wait_until(pump, lambda: any(p == pid for p, _ in exited),
                               'Owned WebView2 browser process did not exit', timeout=25)
                finally:
                    pump.destroy()
                self.assertEqual([kind for p, kind in exited if p == pid], ['Normal'])
                print('WebView2 BrowserProcessExited: matching PID, Normal', flush=True)
                # SDK exit event signifies release of browser resources, including
                # the profile. A real deletion remains mandatory; no ignored errors.
                shutil.rmtree(profile)
                self.assertFalse(profile.exists())
                print('WebView2 isolated profile removed', flush=True)
            finally:
                try:
                    if subscribed:
                        env.BrowserProcessExited -= on_exit
                finally:
                    core = env = None
                    if sta:
                        ctypes.windll.ole32.OleUninitialize()
            return True

        with patch.object(sys, 'argv', ['video_translator.py']), ApplicationInstanceLock(), \
                patch.object(App, 'schedule_model_maintenance'):
            root = tk.Tk()
            app = None
            cleanup_verified = False
            try:
                app = App(root, _private_qwen_service=self.service)
                desktop = app.desktop
                self.assertIsNotNone(desktop)
                wait_until(root, lambda: desktop.painted or desktop.closed, 'WebView2 paint timed out')
                self.assertTrue(desktop.painted and desktop.active and not desktop.closed,
                                'Native WebView2 unavailable or fell back to Tk: ' +
                                json.dumps(desktop.startup_diagnostics(), sort_keys=True))
                self.assertTrue(desktop.controller.IsVisible)

                def script(source):
                    task = desktop.core.ExecuteScriptAsync(source)
                    wait_until(root, lambda: task.IsCompleted, 'WebView2 script timed out')
                    self.assertFalse(task.IsFaulted or task.IsCanceled)
                    return json.loads(str(task.Result))

                self.assertTrue(script("document.querySelector('[data-a=go][data-v=models]').click(); true"))
                self.assertEqual(script("Array.from(document.querySelectorAll('[data-a=modelInfo]')).map(x=>x.dataset.v).filter(x=>x.startsWith('local-tts-')).sort()"),
                                 ['local-tts-qwen_base', 'local-tts-qwen_custom'])
                self.assertTrue(script("document.querySelector('[data-a=modelInfo][data-v=local-tts-qwen_custom]').click(); true"))
                with patch('videotranslator.ui.dialogs.askyesno', return_value=False) as confirm, \
                        patch('tkinter.filedialog.askopenfilename') as pick:
                    self.assertTrue(script("document.querySelector('[data-a=install][data-v=local-tts-qwen_custom]').click(); true"))
                    wait_until(root, lambda: confirm.called, 'Renderer install action did not reach native dialog')
                    confirm.assert_called_once()
                    pick.assert_not_called()
                self.assertFalse(app._model_action_running)
                self.assertIsNone(private_adapter(app).selection)
                self.assertEqual(self.service.status('qwen_custom')['model_files'], 'missing')
            finally:
                if app is not None:
                    desktop = app.desktop
                    if desktop is not None:
                        print('WebView2 before close: ' + json.dumps(desktop.startup_diagnostics(), sort_keys=True), flush=True)
                    if desktop is None:
                        app._on_close()
                    else:
                        cleanup_verified = close_and_verify_profile(app, desktop)
                    if desktop is not None:
                        print('WebView2 after close: ' + json.dumps(desktop.startup_diagnostics(), sort_keys=True), flush=True)
                else:
                    root.destroy()
            self.assertTrue(cleanup_verified, 'Native WebView2 profile release was not verified')


if __name__ == '__main__':
    unittest.main()
