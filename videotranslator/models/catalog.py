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

# The original Russian medium Piper voices are all ~63.3 MB including
# their tiny JSON config.  SHA256 values are for the ONNX model files.
_PIPER_RU = [
    ("dmitri", "Дмитрий", "9ed9941bac7373f2ec1be36627e0e71a349a59ca5522d4363fd50701db05193a", "c3741c9c1558fc38e902fd80d39155c32a7d019d7d17e3a43eac66b7bd3fbe09"),
    ("denis", "Денис", "879bc365cb14d1380e3f5ed6044162ccf54c99f6161871569b7f830aec3ce841", "5891b94580ae739a8cdc5d17591db6800333f85164d13599aca893883d99b9eb"),
    ("irina", "Ирина", "4b728cb782e535c3042df35a7f29c08a720e72ceb3ad681d5bc786db4011fadd", "f525573fbc96f2f8c07cb4a1299496bd1aee3b807c81a27f408a6a282310491f"),
    ("ruslan", "Руслан", "0e1ca670683224328d07a6b28d45295dd00de18f50d4b94b62882b8e39681ffa", "430d08ebafe33b6d187a7d7918517b9ab410534230d426db94452b32ebb13de1"),
]

# Sources with different releases and attribution. Model and sidecar stay paired.
_EXTRA_PIPER = [
    ("natasha", "Наташа", "rhasspy/piper-voices", "b35e8d70c72a6e090b48d2886a80bce91d8a9593",
     "ru/ru_RU/natasha/medium/ru_RU-natasha-medium.onnx",
     "e8b6fda373e043e0e45d806c92eb782aec3b92e7c04633f44eecde6cd9538b7e",
     "f3d579337ceba34873c7ef473c522eb83d00587e09863b7991afdc886846e64c",
     "rhasspy · SOVA TTS, Natasha · данные CC BY 4.0", "Женский голос на основе записей SOVA TTS."),
    ("valya", "Валя", "nonamebard/valya-piper-tts", "2d96f5f6d463dd3b8cc04c8683245a3c8827cbab",
     "ru_RU-valya-medium.onnx",
     "3c15435c312238b0d787e1d08369c75b3950d06d39b991ee79b604e2d3ec4de7",
     "d6d8bb703006b34d5b0bbbbcf1f4ebfde7c66494d4f4c20b355deb5d410b2179",
     "nonamebard · MIT · основа Piper Ирина (RHVoice)", "Женский голос на основе Ирины."),
    ("berkut", "Беркут", "Vivean/berkut-piper-tts", "b46b62d777d21defddd82f895e0401a221bb80db",
     "ru_RU-berkut-v4.onnx",
     "e9597a9227c7f9ad47c883f5aee01229f41a034ac6163f7c3d3fd680f81afe5b",
     "ae735a193d3423adb00ae3d05312cd8e3c78b17112b0603553585066888b30d3",
     "Vivean · CC BY-NC 4.0 · с указанием авторства", "Мужской голос для коротких фраз. Только некоммерческое использование."),
]

for slug, display, repo, revision, remote, sha256, config_sha256, license_note, description in [
    (slug, name, "rhasspy/piper-voices", PIPER_VOICE_REVISION,
     f"ru/ru_RU/{slug}/medium/ru_RU-{slug}-medium.onnx", sha, config,
     "MIT (rhasspy/piper-voices)", f"Читает русский перевод голосом «{name}». Нужен движок Piper.")
    for slug, name, sha, config in _PIPER_RU
] + _EXTRA_PIPER:
    filename = remote.rsplit("/", 1)[-1]
    url = f"https://huggingface.co/{repo}/resolve/{revision}/{remote}"
    size = 63.6 if slug in {"valya", "berkut"} else 63.3
    MODELS.append({
        "id": f"piper-{slug}-ru",
        "name": f"Piper {display} — русский" if slug == "berkut" else f"Piper {display} — русский medium",
        "type": "voice",
        "engine": "piper",
        "voice_code": filename.removesuffix(".onnx"),
        "language": "ru",
        "size_download_mb": size,
        "size_disk_mb": 64,
        "size_note": f"{size} МБ голос; +34.1 МБ Piper Engine при первой установке",
        "offline": True,
        "quality": description,
        "recommended": slug in {"dmitri", "natasha"},
        "license_note": license_note,
        "filename": filename,
        "config_filename": f"{filename}.json",
        "url": f"{url}?download=true",
        "config_url": f"{url}.json?download=true",
        "sha256": sha256,
        "config_sha256": config_sha256,
        "source_revision": revision,
    })


SILERO_ID = "silero-v5-6-ru"
SILERO_SPEAKERS = {
    "aidar": "Айдар", "baya": "Бая", "kseniya": "Ксения",
    "xenia": "Ксения (Xenia)", "eugene": "Евгений",
}
MODELS.append({
    "id": SILERO_ID, "type": "voice", "engine": "silero", "language": "ru",
    "name": "Silero 5.6 — пять русских голосов",
    "quality": "Айдар, Бая, Ксения, Xenia и Евгений. Автоударения, 48 кГц. Только некоммерческое использование.",
    "size_download_mb": 147.7, "size_disk_mb": 148, "offline": True, "recommended": True,
    "size_note": "148 МБ за все пять голосов · процессор с AVX2",
    "license_note": "Silero Team · CC BY-NC-SA 4.0 · с указанием авторства",
    "filename": "v5_6_ru.pt", "bytes": 147664410,
    "url": "https://models.silero.ai/models/tts/ru/v5_6_ru.pt",
    "sha256": "04cc9b1d08ce38bcaa9d02c488d80d3e6806d17f7eaa7c95982f36a3cbf50b2e",
})


def voice_choices(item: dict) -> dict[str, str]:
    """Stable selection IDs, distinct from the shared installation ID."""
    if item["type"] != "voice":
        return {}
    if item["engine"] == "silero":
        return {f"silero-{key}-ru": f"Silero · {name}" for key, name in SILERO_SPEAKERS.items()}
    return {item["id"]: item["name"].split(" — ")[0]}


def voice_model(voice_id: str) -> dict | None:
    return next((row for row in get_catalog() if voice_id in voice_choices(row)), None)


def get_catalog() -> list[dict]:
    return [dict(item) for item in MODELS]


def get_model(model_id: str) -> dict:
    for item in MODELS:
        if item["id"] == model_id:
            return dict(item)
    raise KeyError(model_id)


def iter_piper_voices(language: str = "ru") -> Iterable[dict]:
    for item in MODELS:
        if item.get("engine") == "piper" and item.get("language") == language:
            yield dict(item)


def get_recommended_for_ram(ram_gb: float):
    if ram_gb < 8:
        return ["argos-en-ru", "piper-engine", "piper-dmitri-ru"]
    return ["argos-en-ru", "marian-en-ru", "piper-engine", "piper-dmitri-ru"]
