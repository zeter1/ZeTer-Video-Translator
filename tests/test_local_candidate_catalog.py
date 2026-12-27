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
        self.assertEqual(set(rows), {'silero', 'xtts', 'f5'})
        self.assertEqual(rows['silero']['size_bytes'], 147664410)
        self.assertEqual(rows['xtts']['size_bytes'], 1863601630 + 7754818 + 4355 + 335171)
        self.assertEqual(rows['f5']['size_bytes'], 1348435761 + 565 + 13800 + 461 + 54365991)
        legacy = {row['id'] for row in get_catalog()}
        for row in rows.values():
            self.assertNotIn(row['id'], legacy)
            self.assertTrue(is_local_candidate_id(row['id']))
            self.assertFalse(row['installed'])
            self.assertFalse(row['ready'])
            self.assertTrue(row['read_only'])
            self.assertIn('runtime', row['disk_note'])
            self.assertIn('Некоммерческое', row['license_note'])
            self.assertTrue(all(url.startswith('https://') for _, url in row['license_terms']))
        self.assertFalse(is_local_candidate_id('piper-engine'))
        self.assertFalse(is_local_candidate_id('local-tts-other'))

    def test_desktop_candidate_rows_are_not_selectable_or_dispatchable(self):
        a = SimpleNamespace(ai_models_tree=Mock(), runtime_model_manager=Mock(root='test'),
                            _model_action=Mock(), _processing=False)
        a.ai_models_tree.exists.return_value = True
        a.ai_models_tree.item.return_value = ('', '', '', '', '', 'Установлено')
        data = read_catalog(a)['items']
        candidates = [m for m in data if m.get('readOnly')]
        self.assertEqual(len(candidates), 3)
        for m in candidates:
            self.assertFalse(m['available'])
            self.assertNotEqual(m['kind'], 'voice')
            self.assertTrue(m['licenseTerms'])
            for op in ('install', 'verify', 'remove', 'update', 'unplan'):
                with self.assertRaises(ValueError):
                    model_action(a, [op, m['id']])
        a._model_action.assert_not_called()
        self.assertTrue(next(m for m in data if m['id'] == 'piper-engine')['available'])

    def test_tk_selection_disables_actions_and_preserves_legacy_buttons(self):
        a = UIModelsMixin()
        a._processing = False
        a.ai_models_tree = Mock()
        a.ai_models_tree.selection.return_value = ('local-tts-xtts',)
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
