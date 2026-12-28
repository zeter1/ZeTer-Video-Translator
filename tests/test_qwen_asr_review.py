import contextlib
import io
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
import wave
import zipfile

from tools import review_qwen_asr as asr


class QwenASRReviewTests(unittest.TestCase):
    def test_inventory_and_hash(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'corpus.zip'
            with zipfile.ZipFile(path, 'w') as archive:
                archive.writestr('unexpected.wav', b'bad')
            with self.assertRaisesRegex(ValueError, 'archive hash'):
                asr.load_cases(path)
            with self.assertRaisesRegex(ValueError, 'inventory'):
                asr.load_cases(path, asr.digest(path))

    def test_complete_case_identity_and_reference(self):
        stream = io.BytesIO()
        with wave.open(stream, 'wb') as audio:
            audio.setparams((1, 2, 24000, 0, 'NONE', 'not compressed'))
            audio.writeframes(b'\x00\x00' * 480)
        data = stream.getvalue()
        sha = asr.wav_metrics(data)['sha256']
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'corpus.zip'
            with zipfile.ZipFile(path, 'w') as archive:
                archive.writestr('synthetic-reference.wav', data)
                for engine, voice in asr.VOICES:
                    for key, text, expected in asr.CORPUS:
                        stem = f'{engine}-{voice}-{key}'
                        archive.writestr(stem + '.wav', data)
                        archive.writestr(stem + '.json', json.dumps(dict(engine=engine, voice=voice, case=key, text=text, expected=expected or text, sha256=sha)))
            with self.assertRaisesRegex(ValueError, 'reference mismatch'):
                asr.load_cases(path, asr.digest(path))
            with patch.object(asr, 'REF_SHA', sha):
                cases = asr.load_cases(path, asr.digest(path))
            self.assertEqual(len(cases), 43)
            self.assertEqual(cases[1][0], 'qwen_custom-ono_anna-names_date')

    def test_raw_metrics_and_partial_evidence(self):
        with tempfile.TemporaryDirectory() as tmp, contextlib.redirect_stdout(io.StringIO()):
            output = Path(tmp) / 'review'
            def recognize(stem, data):
                if stem == 'second':
                    raise RuntimeError('ASR failed')
                return 'одно'
            with self.assertRaisesRegex(RuntimeError, 'ASR failed'):
                asr.evaluate([('first', 'одно слово', b'', 'hash'), ('second', 'два', b'', 'hash')], recognize, output)
            row = json.loads((output / 'first.json').read_text(encoding='utf-8'))
            self.assertEqual(row['raw']['wer'], .5)
            self.assertIsNone(row['adjudicated'])
            self.assertEqual(row['quality'], 'not_reviewed')
            self.assertFalse((output / 'second.json').exists())
