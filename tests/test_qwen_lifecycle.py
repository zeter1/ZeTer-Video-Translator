"""Private Qwen lifecycle; synthetic archives, weights and consent only."""
from dataclasses import replace
import hashlib
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch, Mock
import zipfile

from videotranslator.models.local_manifest import ModelFile
from videotranslator.models.local_packages import _item, _consent_bytes
from videotranslator.models.manager_v8 import RuntimeModelManager
from videotranslator.models.runtime_archive import RuntimeArchivePin, runtime_tree_digest
from videotranslator.tts.local_contract import LocalTTSError, LocalTTSRequest, require_local_pipeline_ready
from videotranslator.tts import qwen_runtime as q


class QwenLifecycleTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.manager = RuntimeModelManager(self.root / 'store')
        runtime = self.root / 'runtime'; runtime.mkdir()
        (runtime / 'python.exe').write_bytes(b'fixture only')
        self.archive = self.root / 'runtime.zip'
        with zipfile.ZipFile(self.archive, 'w') as archive:
            archive.write(runtime / 'python.exe', 'python.exe')
        self.pin = RuntimeArchivePin(hashlib.sha256(self.archive.read_bytes()).hexdigest(), runtime_tree_digest(runtime))
        data = b'fixture weight'
        record = ModelFile('model.safetensors', 'https://example.invalid/model', len(data), hashlib.sha256(data).hexdigest())
        p = patch('videotranslator.models.local_packages.package_records', return_value=(record,))
        p.start(); self.addCleanup(p.stop)
        version = '85e237c12c027371202489a0ec509ded67b5e4b5'
        item, _ = _item('qwen_custom', version)
        model = self.manager._item_path(item); model.mkdir(parents=True)
        (model / record.name).write_bytes(data)
        self.receipt = model / '.license-consent.json'; self.receipt.write_bytes(_consent_bytes(item))
        self.request = LocalTTSRequest('Привет', 'ru', 'qwen_custom', 'vivian', item['sha256'], version, True, device='cpu')
        self.self_test = Mock()

    def install(self, **kw):
        return q._install_private_qwen_runtime(self.manager, self.archive, self.pin, self.self_test, **kw)

    def context(self, **kw):
        return q._resolve_private_qwen_context(self.manager, kw.pop('request', self.request), None,
            runtime_pin=kw.pop('runtime_pin', self.pin), source_root=self.root,
            source_revision='b'*40, **kw)

    def test_explicit_install_and_reopen_shared_store(self):
        with self.assertRaises(LocalTTSError):
            self.context()
        path = self.install()
        self.self_test.assert_called_once()
        self.manager = RuntimeModelManager(self.manager.root)
        self.assertEqual(self.context()['runtime_root'], path)
        self.assertEqual(self.context()['request'], self.request)
        self.assertEqual(self.install(), path)
        self.self_test.assert_called_once()
        with self.assertRaises(LocalTTSError):
            require_local_pipeline_ready('qwen_custom')

    def test_revocation_and_corruption_fail_closed(self):
        path = self.install()
        with self.assertRaises(LocalTTSError) as exc:
            self.context(request=replace(self.request, license_accepted=False))
        self.assertEqual(exc.exception.code, 'LICENSE_REQUIRED')
        self.receipt.unlink()
        with self.assertRaises(LocalTTSError) as exc:
            self.context()
        self.assertEqual(exc.exception.code, 'LICENSE_REQUIRED')
        (path / 'python.exe').write_bytes(b'tampered')
        with self.assertRaises(LocalTTSError):
            self.install()
        self.assertEqual((path / 'python.exe').read_bytes(), b'tampered')

    def test_cancel_wrong_pin_no_publication(self):
        with self.assertRaises(LocalTTSError) as exc:
            self.install(cancelled=lambda: True)
        self.assertEqual(exc.exception.code, 'CANCELLED')
        with self.assertRaises(LocalTTSError):
            self.context(runtime_pin=RuntimeArchivePin('a'*64, '../escape'))
        self.self_test.assert_not_called()
        with self.assertRaises(LocalTTSError):
            self.context()

    def test_runtime_tamper_rejected_by_resolution(self):
        path = self.install()
        (path / 'python.exe').write_bytes(b'tampered')
        with self.assertRaises(LocalTTSError) as exc:
            self.context()
        self.assertEqual(exc.exception.code, 'RUNTIME_MISSING')
