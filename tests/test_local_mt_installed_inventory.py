"""Read-only inventory of explicit installed model roots; not inference evidence."""
import hashlib
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from tools.local_mt_installed_inventory import observe_local_model
from videotranslator.models.catalog import MARIAN_MODEL_FILES
from videotranslator.translation.local.quickmt_engine import MODEL_FILES


class InstalledInventoryTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)

    def put(self, rel, data=b'weights'):
        p = self.root / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(data)
        return p

    def fill_argos(self, metadata=None):
        self.put('metadata.json', metadata or b'{"from_code":"en","to_code":"ru","package_version":"1.9"}')
        self.put('sentencepiece.model', b'tokenizer')
        self.put('model/config.json', b'{"architecture":"example"}')
        self.put('model/model.bin')
        self.put('model/shared_vocabulary.json', b'["word"]')

    def fill_marian(self, legacy=False):
        for name in MARIAN_MODEL_FILES:
            if legacy and name == 'model.safetensors':
                self.put('pytorch_model.bin')
            else:
                self.put(name, b'{}' if name.endswith('.json') else b'weights')

    def test_argos_observes_bytes_without_claiming_runtime_or_revision(self):
        self.fill_argos()
        self.put('install_manifest.json', b'{"model_revision":"not-proof","ready":true}')
        item = observe_local_model('argos', self.root)
        self.assertTrue(item.file_complete)
        self.assertEqual(item.pair, ('en', 'ru'))
        self.assertEqual(item.package_version, '1.9')
        self.assertIsNone(item.model_revision)
        self.assertEqual(item.weights_sha256, hashlib.sha256(b'weights').hexdigest())
        self.assertEqual(len(item.files), 5)
        self.assertEqual(item, observe_local_model('argos', self.root))
        self.assertFalse(hasattr(item, 'ready'))
        self.put('model/config.json', b'{"architecture":"changed"}')
        changed = observe_local_model('argos', self.root)
        self.assertEqual(item.weights_sha256, changed.weights_sha256)
        self.assertNotEqual(item.artifact_sha256, changed.artifact_sha256)

    def test_marian_legacy_manifest_does_not_make_model_complete(self):
        self.fill_marian(legacy=True)
        self.put('install_manifest.json', b'{"schema":1,"model_id":"marian-en-ru"}')
        item = observe_local_model('marian', self.root)
        self.assertFalse(item.file_complete)
        self.assertEqual(item.failure, 'MISSING_REQUIRED_FILES')
        self.assertIn('model.safetensors', item.missing)
        self.assertTrue(item.legacy_weights_present)
        self.assertIsNone(item.weights_sha256)
        self.assertIsNone(item.artifact_sha256)
        self.assertEqual((self.root / 'pytorch_model.bin').read_bytes(), b'weights')

    def test_complete_marian_and_explicit_quickmt(self):
        self.fill_marian()
        marian = observe_local_model('marian', self.root)
        self.assertTrue(marian.file_complete)
        self.assertEqual(len(marian.files), len(MARIAN_MODEL_FILES))
        self.assertIsNone(marian.model_revision)
        for name in MODEL_FILES:
            self.put(name, b'{}' if name.endswith('.json') else b'weights')
        quickmt = observe_local_model('quickmt', self.root)
        self.assertTrue(quickmt.file_complete)
        self.assertEqual(len(quickmt.files), len(MODEL_FILES))
        self.assertIsNone(quickmt.model_revision)

    def test_argos_wrong_pair_duplicate_metadata_and_malformed_config(self):
        self.fill_argos(b'{"from_code":"ru","to_code":"en","package_version":"1.9"}')
        self.assertEqual(observe_local_model('argos', self.root).failure, 'PAIR_MISMATCH')
        self.fill_argos(b'{"from_code":"en","from_code":"en","to_code":"ru","package_version":"1.9"}')
        self.assertEqual(observe_local_model('argos', self.root).failure, 'INVALID_MODEL_JSON')
        self.fill_argos()
        self.put('model/config.json', b'{')
        self.assertEqual(observe_local_model('argos', self.root).failure, 'INVALID_MODEL_JSON')

    def test_missing_and_empty_files_fail_closed(self):
        item = observe_local_model('quickmt', self.root / 'absent')
        self.assertFalse(item.file_complete)
        self.assertEqual(item.failure, 'MISSING_REQUIRED_FILES')
        self.assertFalse((self.root / 'absent').exists())
        self.fill_argos()
        self.put('sentencepiece.model', b'')
        self.assertEqual(observe_local_model('argos', self.root).failure, 'INVALID_MODEL_FILE')

    def test_reparse_attribute_not_followed(self):
        self.fill_argos()
        target = self.root / 'model' / 'model.bin'
        original = Path.lstat
        class Reparse:
            st_file_attributes = 1024
        def stat_path(path):
            if path == target:
                return Reparse()
            return original(path)
        with patch.object(Path, 'lstat', stat_path):
            item = observe_local_model('argos', self.root)
        self.assertFalse(item.file_complete)
        self.assertEqual(item.failure, 'UNSAFE_MODEL_PATH')

    def test_change_during_observation_rejects_artifact(self):
        self.fill_argos()
        from tools import local_mt_installed_inventory as inventory
        original = inventory._observe_file
        def mutate(root, rel):
            observation = original(root, rel)
            if rel == 'model/model.bin':
                self.put('metadata.json', b'{"from_code":"en","to_code":"ru","package_version":"changed"}')
            return observation
        with patch.object(inventory, '_observe_file', mutate):
            item = observe_local_model('argos', self.root)
        self.assertFalse(item.file_complete)
        self.assertEqual(item.failure, 'MODEL_CHANGED')
        self.assertIsNone(item.artifact_sha256)

    def test_unknown_model_kind_is_not_discovered_or_downloaded(self):
        with self.assertRaises(ValueError):
            observe_local_model('other', self.root)
        self.assertEqual(list(self.root.iterdir()), [])


if __name__ == '__main__':
    unittest.main()
