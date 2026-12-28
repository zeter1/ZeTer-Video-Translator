"""Opt-in local TTS request contract; no runtime imports or network side effects.

Model SHA-256 is an identity (multi-file models use a manifest digest), not
proof of trust. A model manager must independently verify a trusted manifest
before opening any weights. Existing automatic TTS routing is unaffected.
"""
from __future__ import annotations

from dataclasses import dataclass, field
import hashlib
import json
import re
from types import MappingProxyType
import unicodedata

SILERO_VOICES = MappingProxyType({
    "aidar": "Айдар", "baya": "Бая", "kseniya": "Ксения",
    "xenia": "Xenia", "eugene": "Евгений",
})


QWEN_VOICES = ("vivian", "serena", "uncle_fu", "dylan", "eric", "ryan", "aiden", "ono_anna", "sohee")
COMMERCIAL_TTS_MODES = ("qwen_custom", "qwen_base")
# Reserved for fail-closed loading of historical settings/tasks, not a supported engine.
RETIRED_TTS_MODE = "chatterbox"
RETIRED_TTS_MESSAGE = "Chatterbox больше не поддерживается. Выберите другой голос явно."
LOCAL_TTS_MODES = ("silero", "xtts", "f5", *COMMERCIAL_TTS_MODES, RETIRED_TTS_MODE)


class LocalTTSError(RuntimeError):
    """Stable error code, with a message that must not contain reference audio/text."""

    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code


def _sha256(value: str) -> bool:
    return isinstance(value, str) and re.fullmatch(r"[0-9a-f]{64}", value) is not None


@dataclass(frozen=True)
class LocalTTSRequest:
    text: str = field(repr=False)
    language: str
    engine: str
    voice: str
    model_sha256: str
    model_version: str
    license_accepted: bool = False
    device: str = "auto"
    sample_rate: int = 24000
    reference_sha256: str = field(default="", repr=False)
    reference_authorized: bool = False
    reference_text: str = field(default="", repr=False)

    def validate(self) -> None:
        if not isinstance(self.text, str) or not self.text.strip():
            raise LocalTTSError("EMPTY_TEXT", "Не задан текст для озвучивания")
        if self.engine == RETIRED_TTS_MODE:
            raise LocalTTSError("UNSUPPORTED", RETIRED_TTS_MESSAGE)
        if self.engine not in LOCAL_TTS_MODES or self.language != "ru":
            raise LocalTTSError("UNSUPPORTED", "Неподдерживаемый движок или язык")
        if self.license_accepted is not True:
            raise LocalTTSError("LICENSE_REQUIRED", "Необходимо принять условия модели")
        if not _sha256(self.model_sha256) or not isinstance(self.model_version, str) or not self.model_version.strip():
            raise LocalTTSError("MODEL_IDENTITY", "Не задана версия или хэш модели")
        if self.device not in ("auto", "cpu", "cuda"):
            raise LocalTTSError("DEVICE_UNAVAILABLE", "Неподдерживаемое устройство")
        if not isinstance(self.reference_text, str):
            raise LocalTTSError("REFERENCE_TEXT_REQUIRED", "Некорректный текст образца")
        if self.engine == "silero":
            if self.voice not in SILERO_VOICES or self.model_version != "v5_6_ru":
                raise LocalTTSError("UNSUPPORTED", "Неизвестный голос или версия Silero")
            if self.sample_rate not in (8000, 24000, 48000):
                raise LocalTTSError("FORMAT", "Неподдерживаемая частота Silero")
            if self.reference_sha256 or self.reference_text or self.reference_authorized:
                raise LocalTTSError("UNSUPPORTED", "Silero не принимает голосовой образец")
        elif self.engine == "qwen_custom":
            if self.voice not in QWEN_VOICES or self.sample_rate != 24000:
                raise LocalTTSError("UNSUPPORTED", "Неизвестный голос или формат Qwen")
            if self.reference_sha256 or self.reference_text or self.reference_authorized:
                raise LocalTTSError("UNSUPPORTED", "Готовый голос Qwen не принимает образец")
        else:
            if self.voice != "reference" or self.sample_rate != 24000:
                raise LocalTTSError("UNSUPPORTED", "Неподдерживаемый формат клонирования")
            if self.reference_authorized is not True or not _sha256(self.reference_sha256):
                raise LocalTTSError("REFERENCE_REQUIRED", "Нужен образец и подтверждение прав на голос")
            if self.engine in ("f5", "qwen_base") and (not isinstance(self.reference_text, str) or not self.reference_text.strip()):
                raise LocalTTSError("REFERENCE_TEXT_REQUIRED", "Укажите текст образца речи")

    @property
    def normalized_text(self) -> str:
        return unicodedata.normalize("NFC", self.text.strip())

    @property
    def normalized_reference_text(self) -> str:
        return unicodedata.normalize("NFC", self.reference_text.strip())

    def fingerprint(self) -> str:
        self.validate()
        payload = {
            "schema": 2, "engine": self.engine, "voice": self.voice,
            "language": self.language, "model_version": self.model_version,
            "model_sha256": self.model_sha256, "device": self.device,
            "sample_rate": self.sample_rate,
            "text": self.normalized_text,
            "reference_sha256": self.reference_sha256,
            "reference_text": self.normalized_reference_text,
        }
        encoded = json.dumps(payload, sort_keys=True, ensure_ascii=True, separators=(",", ":"))
        return hashlib.sha256(encoded.encode("utf-8")).hexdigest()


def require_local_pipeline_ready(mode) -> None:
    """Block reserved local modes until verified synthesis is wired end to end."""
    if mode == RETIRED_TTS_MODE:
        raise LocalTTSError("RUNTIME_UNAVAILABLE", RETIRED_TTS_MESSAGE)
    if mode in LOCAL_TTS_MODES:
        raise LocalTTSError("RUNTIME_UNAVAILABLE", "Локальный движок пока недоступен. Выберите другой голос явно.")
