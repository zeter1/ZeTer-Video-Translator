import tempfile
import unittest
import wave
from pathlib import Path
import numpy as np
from videotranslator.media.audio import sample_voice_audio_metrics


class VoiceMetricTests(unittest.TestCase):
    def test_pcm_metrics_on_tone(self):
        with tempfile.TemporaryDirectory() as d:
            p=Path(d)/"tone.wav"
            with wave.open(str(p),"wb") as w:
                w.setparams((1,2,16000,0,"NONE","not compressed"))
                t=np.arange(16000)/16000
                w.writeframes((np.sin(2*np.pi*440*t)*8000).astype("<i2").tobytes())
            stats=sample_voice_audio_metrics(p)
        self.assertEqual(stats["sampled_non_silent_windows"],3)
        self.assertAlmostEqual(stats["sampled_spectral_centroid_hz"],440,delta=20)

    def test_unavailable_audio_is_not_reported_as_silence(self):
        with tempfile.TemporaryDirectory() as d:
            self.assertEqual(sample_voice_audio_metrics(Path(d)/"missing.wav"),{})
