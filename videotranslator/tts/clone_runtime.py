"""Candidate source-only CPU clone adapters. No installer, runtime lock or native sandbox."""
from array import array
from contextlib import redirect_stdout, redirect_stderr
import importlib
from importlib import metadata
import math
import json
import os
from pathlib import Path
import sys
import wave

from videotranslator.tts.local_clone import stage_clone_inputs
from videotranslator.tts.local_contract import LocalTTSError

_RUNTIME = {'xtts': ('coqui-tts', '0.29.0'), 'f5': ('f5-tts', '1.2.1')}
# Provisional job bounds, not a measured model/token or quality limit.
_MAX_TEXT_BYTES = 16 * 1024
_MAX_REFERENCE_TEXT_BYTES = 4 * 1024
_MAX_JOB_FRAMES = 20 * 60 * 24000
_F5_ARCH = dict(dim=1024, depth=22, heads=16, ff_mult=2, text_dim=512,
                text_mask_padding=False, conv_layers=4, pe_attn_head=1,
                attn_backend='torch', attn_mask_enabled=False,
                checkpoint_activations=False, torch_compile=False)


def _reference_duration(path):
    try:
        with wave.open(str(path), 'rb') as stream:
            rate, count = stream.getframerate(), stream.getnframes()
            if (stream.getnchannels(), stream.getsampwidth()) != (1, 2) or not 8000 <= rate <= 48000 or not rate <= count <= 12 * rate:
                raise ValueError('reference format or duration')
            data = stream.readframes(count)
            if len(data) != count * 2 or not any(data):
                raise ValueError('silent or truncated reference')
            return count / rate
    except (OSError, EOFError, ValueError, wave.Error):
        raise LocalTTSError('REFERENCE_REQUIRED', 'Нужен непустой PCM16 mono WAV длиной 1–12 секунд') from None


def _pcm(samples):
    if samples is not None and hasattr(samples, 'tolist'):
        if getattr(samples, 'ndim', 1) != 1 or len(samples) > 120 * 24000:
            raise LocalTTSError('INVALID_AUDIO', 'Некорректная форма или длина звука')
        samples = samples.tolist()
    if not isinstance(samples, list) or not samples or len(samples) > 120 * 24000 or not all(isinstance(x, (int, float)) and math.isfinite(x) for x in samples):
        raise LocalTTSError('INVALID_AUDIO', 'Некорректный звук от движка')
    peak = max(abs(x) for x in samples)
    if peak == 0:
        raise LocalTTSError('INVALID_AUDIO', 'Движок вернул тишину')
    scale = 32767 / max(1.0, peak)
    pcm = array('h', (round(x * scale) for x in samples))
    if not any(pcm):
        raise LocalTTSError('INVALID_AUDIO', 'Движок вернул слишком тихий звук')
    if sys.byteorder != 'little':
        pcm.byteswap()
    return pcm.tobytes()


def _load_xtts(root, reference):
    config = importlib.import_module('TTS.tts.configs.xtts_config').XttsConfig()
    config.load_json(str(root / 'config.json'))
    model = importlib.import_module('TTS.tts.models.xtts').Xtts.init_from_config(config)
    model.load_checkpoint(config, checkpoint_dir=str(root), checkpoint_path=str(root / 'model.pth'),
                          vocab_path=str(root / 'vocab.json'), speaker_file_path=str(root / 'speakers_xtts.pth'),
                          eval=True, strict=True, use_deepspeed=False)
    model.to('cpu')
    latent, speaker = model.get_conditioning_latents(audio_path=str(reference))

    def infer(text):
        return model.inference(text, 'ru', latent, speaker, enable_text_splitting=True)['wav']
    return infer


def _load_f5(root, reference, transcript):
    if not transcript.strip():
        raise LocalTTSError('REFERENCE_TEXT_REQUIRED', 'Укажите текст образца речи')
    transcript = transcript.strip()
    if transcript[-1] not in '.!?':
        transcript += '.'
    utils = importlib.import_module('f5_tts.infer.utils_infer')
    dit = importlib.import_module('f5_tts.model').DiT
    model = utils.load_model(dit, dict(_F5_ARCH), str(root / 'model_last.safetensors'),
                             mel_spec_type='vocos', vocab_file=str(root / 'vocab.txt'),
                             device='cpu', use_ema=True)
    vocoder = utils.load_vocoder(vocoder_name='vocos', is_local=True, local_path=str(root), device='cpu')
    audio = importlib.import_module('torchaudio').load(str(reference))

    def infer(text):
        # Bypass upstream preprocessing (which may run ASR) and parallel multi-batch inference.
        iterator = utils.infer_batch_process(audio, transcript, [text], model, vocoder,
                                            mel_spec_type='vocos', progress=None, device='cpu', cross_fade_duration=0)
        try:
            samples, rate, _ = next(iterator)
            if rate != 24000:
                raise LocalTTSError('INVALID_AUDIO', 'Некорректная частота звука F5')
            return samples
        finally:
            close = getattr(iterator, 'close', None)
            if close is not None:
                close()
    return infer


def _chunks(text, byte_limit):
    # Conservative UTF-8 byte budget, not a measured model/token limit.
    if byte_limit < 4:
        raise ValueError('byte limit must fit any Unicode codepoint')
    text = text.strip()
    while text:
        size = 0
        cut = 0
        last_space = 0
        for i, char in enumerate(text):
            width = len(char.encode('utf-8'))
            if size + width > byte_limit:
                break
            if char.isspace() and i:
                last_space = i
            size += width
            cut = i + 1
        if cut < len(text) and not text[cut].isspace() and last_space:
            cut = last_space
        chunk = text[:cut].strip()
        if chunk:
            yield chunk
        text = text[cut:].lstrip()


def _typed_failure(exc, torch, default):
    oom = (getattr(torch, 'OutOfMemoryError', None),
           getattr(getattr(torch, 'cuda', None), 'OutOfMemoryError', None))
    if isinstance(exc, MemoryError) or any(isinstance(cls, type) and isinstance(exc, cls) for cls in oom):
        return 'OUT_OF_MEMORY'
    if isinstance(exc, ImportError):
        return 'RUNTIME_MISSING'
    return default


def _validate_clone_request(request):
    request.validate()
    if request.engine not in _RUNTIME:
        raise LocalTTSError('UNSUPPORTED', 'Нужен запрос клонирования')
    if request.device not in ('auto', 'cpu'):
        raise LocalTTSError('DEVICE_UNAVAILABLE', 'GPU для данного runtime пока не проверен')
    try:
        if len(request.normalized_text.encode('utf-8')) > _MAX_TEXT_BYTES:
            raise LocalTTSError('UNSUPPORTED', 'Слишком длинный текст для одного задания')
        if len(request.normalized_reference_text.encode('utf-8')) > _MAX_REFERENCE_TEXT_BYTES:
            raise LocalTTSError('REFERENCE_TEXT_REQUIRED', 'Слишком длинный текст образца')
    except UnicodeError:
        raise LocalTTSError('UNSUPPORTED', 'Некорректный Unicode в запросе') from None


def _clone_job(output, request, model_dir, reference_path):
    _validate_clone_request(request)
    # Runs only inside the spawned worker. Offline flags are defense in depth, not a network sandbox.
    os.environ.update(HF_HUB_OFFLINE='1', TRANSFORMERS_OFFLINE='1', HF_DATASETS_OFFLINE='1',
                      HF_HUB_DISABLE_TELEMETRY='1')
    with stage_clone_inputs(request, model_dir, reference_path, scratch=Path(output).parent) as (root, reference):
        duration = _reference_duration(reference)
        package, version = _RUNTIME[request.engine]
        torch = None
        with open(os.devnull, 'w', encoding='utf-8') as quiet, redirect_stdout(quiet), redirect_stderr(quiet):
            try:
                if metadata.version(package) != version:
                    raise LocalTTSError('RUNTIME_MISSING', 'Требуется закреплённая версия runtime')
                torch = importlib.import_module('torch')
                if request.engine == 'xtts':
                    infer = _load_xtts(root, reference)
                    limit = 320
                else:
                    transcript = request.normalized_reference_text
                    # Bound estimated total duration; actual Russian quality/resource validation pending.
                    limit = min(256, int(len(transcript.encode('utf-8')) / duration * (30 - duration)))
                    if limit < 4:
                        raise LocalTTSError('REFERENCE_REQUIRED', 'Слишком короткий текст образца')
                    infer = _load_f5(root, reference, transcript)
            except LocalTTSError:
                raise
            except Exception as exc:
                code = _typed_failure(exc, torch, 'MODEL_LOAD_FAILED')
                raise LocalTTSError(code, 'Не удалось загрузить локальную модель') from None
            try:
                with wave.open(str(output), 'wb') as stream:
                    stream.setparams((1, 2, 24000, 0, 'NONE', 'not compressed'))
                    frames = 0
                    for chunk in _chunks(request.normalized_text, limit):
                        pcm = _pcm(infer(chunk))
                        frames += len(pcm) // 2
                        if frames > _MAX_JOB_FRAMES:
                            raise LocalTTSError('INVALID_AUDIO', 'Превышена длительность задания озвучивания')
                        stream.writeframesraw(pcm)
            except LocalTTSError:
                raise
            except Exception as exc:
                code = _typed_failure(exc, torch, 'SYNTHESIS_FAILED')
                raise LocalTTSError(code, 'Не удалось синтезировать речь') from None


def synthesize_clone_worker(request, model_dir, reference_path, output, *, timeout, cancelled=lambda: False):
    """Opt-in candidate, CPU source runtime only. Parent validates and publishes staged output."""
    _validate_clone_request(request)
    from videotranslator.tts.local_worker import run_staged_worker
    return run_staged_worker(_clone_job, (request, Path(model_dir), Path(reference_path)), output,
                             timeout=timeout, cancelled=cancelled)

_EXTERNAL_BOOTSTRAP = (
    'import sys; sys.path.insert(0, sys.argv[1]); '
    'from videotranslator.tts.clone_runtime import _external_clone_entry; '
    'raise SystemExit(_external_clone_entry())'
)


def _external_clone_entry():
    """Fixed private child entry point; no user-selected code or output path."""
    from videotranslator.models.local_packages import _consent_valid, _item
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
        _validate_clone_request(request)
        if request.fingerprint() != envelope['fingerprint']:
            raise LocalTTSError('MODEL_IDENTITY', 'Некорректный fingerprint запроса')
        model_dir = Path(envelope['model_dir'])
        reference = Path(envelope['reference'])
        if not model_dir.is_absolute() or not reference.is_absolute():
            raise ValueError('absolute inputs required')
        item, _ = _item(request.engine, request.model_version)
        if not _consent_valid(model_dir, item):
            raise LocalTTSError('LICENSE_REQUIRED', 'Нет согласия для установленного пакета')
        # Audit is defense in depth; native network isolation is not established by this.
        def guard(event, args):
            if event in ('socket.connect', 'socket.getaddrinfo', 'socket.gethostbyname', 'socket.gethostbyname_ex'):
                raise RuntimeError('Python network access denied')
        sys.addaudithook(guard)
        _clone_job(Path.cwd() / 'speech.wav', request, model_dir, reference)
        return 0
    except MemoryError:
        return _EXTERNAL_CODES['OUT_OF_MEMORY']
    except LocalTTSError as exc:
        return _EXTERNAL_CODES.get(exc.code, 1)
    except Exception:
        return 1


def synthesize_clone_external(request, model_dir, reference_path, output, *, runtime_python,
                              source_root, timeout, cancelled=lambda: False):
    """Developer-only external worker. Caller must independently verify runtime and source.

    Not wired to the public pipeline; a user-supplied executable/path is not a trust anchor.
    """
    from dataclasses import asdict
    from videotranslator.tts.local_worker import run_external_staged_worker

    _validate_clone_request(request)
    payload = json.dumps({'request': asdict(request), 'fingerprint': request.fingerprint(),
                          'model_dir': str(Path(model_dir).absolute()),
                          'reference': str(Path(reference_path).absolute())},
                         ensure_ascii=False, separators=(',', ':')).encode('utf-8')
    return run_external_staged_worker([Path(runtime_python).absolute(), '-I', '-B', '-c',
                                       _EXTERNAL_BOOTSTRAP, Path(source_root).absolute()], payload, output,
                                      timeout=timeout, cancelled=cancelled)
