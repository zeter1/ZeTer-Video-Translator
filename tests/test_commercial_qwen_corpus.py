import tempfile
import unittest
from pathlib import Path

from tools.probe_qwen_corpus import render_case
from tools.review_commercial_tts import CORPUS


class QwenCorpusTests(unittest.TestCase):
    def test_long_case_uses_production_chunks_in_order(self):
        from videotranslator.tts.clone_runtime import _chunks
        key, text, expected = CORPUS[-1]
        seen = []
        def infer(chunk):
            seen.append(chunk)
            return [0.1] * 2400
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / 'long.wav'
            result = render_case(out, key, text, expected, infer)
            self.assertEqual(seen, list(_chunks(text, 512)))
            self.assertGreater(len(seen), 1)
            self.assertEqual(result['chunks'], seen)
            self.assertAlmostEqual(result['duration_s'], len(seen) / 10)
            self.assertEqual(result['quality'], 'not_reviewed')
            self.assertTrue(out.is_file())

    def test_failed_chunk_does_not_replace_previous_wav(self):
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / 'long.wav'
            out.write_bytes(b'previous')
            def fail(chunk):
                raise RuntimeError('failure')
            with self.assertRaises(RuntimeError):
                render_case(out, *CORPUS[-1], fail)
            self.assertEqual(out.read_bytes(), b'previous')
            self.assertEqual(list(Path(tmp).iterdir()), [out])
