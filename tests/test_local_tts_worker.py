import os
import tempfile
import time
import unittest
import wave
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from videotranslator.tts.local_contract import LocalTTSError
from videotranslator.tts import local_worker
from videotranslator.tts.local_worker import run_staged_worker


def _tone(path):
    with wave.open(str(path), 'wb') as stream:
        stream.setparams((1, 2, 24000, 0, 'NONE', 'not compressed'))
        stream.writeframes(b'\x01\x00' * 240)


def _long_tone(path):
    with wave.open(str(path), 'wb') as stream:
        stream.setparams((1, 2, 24000, 0, 'NONE', 'not compressed'))
        stream.writeframes(b'\x01\x00' * 70000)


def _crash(path):
    _tone(path)
    os._exit(9)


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

    def test_exact_requested_rate(self):
        self.assert_failure(_tone, 'INVALID_AUDIO', timeout=15, expected_rate=48000)
        run_staged_worker(_tone, (), self.out, timeout=15, expected_rate=24000)

    def test_abnormal_exit_does_not_publish_valid_wav(self):
        self.assert_failure(_crash, 'WORKER_FAILED', timeout=15)

    def test_start_runtime_error_preserves_destination(self):
        ctx = Mock()
        ctx.Pipe.return_value = (Mock(), Mock())
        process = ctx.Process.return_value
        process.pid = None
        process.start.side_effect = RuntimeError('start failed')
        with patch.object(local_worker.mp, 'get_context', return_value=ctx):
            self.assert_failure(_tone, 'WORKER_FAILED', timeout=15)
        process.close.assert_called_once()

    def test_deadline_after_child_exit(self):
        clock = [0.0]
        ctx = Mock()
        receiver, sender = Mock(), Mock()
        ctx.Pipe.return_value = (receiver, sender)
        process = ctx.Process.return_value
        process.pid = 1
        process.exitcode = 0
        process.is_alive.return_value = False
        process.start.side_effect = lambda: clock.__setitem__(0, 2.0)
        with patch.object(local_worker.mp, 'get_context', return_value=ctx), \
             patch.object(local_worker, 'time', SimpleNamespace(monotonic=lambda: clock[0])):
            self.assert_failure(_tone, 'WORKER_TIMEOUT', timeout=1)
        receiver.poll.assert_not_called()

    def test_deadline_during_wav_validation(self):
        clock = [0.0]
        readframes = wave.Wave_read.readframes
        def slow_read(stream, count):
            result = readframes(stream, count)
            clock[0] = 16.0
            return result
        with patch.object(local_worker, 'time', SimpleNamespace(monotonic=lambda: clock[0])), \
             patch.object(wave.Wave_read, 'readframes', slow_read):
            self.assert_failure(_long_tone, 'WORKER_TIMEOUT', timeout=15)

    def test_cancel_during_wav_validation_stops_reading(self):
        reads = []
        readframes = wave.Wave_read.readframes
        def cancel_read(stream, count):
            reads.append(count)
            return readframes(stream, count)
        with patch.object(wave.Wave_read, 'readframes', cancel_read):
            self.assert_failure(_long_tone, 'CANCELLED', timeout=15, cancelled=lambda: bool(reads))
        self.assertEqual(len(reads), 1)

    def test_silero_passes_requested_rate(self):
        request = Mock(engine='silero', sample_rate=48000)
        with patch.object(local_worker, 'run_staged_worker') as run:
            local_worker.synthesize_silero_worker(request, 'model.pt', self.out, timeout=15)
        self.assertEqual(run.call_args.kwargs['expected_rate'], 48000)
