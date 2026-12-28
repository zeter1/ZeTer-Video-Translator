import unittest
from types import SimpleNamespace
from unittest.mock import Mock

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

    def test_desktop_candidate_rows_are_not_selectable_or_dispatchable(self):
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
            for op in ('install', 'verify', 'remove', 'update', 'unplan'):
                with self.assertRaises(ValueError):
                    model_action(a, [op, m['id']])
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
        a.ai_models_tree.selection.return_value = ('piper-engine',)
        a._refresh_model_selection_buttons()
        for attr in buttons:
            getattr(a, attr).config.assert_called_with(state='normal')


if __name__ == '__main__':
    unittest.main()
