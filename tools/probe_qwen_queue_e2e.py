"""Private queued Qwen/FFmpeg probe. Synthetic ASR/translation, no public UI or release approval."""
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import threading
from copy import deepcopy
from types import SimpleNamespace
from unittest.mock import patch
import zipfile


def queued_media(root, service, selection, *, reference=None, transcript='', resume=False):
    from videotranslator.pipeline import process as p
    from videotranslator.pipeline.translator import VideoTranslator
    from videotranslator.media.process import find_ffmpeg, find_ffprobe
    from videotranslator.recovery.translation import translation_checkpoint_path, save_translation_checkpoint
    from videotranslator.recovery.batch import create_batch_recovery_state, save_batch_recovery_state
    from videotranslator.recovery.tasks import (create_translation_task, create_task_queue_state,
        save_task_queue_state, load_task_queue_state, recover_interrupted_tasks)
    from videotranslator.tts.qwen_bridge import PrivateQwenQueueController
    from videotranslator.ui.batch_start import UIBatchStartMixin
    from videotranslator.ui.batch_worker import UIBatchWorkerMixin

    root.mkdir()
    source, out = root / (selection['engine'] + '-input.mp4'), root / 'out'
    queue_path, mirror = root / 'queue.json', root / 'mirror.json'
    ffmpeg = find_ffmpeg(); ffprobe = find_ffprobe(ffmpeg)
    subprocess.run([ffmpeg, '-v', 'error', '-f', 'lavfi', '-i', 'color=c=blue:s=160x120:r=25:d=2',
                    '-f', 'lavfi', '-i', 'sine=frequency=440:sample_rate=48000:duration=2',
                    '-c:v', 'libx264', '-pix_fmt', 'yuv420p', '-c:a', 'aac', '-shortest', str(source)], check=True)
    text = 'Сегодня хороший день. Мы проверяем качество русской речи.'
    rows = [{'start': 0.0, 'end': 2.0, 'text': 'Test sentence.'}]
    save_translation_checkpoint(translation_checkpoint_path(str(source), 'ru'), str(source), 'en', 'ru',
        [{'start': 0.0, 'end': 2.0, 'source': rows[0]['text'], 'translated': text}])
    settings = {'model': 'small', 'voice': selection['voice'], 'target_language': 'ru',
                'audio': {'voice_mode': selection['engine'], 'auto_install_argos_pairs': False,
                          'translation_quality': 'offline'}}
    batch = create_batch_recovery_state([str(source)], str(out), settings, _private_qwen_selection=selection)
    state = create_task_queue_state(); state['tasks'].append(create_translation_task(batch))
    save_task_queue_state(state, queue_path)
    events = []
    from videotranslator.core.paths import get_translated_texts_dir
    before_srt = set(get_translated_texts_dir().glob('*.srt'))

    class Harness(UIBatchStartMixin, UIBatchWorkerMixin):
        def __init__(self, state, cancel_after_audio=False):
            self._task_queue_state = state; self._task_queue_lock = threading.RLock()
            self.task = state['tasks'][0]; self.task['status'] = 'running'
            self._active_task_id = self.task['task_id']; self._closing = False
            self._private_qwen_queue = PrivateQwenQueueController(service)
            self._cancel_event = threading.Event(); self._worker_thread = None
            self._resume_batch_state = self._active_translator = None
            self.last_log_path = ''; self.file_logger = self.problem_logger = None
            self.callbacks = []; self.cancel_after_audio = cancel_after_audio
        def _safe_after(self, _delay, fn, *args):
            self.callbacks.append((fn, args)); return True
        def _problem(self, name, **details):
            events.append((name, details))
            if self.cancel_after_audio and name == 'stage_finished' and details.get('stage_number') == 4:
                self._cancel_event.set()
        def _log(self, s): print(s, flush=True)
        def _set_progress(self, *args): pass
        def _set_busy(self, *args): pass
        def _threadsafe_progress(self, *args): pass
        def _threadsafe_network_notice(self, *args): pass
        def _close_vpn_notice(self): pass
        def review_translations(self, *args): raise AssertionError('unexpected review')
        def _on_task_batch_finished(self, *args): pass  # headless: emulate exit before UI finalizer
        def _on_task_worker_crashed(self, *args): pass
        def _task_start_failed(self, value): self._save_task_queue_state_from_worker(value)
        def _open_batch_logger(self, *args, **kwargs): pass
        def _emit_batch_started(self, *args, **kwargs): pass
        def _persist_task_queue_safely(self):
            save_task_queue_state(self._task_queue_state, queue_path); return True
        def _save_task_queue_state_from_worker(self, value):
            self.task['batch_state'] = deepcopy(value); return self._persist_task_queue_safely()
        def launch(self, bind=True):
            if bind:
                self._private_qwen_queue.bind(self.task['batch_state'], reference=reference, transcript=transcript)
            started = self._launch_queued_task(self.task)
            if started:
                self._worker_thread.join(900)
                if self._worker_thread.is_alive():
                    self._cancel_event.set(); self._worker_thread.join(30)
                    raise RuntimeError('queued worker timeout')
                if self._private_qwen_queue._active is not None:
                    raise RuntimeError('dispatch not released')
            return started

    def forbidden(*args, **kwargs):
        raise AssertionError('unexpected cloud, translation backend or repeated timeline')
    fixture = ({'language': 'en', 'text': rows[0]['text'], 'segments': rows}, {})
    with patch.object(p, 'get_whisper_model', return_value=SimpleNamespace()), \
         patch.object(p, 'transcribe_video', return_value=fixture), patch.object(p, 'is_cuda_available', return_value=False), \
         patch.object(VideoTranslator, 'generate_tts', forbidden), \
         patch.object(VideoTranslator, '_await_selected_voice_or_fallback', forbidden), \
         patch.object(VideoTranslator, '_get_local_translation_manager', forbidden), \
         patch('videotranslator.ui.batch_start.save_batch_recovery_state', side_effect=lambda value: save_batch_recovery_state(value, mirror)), \
         patch('videotranslator.ui.batch_worker.save_batch_recovery_state', side_effect=lambda value: save_batch_recovery_state(value, mirror)):
        h = Harness(state, resume)
        if not h.launch(): raise RuntimeError('queued launch failed')
        if resume:
            if h.task['batch_state']['status'] != 'cancelled' or list(out.glob('*.mp4')):
                raise RuntimeError('cancelled queue published output')
            state = load_task_queue_state(queue_path)
            if not recover_interrupted_tasks(state) or state['tasks'][0]['status'] != 'interrupted':
                raise RuntimeError('interrupted owner state not recovered')
            h = Harness(state)
            if h.launch(bind=False): raise RuntimeError('unbound restart launched worker')
            h = Harness(load_task_queue_state(queue_path))
            with patch.object(VideoTranslator, 'build_timeline', forbidden):
                if not h.launch(): raise RuntimeError('rebound queued launch failed')
            if not any(name == 'voice_checkpoint_restored' for name, _ in events):
                raise RuntimeError('voice checkpoint not restored')
    durable = load_task_queue_state(queue_path)['tasks'][0]['batch_state']
    entry = durable['files'][0]
    if durable['status'] != 'completed' or entry['status'] != 'succeeded':
        raise RuntimeError('queued media failed: ' + str(entry.get('last_error')))
    output = Path(entry['output_path']); receipt = entry['completion_receipt']
    with output.open('rb') as stream: sha = hashlib.file_digest(stream, 'sha256').hexdigest()
    if receipt['kind'] != 'encoded' or receipt['output_proof'] != {'size': output.stat().st_size, 'sha256': sha}:
        raise RuntimeError('durable publication proof mismatch')
    if not any(name == 'stage_finished' and details.get('stage_number') == 4 and details.get('pause_count', 0) > 0 for name, details in events):
        raise RuntimeError('Pause Sync not exercised')
    streams = {s['codec_type']: float(s['duration']) for s in json.loads(subprocess.check_output(
        [ffprobe, '-v', 'error', '-show_streams', '-of', 'json', str(output)]))['streams'] if s['codec_type'] in ('audio', 'video')}
    if set(streams) != {'audio', 'video'} or min(streams.values()) <= 2 or abs(streams['audio'] - streams['video']) > .25:
        raise RuntimeError('output stream duration mismatch')
    pcm = subprocess.check_output([ffmpeg, '-v', 'error', '-i', str(output), '-map', '0:a:0', '-f', 's16le', '-ac', '1', '-ar', '16000', '-'])
    if not any(pcm[32000:]): raise RuntimeError('missing late decoded audio')
    if len(set(get_translated_texts_dir().glob('*.srt')) - before_srt) != 2:
        raise RuntimeError('missing new source/translated subtitles')
    return output, {'engine': selection['engine'], 'mp4_sha256': sha, 'streams': streams,
                    'durable_receipt': 'pass', 'pause_sync': 'pass', 'restart_rebind': 'pass' if resume else 'not_run'}


def probe():
    from tools import smoke_commercial_qwen as smoke, probe_qwen_bridge_e2e as previous
    from videotranslator.models.manager_v8 import RuntimeModelManager
    from videotranslator.models.runtime_archive import runtime_tree_digest
    from videotranslator.tts import qwen_bridge as bridge
    root = smoke.ROOT / 'queue-e2e'; root.mkdir()
    os.environ['VIDEO_TRANSLATOR_RUNTIME_DIR'] = str(root / 'app-state')
    # Source is the exact current checked-out commit, never a UI-provided pin.
    revision = subprocess.check_output(['git', 'rev-parse', 'HEAD'], text=True).strip()
    if revision != os.environ['GITHUB_SHA']: raise RuntimeError('checkout mismatch')
    raw = root / 'git-source.zip'
    subprocess.run(['git', 'archive', '--format=zip', '-o', str(raw), revision, 'videotranslator'], check=True)
    source = smoke.ROOT / 'bridge-source.zip'
    with zipfile.ZipFile(raw) as src, zipfile.ZipFile(source, 'w') as dst:
        if src.comment.decode() != revision: raise RuntimeError('source revision mismatch')
        for name in sorted(i.filename for i in src.infolist() if not i.is_dir()):
            if not name.startswith('videotranslator/'): raise RuntimeError('unexpected source path')
            info = zipfile.ZipInfo(name, date_time=(1980, 1, 1, 0, 0, 0)); info.create_system = 0; info.external_attr = 0x20
            dst.writestr(info, src.read(name))
    source_pin = previous.archive_pin(source)
    with patch.object(previous, 'SOURCE', source_pin), patch.object(previous, 'SOURCE_REV', revision):
        archive, pin = previous.rebuild_runtime()
    if previous.archive_pin(archive) != pin or previous.archive_pin(source) != source_pin:
        raise RuntimeError('test archive recheck failed')
    manager = RuntimeModelManager(root / 'store')
    with patch.object(bridge, '_RUNTIME_PIN', pin), patch.object(bridge, '_SOURCE_PIN', source_pin), patch.object(bridge, '_SOURCE_REVISION', revision):
        service = bridge.PrivateQwenBridge(manager)
        service.install_runtime(archive); archive.unlink()
        installed = service.install_source(source)
        if runtime_tree_digest(installed) != source_pin.tree_sha256: raise RuntimeError('installed source mismatch')
        results = []
        for engine in ('qwen_custom', 'qwen_base'):
            smoke.model(engine)
            service.install_model(engine, source_dir=smoke.ROOT / engine, confirmed=True)  # synthetic CI consent only
            shutil.rmtree(smoke.ROOT / engine)
            state = service.status(engine)
            if state['model_files'] != 'verified' or state['runtime'] != 'verified' or state['source'] != 'verified' or state['ready']:
                raise RuntimeError('private install verification failed')
            reference = smoke.EVIDENCE / 'synthetic-reference.wav' if engine == 'qwen_base' else None
            transcript = smoke.TEXT if reference else ''
            selection = service.grant_reference(reference, transcript, confirmed=True) if reference else service.select(engine, 'vivian')
            output, result = queued_media(root / engine, service, selection, reference=reference, transcript=transcript, resume=not reference)
            shutil.copyfile(output, smoke.EVIDENCE / (engine + '-queued.mp4'))
            results.append(result)
            if reference and not service.revoke_reference(selection, confirmed=True): raise RuntimeError('synthetic grant revoke failed')
            service.remove_model(engine, confirmed=True)
            (smoke.EVIDENCE / 'queue-e2e-result.json').write_text(json.dumps({
                'results': results, 'source_revision': revision, 'source_archive': source_pin.archive_sha256,
                'source_tree': source_pin.tree_sha256, 'runtime_archive': pin.archive_sha256, 'runtime_tree': pin.tree_sha256,
                'asr_translation': 'synthetic fixtures', 'native_gui': 'not_run', 'active_worker_cancel': 'not_run',
                'native_network_denial': 'not_run', 'quality': 'not_reviewed', 'distribution_approved': False}, indent=2), encoding='utf-8')


if __name__ == '__main__':
    if sys.platform != 'win32' or sys.version_info[:3] != (3, 13, 17) or os.environ.get('GITHUB_ACTIONS') != 'true':
        raise SystemExit('Requires disposable GitHub Windows CPython 3.13.17')
    probe()
