"""Disposable Windows private bridge/media proof; not release approval or native denial."""
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import threading
from types import SimpleNamespace
from unittest.mock import patch
import zipfile

from videotranslator.models.runtime_archive import RuntimeArchivePin, runtime_tree_digest

SOURCE = RuntimeArchivePin('2e6c662be62bda89cd96eeaf45702f8747fb8b49f58b47c7084d0d9b438756bc',
                           '488d338696593e7dc26b03eedf020cd86517c865f1bd211c1a0a4032e8def128')
SOURCE_REV = 'cb98af05195cc32dfe926d3ab5781cbc58461af0'
SOURCE_ARTIFACT = '516616819b3750a7535d67110531ec19f5ae8620e9f4e0862fcf4e9167bfd9f8'


def digest(path):
    with Path(path).open('rb') as stream:
        return hashlib.file_digest(stream, 'sha256').hexdigest()


def archive_pin(path):
    """Independent ZIP-content tree digest, not a model-store receipt."""
    tree = hashlib.sha256()
    with zipfile.ZipFile(path) as archive:
        entries = archive.infolist()
        if not entries or len(entries) > 100000 or sum(i.file_size for i in entries) > 4 * 1024**3:
            raise ValueError('archive bounds')
        names = set()
        for entry in sorted(entries, key=lambda i: i.filename):
            name = entry.filename
            if entry.is_dir() or name.casefold() in names:
                raise ValueError('duplicate or directory')
            names.add(name.casefold())
            with archive.open(entry) as stream:
                sha = hashlib.file_digest(stream, 'sha256').hexdigest()
            tree.update(f'{name}\0{entry.file_size}\0{sha}\n'.encode('utf-8'))
    return RuntimeArchivePin(digest(path), tree.hexdigest())


def restore_source():
    from tools import smoke_commercial_qwen as smoke
    artifact = smoke.ROOT / 'bridge-source-artifact.zip'
    smoke.run('curl.exe', '--fail', '--silent', '--show-error', '--location', '--proto', '=https',
              '--proto-redir', '=https', '--max-time', '180', '--max-filesize', '4000000',
              '-H', f'Authorization: Bearer {os.environ["GH_TOKEN"]}', '-o', artifact,
              'https://api.github.com/repos/zeter1/ZeTer-Video-Translator/actions/artifacts/18030695963/zip')
    if digest(artifact) != SOURCE_ARTIFACT:
        raise ValueError('source artifact mismatch')
    source_zip = smoke.ROOT / 'source-checkout.zip'
    with zipfile.ZipFile(artifact) as archive:
        if archive.read('local-tts-source-sha.txt').decode().strip() != SOURCE_REV:
            raise ValueError('source revision mismatch')
        source_zip.write_bytes(archive.read('local-tts-source.zip'))
    target = smoke.ROOT / 'bridge-source.zip'
    with zipfile.ZipFile(source_zip) as src, zipfile.ZipFile(target, 'w') as dst:
        if src.comment.decode() != SOURCE_REV:
            raise ValueError('source comment mismatch')
        for name in sorted(i.filename for i in src.infolist() if not i.is_dir() and i.filename.startswith('videotranslator/')):
            info = zipfile.ZipInfo(name, date_time=(1980, 1, 1, 0, 0, 0))
            info.create_system = 0
            info.external_attr = 0x20
            dst.writestr(info, src.read(name))
    if archive_pin(target) != SOURCE:
        raise ValueError('source pin mismatch')


def rebuild_runtime():
    from tools import smoke_commercial_qwen as smoke, probe_portable_qwen as portable
    installed, original = portable.build()  # exact previous lock; no old worker/corpus run
    target = smoke.ROOT / 'bridge-runtime.zip'
    with zipfile.ZipFile(target, 'w', compression=zipfile.ZIP_STORED) as archive:
        for path in sorted(installed.rglob('*')):
            if path.is_file():
                archive.write(path, path.relative_to(installed).as_posix())
    rebuilt = archive_pin(target)
    if rebuilt.tree_sha256 != original.tree_sha256 or runtime_tree_digest(installed) != rebuilt.tree_sha256:
        raise ValueError('runtime rebuild tree mismatch')
    shutil.rmtree(installed)
    (smoke.EVIDENCE / 'bridge-runtime-pin.json').write_text(json.dumps({
        'archive_sha256': rebuilt.archive_sha256, 'tree_sha256': rebuilt.tree_sha256,
        'lock_sha256': digest(smoke.ROOT / 'smoke-lock.txt'), 'source_revision': SOURCE_REV,
        'source_tree_sha256': SOURCE.tree_sha256, 'distribution_approved': False,
        'native_network_denial': 'not_run'}, indent=2), encoding='utf-8')
    return target, rebuilt


def pipeline(root, service, snapshot):
    from videotranslator.pipeline import process as p
    from videotranslator.pipeline.translator import VideoTranslator
    from videotranslator.recovery.translation import translation_checkpoint_path, save_translation_checkpoint
    from videotranslator.media.process import find_ffmpeg, find_ffprobe
    source, output = root / 'input.mp4', root / 'bridge-output.mp4'
    ffmpeg = find_ffmpeg()
    ffprobe = find_ffprobe(ffmpeg)
    subprocess.run([ffmpeg, '-v', 'error', '-f', 'lavfi', '-i', 'color=c=blue:s=160x120:r=25:d=2',
                    '-f', 'lavfi', '-i', 'sine=frequency=440:sample_rate=48000:duration=2',
                    '-c:v', 'libx264', '-pix_fmt', 'yuv420p', '-c:a', 'aac', '-shortest', str(source)], check=True)
    text = 'Сегодня хороший день. Мы проверяем качество русской речи.'
    rows = [{'start': 0.0, 'end': 2.0, 'text': 'Test sentence.'}]
    save_translation_checkpoint(translation_checkpoint_path(str(source), 'ru'), str(source), 'en', 'ru',
                                [{'start': 0.0, 'end': 2.0, 'source': rows[0]['text'], 'translated': text}])
    job = service.job(snapshot, text)
    events = []
    settings = {'voice_mode': 'qwen_custom', 'auto_install_argos_pairs': False, 'translation_quality': 'offline'}
    def run(cancel_after_audio):
        stop = threading.Event()
        def event(name, **details):
            events.append((name, details))
            if cancel_after_audio and name == 'stage_finished' and details.get('stage_number') == 4:
                stop.set()
        translator = VideoTranslator(lambda s: print(s, flush=True), cancel_event=stop, problem_cb=event)
        def forbidden(*args, **kwargs):
            raise AssertionError('unexpected cloud, translation backend or repeated timeline')
        translator.generate_tts = forbidden
        translator._await_selected_voice_or_fallback = forbidden
        translator._get_local_translation_manager = forbidden
        if not cancel_after_audio:
            translator.build_timeline = forbidden
        return translator.process(str(source), str(output), 'vivian', 'small', False, 0,
                                  audio_settings=settings, _qwen_job=job)
    fixture = ({'language': 'en', 'text': rows[0]['text'], 'segments': rows}, {})
    with patch.object(p, 'get_whisper_model', return_value=SimpleNamespace()), \
         patch.object(p, 'transcribe_video', return_value=fixture), patch.object(p, 'is_cuda_available', return_value=False):
        if run(True) or output.exists() or not any(name == 'file_pipeline_cancelled' for name, _ in events):
            raise RuntimeError('cancellation did not preserve recovery')
        if not run(False) or not any(name == 'voice_checkpoint_restored' for name, _ in events):
            raise RuntimeError('real media recovery failed')
    if not any(name == 'stage_finished' and row.get('stage_number') == 4 and row.get('pause_count', 0) > 0 for name, row in events):
        raise RuntimeError('fixture did not exercise Pause Sync')
    probe = json.loads(subprocess.check_output([ffprobe, '-v', 'error', '-show_streams', '-of', 'json', str(output)]))
    streams = {s['codec_type']: float(s['duration']) for s in probe['streams'] if s['codec_type'] in ('audio', 'video')}
    if set(streams) != {'audio', 'video'} or min(streams.values()) <= 2 or abs(streams['audio'] - streams['video']) > .25:
        raise RuntimeError('output stream duration mismatch')
    pcm = subprocess.check_output([ffmpeg, '-v', 'error', '-i', str(output), '-map', '0:a:0', '-f', 's16le', '-ac', '1', '-ar', '16000', '-'])
    if not any(pcm[32000:]) or len(list((root / 'app-state' / 'translated_texts').glob('*.srt'))) != 2:
        raise RuntimeError('missing decoded speech or subtitles')
    return output, streams


def probe():
    from tools import smoke_commercial_qwen as smoke
    from videotranslator.models.manager_v8 import RuntimeModelManager
    from videotranslator.tts import qwen_bridge as bridge
    from videotranslator.tts.local_contract import LocalTTSError
    root = smoke.ROOT / 'bridge-e2e'; root.mkdir()
    os.environ['VIDEO_TRANSLATOR_RUNTIME_DIR'] = str(root / 'app-state')
    archive, pin = rebuild_runtime()
    if archive_pin(archive) != pin or archive_pin(smoke.ROOT / 'bridge-source.zip') != SOURCE:
        raise ValueError('test archive recheck failed')
    manager = RuntimeModelManager(root / 'store')
    # ONLY this isolated harness owns the freshly rebuilt test identities.
    # Production code pins and public readiness remain unchanged.
    with patch.object(bridge, '_RUNTIME_PIN', pin), patch.object(bridge, '_SOURCE_PIN', SOURCE), patch.object(bridge, '_SOURCE_REVISION', SOURCE_REV):
        service = bridge.PrivateQwenBridge(manager)
        service.install_runtime(archive)
        archive.unlink()
        service.install_source(smoke.ROOT / 'bridge-source.zip')
        for engine in ('qwen_custom', 'qwen_base'):
            smoke.model(engine)
            service.install_model(engine, source_dir=smoke.ROOT / engine, confirmed=True)  # synthetic CI receipt only
            shutil.rmtree(smoke.ROOT / engine)
            state = service.status(engine)
            if state['model_files'] != 'verified' or state['runtime'] != 'verified' or state['source'] != 'verified' or state['ready']:
                raise RuntimeError('private install verification failed')
        selection = service.select('qwen_custom', 'vivian')
        preview = root / 'custom-preview'; preview.mkdir()
        sample = service.preview(selection, preview, smoke.TEXT, {}, 1, threading.Event())
        shutil.copyfile(sample, smoke.EVIDENCE / 'bridge-custom-preview.wav')
        output, streams = pipeline(root, service, selection)
        shutil.copyfile(output, smoke.EVIDENCE / 'bridge-output.mp4')
        reference = smoke.EVIDENCE / 'synthetic-reference.wav'
        grant = service.grant_reference(reference, smoke.TEXT, confirmed=True)  # synthetic fixture only
        preview = root / 'base-preview'; preview.mkdir()
        sample = service.preview(grant, preview, 'Это проверка клонирования голоса.', {}, 1, threading.Event(), reference=reference, transcript=smoke.TEXT)
        shutil.copyfile(sample, smoke.EVIDENCE / 'bridge-base-preview.wav')
        active = service.job(grant, smoke.TEXT, reference=reference, transcript=smoke.TEXT)
        stop = threading.Event()
        if not service.cancel_and_revoke_reference(service.reference_grants()[0], confirmed=True, active_job=active, stop=stop) or not stop.is_set():
            raise RuntimeError('cancel/revoke failed')
        try:
            service.job(grant, smoke.TEXT, reference=reference, transcript=smoke.TEXT)
        except LocalTTSError:
            pass
        else:
            raise RuntimeError('revoked grant accepted')
    (smoke.EVIDENCE / 'bridge-e2e-result.json').write_text(json.dumps({
        'private_bridge': 'pass', 'custom_preview': 'pass', 'base_preview': 'pass', 'real_mp4': 'pass',
        'pause_sync': 'pass', 'cancel_after_audio_and_resume': 'pass', 'revoke': 'pass',
        'active_worker_cancel': 'not_run', 'streams': streams, 'mp4_sha256': digest(output),
        'asr_translation': 'synthetic fixtures', 'native_network_denial': 'not_run',
        'native_gui': 'not_run', 'quality': 'not_reviewed', 'distribution_approved': False}, indent=2), encoding='utf-8')


if __name__ == '__main__':
    if sys.platform != 'win32' or sys.version_info[:3] != (3, 13, 17) or os.environ.get('GITHUB_ACTIONS') != 'true':
        raise SystemExit('Requires disposable GitHub Windows CPython 3.13.17')
    {'restore-source': restore_source, 'probe': probe}[sys.argv[1]]()
