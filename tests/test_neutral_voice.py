"""Neutral voice v1 contract; legacy mastering must remain unchanged."""
import os
import shutil
import subprocess
import tempfile
import unittest
import wave
from pathlib import Path
from unittest import mock

from videotranslator.media import audio


class NeutralVoiceTests(unittest.TestCase):
    def test_neutral_master_is_independent_of_gain_and_ducking(self):
        commands = []
        def run(cmd, **kwargs):
            commands.append(cmd)
            with wave.open(cmd[-1], "wb") as target:
                target.setparams((2, 4, audio.SAMPLE_RATE, 0, "NONE", "not compressed"))
                target.writeframes(bytes(audio.SAMPLE_RATE * 8))
            return mock.Mock(returncode=0, stderr="")
        with tempfile.TemporaryDirectory() as directory:
            src = str(Path(directory) / "source.wav")
            with wave.open(src, "wb") as source:
                source.setparams((2, 2, audio.SAMPLE_RATE, 0, "NONE", "not compressed"))
                source.writeframes(bytes(audio.SAMPLE_RATE * 4))
            with mock.patch.object(audio, "run_subprocess", side_effect=run):
                for volume, duck in ((50, False), (150, True)):
                    dst = str(Path(directory) / f"neutral-{volume}.wav")
                    self.assertEqual(audio.master_neutral_voice_audio(
                        "ffmpeg", src, dst, audio_settings={
                            "voice_volume_pct": volume, "duck_original": duck}), dst)
        filters = [c[c.index("-af") + 1] for c in commands]
        self.assertEqual(filters[0], filters[1])
        self.assertIn("loudnorm=", filters[0])
        self.assertIn("volume=0.5", filters[0])
        self.assertNotIn("alimiter=", filters[0])
        self.assertTrue(all("pcm_s32le" in c for c in commands))

    def test_neutral_failure_is_not_legacy_fallback(self):
        with tempfile.TemporaryDirectory() as directory:
            src = str(Path(directory) / "source.wav")
            dst = str(Path(directory) / "neutral.wav")
            with wave.open(src, "wb") as source:
                source.setparams((2, 2, audio.SAMPLE_RATE, 0, "NONE", "not compressed"))
                source.writeframes(bytes(audio.SAMPLE_RATE * 4))
            with mock.patch.object(audio, "run_subprocess",
                                   return_value=mock.Mock(returncode=1, stderr="failure")):
                with self.assertRaises(RuntimeError):
                    audio.master_neutral_voice_audio("ffmpeg", src, dst)
            self.assertFalse(Path(dst).exists())

    def test_gain_filter_compensates_storage_headroom_once(self):
        for value, gain in ((50, "1.0000"), (100, "2.0000"), (150, "3.0000")):
            with self.subTest(value=value):
                graph = audio.neutral_voice_gain_filter(value)
                self.assertIn("volume=" + gain, graph)
                self.assertIn("level=false", graph)
                self.assertIn("latency=true", graph)


if __name__ == "__main__":
    unittest.main()
