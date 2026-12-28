import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

from videotranslator.models.catalog import get_catalog
from videotranslator.models.local_packages import describe_local_candidates, is_local_candidate_id
from videotranslator.ui.desktop.options import model_action, read_catalog
from videotranslator.ui.models_tab import UIModelsMixin


class LocalCandidateCatalogTests(unittest.TestCase):
    def test_candidate_metadata_and_legacy_catalog_separation(self):
        rows = {r['engine']: r for r in describe_local_candidates()}
        self.assertEqual(set(rows), {'qwen_custom', 'qwen_base', 'chatterbox'})
        self.assertEqual(rows['qwen_custom']['size_bytes'], 2498383610)
        self.assertEqual(rows['qwen_base']['size_bytes'], 2516100892)
        self.assertEqual(rows['chatterbox']['size_bytes'], 1056381804 + 2143989928 + 5695784)
        legacy = {row['id'] for row in get_catalog()}
        for row in rows.values():
            self.assertNotIn(row['id'], legacy)
            self.assertTrue(is_local_candidate_id(row['id']))
            self.assertFalse(row['installed'])
            self.assertFalse(row['ready'])
            self.assertTrue(row['read_only'])
            self.assertIn('runtime', row['disk_note'])
            self.assertIn('модел', row['license_note'])
            self.assertIn('не', row['status'].lower())
            self.assertTrue(all(url.startswith('https://') for _, url in row['license_terms']))
        self.assertIn('не менее', rows['chatterbox']['size_note'])
        self.assertIn('MIT', rows['chatterbox']['license_note'])
        for engine in ('silero', 'xtts', 'f5'):
            self.assertTrue(is_local_candidate_id('local-tts-' + engine))
        self.assertFalse(is_local_candidate_id('piper-engine'))
        self.assertFalse(is_local_candidate_id('local-tts-other'))

    def test_desktop_candidate_rows_allow_only_safe_maintenance_not_selection(self):
        a = SimpleNamespace(ai_models_tree=Mock(), runtime_model_manager=Mock(root='test'),
                            _model_action=Mock(), _processing=False)
        a.ai_models_tree.exists.return_value = True
        a.ai_models_tree.item.return_value = ('', '', '', '', '', 'Установлено')
        data = read_catalog(a)['items']
        candidates = [m for m in data if m.get('readOnly')]
        self.assertEqual({m['engine'] for m in candidates}, {'qwen_custom', 'qwen_base', 'chatterbox'})
        for m in candidates:
            self.assertFalse(m['available'])
            self.assertNotEqual(m['kind'], 'voice')
            self.assertTrue(m['licenseTerms'])
            permitted = {'verify', 'remove'} if m['engine'] in ('qwen_custom', 'qwen_base') else set()
            if m['engine'] == 'qwen_base':
                permitted.add('rights')
            for op in ('install', 'verify', 'remove', 'update', 'unplan', 'rights'):
                a._model_action.reset_mock()
                if op in permitted:
                    model_action(a, [op, m['id']])
                    a._model_action.assert_called_once_with(op)
                else:
                    with self.assertRaises(ValueError):
                        model_action(a, [op, m['id']])
                    a._model_action.assert_not_called()
        a._model_action.reset_mock()
        for engine in ('silero', 'xtts', 'f5'):
            with self.assertRaises(ValueError):
                model_action(a, ['install', 'local-tts-' + engine])
        a._model_action.assert_not_called()
        self.assertTrue(next(m for m in data if m['id'] == 'piper-engine')['available'])

    def test_tk_selection_disables_actions_and_preserves_legacy_buttons(self):
        a = UIModelsMixin()
        a._processing = False
        a.ai_models_tree = Mock()
        a.ai_models_tree.selection.return_value = ('local-tts-chatterbox',)
        a.lbl_model_action = Mock()
        buttons = ('btn_model_install', 'btn_model_remove', 'btn_model_verify', 'btn_model_update')
        for attr in (*buttons, 'btn_model_refresh'):
            setattr(a, attr, Mock())
        a._refresh_model_selection_buttons()
        for attr in buttons:
            getattr(a, attr).config.assert_called_with(state='disabled')
        a.btn_model_refresh.config.assert_called_with(state='normal')
        a.runtime_model_manager = Mock()
        for op in ('install', 'verify', 'remove', 'update'):
            a._model_action(op)
        self.assertEqual(a.runtime_model_manager.mock_calls, [])
        a.ai_models_tree.selection.return_value = ('local-tts-qwen_base',)
        a.btn_model_rights = Mock()
        a._refresh_model_selection_buttons()
        a.btn_model_install.config.assert_called_with(state='disabled')
        a.btn_model_update.config.assert_called_with(state='disabled')
        a.btn_model_verify.config.assert_called_with(state='normal')
        a.btn_model_remove.config.assert_called_with(state='normal')
        a.btn_model_rights.config.assert_called_with(state='normal', text='Права на голос')
        a._qwen_model_action = Mock()
        for op in ('verify', 'remove', 'rights'):
            a._model_action(op)
            a._qwen_model_action.assert_called_with(op, 'local-tts-qwen_base')
        a._qwen_model_action.reset_mock()
        a._model_action('install')
        a._model_action('update')
        a._qwen_model_action.assert_not_called()
        a.ai_models_tree.selection.return_value = ('piper-engine',)
        a._refresh_model_selection_buttons()
        for attr in buttons:
            getattr(a, attr).config.assert_called_with(state='normal')

    def test_shared_rights_ui_requires_explicit_confirmation(self):
        a = UIModelsMixin()
        a.root = Mock()
        a.runtime_model_manager = Mock()
        a._set_model_buttons_busy = Mock()
        a.lbl_model_action = Mock()
        a.refresh_ai_models = Mock()
        a._safe_after = lambda delay, fn, *args: fn(*args)
        snapshot = {'generation': 'fixture'}
        def synchronous_thread(*, target, **kw):
            return SimpleNamespace(start=target)
        with patch('videotranslator.tts.qwen_bridge.PrivateQwenBridge') as factory, \
             patch('videotranslator.ui.models_tab.threading.Thread', side_effect=synchronous_thread), \
             patch('videotranslator.ui.models_tab._QwenRightsDialog') as dialog, \
             patch('videotranslator.ui.models_tab.messagebox.askyesno') as confirm:
            service = factory.return_value
            service.reference_grants.return_value = [snapshot]
            dialog.return_value.result = snapshot
            confirm.return_value = False
            a._qwen_model_action('rights', 'local-tts-qwen_base')
            service.revoke_reference.assert_not_called()
            a._set_model_buttons_busy.assert_called_with(False)
            confirm.return_value = True
            service.revoke_reference.return_value = True
            a._qwen_model_action('rights', 'local-tts-qwen_base')
            service.revoke_reference.assert_called_once_with(snapshot, confirmed=True)
            a._set_model_buttons_busy.assert_called_with(False)
            service.status.return_value = {'model_files': 'verified', 'runtime': 'missing', 'source': 'unverified'}
            a._qwen_model_action('verify', 'local-tts-qwen_custom')
            service.status.assert_called_once_with('qwen_custom')
            self.assertIn('Публичная озвучка закрыта', a.lbl_model_action.config.call_args.kwargs['text'])
            confirm.return_value = False
            a._qwen_model_action('remove', 'local-tts-qwen_custom')
            service.remove_model.assert_not_called()
            confirm.return_value = True
            a._qwen_model_action('remove', 'local-tts-qwen_custom')
            service.remove_model.assert_called_once_with('qwen_custom', confirmed=True)


if __name__ == '__main__':
    unittest.main()
