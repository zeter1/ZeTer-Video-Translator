import io
import struct
import unittest
import wave

from tools.review_commercial_tts import CORPUS, transcript_metrics, wav_metrics


class CommercialTTSReviewTests(unittest.TestCase):
    def test_fixed_corpus_crosses_chunk_limit(self):
        text = dict((key, text) for key, text, _ in CORPUS)['long']
        self.assertGreater(len(text.encode('utf-8')), 512)
        self.assertIn('\n\n', text)

    def test_transcript_metrics_preserve_omission(self):
        result = transcript_metrics('Привет, мир!', 'привет')
        self.assertEqual(result['wer'], 0.5)
        self.assertGreater(result['cer'], 0)
        self.assertEqual(transcript_metrics('За́мок!', 'замок')['cer'], 0)
        self.assertGreater(transcript_metrics('12', '13')['cer'], 0)

    def test_wav_metrics(self):
        buf = io.BytesIO()
        with wave.open(buf, 'wb') as w:
            w.setparams((1, 2, 24000, 0, 'NONE', 'not compressed'))
            w.writeframes(struct.pack('<960h', *([0]*480 + [32767]*480)))
        result = wav_metrics(buf.getvalue())
        self.assertEqual(result['clipped_samples'], 480)
        self.assertEqual(result['quiet_20ms_fraction'], 0.5)
        self.assertEqual(result['longest_quiet_s'], 0.02)
        self.assertEqual(result['quality'], 'not_reviewed')
        with self.assertRaises(ValueError):
            wav_metrics(buf.getvalue()[:-2])
