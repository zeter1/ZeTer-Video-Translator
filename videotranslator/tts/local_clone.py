"""Internal clone-input staging. Candidate records, not an installer or inference runtime."""
from contextlib import contextmanager
import hashlib
import json
import errno
import shutil
from pathlib import Path
import tempfile

from videotranslator.models.local_manifest import ModelFile
from videotranslator.tts.local_contract import LocalTTSError

_XTTS = 'https://huggingface.co/coqui/XTTS-v2/resolve/6b5c4844e7dcd49d8c160fcd3c9a6e87de213fbe/'
_F5 = 'https://huggingface.co/hotstone228/F5-TTS-Russian/resolve/4b9fcb51e68b0b7e96dbc8c9df3d80b4a835b914/'
_VOCOS = 'https://huggingface.co/charactr/vocos-mel-24khz/resolve/0feb3fdd929bcd6649e0e7c5a688cf7dd012ef21/'
_RECORDS = {
    ('xtts', 'v2.0.2'): (
        ModelFile('model.pth', _XTTS+'model.pth', 1863601630, '6817f33ceb69480a4a665a91b61461f0aca6dd1397c0ba46ebffbe13c6f5fe80'),
        ModelFile('speakers_xtts.pth', _XTTS+'speakers_xtts.pth', 7754818, '14aec53dbf98ca82d05783785eab4dd2490fe808e391c6c9cda313373afc8801'),
        ModelFile('config.json', _XTTS+'config.json', 4355, '7187e9fb84193c2780769227ba07eeb1b74b474a52cd5f9d537964a566a8dc90'),
        ModelFile('vocab.json', _XTTS+'vocab.json', 335171, 'df6f3454c184d2d01c5461ac82087da2eacff6aaafc9fdf65b8264550d5cb779'),
    ),
    ('f5', '4b9fcb51e68b0b7e96dbc8c9df3d80b4a835b914'): (
        ModelFile('model_last.safetensors', _F5+'model_last.safetensors', 1348435761, 'f6cf6e0e8f7a5c0d1303710729fc44dbdea58e31c69a90d8aaa0f00c37e034c4'),
        ModelFile('setting.json', _F5+'setting.json', 565, 'd27021bbb9d29d061e93559f32556e14243532c714703780ef5e661b4dd05d99'),
        ModelFile('vocab.txt', _F5+'vocab.txt', 13800, '2a05f992e00af9b0bd3800a8d23e78d520dbd705284ed2eedb5f4bd29398fa3c'),
        ModelFile('config.yaml', _VOCOS+'config.yaml', 461, 'da9033922f969a47f0c160010226919e59f27761fd5066f3828d46de6650b0fc'),
        ModelFile('pytorch_model.bin', _VOCOS+'pytorch_model.bin', 54365991, '97ec976ad1fd67a33ab2682d29c0ac7df85234fae875aefcc5fb215681a91b2a'),
    ),
}


def trusted_clone_files(engine, version):
    try:
        records = _RECORDS[engine, version]
    except KeyError:
        raise LocalTTSError('MODEL_IDENTITY', 'Неизвестная версия модели') from None
    identity = [engine, version, [(r.name, r.size_bytes, r.sha256) for r in records]]
    digest = hashlib.sha256(json.dumps(identity, separators=(',', ':')).encode()).hexdigest()
    return digest, records


def _cancel(cancelled):
    if cancelled():
        raise LocalTTSError('CANCELLED', 'Озвучивание отменено')


def _copy_checked(source, dest, digest, limit, exact, code, cancelled):
    size = 0
    hasher = hashlib.sha256()
    try:
        if source.is_symlink() or not source.is_file():
            raise LocalTTSError(code, 'Файл отсутствует или недопустим')
        with source.open('rb') as src, dest.open('xb') as dst:
            while chunk := src.read(1024 * 1024):
                _cancel(cancelled)
                size += len(chunk)
                if size > limit:
                    raise LocalTTSError(code, 'Некорректный размер файла')
                hasher.update(chunk)
                dst.write(chunk)
        _cancel(cancelled)
        if not size or (exact and size != limit) or hasher.hexdigest() != digest:
            raise LocalTTSError(code, 'Контрольная сумма или размер не совпадает')
    except OSError as exc:
        if exc.errno == errno.ENOSPC:
            raise LocalTTSError('OUTPUT_FAILED', 'Недостаточно места для локальной озвучки') from None
        raise LocalTTSError(code, 'Не удалось подготовить файл') from None


@contextmanager
def stage_clone_inputs(request, model_dir, reference_path, *, scratch, cancelled=lambda: False):
    """Yield only verified temporary copies. Caller owns the private scratch context.

    This is not a native sandbox or defense against another process of the same user.
    Reference bytes are verified, not decoded here. No runtime imports or downloads.
    """
    request.validate()
    _cancel(cancelled)
    identity, records = trusted_clone_files(request.engine, request.model_version)
    if request.model_sha256 != identity:
        raise LocalTTSError('MODEL_INTEGRITY', 'Модель не соответствует доверенному каталогу')
    # Reserve room for verified weights, reference (64 MiB cap), and output.
    required = sum(record.size_bytes for record in records) + 128 * 1024 * 1024
    try:
        free = shutil.disk_usage(scratch).free
    except OSError:
        raise LocalTTSError('OUTPUT_FAILED', 'Не удалось проверить свободное место') from None
    if free < required:
        raise LocalTTSError('OUTPUT_FAILED', 'Недостаточно места для локальной озвучки')
    _cancel(cancelled)
    with tempfile.TemporaryDirectory(prefix='.clone-', dir=scratch) as root:
        root = Path(root)
        model = root / 'model'
        model.mkdir()
        reference = root / 'reference.wav'
        # Provisional bound for a short reference; actual WAV validation belongs to the adapter.
        _copy_checked(Path(reference_path), reference, request.reference_sha256,
                      64 * 1024 * 1024, False, 'REFERENCE_REQUIRED', cancelled)
        for record in records:
            _copy_checked(Path(model_dir) / record.name, model / record.name, record.sha256,
                          record.size_bytes, True, 'MODEL_INTEGRITY', cancelled)
        _cancel(cancelled)
        yield model, reference
