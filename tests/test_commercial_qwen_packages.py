"""Pinned Qwen identity and shared transaction; synthetic files only, no network."""
import hashlib
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from videotranslator.models.local_manifest import ModelFile, get_local_manifest
from videotranslator.models.local_packages import _item, describe_local_candidates, is_local_candidate_id
from videotranslator.models.manager_v8 import RuntimeModelManager
from videotranslator.tts.local_contract import LocalTTSError

CUSTOM = '85e237c12c027371202489a0ec509ded67b5e4b5'
BASE = '5d83992436eae1d760afd27aff78a71d676296fc'


class CommercialQwenPackageTests(unittest.TestCase):
    def test_exact_pins(self):
        for engine, version, size, digest in (
            ('qwen_custom', CUSTOM, 2498383610, '5dc660ae57884d483e9b17f30b2b1de9c853c19afe4e98dc60e3d17ee6cdd19e'),
            ('qwen_base', BASE, 2516100892, '1b26f6cc9e7f39975985daddcc928452674fa9d837054a98a418a0dfa26510e5'),
        ):
            with self.subTest(engine=engine):
                manifest = get_local_manifest(engine, version)
                item, records = _item(engine, version)
                self.assertEqual(records, manifest.files)
                self.assertEqual(len(records), 11)
                self.assertEqual(sum(r.size_bytes for r in records), size)
                self.assertEqual(item['sha256'], digest)
                self.assertEqual(manifest.license_id, 'Apache-2.0')
                self.assertTrue(all('/resolve/' + version + '/' in r.url for r in records))
                self.assertTrue(is_local_candidate_id(item['id']))
                with self.assertRaises(LocalTTSError):
                    _item(engine, 'main')
        rows = {row['engine']: row for row in describe_local_candidates()}
        for engine in ('qwen_custom', 'qwen_base'):
            self.assertTrue(rows[engine]['read_only'])
            self.assertFalse(rows[engine]['ready'])
            self.assertEqual(rows[engine]['license_terms'][0][0], 'Apache-2.0')

    def test_consent_and_transaction_are_bound_to_exact_engine(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            manager = RuntimeModelManager(root / 'store')
            source = root / 'source'
            data = b'synthetic fixture only'
            records = tuple(ModelFile(name, 'https://example.invalid/' + name, len(data),
                            hashlib.sha256(data).hexdigest()) for name in
                            ('config.json', 'speech_tokenizer/model.safetensors'))
            for record in records:
                path = source / record.name
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_bytes(data)
            with patch('videotranslator.models.local_packages.package_records', return_value=records):
                with self.assertRaises(LocalTTSError) as exc:
                    manager.prepare_local_package('qwen_custom', CUSTOM, source_dir=source)
                self.assertEqual(exc.exception.code, 'LICENSE_REQUIRED')
                self.assertEqual(manager.local_package_status('qwen_custom', CUSTOM)['model_files'], 'missing')
                result = manager.prepare_local_package('qwen_custom', CUSTOM, source_dir=source, license_accepted=True)
                self.assertEqual(result['model_files'], 'verified')
                self.assertTrue(result['license_accepted'])
                self.assertFalse(result['ready'])
                self.assertEqual(result['license_terms'][0][0], 'Apache-2.0')
                custom = manager.root / 'local_tts' / 'qwen_custom' / CUSTOM
                base = manager.root / 'local_tts' / 'qwen_base' / BASE
                manager.prepare_local_package('qwen_base', BASE, source_dir=source, license_accepted=True)
                receipt = json.loads((custom / '.license-consent.json').read_text())
                self.assertEqual(receipt['engine'], 'qwen_custom')
                self.assertEqual(receipt['version'], CUSTOM)
                (base / '.license-consent.json').write_bytes((custom / '.license-consent.json').read_bytes())
                self.assertFalse(manager.local_package_status('qwen_base', BASE)['license_accepted'])
                self.assertTrue(manager.remove_local_package('qwen_custom', CUSTOM))
                self.assertTrue(base.exists())
