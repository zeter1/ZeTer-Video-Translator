"""Curated local AI catalog used by the runtime model manager.

Only models that are actually wired into the application are listed here.
Sizes are approximate download / installed sizes and are intentionally shown in
UI before any large network operation starts.
"""
from __future__ import annotations

from typing import Iterable

# Immutable upstream revision; hashes independently checked against LFS metadata
# and config bytes against Git blob IDs on 2026-12-26.
PIPER_VOICE_REVISION = "6992629d6fdfcf57cbf19cae34e747a532a390f6"
PIPER_VOICE_BASE = f"https://huggingface.co/rhasspy/piper-voices/resolve/{PIPER_VOICE_REVISION}"

# Single source of truth for the managed Marian EN→RU directory. Both the
# installer/integrity manager and runtime adapter import this tuple so their
# definition of a complete model cannot silently drift apart.
MARIAN_MODEL_FILES = (
    "config.json", "generation_config.json", "model.safetensors", "source.spm",
    "target.spm", "tokenizer_config.json", "vocab.json",
)

MODELS = [
    {
        "id": "argos-en-ru",
        "name": "Argos Translate — English → Russian",
        "type": "translation",
        "engine": "argos",
        "source_lang": "en",
        "target_lang": "ru",
        "size_download_mb": 187,
        "size_disk_mb": 500,
        "size_note": "≈187 МБ языковой пакет; зависимости Argos могут добавить ещё ~100–300 МБ",
        "offline": True,
        "quality": "Хорошее / быстрое",
        "recommended": True,
        "license_note": "Open-source; языковой пакет хранится локально",
        "url": "https://argos-net.com/v1/translate-en_ru-1_9.argosmodel",
        "filename": "translate-en_ru-1_9.argosmodel",
    },
    {
        "id": "marian-en-ru",
        "name": "MarianMT OPUS — English → Russian",
        "type": "translation",
        "engine": "marian",
        "source_lang": "en",
        "target_lang": "ru",
        "size_download_mb": 315,
        "size_disk_mb": 380,
        "size_note": "≈315 МБ модель; PyTorch уже нужен Whisper и обычно повторно не скачивается",
        "offline": True,
        "quality": "Очень хорошее EN→RU",
        "recommended": True,
        "license_note": "Apache-2.0 (модель Helsinki-NLP)",
        "model_repo": "Helsinki-NLP/opus-mt-en-ru",
        # Verified SFconvertbot conversion commit in the upstream repository.
        # Never deserialize the legacy pickle checkpoint in the application.
        "model_revision": "cd80d4414addb42379be7c8a75c72940372fa6c2",
    },
    {
        "id": "piper-engine",
        "name": "Piper TTS 1.8 — локальный движок",
        "type": "voice_engine",
        "engine": "piper",
        "size_download_mb": 34.1,
        "size_disk_mb": 85,
        "offline": True,
        "quality": "Озвучивает текст на компьютере. Для работы нужен один голос Piper.",
        "recommended": True,
        "license_note": "GPL-3.0 движок; голоса имеют свои лицензии",
        "pip": "piper-tts==1.8.0",
    },
]

# The four maintained Russian medium Piper voices are all ~63.3 MB including
# their tiny JSON config.  SHA256 values are for the ONNX model files.
_PIPER_RU = [
    ("dmitri", "Дмитрий", "9ed9941bac7373f2ec1be36627e0e71a349a59ca5522d4363fd50701db05193a", "c3741c9c1558fc38e902fd80d39155c32a7d019d7d17e3a43eac66b7bd3fbe09"),
    ("denis", "Денис", "879bc365cb14d1380e3f5ed6044162ccf54c99f6161871569b7f830aec3ce841", "5891b94580ae739a8cdc5d17591db6800333f85164d13599aca893883d99b9eb"),
    ("irina", "Ирина", "4b728cb782e535c3042df35a7f29c08a720e72ceb3ad681d5bc786db4011fadd", "f525573fbc96f2f8c07cb4a1299496bd1aee3b807c81a27f408a6a282310491f"),
    ("ruslan", "Руслан", "0e1ca670683224328d07a6b28d45295dd00de18f50d4b94b62882b8e39681ffa", "430d08ebafe33b6d187a7d7918517b9ab410534230d426db94452b32ebb13de1"),
]

for slug, display, sha256, config_sha256 in _PIPER_RU:
    filename = f"ru_RU-{slug}-medium.onnx"
    rel = f"ru/ru_RU/{slug}/medium"
    MODELS.append({
        "id": f"piper-{slug}-ru",
        "name": f"Piper {display} — русский medium",
        "type": "voice",
        "engine": "piper",
        "voice_code": f"ru_RU-{slug}-medium",
        "language": "ru",
        "size_download_mb": 63.3,
        "size_disk_mb": 64,
        "size_note": "63.3 МБ голос; +34.1 МБ Piper Engine при первой установке",
        "offline": True,
        "quality": (f"Читает русский перевод голосом «{display}». Нужен движок Piper."
                    if slug in ("dmitri", "denis") else
                    f"Русский голос «{display}» для прослушивания образцов. Для сборки выберите Дениса или Дмитрия."),
        "recommended": slug in {"dmitri", "irina"},
        "license_note": "MIT (rhasspy/piper-voices)",
        "filename": filename,
        "config_filename": f"{filename}.json",
        "url": f"{PIPER_VOICE_BASE}/{rel}/{filename}?download=true",
        "config_url": f"{PIPER_VOICE_BASE}/{rel}/{filename}.json?download=true",
        "sha256": sha256,
        "config_sha256": config_sha256,
        "source_revision": PIPER_VOICE_REVISION,
    })


def get_catalog() -> list[dict]:
    return [dict(item) for item in MODELS]


def get_model(model_id: str) -> dict:
    for item in MODELS:
        if item["id"] == model_id:
            return dict(item)
    raise KeyError(model_id)


def iter_piper_voices(language: str = "ru") -> Iterable[dict]:
    for item in MODELS:
        if item.get("type") == "voice" and item.get("language") == language:
            yield dict(item)


def get_recommended_for_ram(ram_gb: float):
    if ram_gb < 8:
        return ["argos-en-ru", "piper-engine", "piper-dmitri-ru"]
    return ["argos-en-ru", "marian-en-ru", "piper-engine", "piper-dmitri-ru"]
