import tempfile
import time
import unittest
import wave
from pathlib import Path

from videotranslator.tts.local_contract import LocalTTSError
from videotranslator.tts.local_worker import run_staged_worker


def _tone(path):
    with wave.open(str(path), 'wb') as stream:
        stream.setparams((1, 2, 24000, 0, 'NONE', 'not compressed'))
        stream.writeframes(b'\x01\x00' * 240)


def _hang(path):
    path.write_bytes(b'partial')
    time.sleep(60)


def _oom(path):
    raise MemoryError()


def _invalid(path):
    path.write_bytes(b'invalid')


class LocalWorkerTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.out = Path(self.tmp.name) / 'speech.wav'
        self.out.write_bytes(b'old')

    def assert_failure(self, job, code, **kwargs):
        with self.assertRaises(LocalTTSError) as exc:
            run_staged_worker(job, (), self.out, **kwargs)
        self.assertEqual(exc.exception.code, code)
        self.assertEqual(self.out.read_bytes(), b'old')
        self.assertEqual(list(self.out.parent.iterdir()), [self.out])

    def test_success_publishes_only_valid_wav(self):
        run_staged_worker(_tone, (), self.out, timeout=15)
        with wave.open(str(self.out), 'rb') as stream:
            self.assertEqual(stream.getnframes(), 240)
        self.assertEqual(list(self.out.parent.iterdir()), [self.out])

    def test_cancel_stops_hanging_child(self):
        start = time.monotonic()
        self.assert_failure(_hang, 'CANCELLED', timeout=20,
                            cancelled=lambda: time.monotonic() - start > 1)
        self.assertLess(time.monotonic() - start, 8)

    def test_timeout_stops_hanging_child(self):
        self.assert_failure(_hang, 'WORKER_TIMEOUT', timeout=1)

    def test_oom_preserves_destination(self):
        self.assert_failure(_oom, 'OUT_OF_MEMORY', timeout=15)

    def test_invalid_audio_preserves_destination(self):
        self.assert_failure(_invalid, 'INVALID_AUDIO', timeout=15)
