"""Pinned adapter regression; no model imports or inference in unit tests."""
from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from tools.local_mt_auto_executor import ProviderFailure
from tools.local_mt_contracts import Segment
from tools.local_mt_installed_inventory import observe_local_model
from tools.local_mt_pinned_argos import PinnedArgosAdapter


class PinnedArgosTests(unittest.TestCase):
    def setUp(self):
        self.temp = TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name) / 'package'
        (self.root / 'model').mkdir(parents=True)
        for name, value in {
            'metadata.json': b'{"from_code":"en","to_code":"ru","package_version":"1.9"}',
            'model/config.json': b'{}',
            'model/shared_vocabulary.json': b'[]',
            'model/model.bin': b'weights',
            'sentencepiece.model': b'tokens',
        }.items():
            (self.root / name).write_bytes(value)
        self.obs = observe_local_model('argos', self.root)
        self.adapter = PinnedArgosAdapter(self.root, self.obs, ('en', 'ru'), clock=lambda: 0)
        self.row = Segment('s', 'Hello', 0, 1000)
        self.proof = self.adapter.prepare_provenance(self.row)

    def test_prepare_and_initiate_are_declarative(self):
        with patch('tools.local_mt_pinned_argos.observe_local_model', side_effect=AssertionError):
            self.assertEqual(self.adapter.prepare_provenance(self.row), self.proof)
            self.adapter.initiate_pinned(self.row, 10, self.proof)
        self.assertIsNone(self.proof.model_revision)

    def test_wrong_pair_and_receipt(self):
        with self.assertRaises(ValueError):
            PinnedArgosAdapter(self.root, self.obs, ('ru', 'en'))
        with self.assertRaises(ProviderFailure):
            self.adapter.initiate_pinned(self.row, 10, replace(self.proof, model_id='other'))

    def test_mutated_files_rejected_before_inference(self):
        handle = self.adapter.initiate_pinned(self.row, 10, self.proof)
        (self.root / 'model/config.json').write_bytes(b'{"changed":true}')
        with patch.object(self.adapter, '_infer', side_effect=AssertionError):
            with self.assertRaises(ProviderFailure):
                self.adapter.wait_pinned(handle, 10)

    def test_unobserved_extra_file_rejected(self):
        handle = self.adapter.initiate_pinned(self.row, 10, self.proof)
        (self.root / 'model/extra.bin').write_bytes(b'unknown')
        with patch.object(self.adapter, '_infer', side_effect=AssertionError):
            with self.assertRaises(ProviderFailure):
                self.adapter.wait_pinned(handle, 10)

    def test_mutation_during_inference_rejected(self):
        handle = self.adapter.initiate_pinned(self.row, 10, self.proof)
        def mutate(text):
            (self.root / 'model/model.bin').write_bytes(b'changed')
            return 'test'
        with patch.object(self.adapter, '_infer', side_effect=mutate):
            with self.assertRaises(ProviderFailure):
                self.adapter.wait_pinned(handle, 10)

    def test_result_binds_source_and_receipt(self):
        handle = self.adapter.initiate_pinned(self.row, 10, self.proof)
        with patch.object(self.adapter, '_infer', return_value='test') as infer:
            result = self.adapter.wait_pinned(handle, 10)
        infer.assert_called_once_with('Hello')
        self.assertEqual(result.provenance, self.proof)
        self.assertEqual((result.candidate.id, result.candidate.source,
                          result.candidate.start_ms, result.candidate.end_ms),
                         ('s', 'Hello', 0, 1000))

    def test_timeout_and_invalid_result(self):
        with self.assertRaises(ProviderFailure):
            self.adapter.initiate_pinned(self.row, 0, self.proof)
        handle = self.adapter.initiate_pinned(self.row, 10, self.proof)
        with patch.object(self.adapter, '_infer', return_value=''):
            with self.assertRaises(ProviderFailure):
                self.adapter.wait_pinned(handle, 10)

    def test_handle_cannot_be_replayed_or_moved(self):
        handle = self.adapter.initiate_pinned(self.row, 10, self.proof)
        other = PinnedArgosAdapter(self.root, self.obs, ('en', 'ru'), clock=lambda: 0)
        with self.assertRaises(ProviderFailure):
            other.wait_pinned(handle, 10)
        with patch.object(self.adapter, '_infer', return_value='test') as infer:
            self.adapter.wait_pinned(handle, 10)
            with self.assertRaises(ProviderFailure):
                self.adapter.wait_pinned(handle, 10)
            infer.assert_called_once()

    def test_unknown_runtime_rejected_before_native_import(self):
        handle = self.adapter.initiate_pinned(self.row, 10, self.proof)
        with patch('tools.local_mt_pinned_argos.metadata.version', return_value='99'):
            with self.assertRaises(ProviderFailure) as error:
                self.adapter.wait_pinned(handle, 10)
        self.assertEqual(str(error.exception), 'UNSUPPORTED')

    def test_wrong_decoder_config_rejected_before_translate_import(self):
        import sys
        from types import ModuleType, SimpleNamespace
        parent = ModuleType('argostranslate')
        parent.__path__ = []
        settings = ModuleType('argostranslate.settings')
        parent.settings = settings
        local = object()
        settings.ModelProvider = SimpleNamespace(OPENNMT=local)
        settings.model_provider = local
        settings.device = 'cuda'
        versions = {'argostranslate':'1.11.0','ctranslate2':'4.6.2','sentencepiece':'0.2.1'}
        handle = self.adapter.initiate_pinned(self.row, 10, self.proof)
        with patch.dict(sys.modules, {'argostranslate':parent,
                                     'argostranslate.settings':settings,
                                     'argostranslate.translate':None}):
            with patch('tools.local_mt_pinned_argos.metadata.version', side_effect=versions.__getitem__):
                with self.assertRaises(ProviderFailure) as error:
                    self.adapter.wait_pinned(handle, 10)
        self.assertEqual(str(error.exception), 'DISPATCH_INVALIDATED')

    def test_executor_rejects_misregistered_route_before_reservation(self):
        from tools.local_mt_auto_executor import AutoExecutor, Budget, Snapshot
        from tools.local_mt_auto_policy import InventoryEntry, RoutePolicy
        from tools.local_mt_attempt_ledger import AttemptLedger
        for i, (provider, kind, pair) in enumerate((
            ('wrong-alias', 'local', ('en', 'ru')),
            ('argos-en-ru', 'online', ('en', 'ru')),
            ('argos-en-ru', 'local', ('ru', 'en')),
        )):
            with self.subTest(provider=provider, kind=kind, pair=pair):
                ledger = AttemptLedger(self.root.parent / (self.root.name + str(i) + '.sqlite'),
                    job='route-test', pair=pair, policy_version='test', max_calls=1,
                    max_online_chars=100, expires_at=4102444800, provenance_version=2,
                    models={provider:(kind,'unknown',self.obs.weights_sha256)})
                inv = (InventoryEntry(provider, kind, frozenset({pair}), True, True, True, 1, 0),)
                ex = AutoExecutor(pair, lambda: Snapshot(inv,RoutePolicy(False,frozenset(),10,0),
                    {provider:0},0), {provider:self.adapter}, Budget(1,100,10),
                    lambda:0,lambda:False,explicit_consent=True,attempt_ledger=ledger)
                try:
                    ex.set_allowed(frozenset({provider}))
                    with patch.object(self.adapter, '_infer', return_value='test') as infer:
                        result = ex.run((self.row,))[0]
                    self.assertEqual(result.status, 'BLOCKED')
                    self.assertEqual(ledger.counts(), (0,0))
                    infer.assert_not_called()
                finally:
                    ex.close()


if __name__ == '__main__':
    unittest.main()
