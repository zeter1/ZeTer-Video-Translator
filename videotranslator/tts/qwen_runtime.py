"""Private Qwen candidate inference; not a public installer or trust boundary.

Only call inside the isolated worker with independently verified, privately
staged model and reference files. Real runtime and model pins are pending.
"""
import importlib
from pathlib import Path

from videotranslator.tts.local_contract import LocalTTSError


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
