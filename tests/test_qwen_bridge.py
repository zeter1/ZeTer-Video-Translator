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
