"""Immutable plan and neutral-artifact boundaries (offline, temporary fixtures)."""
from dataclasses import FrozenInstanceError
import json
from pathlib import Path
import tempfile
import unittest
import wave

from videotranslator.media.mix_plan import build_neutral_mix_plan


class NeutralMixPlanTests(unittest.TestCase):
    def setUp(self):
        root = tempfile.TemporaryDirectory()
        self.addCleanup(root.cleanup)
        self.source = Path(root.name) / "source.mp4"
        self.source.write_bytes(b"fixture")
        self.voice = Path(root.name) / "voice.wav"
        self.write_voice(1.2)
        self.pauses = [{"at": 0.4, "duration": 0.2, "segments": [2]}]
        self.timing = {"video": {"fps": 25}, "audio": {"index": 3, "start_time": 0.6},
                       "format_start_time": 0.1}

    def write_voice(self, duration, width=4):
        with wave.open(str(self.voice), "wb") as w:
            w.setparams((2, width, 44100, 0, "NONE", "not compressed"))
            w.writeframes(bytes(round(44100 * duration) * 2 * width))

    def plan(self, **overrides):
        args = dict(timing=self.timing, audio_stream_index=3, video_duration=1.0,
                    final_duration=1.2, pauses=self.pauses, keep_original=True,
                    original_volume_pct=50, voice_volume_pct=100,
                    requested_ducking=False, effective_ducking=False)
        return build_neutral_mix_plan(self.source, self.voice, **dict(args, **overrides))

    def test_snapshot_identity_timing_and_immutable_pauses(self):
        plan = self.plan()
        self.assertEqual(plan.audio_stream_index, 3)
        self.assertAlmostEqual(plan.audio_offset, 0.5)
        self.assertEqual(plan.pause_frames, (5,))
        self.assertEqual(plan, self.plan())
        self.pauses[0]["segments"].append(9)
        self.assertEqual(plan.pauses[0][2], (2,))
        plan.pause_plan()[0]["segments"].append(99)
        self.assertEqual(plan.pauses[0][2], (2,))
        json.dumps(plan.contract(), allow_nan=False)
        with self.assertRaises(FrozenInstanceError):
            plan.voice_volume_pct = 50
        plan.assert_current(self.source, self.voice)
        self.source.write_bytes(b"changed source")
        with self.assertRaises(ValueError):
            plan.assert_current(self.source, self.voice)

    def test_gain_duck_and_stream_contract(self):
        a = self.plan()
        b = self.plan(voice_volume_pct=150, requested_ducking=True, effective_ducking=True)
        self.assertNotEqual(a.contract(), b.contract())
        self.assertIn("volume=2.0000", a.voice_filter())
        self.assertIn("volume=3.0000", b.voice_filter())
        with self.assertRaises(ValueError):
            self.plan(audio_stream_index=1)

    def test_invalid_or_incomplete_artifact_rejected(self):
        self.write_voice(1.1)
        with self.assertRaises(ValueError):
            self.plan()
        self.write_voice(1.2, 2)
        with self.assertRaises(ValueError):
            self.plan()
