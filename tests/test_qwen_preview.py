"""Private Qwen preview contract; synthetic consent and worker only."""
from pathlib import Path
import tempfile
import threading
import unittest
from unittest.mock import Mock, patch

from videotranslator.core.cancel import CancelledError
from videotranslator.tts.local_contract import LocalTTSError, LocalTTSRequest
from videotranslator.ui.voice_preview import render_sample


class QwenPreviewTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.stop = threading.Event()
        self.request = LocalTTSRequest('Привет', 'ru', 'qwen_custom', 'vivian',
                                       'a'*64, 'candidate', True, device='cpu')
        self.worker = self.mock('videotranslator.tts.qwen_runtime.synthesize_qwen_external')
        self.master = self.mock('videotranslator.ui.voice_preview.master_voice_audio',
                                side_effect=lambda ffmpeg, raw, output, **kw: output)
        self.mock('videotranslator.ui.voice_preview.find_ffmpeg', return_value='ffmpeg')
        self.context = dict(request=self.request, manager=Mock(), reference_path=None,
                            runtime_root=self.root, runtime_pin=Mock(), source_root=self.root)

    def mock(self, name, **kwargs):
        p = patch(name, **kwargs)
        self.addCleanup(p.stop)
        return p.start()

    def render(self, **kw):
        return render_sample(self.root, 'Привет', 'qwen_custom', 'vivian', {}, 1, self.stop, **kw)

    def test_explicit_private_context_uses_worker_and_master(self):
        self.assertEqual(self.render(_qwen_candidate=self.context), str(self.root / 'sample.wav'))
        args, kwargs = self.worker.call_args
        self.assertEqual(args, (self.request, self.context['manager'], None, self.root / 'speech.wav'))
        self.assertEqual(kwargs['runtime_pin'], self.context['runtime_pin'])
        self.assertFalse(kwargs['cancelled']())
        self.master.assert_called_once()

    def test_no_context_or_mismatched_request_cannot_synthesize(self):
        with self.assertRaises(LocalTTSError):
            self.render()
        from dataclasses import replace
        for request in (replace(self.request, text='Другой текст'), replace(self.request, voice='ryan'),
                        replace(self.request, license_accepted=False)):
            with self.assertRaises(LocalTTSError):
                self.render(_qwen_candidate=dict(self.context, request=request))
        self.worker.assert_not_called()
        self.master.assert_not_called()

    def test_base_preserves_reference_and_transcript(self):
        from dataclasses import replace
        ref = self.root / 'reference.wav'
        request = replace(self.request, engine='qwen_base', voice='reference',
                          reference_sha256='b'*64, reference_authorized=True,
                          reference_text='Текст образца.')
        context = dict(self.context, request=request, reference_path=ref)
        render_sample(self.root, 'Привет', 'qwen_base', 'reference', {}, 1, self.stop,
                      _qwen_candidate=context)
        self.assertEqual(self.worker.call_args.args[:3], (request, context['manager'], ref))
        self.worker.reset_mock()
        with self.assertRaises(LocalTTSError):
            render_sample(self.root, 'Привет', 'qwen_base', 'reference', {}, 1, self.stop,
                          _qwen_candidate=dict(context, request=replace(request, reference_authorized=False)))
        self.worker.assert_not_called()

    def test_cancel_and_failure_do_not_master(self):
        self.worker.side_effect = LocalTTSError('CANCELLED', 'test')
        with self.assertRaises(CancelledError):
            self.render(_qwen_candidate=self.context)
        self.worker.side_effect = LocalTTSError('MODEL_INTEGRITY', 'test')
        with self.assertRaises(LocalTTSError) as exc:
            self.render(_qwen_candidate=self.context)
        self.assertEqual(exc.exception.code, 'MODEL_INTEGRITY')
        self.master.assert_not_called()
