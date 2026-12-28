import hashlib
import tempfile
import unittest
import wave
from pathlib import Path


class PiperBaselineAudioTests(unittest.TestCase):
    def test_exact_identity_rejects_wrong_size_or_hash(self):
        from tools.probe_piper_baseline import checked_file
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'fixture'
            path.write_bytes(b'abc')
            digest = hashlib.sha256(b'abc').hexdigest()
            self.assertEqual(checked_file(path, 3, digest), digest)
            with self.assertRaises(ValueError):
                checked_file(path, 4, digest)
            with self.assertRaises(ValueError):
                checked_file(path, 3, '0' * 64)

    def test_native_rate_wav_rejects_silence_and_truncation(self):
        from tools.probe_piper_baseline import measure_wav
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'fixture.wav'
            def write(samples):
                with wave.open(str(path), 'wb') as stream:
                    stream.setparams((1, 2, 22050, 0, 'NONE', 'not compressed'))
                    stream.writeframes(samples)
            write(b'\x00\x10' * 2205)
            self.assertEqual(measure_wav(path)['duration_s'], 0.1)
            path.write_bytes(path.read_bytes()[:-2])
            with self.assertRaises(ValueError):
                measure_wav(path)
            write(b'\x00\x00' * 2205)
            with self.assertRaises(ValueError):
                measure_wav(path)

    def test_fixed_corpus_only_and_complete_output(self):
        from tools.probe_piper_baseline import render_corpus
        from tools.review_commercial_tts import CORPUS
        with tempfile.TemporaryDirectory() as tmp:
            output = Path(tmp) / 'evidence'
            seen = []
            def render(text, path):
                seen.append(text)
                with wave.open(str(path), 'wb') as stream:
                    stream.setparams((1, 2, 22050, 0, 'NONE', 'not compressed'))
                    stream.writeframes(b'\x00\x10' * 2205)
            rows = render_corpus(output, render)
            self.assertEqual(seen, [text for _, text, _ in CORPUS])
            self.assertEqual(len(rows), 7)
            self.assertEqual(len(list(output.glob('*.wav'))), 7)
            self.assertTrue(all(row['quality'] == 'not_reviewed' for row in rows))

    def test_blind_package_preserves_hashes_and_separates_key(self):
        import json
        import zipfile
        from tools.probe_piper_baseline import create_blind_package
        rows = [(f'voice-{i}', 'case', 'expected', str(i).encode(), hashlib.sha256(str(i).encode()).hexdigest()) for i in range(49)]
        with tempfile.TemporaryDirectory() as tmp:
            archive, key = Path(tmp) / 'blind.zip', Path(tmp) / 'key.json'
            create_blind_package(rows, archive, key)
            mapping = json.loads(key.read_text(encoding='utf-8'))['cases']
            with zipfile.ZipFile(archive) as source:
                self.assertEqual(len(source.namelist()), 50)
                for row in mapping:
                    self.assertEqual(hashlib.sha256(source.read(row['id'] + '.wav')).hexdigest(), row['sha256'])
                self.assertNotIn('voice-', source.read('scores.csv').decode('utf-8-sig'))
            with self.assertRaises(ValueError):
                create_blind_package(rows[:-1], archive, key)
