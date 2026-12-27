import json
from pathlib import Path
import sys
import tempfile
import time
import unittest
import wave

from videotranslator.tts.clone_runtime import synthesize_clone_external
from videotranslator.tts.local_clone import trusted_clone_files
from videotranslator.tts.local_contract import LocalTTSError, LocalTTSRequest
from videotranslator.tts.local_worker import run_external_staged_worker


_TONE = '''import sys, json, wave
assert json.loads(sys.stdin.buffer.read())['text'] == 'Привет'
with wave.open('speech.wav', 'wb') as stream:
    stream.setparams((1, 2, 24000, 0, 'NONE', 'not compressed'))
    stream.writeframes(bytes([1, 0]) * 240)
'''


class ExternalCloneWorkerTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.output = self.root / 'speech.wav'
        self.output.write_bytes(b'old')
        self.payload = json.dumps({'text': 'Привет'}, ensure_ascii=False).encode('utf-8')

    def run_child(self, script, **kwargs):
        return run_external_staged_worker([sys.executable, '-I', '-B', '-c', script],
                                          self.payload, self.output, **kwargs)

    def check_failure(self, script, code, **kwargs):
        with self.assertRaises(LocalTTSError) as exc:
            self.run_child(script, **kwargs)
        self.assertEqual(exc.exception.code, code)
        self.assertEqual(self.output.read_bytes(), b'old')
        self.assertEqual(list(self.root.iterdir()), [self.output])

    def test_real_external_process_publishes_pcm(self):
        self.run_child(_TONE, timeout=15)
        with wave.open(str(self.output), 'rb') as stream:
            self.assertEqual(stream.getnframes(), 240)
        self.assertEqual(list(self.root.iterdir()), [self.output])

    def test_real_external_process_timeout(self):
        self.check_failure("import time; open('speech.wav','wb').write(b'partial'); time.sleep(60)",
                           'WORKER_TIMEOUT', timeout=0.5)

    def test_real_external_process_cancel(self):
        start = time.monotonic()
        self.check_failure('import time; time.sleep(60)', 'CANCELLED', timeout=15,
                           cancelled=lambda: time.monotonic() - start > 0.5)

    def test_nonzero_and_invalid_output_preserve_destination(self):
        self.check_failure(_TONE + '\nraise SystemExit(2)', 'WORKER_FAILED', timeout=15)
        self.check_failure("open('speech.wav','wb').write(b'broken')", 'INVALID_AUDIO', timeout=15)

    def test_actual_clone_entry_requires_package_receipt(self):
        identity, _ = trusted_clone_files('xtts', 'v2.0.2')
        request = LocalTTSRequest('Привет', 'ru', 'xtts', 'reference', identity, 'v2.0.2',
                                  license_accepted=True, reference_authorized=True, reference_sha256='a'*64)
        with self.assertRaises(LocalTTSError) as exc:
            synthesize_clone_external(request, self.root, self.root / 'ref.wav', self.output,
                                      runtime_python=sys.executable,
                                      source_root=Path(__file__).resolve().parents[1], timeout=15)
        self.assertEqual(exc.exception.code, 'LICENSE_REQUIRED')
        self.assertEqual(self.output.read_bytes(), b'old')
        self.assertEqual(list(self.root.iterdir()), [self.output])
