import hashlib
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from videotranslator.models.local_runtime import stage_runtime_wheelhouse


def digest(data):
    return hashlib.sha256(data).hexdigest()


class RuntimeWheelhouseTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.source = self.root / 'wheelhouse'
        self.source.mkdir()
        self.scratch = self.root / 'scratch'
        self.scratch.mkdir()
        self.name = 'coqui_tts-0.29.0-py3-none-any.whl'
        self.data = b'synthetic wheel bytes'
        (self.source / self.name).write_bytes(self.data)
        self.row = {'name': 'coqui-tts', 'version': '0.29.0', 'filename': self.name,
                    'size_bytes': len(self.data), 'sha256': digest(self.data)}
        self.metadata = self.root / 'wheel-metadata.json'
        self.pin = self.write_metadata()

    def write_metadata(self):
        raw = json.dumps({'platform': 'win32', 'python': '3.12.10 (synthetic)',
                          'wheels': [self.row], 'license_review': 'pending',
                          'real_inference': 'not_run'}).encode()
        self.metadata.write_bytes(raw)
        return digest(raw)

    def stage(self, **kw):
        from contextlib import contextmanager
        @contextmanager
        def fixture():
            with patch.dict('videotranslator.models.local_runtime._CANDIDATE_METADATA', {'xtts': self.pin}, clear=True):
                with stage_runtime_wheelhouse('xtts', self.metadata, self.source, scratch=self.scratch, **kw) as staged:
                    yield staged
        return fixture()

    def test_unknown_engine_and_unpinned_metadata_cannot_stage(self):
        for engine in ('xtts', 'f5', 'silero'):
            with self.subTest(engine=engine), self.assertRaises(ValueError):
                with stage_runtime_wheelhouse(engine, self.metadata, self.source, scratch=self.scratch):
                    pass

    def test_exact_private_copy_and_requirements_then_cleanup(self):
        events = []
        with self.stage(progress_cb=lambda n, total: events.append((n, total))) as staged:
            self.assertNotEqual(staged.wheelhouse, self.source)
            self.assertEqual((staged.wheelhouse / self.name).read_bytes(), self.data)
            self.assertEqual(staged.requirements.read_text(),
                             f'coqui-tts==0.29.0 --hash=sha256:{digest(self.data)}\n')
            (self.source / self.name).write_bytes(b'changed source')
            self.assertEqual((staged.wheelhouse / self.name).read_bytes(), self.data)
            self.assertEqual(events[-1], (len(self.data), len(self.data)))
            private = staged.wheelhouse.parent
        self.assertFalse(private.exists())

    def test_untrusted_or_changed_metadata_rejected(self):
        self.metadata.write_bytes(self.metadata.read_bytes() + b' ')
        with self.assertRaisesRegex(ValueError, 'metadata digest'):
            with self.stage():
                self.fail('accepted changed metadata')
        self.assertEqual(list(self.scratch.iterdir()), [])

    def test_wrong_wheel_bytes_extra_file_and_cancel(self):
        (self.source / self.name).write_bytes(b'x' * len(self.data))
        with self.assertRaisesRegex(ValueError, 'wheel digest'):
            with self.stage():
                pass
        (self.source / self.name).write_bytes(self.data)
        (self.source / 'foreign.whl').write_bytes(b'x')
        with self.assertRaisesRegex(ValueError, 'wheelhouse contents'):
            with self.stage():
                pass
        (self.source / 'foreign.whl').unlink()
        with self.assertRaisesRegex(InterruptedError, 'cancel'):
            with self.stage(cancelled=lambda: True):
                pass
        self.assertEqual(list(self.scratch.iterdir()), [])

    def test_reject_unsafe_and_wrong_engine_even_with_matching_metadata_pin(self):
        self.row['filename'] = '../escape.whl'
        self.pin = self.write_metadata()
        with self.assertRaises(ValueError):
            with self.stage():
                pass
        self.row['filename'] = self.name
        self.row['name'] = 'f5-tts'
        self.pin = self.write_metadata()
        with self.assertRaises(ValueError):
            with self.stage():
                pass

    def test_low_disk_and_cancel_during_copy_leave_no_staged_data(self):
        from collections import namedtuple
        usage = namedtuple('usage', 'total used free')
        with patch('videotranslator.models.local_runtime.shutil.disk_usage', return_value=usage(1,1,0)):
            with self.assertRaises(OSError):
                with self.stage():
                    pass
        flags = []
        with self.assertRaises(InterruptedError):
            with self.stage(cancelled=lambda: bool(flags), progress_cb=lambda *_: flags.append(True)):
                pass
        self.assertEqual(list(self.scratch.iterdir()), [])

if __name__ == '__main__':
    unittest.main()
