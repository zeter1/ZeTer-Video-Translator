import unittest
from unittest.mock import Mock

from videotranslator.config import normalize_audio_settings
from videotranslator.pipeline.tts_generate import TTSGenerateMixin
from videotranslator.pipeline.tts_prepare import TTSPrepareMixin
from videotranslator.tts.local_contract import LocalTTSError, LocalTTSRequest, LOCAL_TTS_MODES, COMMERCIAL_TTS_MODES


class LocalModeGateTests(unittest.TestCase):
    def test_retired_chatterbox_stays_reserved_but_cannot_validate(self):
        self.assertNotIn('chatterbox', COMMERCIAL_TTS_MODES)
        self.assertIn('chatterbox', LOCAL_TTS_MODES)
        request = LocalTTSRequest('Привет', 'ru', 'chatterbox', 'reference',
                                  'a'*64, 'old', license_accepted=True,
                                  reference_sha256='b'*64, reference_authorized=True)
        with self.assertRaises(LocalTTSError) as exc:
            request.validate()
        self.assertEqual(exc.exception.code, 'UNSUPPORTED')

    def test_explicit_mode_survives_normalization(self):
        for mode in LOCAL_TTS_MODES:
            with self.subTest(mode=mode):
                self.assertEqual(normalize_audio_settings({'voice_mode': mode})['voice_mode'], mode)
        for mode in ('piper', 'edge'):
            self.assertEqual(normalize_audio_settings({'voice_mode': mode})['voice_mode'], mode)
        for mode in ('auto', 'unknown'):
            self.assertNotIn('voice_mode', normalize_audio_settings({'voice_mode': mode}))

    def test_generation_rejects_pending_local_before_cache_or_network(self):
        for mode in LOCAL_TTS_MODES:
            with self.subTest(mode=mode):
                engine = Mock(_voice_mode=mode, target_info={'code': 'ru'}, _tts_allow_gtts_fallback=True)
                engine.tts_cache.make_key.side_effect = AssertionError('legacy cache accessed')
                with self.assertRaises(LocalTTSError) as exc:
                    TTSGenerateMixin.generate_tts(engine, 'Привет', 'unused.wav', 'voice')
                self.assertEqual(exc.exception.code, 'RUNTIME_UNAVAILABLE')
                engine._edge_or_fallback.assert_not_called()
                engine._fallback_voice.assert_not_called()
                engine.tts_cache.make_key.assert_not_called()
                engine._check_cancel.assert_called_once()

    def test_prepared_cache_cannot_return_legacy_voice(self):
        for mode in LOCAL_TTS_MODES:
            with self.subTest(mode=mode):
                engine = Mock(_voice_mode=mode)
                engine.target_info.get.side_effect = AssertionError('legacy prepared path accessed')
                with self.assertRaises(LocalTTSError) as exc:
                    TTSPrepareMixin._get_prepared_tts_audio(engine, 'Привет', 'voice', 0, 0, 'edge_0')
                self.assertEqual(exc.exception.code, 'RUNTIME_UNAVAILABLE')
                engine.tts_cache.restore.assert_not_called()
                engine.generate_tts.assert_not_called()

    def test_legacy_generation_routes_are_unchanged(self):
        for mode, provider in (('auto', 'edge_tts'), ('edge', 'edge_tts'), ('piper', 'piper')):
            with self.subTest(mode=mode):
                engine = Mock(_voice_mode=mode, target_info={'code': 'ru'}, _tts_allow_gtts_fallback=True)
                engine._edge_or_fallback.return_value = 'edge_tts'
                engine._fallback_voice.return_value = 'piper'
                self.assertEqual(TTSGenerateMixin.generate_tts(engine, 'Привет', 'unused.wav', 'voice'), provider)
                if mode == 'piper':
                    engine._edge_or_fallback.assert_not_called()
                else:
                    engine._fallback_voice.assert_not_called()


if __name__ == '__main__':
    unittest.main()
