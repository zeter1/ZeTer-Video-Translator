from pathlib import Path
import sys
import tempfile
import threading
import types
import unittest
from unittest.mock import AsyncMock, Mock, patch

from videotranslator.models.local_manifest import SILERO
from videotranslator.core.cancel import CancelledError
from videotranslator.tts.local_contract import LocalTTSError, SILERO_VOICES
from videotranslator.ui.voice_preview import render_sample


class SileroPreviewTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.stop = threading.Event()
        self.model = self.root / SILERO.files[0].name
        self.record = SILERO.files[0]
        self.settings = {'silero_license_accepted': True}
        self.manager = self.mock('videotranslator.models.manager_v8.RuntimeModelManager')
        self.resolve = self.manager.return_value.resolve_installed_silero
        self.resolve.return_value = (self.model, self.record)
        self.worker = self.mock('videotranslator.tts.local_worker.synthesize_silero_worker')
        self.mock('videotranslator.ui.voice_preview.find_ffmpeg', return_value='ffmpeg')
        self.master = self.mock('videotranslator.ui.voice_preview.master_voice_audio',
                                side_effect=lambda ffmpeg, raw, output, **kw: output)
        self.piper = self.mock('videotranslator.tts.piper.PiperVoice')
        self.edge = Mock()
        modules = patch.dict(sys.modules, {'edge_tts': types.SimpleNamespace(Communicate=self.edge)})
        modules.start()
        self.addCleanup(modules.stop)

    def mock(self, name, **kwargs):
        p = patch(name, **kwargs)
        self.addCleanup(p.stop)
        return p.start()

    def render(self, engine='silero', voice='aidar'):
        return render_sample(self.root, 'Привет', engine, voice, self.settings, 1, self.stop)

    def test_all_five_voices_use_verified_worker_without_fallback(self):
        for voice in SILERO_VOICES:
            self.assertEqual(self.render(voice=voice), str(self.root / 'sample.wav'))
            request, model, output = self.worker.call_args.args
            self.assertEqual((request.engine, request.language, request.voice, request.device,
                              request.sample_rate, request.model_sha256, request.model_version),
                             ('silero', 'ru', voice, 'cpu', 24000, self.record.sha256, SILERO.version))
            self.assertIs(request.license_accepted, True)
            self.assertEqual((model, output), (self.model, self.root / 'speech.wav'))
            self.assertEqual(self.resolve.call_args.args, (voice,))
            self.assertIs(self.resolve.call_args.kwargs['license_accepted'], True)
        self.piper.assert_not_called()
        self.edge.assert_not_called()

    def test_no_consent_no_worker_or_fallback(self):
        for value in (False, None, 'true', 1):
            self.settings['silero_license_accepted'] = value
            with self.assertRaises(LocalTTSError) as exc:
                self.render()
            self.assertEqual(exc.exception.code, 'LICENSE_REQUIRED')
        self.manager.assert_not_called()
        self.worker.assert_not_called()
        self.edge.assert_not_called()
        self.master.assert_not_called()

    def test_missing_tampered_or_worker_error_never_falls_back(self):
        for code in ('MODEL_MISSING', 'MODEL_INTEGRITY'):
            self.resolve.side_effect = LocalTTSError(code, 'test')
            with self.assertRaises(LocalTTSError) as exc:
                self.render()
            self.assertEqual(exc.exception.code, code)
        self.worker.assert_not_called()
        self.resolve.side_effect = None
        self.worker.side_effect = LocalTTSError('OUT_OF_MEMORY', 'test')
        with self.assertRaises(LocalTTSError) as exc:
            self.render()
        self.assertEqual(exc.exception.code, 'OUT_OF_MEMORY')
        self.edge.assert_not_called()
        self.piper.assert_not_called()
        self.master.assert_not_called()

    def test_cancel_before_and_during_worker(self):
        self.stop.set()
        with self.assertRaises(CancelledError):
            self.render()
        self.manager.assert_not_called()
        self.stop.clear()
        self.worker.side_effect = LocalTTSError('CANCELLED', 'test')
        with self.assertRaises(CancelledError):
            self.render()
        self.master.assert_not_called()
        self.edge.assert_not_called()

    def test_existing_piper_and_edge_routes(self):
        self.manager.return_value.installed_piper_voices.return_value = [('piper-id', self.model)]
        self.render('piper', 'piper-id')
        self.piper.return_value.synthesize.assert_called_once_with('Привет', self.model, self.root / 'speech.wav')
        self.edge.return_value.save = AsyncMock()
        self.render('edge', 'ru-RU-TestNeural')
        self.edge.assert_called_once_with('Привет', 'ru-RU-TestNeural')
        self.edge.return_value.save.assert_awaited_once_with(str(self.root / 'speech.mp3'))
        self.worker.assert_not_called()
