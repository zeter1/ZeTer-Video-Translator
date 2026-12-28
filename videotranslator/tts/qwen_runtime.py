"""Private Qwen candidate inference; not a public installer or trust boundary.

Only call inside the isolated worker with independently verified, privately
staged model and reference files. Production runtime approval is pending.
"""
import importlib
from pathlib import Path

from videotranslator.tts.local_contract import LocalTTSError
from videotranslator.tts.reference_rights import _check_reference_grant


def _load_qwen_candidate(root, request, reference=None):
    request.validate()
    if request.engine not in ('qwen_custom', 'qwen_base'):
        raise LocalTTSError('UNSUPPORTED', 'Нужен запрос Qwen')
    if request.device not in ('cpu', 'auto'):
        raise LocalTTSError('DEVICE_UNAVAILABLE', 'GPU для Qwen пока не проверен')
    root = Path(root)
    if not root.is_absolute() or not root.is_dir():
        raise LocalTTSError('MODEL_MISSING', 'Нужен проверенный локальный каталог Qwen')
    if request.engine == 'qwen_base':
        if reference is None or not Path(reference).is_absolute() or not Path(reference).is_file():
            raise LocalTTSError('REFERENCE_REQUIRED', 'Нужен локальный образец речи')
    elif reference is not None:
        raise LocalTTSError('UNSUPPORTED', 'Готовый голос Qwen не принимает образец')
    torch = importlib.import_module('torch')
    model = importlib.import_module('qwen_tts').Qwen3TTSModel.from_pretrained(
        str(root), device_map='cpu', dtype=torch.float32, attn_implementation='eager',
        local_files_only=True, use_safetensors=True, trust_remote_code=False)
    if request.engine == 'qwen_base':
        prompt = model.create_voice_clone_prompt(ref_audio=str(reference),
            ref_text=request.normalized_reference_text, x_vector_only_mode=False)

        def generate(text):
            return model.generate_voice_clone(text=text, language='Russian', voice_clone_prompt=prompt)
    else:
        def generate(text):
            return model.generate_custom_voice(text=text, language='Russian', speaker=request.voice)

    def infer(text):
        wavs, rate = generate(text)
        if rate != 24000 or not isinstance(wavs, (list, tuple)) or len(wavs) != 1:
            raise LocalTTSError('INVALID_AUDIO', 'Некорректный формат звука Qwen')
        # Shared worker must validate samples and publish PCM atomically.
        return wavs[0]
    return infer


def _validate_qwen_request(request, reference):
    from videotranslator.tts.clone_runtime import _MAX_TEXT_BYTES, _MAX_REFERENCE_TEXT_BYTES

    request.validate()
    if request.engine not in ('qwen_custom', 'qwen_base'):
        raise LocalTTSError('UNSUPPORTED', 'Нужен запрос Qwen')
    if request.device not in ('cpu', 'auto'):
        raise LocalTTSError('DEVICE_UNAVAILABLE', 'GPU для Qwen пока не проверен')
    if (reference is None) != (request.engine == 'qwen_custom'):
        raise LocalTTSError('REFERENCE_REQUIRED' if reference is None else 'UNSUPPORTED',
                            'Некорректный образец речи Qwen')
    try:
        if len(request.normalized_text.encode('utf-8')) > _MAX_TEXT_BYTES:
            raise LocalTTSError('UNSUPPORTED', 'Слишком длинный текст для одного задания')
        if len(request.normalized_reference_text.encode('utf-8')) > _MAX_REFERENCE_TEXT_BYTES:
            raise LocalTTSError('REFERENCE_TEXT_REQUIRED', 'Слишком длинный текст образца')
    except UnicodeError:
        raise LocalTTSError('UNSUPPORTED', 'Некорректный Unicode в запросе') from None


def _qwen_job(output, request, model_dir, reference_path):
    """Private child: stage exact nested package, load once, synthesize bounded PCM."""
    from contextlib import redirect_stdout, redirect_stderr
    from importlib import metadata
    import os
    import shutil
    import stat
    import tempfile
    import wave
    from videotranslator.models.local_packages import (
        _item, _consent_valid, _check_tree, _package_layout, _record_path, _guard,
    )
    from videotranslator.tts.local_clone import _copy_checked
    from videotranslator.tts.clone_runtime import (
        _reference_duration, _pcm, _chunks, _typed_failure, _MAX_JOB_FRAMES,
    )

    _validate_qwen_request(request, reference_path)
    item, records = _item(request.engine, request.model_version)
    if request.model_sha256 != item['sha256']:
        raise LocalTTSError('MODEL_INTEGRITY', 'Модель не соответствует доверенному каталогу')
    model_dir, output = Path(model_dir), Path(output)
    _guard(model_dir, stat.S_ISDIR)
    _check_tree(model_dir, _package_layout(records))
    if not _consent_valid(model_dir, item):
        raise LocalTTSError('LICENSE_REQUIRED', 'Нет согласия для установленного пакета')
    if shutil.disk_usage(output.parent).free < sum(r.size_bytes for r in records) + 128 * 1024**2:
        raise LocalTTSError('OUTPUT_FAILED', 'Недостаточно места для локальной озвучки')
    with tempfile.TemporaryDirectory(prefix='.qwen-', dir=output.parent) as tmp:
        root = Path(tmp) / 'model'
        root.mkdir()
        for record in records:
            source = _record_path(model_dir, record.name)
            _guard(source, stat.S_ISREG)
            dest = root / record.name
            dest.parent.mkdir(parents=True, exist_ok=True)
            _copy_checked(source, dest, record.sha256, record.size_bytes, True,
                          'MODEL_INTEGRITY', lambda: False)
        reference = None
        if reference_path is not None:
            source = Path(reference_path)
            _guard(source, stat.S_ISREG)
            reference = Path(tmp) / 'reference.wav'
            _copy_checked(source, reference, request.reference_sha256, 64 * 1024**2, False,
                          'REFERENCE_REQUIRED', lambda: False)
            _reference_duration(reference)
        torch = None
        with open(os.devnull, 'w', encoding='utf-8') as quiet, redirect_stdout(quiet), redirect_stderr(quiet):
            try:
                if metadata.version('qwen-tts') != '0.1.1':
                    raise LocalTTSError('RUNTIME_MISSING', 'Требуется закреплённая версия runtime Qwen')
                torch = importlib.import_module('torch')
                torch.set_num_threads(min(4, os.cpu_count() or 1))
                infer = _load_qwen_candidate(root, request, reference)
            except LocalTTSError:
                raise
            except Exception as exc:
                raise LocalTTSError(_typed_failure(exc, torch, 'MODEL_LOAD_FAILED'),
                                    'Не удалось загрузить Qwen') from None
            try:
                with wave.open(str(output), 'wb') as stream:
                    stream.setparams((1, 2, 24000, 0, 'NONE', 'not compressed'))
                    frames = 0
                    # Provisional bound, not a measured quality/token limit.
                    for chunk in _chunks(request.normalized_text, 512):
                        pcm = _pcm(infer(chunk))
                        frames += len(pcm) // 2
                        if frames > _MAX_JOB_FRAMES:
                            raise LocalTTSError('INVALID_AUDIO', 'Превышена длительность задания озвучивания')
                        stream.writeframesraw(pcm)
            except LocalTTSError:
                raise
            except Exception as exc:
                raise LocalTTSError(_typed_failure(exc, torch, 'SYNTHESIS_FAILED'),
                                    'Не удалось синтезировать речь Qwen') from None


_QWEN_BOOTSTRAP = (
    'import sys; sys.path.insert(0, sys.argv[1]); '
    'from videotranslator.tts.qwen_runtime import _external_qwen_entry; '
    'raise SystemExit(_external_qwen_entry())'
)


def _external_qwen_entry():
    import json
    import sys
    from videotranslator.tts.local_contract import LocalTTSRequest
    from videotranslator.tts.local_worker import _EXTERNAL_CODES, _EXTERNAL_REQUEST_LIMIT

    try:
        raw = sys.stdin.buffer.read(_EXTERNAL_REQUEST_LIMIT + 1)
        if len(raw) > _EXTERNAL_REQUEST_LIMIT:
            raise LocalTTSError('UNSUPPORTED', 'Слишком большой запрос озвучивания')
        envelope = json.loads(raw)
        if not isinstance(envelope, dict) or set(envelope) != {'request', 'fingerprint', 'model_dir', 'reference'}:
            raise ValueError('invalid request envelope')
        request = LocalTTSRequest(**envelope['request'])
        model_dir = Path(envelope['model_dir'])
        reference = None if envelope['reference'] is None else Path(envelope['reference'])
        _validate_qwen_request(request, reference)
        if request.fingerprint() != envelope['fingerprint']:
            raise LocalTTSError('MODEL_IDENTITY', 'Некорректный fingerprint запроса')
        if not model_dir.is_absolute() or (reference is not None and not reference.is_absolute()):
            raise ValueError('absolute inputs required')

        # Defense in depth only; not native network isolation.
        def guard(event, args):
            if event in ('socket.connect', 'socket.getaddrinfo', 'socket.gethostbyname', 'socket.gethostbyname_ex'):
                raise RuntimeError('Python network access denied')
        sys.addaudithook(guard)
        _qwen_job(Path.cwd() / 'speech.wav', request, model_dir, reference)
        return 0
    except MemoryError:
        return _EXTERNAL_CODES['OUT_OF_MEMORY']
    except LocalTTSError as exc:
        return _EXTERNAL_CODES.get(exc.code, 1)
    except Exception:
        return 1


def _verify_qwen_source(root, expected, cancelled=lambda: False):
    """Optional pinned source for the private bridge; legacy private tests remain separate."""
    if expected is None:
        return
    from videotranslator.models.runtime_archive import runtime_tree_digest
    try:
        if runtime_tree_digest(root, cancelled) != expected:
            raise ValueError('source integrity mismatch')
    except InterruptedError:
        raise LocalTTSError('CANCELLED', 'Озвучивание отменено') from None
    except (OSError, ValueError):
        raise LocalTTSError('RUNTIME_MISSING', 'Исходный код worker не прошёл проверку') from None


def synthesize_qwen_external(request, manager, reference_path, output, *, runtime_root,
                             runtime_pin, source_root, timeout, cancelled=lambda: False, reference_grant=None, source_tree_sha256=None):
    """Internal candidate route only. Pin/source must come from trusted development code.

    No public runtime approved; not a UI API. Hold model manager lock until child exits.
    Existing transport owns cancellation, timeout, output validation and publication.
    """
    from dataclasses import asdict
    import json
    from videotranslator.models.runtime_archive import runtime_tree_digest
    from videotranslator.models.local_packages import _item, _paths, _consent_valid
    from videotranslator.tts.local_worker import run_external_staged_worker

    _validate_qwen_request(request, reference_path)
    item, records = _item(request.engine, request.model_version)
    if request.model_sha256 != item['sha256']:
        raise LocalTTSError('MODEL_INTEGRITY', 'Модель не соответствует доверенному каталогу')
    runtime_root = Path(runtime_root).absolute()
    with manager._exclusive_model_operation():
        _check_reference_grant(reference_grant, manager, request)
        if cancelled():
            raise LocalTTSError('CANCELLED', 'Озвучивание отменено')
        try:
            actual = runtime_tree_digest(runtime_root, cancelled)
            if actual != runtime_pin.tree_sha256 or not (runtime_root / 'python.exe').is_file():
                raise ValueError('runtime integrity mismatch')
        except InterruptedError:
            raise LocalTTSError('CANCELLED', 'Озвучивание отменено') from None
        except (OSError, ValueError):
            raise LocalTTSError('RUNTIME_MISSING', 'Runtime Qwen не прошёл проверку') from None
        _verify_qwen_source(source_root, source_tree_sha256, cancelled)
        target, _, _ = _paths(manager, item, records)
        if not _consent_valid(target, item):
            raise LocalTTSError('LICENSE_REQUIRED', 'Нет согласия для установленного пакета')
        payload = json.dumps({'request': asdict(request), 'fingerprint': request.fingerprint(),
                              'model_dir': str(target.absolute()),
                              'reference': None if reference_path is None else str(Path(reference_path).absolute())},
                             ensure_ascii=False, separators=(',', ':')).encode('utf-8')
        return run_external_staged_worker([runtime_root / 'python.exe', '-I', '-B', '-c',
                                           _QWEN_BOOTSTRAP, Path(source_root).absolute()], payload, output,
                                          timeout=timeout, cancelled=cancelled, contain_tree=True)


def _verify_qwen_cache_trust(request, manager, reference_path, runtime_root, runtime_pin, scratch, cancelled):
    """Called under the model store lock before reusing private cached speech."""
    from videotranslator.models.local_packages import _item, _paths, _consent_valid, _guard, _record_path
    from videotranslator.models.local_manifest import verify_model_file
    from videotranslator.models.runtime_archive import runtime_tree_digest
    from videotranslator.tts.local_clone import _copy_checked, _cancel
    from videotranslator.tts.clone_runtime import _reference_duration
    import stat

    _cancel(cancelled)
    item, records = _item(request.engine, request.model_version)
    if request.model_sha256 != item['sha256']:
        raise LocalTTSError('MODEL_INTEGRITY', 'Модель не соответствует доверенному каталогу')
    target, _, _ = _paths(manager, item, records)
    if not _consent_valid(target, item):
        raise LocalTTSError('LICENSE_REQUIRED', 'Нет согласия для установленного пакета')
    for record in records:
        path = _record_path(target, record.name)
        _guard(path, stat.S_ISREG)
        valid = verify_model_file(path, record, cancelled=cancelled)
        _cancel(cancelled)
        if not valid:
            raise LocalTTSError('MODEL_INTEGRITY', 'Контрольная сумма модели не совпадает')
    root = Path(runtime_root).absolute()
    try:
        if runtime_tree_digest(root, cancelled) != runtime_pin.tree_sha256 or not (root / 'python.exe').is_file():
            raise ValueError('runtime integrity mismatch')
    except InterruptedError:
        raise LocalTTSError('CANCELLED', 'Озвучивание отменено') from None
    except (OSError, ValueError):
        raise LocalTTSError('RUNTIME_MISSING', 'Runtime Qwen не прошёл проверку') from None
    if reference_path is not None:
        source = Path(reference_path)
        _guard(source, stat.S_ISREG)
        reference = scratch / 'reference.wav'
        _copy_checked(source, reference, request.reference_sha256, 64 * 1024**2, False,
                      'REFERENCE_REQUIRED', cancelled)
        _reference_duration(reference)
    _cancel(cancelled)


def _private_runtime_target(manager, pin, *, create=False):
    """Versioned shared private store; never select a path from GUI/settings."""
    import re
    import stat
    from videotranslator.models.local_runtime import _guard

    if not all(isinstance(value, str) and re.fullmatch(r'[0-9a-f]{64}', value)
               for value in (pin.archive_sha256, pin.tree_sha256)):
        raise LocalTTSError('RUNTIME_MISSING', 'Некорректная идентичность runtime Qwen')
    path = manager.root.absolute()
    _guard(path, stat.S_ISDIR)
    for component in ('local_tts', 'qwen_runtime'):
        path = path / component
        if create:
            path.mkdir(exist_ok=True)
        _guard(path, stat.S_ISDIR)
    return path / ('runtime-' + pin.tree_sha256)


def _install_private_qwen_runtime(manager, archive, pin, self_test, *, cancelled=lambda: False, repair=False):
    """Explicit private archive installation; pins and self-test are trusted code inputs."""
    from videotranslator.models.runtime_archive import _install_verified_archive
    from videotranslator.tts.local_clone import _cancel

    with manager._exclusive_model_operation():
        _cancel(cancelled)
        try:
            target = _private_runtime_target(manager, pin, create=True)
            def probe(stage):
                if not (stage / 'python.exe').is_file():
                    raise ValueError('Missing Python interpreter')
                self_test(stage)
            installed = _install_verified_archive(archive, target, pin, probe, cancelled=cancelled, repair=repair)
            if not (installed / 'python.exe').is_file():
                raise ValueError('Missing Python interpreter')
            return installed
        except InterruptedError:
            raise LocalTTSError('CANCELLED', 'Установка runtime отменена') from None
        except (OSError, ValueError):
            raise LocalTTSError('RUNTIME_MISSING', 'Установка runtime Qwen не прошла проверку') from None


def _resolve_private_qwen_context(manager, request, reference_path, *, runtime_pin,
                                  source_root, source_revision, cancelled=lambda: False):
    """Resolve existing managed runtime and current model/reference rights, no downloads.

    This is an internal development route; returned context is not a readiness
    claim. Worker/cache must revalidate at use, not trust this snapshot.
    """
    import re
    import tempfile
    from videotranslator.tts.local_clone import _cancel

    _validate_qwen_request(request, reference_path)
    _cancel(cancelled)
    if not isinstance(source_revision, str) or not re.fullmatch(r'[0-9a-f]{40}', source_revision):
        raise LocalTTSError('RUNTIME_MISSING', 'Не задана исходная ревизия Qwen')
    with manager._exclusive_model_operation():
        try:
            target = _private_runtime_target(manager, runtime_pin)
        except (OSError, ValueError):
            raise LocalTTSError('RUNTIME_MISSING', 'Runtime Qwen не установлен') from None
        with tempfile.TemporaryDirectory(prefix='.qwen-context-') as tmp:
            _verify_qwen_cache_trust(request, manager, reference_path, target, runtime_pin,
                                     Path(tmp), cancelled)
    return dict(request=request, manager=manager, reference_path=reference_path,
                runtime_root=target, runtime_pin=runtime_pin, source_root=Path(source_root).absolute(),
                source_revision=source_revision)


def synthesize_qwen_cached(cache, output, *, request, manager, reference_path,
                           runtime_root, runtime_pin, source_root, source_revision,
                           timeout, cancelled=lambda: False, reference_grant=None, source_tree_sha256=None):
    """Private raw PCM cache; return True on verified recovery, False on synthesis.

    Source revision and runtime pin are trusted development inputs, not public settings.
    Raw WAV shares existing WAV retention policy. No runtime/model bytes in cache.
    """
    import hashlib
    import json
    import os
    import re
    import tempfile
    from videotranslator.tts.local_clone import _cancel
    from videotranslator.tts.local_worker import _validate_wav

    _validate_qwen_request(request, reference_path)
    _cancel(cancelled)
    if not all(isinstance(value, str) and re.fullmatch(pattern, value) for value, pattern in (
        (source_revision, r'[0-9a-f]{40}'), (runtime_pin.tree_sha256, r'[0-9a-f]{64}'),
        (runtime_pin.archive_sha256, r'[0-9a-f]{64}'))):
        raise LocalTTSError('RUNTIME_MISSING', 'Не задана доверенная идентичность runtime Qwen')
    identity = {'schema': 1, 'request': request.fingerprint(), 'runtime_tree': runtime_pin.tree_sha256,
                'runtime_archive': runtime_pin.archive_sha256, 'source_revision': source_revision}
    _check_reference_grant(reference_grant, manager, request)
    if source_tree_sha256 is not None:
        identity['source_tree'] = source_tree_sha256
    if reference_grant is not None:
        identity['reference_grant_generation'] = reference_grant.generation
    key = hashlib.sha256(json.dumps(identity, sort_keys=True, separators=(',', ':')).encode()).hexdigest()
    output = Path(output)
    guard = lambda: _cancel(cancelled)

    def digest(path):
        h = hashlib.sha256()
        with path.open('rb') as stream:
            while chunk := stream.read(1024 * 1024):
                guard()
                h.update(chunk)
        return h.hexdigest()

    with cache.key_lock(key), tempfile.TemporaryDirectory(prefix='.qwen-cache-', dir=output.parent) as tmp:
        scratch = Path(tmp)
        raw = scratch / 'speech.wav'
        # Never copy unverified cache bytes directly to the caller's destination.
        hit = False
        try:
            meta_path = cache.directory / f'{key}.json'
            with meta_path.open('rb') as stream:
                meta = json.loads(stream.read(16385))
            if (isinstance(meta, dict) and meta.get('qwen_identity') == identity and
                    cache.restore(key, str(raw), suffix='.wav')):
                _validate_wav(raw, request.sample_rate, guard)
                hit = digest(raw) == meta.get('audio_sha256')
        except LocalTTSError as exc:
            if exc.code != 'INVALID_AUDIO':
                raise
        except (OSError, ValueError):
            pass
        if hit:
            # Keep trust verification outside cache-corruption handling: a failure
            # cannot silently become a new synthesis or fall through to a cloud path.
            with manager._exclusive_model_operation():
                _verify_qwen_source(source_root, source_tree_sha256, cancelled)
                _verify_qwen_cache_trust(request, manager, reference_path, runtime_root,
                                         runtime_pin, scratch, cancelled)
                _check_reference_grant(reference_grant, manager, request)
                guard()
                os.replace(raw, output)
            return True
        raw.unlink(missing_ok=True)
        guard()
        synthesize_qwen_external(request, manager, reference_path, raw, runtime_root=runtime_root,
                                 runtime_pin=runtime_pin, source_root=source_root,
                                 timeout=timeout, cancelled=cancelled,
                                 **({"source_tree_sha256": source_tree_sha256} if source_tree_sha256 is not None else {}),
                                 **({"reference_grant": reference_grant} if reference_grant is not None else {}))
        _validate_wav(raw, request.sample_rate, guard)
        # Synthesis has released its store lock. A removal/revocation may have
        # occurred meanwhile; revalidate before publishing new audio as well.
        with manager._exclusive_model_operation():
            _verify_qwen_source(source_root, source_tree_sha256, cancelled)
            _verify_qwen_cache_trust(request, manager, reference_path, runtime_root,
                                     runtime_pin, scratch, cancelled)
            _check_reference_grant(reference_grant, manager, request)
            guard()
            cache.store(key, str(raw), {'provider': request.engine, 'qwen_identity': identity,
                                        'audio_sha256': digest(raw)}, suffix='.wav')
            guard()
            os.replace(raw, output)
        return False
