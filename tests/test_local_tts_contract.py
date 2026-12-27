"""Local TTS contract: no heavy imports or network required."""
import unittest
from dataclasses import replace
from videotranslator.tts.local_contract import LocalTTSRequest, LocalTTSError, SILERO_VOICES


class LocalTTSContractTests(unittest.TestCase):
    def request(self, **kw):
        base = dict(text="Ёжик, 12 яблок.", language="ru", engine="silero",
                    voice="aidar", model_sha256="a"*64, model_version="v5_6_ru",
                    license_accepted=True)
        return LocalTTSRequest(**(base | kw))

    def test_five_distinct_voices(self):
        self.assertEqual(set(SILERO_VOICES), {"aidar", "baya", "kseniya", "xenia", "eugene"})

    def test_cache_identity_changes(self):
        request = self.request()
        key = request.fingerprint()
        for change in (dict(voice="baya"), dict(model_sha256="b"*64),
                       dict(text="Другой текст"), dict(device="cpu", sample_rate=48000)):
            self.assertNotEqual(key, replace(request, **change).fingerprint())

    def test_reject_invalid_request(self):
        for change in (dict(text=" "), dict(language="en"), dict(voice="missing"),
                       dict(model_sha256="bad"), dict(license_accepted=False),
                       dict(device="unknown")):
            with self.subTest(change=change), self.assertRaises(LocalTTSError):
                self.request(**change).validate()

    def test_clone_requires_consent_and_reference(self):
        request = self.request(engine="xtts", voice="reference", model_version="v2")
        with self.assertRaises(LocalTTSError):
            request.validate()
        request = replace(request, reference_sha256="c"*64, reference_authorized=True)
        request.validate()
        self.assertNotEqual(request.fingerprint(), replace(request, reference_sha256="d"*64).fingerprint())

    def test_f5_requires_reference_text(self):
        request = self.request(engine="f5", voice="reference", model_version="russian",
                               reference_sha256="c"*64, reference_authorized=True)
        with self.assertRaises(LocalTTSError):
            request.validate()
        replace(request, reference_text="Образец речи.").validate()

    def test_normalized_text_identity(self):
        a = self.request(text="  е\u0308ж  ")
        b = self.request(text="ёж")
        self.assertEqual(a.normalized_text, b.normalized_text)
        self.assertEqual(a.fingerprint(), b.fingerprint())

    def test_bad_reference_text_is_typed(self):
        request = self.request(engine="xtts", voice="reference", model_version="v2",
                               reference_sha256="c"*64, reference_authorized=True,
                               reference_text=None)
        with self.assertRaises(LocalTTSError) as exc:
            request.fingerprint()
        self.assertEqual(exc.exception.code, "REFERENCE_TEXT_REQUIRED")
