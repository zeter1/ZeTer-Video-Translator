"""Read-only resolution of the reserved Silero model-store path, not an installer."""
from pathlib import Path

from videotranslator.models.local_manifest import get_local_manifest, verify_model_file
from videotranslator.tts.local_contract import LocalTTSError, SILERO_VOICES


def resolve_installed_silero(root, voice, *, license_accepted=False, cancelled=lambda: False):
    """Return the exact local file and trust record; never download or fall back."""
    def guard():
        if cancelled():
            raise LocalTTSError('CANCELLED', 'Озвучивание отменено')

    guard()
    if license_accepted is not True:
        raise LocalTTSError('LICENSE_REQUIRED', 'Необходимо принять условия Silero')
    if not isinstance(voice, str) or voice not in SILERO_VOICES:
        raise LocalTTSError('UNSUPPORTED', 'Неизвестный голос Silero')
    manifest = get_local_manifest('silero', 'v5_6_ru')
    record = manifest.files[0]
    path = Path(root)
    try:
        for part in ('local_tts', manifest.engine, manifest.version, record.name):
            path = path / part
            if path.is_symlink() or getattr(path, 'is_junction', lambda: False)():
                raise LocalTTSError('MODEL_INTEGRITY', 'Ссылка вместо файла модели Silero')
        if not path.is_file():
            raise LocalTTSError('MODEL_MISSING', 'Модель Silero не установлена')
        valid = verify_model_file(path, record, cancelled=cancelled)
        guard()
        if not valid:
            raise LocalTTSError('MODEL_INTEGRITY', 'Контрольная сумма Silero не совпадает')
    except OSError:
        raise LocalTTSError('MODEL_INTEGRITY', 'Не удалось проверить модель Silero') from None
    # The worker must still verify the private bytes before deserialization.
    return path, record
