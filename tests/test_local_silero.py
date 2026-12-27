"""Silero adapter boundary tests; fake tensor/model, never real inference."""
import hashlib
from contextlib import nullcontext
from types import SimpleNamespace
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
import wave
from dataclasses import replace

from videotranslator.tts.local_contract import LocalTTSRequest, LocalTTSError, SILERO_VOICES
from videotranslator.tts.silero import SileroAdapter


class FakeTensor:
    def __init__(self, values):
        self.values = values

    def detach(self):
        return self

    def cpu(self):
        return self

    def tolist(self):
        return self.values


class FakeModel:
    def __init__(self):
        self.values = [0.0, 0.25, -0.5] * 100
        self.calls = []

    def apply_tts(self, **kw):
        self.calls.append(kw)
        return FakeTensor(self.values)


class SileroAdapterTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.path = self.root / "model.pt"
        self.path.write_bytes(b"synthetic-model")
        self.sha = hashlib.sha256(self.path.read_bytes()).hexdigest()
        self.request = LocalTTSRequest("Ёжик, 12 яблок.", "ru", "silero", "aidar",
                                       self.sha, "v5_6_ru", license_accepted=True)
        self.output = self.root / "output.wav"
        self.model = FakeModel()

    def test_all_voices_write_valid_pcm(self):
        adapter = SileroAdapter(self.path, self.sha)
        with patch.object(adapter, "_torch", SimpleNamespace(inference_mode=nullcontext)), \
                patch.object(adapter, "_get_model", return_value=(self.model, "cpu")):
            for voice in SILERO_VOICES:
                request = replace(self.request, voice=voice)
                result = adapter.synthesize(request, self.output)
                with wave.open(str(self.output), "rb") as stream:
                    self.assertEqual((stream.getnchannels(), stream.getsampwidth(), stream.getframerate()), (1, 2, 24000))
                    self.assertEqual(stream.getnframes(), 300)
                self.assertEqual(result.device, "cpu")
                self.assertEqual(result.duration, 300 / 24000)
        self.assertEqual([x["speaker"] for x in self.model.calls], list(SILERO_VOICES))

    def test_bad_model_hash_refused_before_runtime_import(self):
        self.path.write_bytes(b"corrupt")
        adapter = SileroAdapter(self.path, self.sha)
        with patch("videotranslator.tts.silero.importlib.import_module") as importer:
            with self.assertRaises(LocalTTSError) as exc:
                adapter.synthesize(self.request, self.output)
        self.assertEqual(exc.exception.code, "MODEL_INTEGRITY")
        importer.assert_not_called()
        self.assertFalse(self.output.exists())

    def test_cancel_does_not_replace_destination(self):
        self.output.write_bytes(b"keep")
        adapter = SileroAdapter(self.path, self.sha)
        with patch.object(adapter, "_torch", SimpleNamespace(inference_mode=nullcontext)), \
                patch.object(adapter, "_get_model", return_value=(self.model, "cpu")):
            with self.assertRaises(LocalTTSError) as exc:
                adapter.synthesize(self.request, self.output, cancelled=lambda: True)
        self.assertEqual(exc.exception.code, "CANCELLED")
        self.assertEqual(self.output.read_bytes(), b"keep")
        self.assertFalse(self.model.calls)

    def test_bad_audio_does_not_replace_destination(self):
        self.output.write_bytes(b"keep")
        adapter = SileroAdapter(self.path, self.sha)
        with patch.object(adapter, "_torch", SimpleNamespace(inference_mode=nullcontext)), \
                patch.object(adapter, "_get_model", return_value=(self.model, "cpu")):
            for values in ([], [0.0], [float("nan")], [float("inf")]):
                self.model.values = values
                with self.assertRaises(LocalTTSError) as exc:
                    adapter.synthesize(self.request, self.output)
                self.assertEqual(exc.exception.code, "INVALID_AUDIO")
                self.assertEqual(self.output.read_bytes(), b"keep")

    def test_synthesis_uses_same_normalized_text_as_fingerprint(self):
        request = replace(self.request, text="  е\u0308ж  ")
        adapter = SileroAdapter(self.path, self.sha)
        with patch.object(adapter, "_torch", SimpleNamespace(inference_mode=nullcontext)), \
                patch.object(adapter, "_get_model", return_value=(self.model, "cpu")):
            adapter.synthesize(request, self.output)
        self.assertEqual(self.model.calls[0]["text"], "ёж")
        self.assertEqual(request.fingerprint(), replace(request, text="ёж").fingerprint())

    def test_package_loaded_on_cpu_and_buffer_closed(self):
        model = SimpleNamespace(to=lambda device: None)
        importer = SimpleNamespace(load_pickle=unittest.mock.Mock(return_value=model))
        torch = SimpleNamespace(package=SimpleNamespace(PackageImporter=unittest.mock.Mock(return_value=importer)))
        adapter = SileroAdapter(self.path, self.sha)
        with patch("videotranslator.tts.silero.importlib.import_module", return_value=torch):
            self.assertEqual(adapter._get_model(self.request, lambda: False), (model, "cpu"))
        importer.load_pickle.assert_called_once_with("tts_models", "model", map_location="cpu")
        buffer = adapter._package
        adapter.close()
        self.assertTrue(buffer.closed)
        self.assertIsNone(adapter._model)


    def test_long_text_is_segmented_without_dropping_words(self):
        request = replace(self.request, text=" ".join(
            f"Фраза номер {i}." for i in range(120)))
        adapter = SileroAdapter(self.path, self.sha)
        with patch.object(adapter, "_torch", SimpleNamespace(inference_mode=nullcontext)), \
                patch.object(adapter, "_get_model", return_value=(self.model, "cpu")):
            result = adapter.synthesize(request, self.output)
        chunks = [call["text"] for call in self.model.calls]
        self.assertGreater(len(chunks), 1)
        self.assertTrue(all(0 < len(chunk) <= 400 for chunk in chunks))
        self.assertEqual(" ".join(" ".join(chunks).split()), request.normalized_text)
        self.assertEqual(result.duration, len(chunks) * 300 / 24000)
        with wave.open(str(self.output), "rb") as stream:
            self.assertEqual(stream.getnframes(), len(chunks) * 300)

    def test_cancel_between_segments_preserves_destination(self):
        self.output.write_bytes(b"keep")
        request = replace(self.request, text="Длинная фраза. " * 100)
        adapter = SileroAdapter(self.path, self.sha)
        with patch.object(adapter, "_torch", SimpleNamespace(inference_mode=nullcontext)), \
                patch.object(adapter, "_get_model", return_value=(self.model, "cpu")):
            with self.assertRaises(LocalTTSError) as exc:
                adapter.synthesize(request, self.output,
                                   cancelled=lambda: len(self.model.calls) >= 1)
        self.assertEqual(exc.exception.code, "CANCELLED")
        self.assertEqual(len(self.model.calls), 1)
        self.assertEqual(self.output.read_bytes(), b"keep")
        self.assertEqual(list(self.root.glob(".silero-*.wav")), [])

    def test_invalid_second_segment_preserves_destination(self):
        self.output.write_bytes(b"keep")
        request = replace(self.request, text="Длинная фраза. " * 100)
        adapter = SileroAdapter(self.path, self.sha)
        with patch.object(adapter, "_torch", SimpleNamespace(inference_mode=nullcontext)), \
                patch.object(adapter, "_get_model", return_value=(self.model, "cpu")), \
                patch.object(self.model, "apply_tts", side_effect=[
                    FakeTensor(self.model.values), FakeTensor([float("nan")])]) as apply:
            with self.assertRaises(LocalTTSError) as exc:
                adapter.synthesize(request, self.output)
        self.assertEqual(exc.exception.code, "INVALID_AUDIO")
        self.assertEqual(apply.call_count, 2)
        self.assertEqual(self.output.read_bytes(), b"keep")
        self.assertEqual(list(self.root.glob(".silero-*.wav")), [])

    def test_memory_error_during_model_load_is_typed_and_retryable(self):
        adapter = SileroAdapter(self.path, self.sha)
        self.output.write_bytes(b"keep")
        model = SimpleNamespace(to=lambda device: None)
        importer = SimpleNamespace(load_pickle=unittest.mock.Mock(
            side_effect=[MemoryError(), model]))
        torch = SimpleNamespace(package=SimpleNamespace(PackageImporter=lambda package: importer))
        with patch("videotranslator.tts.silero.importlib.import_module", return_value=torch):
            with self.assertRaises(LocalTTSError) as exc:
                adapter.synthesize(self.request, self.output)
            self.assertEqual(exc.exception.code, "OUT_OF_MEMORY")
            self.assertEqual(self.output.read_bytes(), b"keep")
            self.assertIsNone(adapter._model)
            self.assertIsNone(adapter._package)
            self.assertEqual(adapter._get_model(self.request, lambda: False), (model, "cpu"))
        adapter.close()

    def test_torch_oom_during_deserialization_is_typed(self):
        class TorchOOM(RuntimeError):
            pass
        adapter = SileroAdapter(self.path, self.sha)
        importer = SimpleNamespace(load_pickle=unittest.mock.Mock(side_effect=TorchOOM()))
        torch = SimpleNamespace(OutOfMemoryError=TorchOOM,
                                package=SimpleNamespace(PackageImporter=lambda package: importer))
        with patch("videotranslator.tts.silero.importlib.import_module", return_value=torch):
            with self.assertRaises(LocalTTSError) as exc:
                adapter.synthesize(self.request, self.output)
        self.assertEqual(exc.exception.code, "OUT_OF_MEMORY")
        self.assertIsNone(adapter._model)
        self.assertIsNone(adapter._package)
        self.assertFalse(self.output.exists())

    def test_long_unicode_token_keeps_all_codepoints(self):
        from videotranslator.tts.silero import _segments
        token = "ёж𐍈" * 301
        chunks = list(_segments(token))
        self.assertTrue(all(0 < len(chunk) <= 400 for chunk in chunks))
        self.assertEqual("".join(chunks), token)
