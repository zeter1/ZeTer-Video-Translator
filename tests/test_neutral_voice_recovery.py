"""RED contracts for separately versioned neutral voice recovery.

No pipeline opt-in until every export path restores the storage scale.
"""
import json
from pathlib import Path
import tempfile
import threading
import unittest
from unittest.mock import patch
import wave

from videotranslator.core.cancel import CancelledError
from videotranslator.recovery import stages


class NeutralVoiceRecoveryTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        source = self.root / "source.mp4"
        source.write_bytes(b"synthetic source identity")
        self.cancel = threading.Event()
        self.recovery = stages.StageRecovery(self.root / "recovery", source, {}, self.cancel)
        capacity = patch.object(self.recovery, "_ensure_capacity",
                                side_effect=lambda size: self.recovery.root.mkdir(parents=True, exist_ok=True))
        capacity.start()
        self.addCleanup(capacity.stop)
        self.settings = {"voice": "test", "target": {"code": "ru"},
                         "audio_settings": {"voice_volume_pct": 100, "duck_original": True},
                         "video_duration": 0.1, "translated": [{"translated": "test"}]}

    def wav(self, name, width=4, channels=2, rate=44100):
        path = self.root / name
        with wave.open(str(path), "wb") as w:
            w.setnchannels(channels)
            w.setsampwidth(width)
            w.setframerate(rate)
            w.writeframes(bytes(round(rate * 0.1) * width * channels))
        return path

    def neutral(self):
        return {**self.settings, "voice_artifact_version": 1}

    def test_key_ignores_only_mixer_fields_in_neutral_version(self):
        build = stages.build_audio_recovery_settings
        params = dict(self.settings)
        legacy = build(**params)
        self.assertEqual(legacy, params)
        neutral = build(**params, neutral_version=1)
        self.assertEqual(neutral["voice_artifact_version"], 1)
        changed = {**params["audio_settings"], "voice_volume_pct": 150, "duck_original": False}
        self.assertEqual(neutral, build(**{**params, "audio_settings": changed}, neutral_version=1))
        self.assertNotEqual(legacy, build(**{**params, "audio_settings": changed}))
        for field, value in (("noise_reduction", True), ("speech_speed_limit", 1.2),
                             ("pronunciation", "custom"), ("future_unknown", "preserve")):
            with self.subTest(field=field):
                self.assertNotEqual(neutral, build(**{**params, "audio_settings": {**changed, field: value}}, neutral_version=1))
        self.assertNotEqual(neutral, build(**{**params, "translated": [{"translated": "changed"}]}, neutral_version=1))
        self.assertNotEqual(neutral, build(**{**params, "video_duration": 0.2}, neutral_version=1))
        self.assertNotEqual(legacy, neutral)
        for marker in (True, False, "1", 1.0, 0, 2):
            with self.subTest(marker=marker), self.assertRaises(ValueError):
                build(**params, neutral_version=marker)

    def test_neutral_roundtrip_is_separate_and_manifest_versioned(self):
        legacy = self.wav("legacy.wav", width=2)
        neutral = self.wav("neutral.wav")
        self.recovery.save_audio(self.settings, legacy, [], 0.1, {})
        self.assertIsNone(self.recovery.load_audio(self.neutral()))
        self.recovery.save_audio(self.neutral(), neutral, [], 0.1, {"created": 1})
        loaded = self.recovery.load_audio(self.neutral())
        self.assertIsNotNone(loaded)
        with wave.open(loaded[0], "rb") as w:
            self.assertEqual((w.getsampwidth(), w.getnchannels(), w.getframerate()), (4, 2, 44100))
        self.assertEqual(loaded[3], {"created": 1})
        self.assertIsNotNone(self.recovery.load_audio(self.settings))
        _, manifest = self.recovery._audio_paths(self.neutral())
        data = json.loads(manifest.read_text(encoding="utf-8"))
        self.assertEqual(type(data["payload"]["voice_artifact_version"]), int)
        self.assertEqual(data["payload"]["voice_artifact_version"], 1)

    def test_neutral_rejects_wrong_format_and_invalid_version(self):
        for width, channels, rate in ((2, 2, 44100), (4, 1, 44100), (4, 2, 48000)):
            with self.subTest(format=(width, channels, rate)):
                wrong = self.wav("wrong.wav", width, channels, rate)
                with self.assertRaises(ValueError):
                    self.recovery.save_audio(self.neutral(), wrong, [], 0.1, {})
        valid = self.wav("valid.wav")
        for marker in (True, False, 1.0, "1", 2, None):
            with self.subTest(marker=marker):
                invalid = {**self.settings, "voice_artifact_version": marker}
                with self.assertRaises(ValueError):
                    self.recovery.save_audio(invalid, valid, [], 0.1, {})
                self.assertIsNone(self.recovery.load_audio(invalid))

    def test_neutral_rejects_manifest_mismatch_even_with_valid_digest(self):
        self.recovery.save_audio(self.neutral(), self.wav("valid.wav"), [], 0.1, {})
        _, manifest = self.recovery._audio_paths(self.neutral())
        baseline = json.loads(manifest.read_text(encoding="utf-8"))
        for marker in (None, True, 2, "1"):
            with self.subTest(marker=marker):
                payload = dict(baseline["payload"])
                if marker is None:
                    payload.pop("voice_artifact_version", None)
                else:
                    payload["voice_artifact_version"] = marker
                manifest.write_text(json.dumps({"payload": payload, "hash": stages._digest(payload)}), encoding="utf-8")
                self.assertIsNone(self.recovery.load_audio(self.neutral()))

    def test_neutral_corruption_and_cancel_preserve_previous_artifact(self):
        self.recovery.save_audio(self.neutral(), self.wav("valid.wav"), [], 0.1, {})
        audio, manifest = self.recovery._audio_paths(self.neutral())
        previous = (audio.read_bytes(), manifest.read_bytes())
        self.cancel.set()
        with self.assertRaises(CancelledError):
            self.recovery.save_audio(self.neutral(), self.wav("other.wav"), [], 0.1, {})
        with self.assertRaises(CancelledError):
            self.recovery.load_audio(self.neutral())
        self.assertEqual((audio.read_bytes(), manifest.read_bytes()), previous)
        self.cancel.clear()
        corrupted = bytearray(previous[0])
        corrupted[-1] ^= 1
        audio.write_bytes(corrupted)
        self.assertIsNone(self.recovery.load_audio(self.neutral()))


if __name__ == "__main__":
    unittest.main()
